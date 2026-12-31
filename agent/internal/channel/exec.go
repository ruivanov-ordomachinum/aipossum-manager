package channel

import (
	"context"
	"encoding/json"
	"fmt"
	"sync"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

// Runtime — то, что агент умеет делать с контейнерами (runtime.Docker; в тестах — фейк).
type Runtime interface {
	Start(ctx context.Context, spec *pb.ModelSpec, progress func(uint32, string)) error
	Stop(ctx context.Context, modelID string) error
	StopAll(ctx context.Context) error
	EnvInstall(ctx context.Context, e *pb.EnvInstallSpec, progress func(uint32, string)) (*pb.EnvironmentInfo, error)
	EnvRemove(ctx context.Context, e *pb.EnvInstallSpec) error
	Logs(ctx context.Context, modelID string, tail int) (*pb.ModelLogs, error)
	Weights(ctx context.Context, op pb.Command_Op, w *pb.WeightsOp, progress func(uint32, string)) (*pb.WeightsInventory, error)
	RunningModelIDs(ctx context.Context) []string
}

// Net — сеть узла (netcfg.Manager); nil — команда NET не поддерживается.
type Net interface {
	Handle(ctx context.Context, op *pb.NetOp) (any, error)
}

// Updater — обновление самого агента (selfupdate.Updater); nil — команда AGENT_UPDATE не поддерживается.
type Updater interface {
	Can() (bool, string)
	Handle(ctx context.Context, id string, s *pb.AgentUpdateSpec, progress func(uint32, string)) error
	Confirm() error
}

// executor выполняет команды асинхронно и идемпотентно по Command.id (CP повторяет их после переподключения).
type executor struct {
	rt  Runtime
	net Net
	upd Updater

	mu       sync.Mutex
	done     map[string]*pb.CommandAck     // финальные ACK — повтор команды получает тот же ответ
	inflight map[string]context.CancelFunc // command id → отмена
	canceled map[string]string             // command id → причина отмены по просьбе CP
	byModel  map[string]string             // model id → command id запуска в процессе
}

func newExecutor(rt Runtime) *executor {
	return &executor{rt: rt, done: map[string]*pb.CommandAck{}, inflight: map[string]context.CancelFunc{}, canceled: map[string]string{},
		byModel: map[string]string{}}
}

func ack(id string, st pb.CommandAck_AckStatus, err error) *pb.CommandAck {
	a := &pb.CommandAck{CommandId: id, Status: st, TsMs: time.Now().UnixMilli()}
	if err != nil {
		a.Error = &pb.ErrorInfo{Code: "unprocessable", Message: err.Error()}
	}
	return a
}

// handle возвращается сразу; send вызывается из горутины команды (send потокобезопасен).
func (x *executor) handle(ctx context.Context, c *pb.Command, send func(*pb.AgentMessage) error) {
	sendAck := func(a *pb.CommandAck) { _ = send(&pb.AgentMessage{Msg: &pb.AgentMessage_Ack{Ack: a}}) }
	x.mu.Lock()
	if a, ok := x.done[c.Id]; ok {
		x.mu.Unlock()
		sendAck(a)
		return
	}
	if _, ok := x.inflight[c.Id]; ok {
		x.mu.Unlock()
		sendAck(ack(c.Id, pb.CommandAck_ACK_ACCEPTED, nil))
		return
	}
	// stop отменяет незавершённый запуск той же модели
	if c.Op == pb.Command_STOP_MODEL {
		if sid, ok := x.byModel[c.ModelId]; ok {
			if cancel := x.inflight[sid]; cancel != nil {
				cancel()
			}
		}
	}
	// команда живёт дольше потока: при обрыве канала запуск продолжается, итог уйдёт при повторе команды
	cctx, cancel := context.WithCancel(context.WithoutCancel(ctx))
	x.inflight[c.Id] = cancel
	if c.Op == pb.Command_START_MODEL {
		x.byModel[c.ModelId] = c.Id
	}
	x.mu.Unlock()
	sendAck(ack(c.Id, pb.CommandAck_ACK_ACCEPTED, nil))

	go func() {
		defer cancel()
		progress := func(pct uint32, msg string) {
			_ = send(&pb.AgentMessage{Msg: &pb.AgentMessage_Progress{Progress: &pb.CommandProgress{
				CommandId: c.Id, ProgressPct: pct, Message: msg, TsMs: time.Now().UnixMilli()}}})
		}
		var err error
		switch c.Op {
		case pb.Command_START_MODEL:
			err = x.rt.Start(cctx, c.GetModel(), progress)
		case pb.Command_STOP_MODEL:
			err = x.rt.Stop(cctx, c.ModelId)
		case pb.Command_DRAIN:
			err = x.rt.StopAll(cctx)
		case pb.Command_ENV_INSTALL:
			var info *pb.EnvironmentInfo
			info, err = x.rt.EnvInstall(cctx, c.GetEnv(), progress)
			if info != nil {
				_ = send(&pb.AgentMessage{Msg: &pb.AgentMessage_EnvStatus{EnvStatus: info}})
			}
		case pb.Command_ENV_REMOVE:
			err = x.rt.EnvRemove(cctx, c.GetEnv())
		case pb.Command_MODEL_LOGS:
			var lg *pb.ModelLogs
			lg, err = x.rt.Logs(cctx, c.ModelId, int(c.LogTail))
			if lg != nil {
				lg.CommandId = c.Id
				_ = send(&pb.AgentMessage{Msg: &pb.AgentMessage_ModelLogs{ModelLogs: lg}})
			}
		case pb.Command_NET:
			if x.net == nil {
				err = errUnsupported(c.Op)
				break
			}
			var res any
			res, err = x.net.Handle(cctx, c.GetNet())
			if err == nil {
				b, _ := json.Marshal(res)
				_ = send(&pb.AgentMessage{Msg: &pb.AgentMessage_NetResult{NetResult: &pb.NetResult{
					CommandId: c.Id, Json: string(b)}}})
			}
		case pb.Command_AGENT_UPDATE:
			if x.upd == nil {
				err = errUnsupported(c.Op)
				break
			}
			err = x.upd.Handle(cctx, c.Id, c.GetUpdate(), progress)
		case pb.Command_WEIGHTS_SCAN, pb.Command_WEIGHTS_FETCH, pb.Command_WEIGHTS_DELETE:
			var inv *pb.WeightsInventory
			inv, err = x.rt.Weights(cctx, c.Op, c.GetWeights(), progress)
			if inv != nil {
				_ = send(&pb.AgentMessage{Msg: &pb.AgentMessage_WeightsInventory{WeightsInventory: inv}})
			}
		default:
			err = errUnsupported(c.Op)
		}
		x.mu.Lock()
		if why, ok := x.canceled[c.Id]; ok && err != nil {
			err = fmt.Errorf("отменено: %s", why)
		}
		delete(x.canceled, c.Id)
		x.mu.Unlock()
		a := ack(c.Id, pb.CommandAck_ACK_DONE, nil)
		if err != nil {
			a = ack(c.Id, pb.CommandAck_ACK_FAILED, err)
		}
		x.mu.Lock()
		x.done[c.Id] = a
		delete(x.inflight, c.Id)
		if x.byModel[c.ModelId] == c.Id {
			delete(x.byModel, c.ModelId)
		}
		x.mu.Unlock()
		sendAck(a)
	}()
}

// cancel — CP просит прервать идущую команду (установка окружения, скачивание весов): контекст команды
// отменяется, docker pull/load и загрузки прерываются, ответом уходит ACK_FAILED «отменено: …».
func (x *executor) cancel(id, reason string) {
	x.mu.Lock()
	defer x.mu.Unlock()
	if f := x.inflight[id]; f != nil {
		if reason == "" {
			reason = "по запросу"
		}
		x.canceled[id] = reason
		f()
	}
}

type errUnsupported pb.Command_Op

func (e errUnsupported) Error() string {
	return "команда не поддерживается этой версией агента: " + pb.Command_Op(e).String()
}
