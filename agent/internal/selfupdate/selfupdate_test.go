package selfupdate

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

func TestUnitFromCgroup(t *testing.T) {
	for in, want := range map[string]string{
		"0::/user.slice/user-1000.slice/user@1000.service/app.slice/dgx-agent-kit.service\n": "dgx-agent-kit.service",
		"0::/system.slice/dgx-agent.service":                                                 "dgx-agent.service",
		"0::/user.slice/user-1000.slice/user@1000.service":                                   "",
		"0::/user.slice/user-1000.slice/session-3.scope":                                     "",
		"": "",
	} {
		if got := unitFromCgroup(in); got != want {
			t.Errorf("%q → %q, ожидалось %q", in, got, want)
		}
	}
}

func spec(version, body string) *pb.AgentUpdateSpec {
	h := sha256.Sum256([]byte(body))
	return &pb.AgentUpdateSpec{Version: version, Sha256: hex.EncodeToString(h[:]), SizeBytes: int64(len(body))}
}

// Любая неудача до запуска сторожа оставляет агента и состояние нетронутыми.
func TestRefusedBeforeSwap(t *testing.T) {
	const good = "#!/bin/sh\necho 2.0\n"
	for name, c := range map[string]struct {
		sent string
		spec *pb.AgentUpdateSpec
		want string
	}{
		"подменённый файл":      {"#!/bin/sh\necho 6.6\n", spec("2.0", good), "не совпадает"},
		"обрыв":                 {good[:5], spec("2.0", good), "не совпадает"},
		"лишние байты":          {good + "#", spec("2.0", good), "больше заявленного"},
		"не та версия":          {good, spec("2.1", good), "называет себя"},
		"без контрольной суммы": {good, &pb.AgentUpdateSpec{Version: "2.0", SizeBytes: 5}, "неполное описание"},
	} {
		t.Run(name, func(t *testing.T) {
			d := t.TempDir()
			exe := filepath.Join(d, "dgx-agent")
			if err := os.WriteFile(exe, []byte("old"), 0o755); err != nil { //nolint:gosec
				t.Fatal(err)
			}
			u := &Updater{Dir: d, Version: "1.0", exe: exe, unit: "x.service", Timeout: time.Second, poll: time.Millisecond,
				Fetch: func(_ context.Context, _ string, w io.Writer) error { _, err := io.WriteString(w, c.sent); return err }}
			err := u.Handle(context.Background(), "op", c.spec, func(uint32, string) {})
			if err == nil || !strings.Contains(err.Error(), c.want) {
				t.Fatalf("ошибка %v, ожидалась «%s»", err, c.want)
			}
			if left, _ := os.ReadDir(d); len(left) != 1 {
				t.Fatalf("остались файлы: %v", left)
			}
			if b, _ := os.ReadFile(exe); string(b) != "old" {
				t.Fatal("агент изменён")
			}
		})
	}
}

// Повтор команды после перезапуска: отвечает по состоянию на диске.
func TestRepeatedCommand(t *testing.T) {
	d := t.TempDir()
	m := marker{ID: "op", From: "1.0", To: "2.0", Phase: phaseSwapped}
	if err := m.save(d); err != nil {
		t.Fatal(err)
	}
	ctx, nop := context.Background(), func(uint32, string) {}
	s := &pb.AgentUpdateSpec{Version: "2.0"}
	next := &Updater{Dir: d, Version: "2.0", poll: time.Millisecond}
	if err := next.Confirm(); err != nil {
		t.Fatal(err)
	}
	if got, _ := load(d); got.Phase != phaseConfirmed {
		t.Fatalf("фаза %q", got.Phase)
	}
	if err := next.Handle(ctx, "op", s, nop); err != nil {
		t.Fatal(err)
	}
	m.Phase, m.Error = phaseRolledBack, "нет связи"
	if err := m.save(d); err != nil {
		t.Fatal(err)
	}
	old := &Updater{Dir: d, Version: "1.0", poll: time.Millisecond}
	if err := old.Confirm(); err != nil {
		t.Fatal(err)
	}
	if err := old.Handle(ctx, "op", s, nop); err == nil || !strings.Contains(err.Error(), "нет связи") {
		t.Fatalf("ошибка %v", err)
	}
}
