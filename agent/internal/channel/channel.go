// Package channel держит единственный mTLS-поток агента к CP:18443 (ADR-001 §7, protocol-mtls-grpc.md §4):
// Hello → Welcome, heartbeat 5 с, телеметрия, команды; переподключение с backoff 1→30 с;
// ротация leaf на 80% TTL через RotateCredential.
package channel

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math/rand/v2"
	"sync"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/keepalive"
	"google.golang.org/grpc/status"

	"github.com/dgx-kit/agent/internal/state"
	"github.com/dgx-kit/agent/internal/telemetry"
	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

// ErrRejected — CP отказал узлу (удалён или отозван): переподключение бессмысленно, нужен повторный join.
var ErrRejected = errors.New("CP отклонил узел (удалён или отозван)")

const CPSpiffeID = "spiffe://dgx.local/cp"

type Agent struct {
	Store     state.Store
	Config    state.Config
	Version   string
	Telemetry telemetry.Source
	Log       *slog.Logger

	Runtime        Runtime
	Net            Net           // сеть узла; nil — без управления сетью
	Update         Updater       // обновление самого агента; nil — без него
	HeartbeatEvery time.Duration // по умолчанию 5 с
	RotateAt       float64       // доля TTL, по умолчанию 0.8

	OnClient func(pb.NodeChannelClient) // канал готов (selfupdate берёт из него FetchAgent)

	exec *executor

	mu   sync.RWMutex
	cert tls.Certificate
	ca   *x509.CertPool
}

// verifyCP: цепочка до pinned CA и SAN URI spiffe://dgx.local/cp. Имя хоста не проверяем — к CP ходят по IP
// прямого линка, идентичность задаёт SPIFFE ID (SPIFFE-совместимо, без SPIRE).
func verifyCP(ca *x509.CertPool) func([][]byte, [][]*x509.Certificate) error {
	return func(raw [][]byte, _ [][]*x509.Certificate) error {
		if len(raw) == 0 {
			return errors.New("CP не предъявил сертификат")
		}
		leaf, err := x509.ParseCertificate(raw[0])
		if err != nil {
			return err
		}
		inter := x509.NewCertPool()
		for _, r := range raw[1:] {
			if c, err := x509.ParseCertificate(r); err == nil {
				inter.AddCert(c)
			}
		}
		if _, err := leaf.Verify(x509.VerifyOptions{Roots: ca, Intermediates: inter,
			KeyUsages: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}); err != nil {
			return fmt.Errorf("сертификат CP: %w", err)
		}
		for _, u := range leaf.URIs {
			if u.String() == CPSpiffeID {
				return nil
			}
		}
		return fmt.Errorf("сертификат CP без SAN %s", CPSpiffeID)
	}
}

func (a *Agent) tlsConfig() *tls.Config {
	a.mu.RLock()
	ca := a.ca
	a.mu.RUnlock()
	return &tls.Config{
		MinVersion:            tls.VersionTLS13,
		InsecureSkipVerify:    true, //nolint:gosec // проверка выполняется в VerifyPeerCertificate (pinned CA + SPIFFE ID)
		VerifyPeerCertificate: verifyCP(ca),
		GetClientCertificate: func(*tls.CertificateRequestInfo) (*tls.Certificate, error) {
			a.mu.RLock()
			defer a.mu.RUnlock()
			c := a.cert
			return &c, nil
		},
	}
}

func (a *Agent) load() error {
	cert, err := a.Store.LoadCredential()
	if err != nil {
		return fmt.Errorf("нет учётных данных узла (выполните dgx-agent join): %w", err)
	}
	ca, err := a.Store.LoadCA()
	if err != nil {
		return err
	}
	a.mu.Lock()
	a.cert, a.ca = cert, ca
	a.mu.Unlock()
	return nil
}

func (a *Agent) leaf() *x509.Certificate {
	a.mu.RLock()
	defer a.mu.RUnlock()
	if a.cert.Leaf != nil {
		return a.cert.Leaf
	}
	c, _ := x509.ParseCertificate(a.cert.Certificate[0])
	return c
}

func (a *Agent) dial() (*grpc.ClientConn, error) {
	return grpc.NewClient(a.Config.CPGRPC,
		grpc.WithTransportCredentials(credentials.NewTLS(a.tlsConfig())),
		grpc.WithKeepaliveParams(keepalive.ClientParameters{Time: 20 * time.Second, Timeout: 10 * time.Second}))
}

// Run работает до отмены ctx.
func (a *Agent) Run(ctx context.Context) error {
	if a.HeartbeatEvery == 0 {
		a.HeartbeatEvery = 5 * time.Second
	}
	if a.RotateAt == 0 {
		a.RotateAt = 0.8
	}
	if err := a.load(); err != nil {
		return err
	}
	a.exec = newExecutor(a.Runtime)
	a.exec.net, a.exec.upd = a.Net, a.Update
	conn, err := a.dial()
	if err != nil {
		return err
	}
	defer conn.Close()
	client := pb.NewNodeChannelClient(conn)
	if a.OnClient != nil {
		a.OnClient(client)
	}

	go a.rotateLoop(ctx, client)

	backoff := time.Second
	for {
		started := time.Now()
		err := a.session(ctx, client)
		if ctx.Err() != nil {
			return nil
		}
		if time.Since(started) > time.Minute {
			backoff = time.Second
		}
		if status.Code(err) == codes.PermissionDenied {
			return fmt.Errorf("%w: %w", ErrRejected, err)
		}
		if time.Now().After(a.leaf().NotAfter) {
			return errors.New("leaf истёк — узел нужно сопрячь заново (dgx-agent join)")
		}
		sleep := backoff + time.Duration(rand.Int64N(int64(backoff/4)+1))
		a.Log.Warn("канал к CP разорван, переподключение", "err", err, "in", sleep.Round(time.Millisecond))
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(sleep):
		}
		backoff = min(backoff*2, 30*time.Second)
	}
}

