package channel

import (
	"context"
	"sync"
	"testing"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

type fakeRT struct {
	started chan struct{}
	mu      sync.Mutex
	starts  int
}

func (f *fakeRT) Start(ctx context.Context, _ *pb.ModelSpec, p func(uint32, string)) error {
	f.mu.Lock()
	f.starts++
	f.mu.Unlock()
	p(10, "loading")
	close(f.started)
	<-ctx.Done() // «долгая загрузка», прерывается stop
	return ctx.Err()
}
func (f *fakeRT) Stop(context.Context, string) error                  { return nil }
func (f *fakeRT) StopAll(context.Context) error                       { return nil }
func (f *fakeRT) EnvRemove(context.Context, *pb.EnvInstallSpec) error { return nil }
func (f *fakeRT) Logs(context.Context, string, int) (*pb.ModelLogs, error) {
	return &pb.ModelLogs{}, nil
}
func (f *fakeRT) Weights(context.Context, pb.Command_Op, *pb.WeightsOp, func(uint32, string)) (*pb.WeightsInventory, error) {
	return &pb.WeightsInventory{}, nil
}

func (f *fakeRT) EnvInstall(context.Context, *pb.EnvInstallSpec, func(uint32, string)) (*pb.EnvironmentInfo, error) {
	return &pb.EnvironmentInfo{Status: pb.EnvironmentInfo_INSTALLED}, nil
}
func (f *fakeRT) RunningModelIDs(context.Context) []string { return nil }

type sink struct {
	mu   sync.Mutex
	msgs []*pb.AgentMessage
}

func (s *sink) send(m *pb.AgentMessage) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.msgs = append(s.msgs, m)
	return nil
}

func (s *sink) acks(id string) []pb.CommandAck_AckStatus {
	s.mu.Lock()
	defer s.mu.Unlock()
	var r []pb.CommandAck_AckStatus
	for _, m := range s.msgs {
		if a := m.GetAck(); a != nil && a.CommandId == id {
			r = append(r, a.Status)
		}
	}
	return r
}

func waitFor(t *testing.T, f func() bool) {
	t.Helper()
	for i := 0; i < 200; i++ {
		if f() {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatal("timeout")
}

func TestExecutorDedupAndStopCancelsStart(t *testing.T) {
	rt := &fakeRT{started: make(chan struct{})}
	x, s := newExecutor(rt), &sink{}
	start := &pb.Command{Id: "c1", Op: pb.Command_START_MODEL, ModelId: "m1", Payload: &pb.Command_Model{Model: &pb.ModelSpec{}}}
	x.handle(context.Background(), start, s.send)
	<-rt.started
	x.handle(context.Background(), start, s.send) // повтор после переподключения — второй Start не запускается
	if rt.starts != 1 {
		t.Fatal(rt.starts)
	}
	x.handle(context.Background(), &pb.Command{Id: "c2", Op: pb.Command_STOP_MODEL, ModelId: "m1"}, s.send)
	waitFor(t, func() bool { return len(s.acks("c1")) == 3 && len(s.acks("c2")) == 2 })
	if a := s.acks("c1"); a[2] != pb.CommandAck_ACK_FAILED {
		t.Fatal(a)
	}
	if a := s.acks("c2"); a[1] != pb.CommandAck_ACK_DONE {
		t.Fatal(a)
	}
	x.handle(context.Background(), start, s.send) // после завершения — тот же финальный ACK
	waitFor(t, func() bool { return len(s.acks("c1")) == 4 })
	if a := s.acks("c1"); a[3] != pb.CommandAck_ACK_FAILED || rt.starts != 1 {
		t.Fatal(a, rt.starts)
	}
}

func TestExecutorEnvInstallSendsStatus(t *testing.T) {
	x, s := newExecutor(&fakeRT{started: make(chan struct{})}), &sink{}
	x.handle(context.Background(), &pb.Command{Id: "e1", Op: pb.Command_ENV_INSTALL,
		Payload: &pb.Command_Env{Env: &pb.EnvInstallSpec{Image: "x"}}}, s.send)
	waitFor(t, func() bool { return len(s.acks("e1")) == 2 })
	found := false
	for _, m := range s.msgs {
		found = found || m.GetEnvStatus() != nil
	}
	if !found {
		t.Fatal("нет env_status")
	}
}

func TestExecutorCancelByCP(t *testing.T) {
	rt := &fakeRT{started: make(chan struct{})}
	x, s := newExecutor(rt), &sink{}
	x.handle(context.Background(), &pb.Command{Id: "c1", Op: pb.Command_START_MODEL, ModelId: "m1",
		Payload: &pb.Command_Model{Model: &pb.ModelSpec{}}}, s.send)
	<-rt.started
	x.cancel("nope", "")             // чужая/завершённая команда — ничего
	x.cancel("c1", "завис на 2 мин") // CP: «Отменить»
	waitFor(t, func() bool { return len(s.acks("c1")) == 2 })
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, m := range s.msgs {
		if a := m.GetAck(); a != nil && a.Status == pb.CommandAck_ACK_FAILED {
			if a.Error.GetMessage() != "отменено: завис на 2 мин" {
				t.Fatal(a.Error.GetMessage())
			}
			return
		}
	}
	t.Fatal("нет ACK_FAILED")
}
