package policy

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// home с тем, что там бывает: веса, кэши, ключи ssh, сама установка менеджера.
func node(t *testing.T) (string, *Policy) {
	t.Helper()
	h, _ := filepath.EvalSymlinks(t.TempDir())
	for _, d := range []string{"models/hub", ".cache/flashinfer", ".ssh", ".config/systemd/user", "dgx/data/keys", "dgx/agent-state"} {
		if err := os.MkdirAll(filepath.Join(h, d), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	return h, &Policy{StateDir: filepath.Join(h, "dgx/agent-state"), Home: h}
}

func TestDefaultPaths(t *testing.T) {
	h, p := node(t)
	_ = os.Symlink("/etc", filepath.Join(h, "models/link"))
	_ = os.Symlink(filepath.Join(h, "models/hub"), filepath.Join(h, "models/inner"))
	for _, ok := range []string{"/models", "/models/hub/new/repo@main", "/.cache/flashinfer", "/.cache/vllm-jit", "/models/inner/x", "/comfiUI/models"} {
		if err := p.Path(h + ok); err != nil {
			t.Errorf("%s: %v", ok, err)
		}
	}
	for _, ok := range []string{"/mnt/ssd/models", "/srv/models", "/data/models"} {
		if err := p.Path(ok); err != nil {
			t.Errorf("%s: %v", ok, err)
		}
	}
	for _, bad := range []string{"/", "/etc", "/etc/passwd", "/var/run/docker.sock", "/run/docker.sock", "/root", "/home", "/usr/bin",
		h, h + "/.ssh", h + "/.ssh/new", h + "/.config/systemd/user", h + "/.bashrc", h + "/dgx", h + "/dgx/data/keys",
		h + "/dgx/agent-state", h + "/models/../.ssh", h + "/models/link", h + "/models/link/cron.d", h + "-other/models",
		"models", "", h + "/models:/etc", h + "/models\n"} {
		if err := p.Path(bad); err == nil {
			t.Errorf("пропущен %q", bad)
		}
	}
	if err := p.Path("/opt/models"); err == nil || !strings.Contains(err.Error(), filepath.Join(p.StateDir, File)) {
		t.Errorf("в отказе нет файла, где это разрешить: %v", err)
	}
}

func TestOwnFile(t *testing.T) {
	h, p := node(t)
	write := func(s string) { _ = os.WriteFile(filepath.Join(p.StateDir, File), []byte(s), 0o600) }
	write(`{"roots": ["/opt/models", "` + h + `"], "images": ["dgx-kit/", "vllm/vllm-openai"], "agent_update": false}`)
	if err := p.Path("/opt/models/x"); err != nil {
		t.Error(err)
	}
	for _, bad := range []string{"/mnt/ssd", h + "/.ssh", h + "/dgx/data"} { // свой список заменяет прежний, ключи закрыты всегда
		if p.Path(bad) == nil {
			t.Errorf("пропущен %s", bad)
		}
	}
	for ref, ok := range map[string]bool{"dgx-kit/vllm:0.29": true, "vllm/vllm-openai:v0.31.0": true, "vllm/vllm-openai@sha256:ab": true,
		"vllm/vllm-openai-evil:1": false, "evil/dgx-kit/x": false} {
		if (p.Image(ref) == nil) != ok {
			t.Errorf("%s: %v", ref, p.Image(ref))
		}
	}
	if p.AgentUpdate() == nil || p.Relaxed() {
		t.Error("agent_update / relaxed_containers")
	}
	write(`{"relaxed_containers": true}`)
	if p.AgentUpdate() != nil || !p.Relaxed() || p.Path(h+"/models") != nil {
		t.Error("остальное должно остаться по умолчанию")
	}
	for _, broken := range []string{`{"roots": [`, `{"root": ["/x"]}`, `{"roots": ["models"]}`} { // опечатка не должна открыть узел
		write(broken)
		if p.Path(h+"/models") == nil || p.Image("a/b") == nil || p.AgentUpdate() == nil || p.Relaxed() {
			t.Errorf("испорченная политика пропускает: %s", broken)
		}
	}
}

func TestImageCannotBeDockerFlag(t *testing.T) {
	_, p := node(t)
	for _, bad := range []string{"--privileged", "-v/:/host", "", "a b", "img\n--privileged"} {
		if p.Image(bad) == nil {
			t.Errorf("пропущен %q", bad)
		}
	}
	if err := p.Image("ghcr.io:443/x/y_z:v1.2@sha256:00"); err != nil {
		t.Error(err)
	}
}

func TestReadableKeepsOnlyAllowed(t *testing.T) {
	h, p := node(t)
	got, err := p.Readable([]string{h, h + "/models", "/etc", "/home/nobody-here/models"})
	if strings.Join(got, ",") != h+","+h+"/models" {
		t.Errorf("%v", got)
	}
	if err == nil || !strings.Contains(err.Error(), "/etc") || strings.Contains(err.Error(), "nobody-here") {
		t.Errorf("%v", err)
	}
}

func TestStateDirInSystemPlace(t *testing.T) { // /etc/dgx/agent: весь /etc от этого не открывается и не мешает
	h, _ := node(t)
	p := &Policy{StateDir: "/etc/dgx/agent", Home: h}
	if p.Path(h+"/models") != nil || p.Path("/etc/dgx/agent") == nil {
		t.Error("state-dir в /etc")
	}
	p = &Policy{StateDir: filepath.Join(h, "agent-state"), Home: h} // каталог состояния прямо в home
	if p.Path(h+"/models") != nil || p.Path(h+"/agent-state") == nil {
		t.Error("state-dir в home")
	}
}