func (a *Agent) session(ctx context.Context, client pb.NodeChannelClient) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	stream, err := client.Connect(ctx)
	if err != nil {
		return err
	}
	var sendMu sync.Mutex
	send := func(m *pb.AgentMessage) error {
		sendMu.Lock()
		defer sendMu.Unlock()
		return stream.Send(m)
	}
	hello := &pb.Hello{NodeId: a.Config.NodeID, AgentVersion: a.Version, TsMs: time.Now().UnixMilli(),
		Capabilities: a.Telemetry.Capabilities(ctx), RunningModelIds: a.Runtime.RunningModelIDs(ctx)}
	if a.Update != nil {
		hello.SelfUpdate, hello.SelfUpdateNote = a.Update.Can()
	}
	// при EOF на Send реальный статус (напр. PERMISSION_DENIED) отдаёт Recv; читателя ещё нет — гонки нет
	if err := send(&pb.AgentMessage{Msg: &pb.AgentMessage_Hello{Hello: hello}}); err != nil && !errors.Is(err, io.EOF) {
		return err
	}
	first, err := stream.Recv()
	if err != nil {
		return err
	}
	w := first.GetWelcome()
	if w == nil || !w.Accepted {
		return fmt.Errorf("CP не принял Hello: %v", first)
	}
	interval := time.Duration(max(1, min(10, int(w.TelemetryIntervalS)))) * time.Second
	a.Log.Info("подключён к CP", "cp", a.Config.CPGRPC, "cluster", w.ClusterId, "telemetry_s", interval.Seconds())

	if a.Update != nil {
		if err := a.Update.Confirm(); err != nil {
			a.Log.Error("обновление агента: не удалось подтвердить новую версию", "err", err)
		}
	}

	errc := make(chan error, 3)
	// heartbeat и телеметрия — в разных горутинах: nvidia-smi/docker под тяжёлым I/O (проверка sha256 десятков ГБ
	// весов) тормозили и heartbeat, CP считал узел пропавшим и снимал загружающуюся модель (2026-12-08).
	go func() {
		hb := time.NewTicker(a.HeartbeatEvery)
		defer hb.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-hb.C:
				lctx, cancel := context.WithTimeout(ctx, a.HeartbeatEvery)
				ids := a.Runtime.RunningModelIDs(lctx) // при таймауте — последний известный список
				cancel()
				if err := send(&pb.AgentMessage{Msg: &pb.AgentMessage_Heartbeat{Heartbeat: &pb.Heartbeat{
					NodeId: a.Config.NodeID, TsMs: time.Now().UnixMilli(), ModelsActive: uint32(len(ids)),
					RunningModelIds: ids}}}); err != nil {
					errc <- err
					return
				}
			}
		}
	}()
	go func() {
		tm := time.NewTicker(interval)
		defer tm.Stop()
		if err := send(&pb.AgentMessage{Msg: &pb.AgentMessage_Telemetry{Telemetry: a.Telemetry.Collect(ctx, a.Config.NodeID)}}); err != nil {
			errc <- err
			return
		}
		for {
			select {
			case <-ctx.Done():
				return
			case <-tm.C:
				if err := send(&pb.AgentMessage{Msg: &pb.AgentMessage_Telemetry{
					Telemetry: a.Telemetry.Collect(ctx, a.Config.NodeID)}}); err != nil {
					errc <- err
					return
				}
			}
		}
	}()
	go func() {
		for {
			m, err := stream.Recv()
			if err != nil {
				errc <- err
				return
			}
			if c := m.GetCommand(); c != nil {
				a.exec.handle(ctx, c, send)
			}
			if c := m.GetCancel(); c != nil {
				a.exec.cancel(c.CommandId, c.Reason)
			}
		}
	}()
	return <-errc
}

// FetchAgent скачивает бинарник агента с CP по каналу узла (selfupdate).
func FetchAgent(ctx context.Context, client pb.NodeChannelClient, sha256 string, w io.Writer) error {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	st, err := client.FetchAgent(ctx, &pb.FetchAgentRequest{Sha256: sha256})
	if err != nil {
		return err
	}
	for {
		c, err := st.Recv()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
		if _, err := w.Write(c.Data); err != nil {
			return err
		}
	}
}

func (a *Agent) rotateLoop(ctx context.Context, client pb.NodeChannelClient) {
	for {
		l := a.leaf()
		at := l.NotBefore.Add(time.Duration(float64(l.NotAfter.Sub(l.NotBefore)) * a.RotateAt))
		select {
		case <-ctx.Done():
			return
		case <-time.After(time.Until(at)):
		}
		if err := a.rotate(ctx, client); err != nil {
			a.Log.Error("ротация leaf не удалась, повтор через 30 с", "err", err)
			select {
			case <-ctx.Done():
				return
			case <-time.After(30 * time.Second):
			}
		}
	}
}

func (a *Agent) rotate(ctx context.Context, client pb.NodeChannelClient) error {
	key, pubPEM, err := state.NewKey()
	if err != nil {
		return err
	}
	cctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	r, err := client.RotateCredential(cctx, &pb.RotateCredentialRequest{NodeId: a.Config.NodeID, PublicKeyPem: string(pubPEM)})
	if err != nil {
		return err
	}
	cert, err := a.Store.SaveCredential(key, []byte(r.LeafCertPem))
	if err != nil {
		return err
	}
	a.mu.Lock()
	a.cert = cert
	a.mu.Unlock()
	a.Log.Info("leaf обновлён", "expires", time.UnixMilli(r.ExpiresAtMs).UTC())
	return nil
}
