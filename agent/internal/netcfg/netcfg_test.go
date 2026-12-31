package netcfg

import (
	"context"
	"os"
	"strings"
	"testing"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

type fake struct {
	calls []string
	files map[string]string // содержимое passwd-file на момент вызова
}

func (f *fake) run(_ context.Context, name string, args ...string) (string, error) {
	line := name + " " + strings.Join(args, " ")
	f.calls = append(f.calls, line)
	switch {
	case strings.Contains(line, "device status"):
		return "wlP9s9:wifi:connected:Home\\:5G\nenP7s7:ethernet:connected:Wired connection 3\n" +
			"enp1s0f0np0:ethernet:connected:dgx-link\nlo:loopback:connected (externally):lo\nveth1:ethernet:unmanaged:\n", nil
	case strings.Contains(line, "GENERAL.CONNECTION device show wlP9s9"):
		return "GENERAL.CONNECTION:Home\\:5G\n", nil
	case strings.Contains(line, "GENERAL.CONNECTION device show enp1s0f0np0"):
		return "GENERAL.CONNECTION:dgx-link\n", nil
	case strings.Contains(line, "GENERAL.CONNECTION device show enP7s7"):
		return "GENERAL.CONNECTION:Wired connection 3\n", nil
	case strings.Contains(line, "device show"):
		return "GENERAL.HWADDR:AA\\:BB\nIP4.ADDRESS[1]:192.168.1.30/24\nIP4.GATEWAY:192.168.1.1\nIP4.DNS[1]:192.168.1.1\n", nil
	case strings.Contains(line, "NAME,TYPE connection show"):
		return "Home\\:5G:802-11-wireless\nWired connection 3:802-3-ethernet\n", nil
	case strings.Contains(line, "connection show"):
		return "ipv4.method:auto\n802-11-wireless.ssid:Home\\:5G\n", nil
	case strings.Contains(line, "general permissions"):
		return "org.freedesktop.NetworkManager.network-control:yes\n" +
			"org.freedesktop.NetworkManager.settings.modify.system:yes\n" +
			"org.freedesktop.NetworkManager.checkpoint-rollback:yes\n", nil
	case strings.HasPrefix(line, "ip -o route get 10.10.10.1"):
		return "10.10.10.1 dev enp1s0f0np0 src 10.10.10.2 uid 1000\n", nil
	case strings.HasPrefix(line, "ip -o route get 192.168.1.20"):
		return "192.168.1.20 dev enP7s7 src 192.168.1.30\n", nil
	case strings.Contains(line, "GetDeviceByIpIface"):
		return `o "/org/freedesktop/NetworkManager/Devices/3"` + "\n", nil
	case strings.Contains(line, "CheckpointCreate"):
		return `o "/org/freedesktop/NetworkManager/Checkpoint/7"` + "\n", nil
	case strings.Contains(line, "passwd-file"):
		p := args[len(args)-1]
		b, _ := os.ReadFile(p)
		f.files[p] = string(b)
	}
	return "", nil
}

func newFake(t *testing.T) (*Manager, *fake) {
	f := &fake{files: map[string]string{}}
	return &Manager{Run: f.run, TmpDir: t.TempDir(), CPAddr: "10.10.10.1:18443", LinkName: "dgx-link"}, f
}

func TestListMarksLinkAndParses(t *testing.T) {
	m, _ := newFake(t)
	r, err := m.List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	ifs := r["interfaces"].([]Iface)
	if len(ifs) != 3 || ifs[0].Connection != "Home:5G" || ifs[0].SSID != "Home:5G" || ifs[0].HWAddr != "AA:BB" {
		t.Fatalf("parse: %+v", ifs)
	}
	if ifs[2].Locked != "link" || ifs[1].Locked != "" || r["writable"] != true {
		t.Fatalf("locks/writable: %+v %v", ifs, r["writable"])
	}
}

func TestLinkNeverChanged(t *testing.T) {
	m, _ := newFake(t)
	_, err := m.IPv4(context.Background(), &pb.NetOp{Device: "enp1s0f0np0", Method: "auto", Force: true})
	if err == nil || !strings.Contains(err.Error(), "линк") {
		t.Fatalf("link must be refused even with force: %v", err)
	}
}

func TestBrowserInterfaceNeedsForce(t *testing.T) {
	m, _ := newFake(t)
	op := &pb.NetOp{Device: "enP7s7", Method: "manual", Address: "192.168.1.150/24", Gateway: "192.168.1.1",
		ClientIp: "192.168.1.20"}
	if _, err := m.IPv4(context.Background(), op); err == nil || !strings.Contains(err.Error(), "force") {
		t.Fatalf("want force error: %v", err)
	}
	op.Force = true
	r, err := m.IPv4(context.Background(), op)
	if err != nil || r["checkpoint"] != "/org/freedesktop/NetworkManager/Checkpoint/7" {
		t.Fatalf("apply: %v %v", r, err)
	}
}

func TestWifiPasswordNotInArgs(t *testing.T) {
	m, f := newFake(t)
	_, err := m.WifiConnect(context.Background(), &pb.NetOp{Device: "wlP9s9", Ssid: "Expo", Psk: "s3cret-pass"})
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range f.calls {
		if strings.Contains(c, "s3cret-pass") {
			t.Fatalf("password in process args: %s", c)
		}
	}
	if len(f.files) != 1 {
		t.Fatalf("passwd-file not used: %v", f.calls)
	}
	for p, body := range f.files {
		if !strings.Contains(body, "psk:s3cret-pass") {
			t.Fatalf("passwd-file body: %q", body)
		}
		if _, err := os.Stat(p); !os.IsNotExist(err) {
			t.Fatal("passwd-file must be removed")
		}
	}
}

func TestBadInputs(t *testing.T) {
	m, _ := newFake(t)
	ctx := context.Background()
	if _, err := m.IPv4(ctx, &pb.NetOp{Device: "enP7s7", Method: "manual", Address: "192.168.1.150"}); err == nil {
		t.Fatal("address without prefix must fail")
	}
	if _, err := m.Handle(ctx, &pb.NetOp{Action: "confirm", Checkpoint: "/etc/passwd"}); err == nil {
		t.Fatal("bad checkpoint path must fail")
	}
	if _, err := m.Scan(ctx, "wl;rm -rf"); err == nil {
		t.Fatal("bad device name must fail")
	}
}

func TestWifiReusesSavedProfile(t *testing.T) {
	m, f := newFake(t)
	if _, err := m.WifiConnect(context.Background(), &pb.NetOp{Device: "wlP9s9", Ssid: "Home:5G"}); err != nil {
		t.Fatal(err)
	}
	m2, f2 := newFake(t)
	if _, err := m2.WifiConnect(context.Background(), &pb.NetOp{Device: "wlP9s9", Ssid: "Home:5G", Psk: "new-pass-123"}); err != nil {
		t.Fatal(err)
	}
	for _, c := range append(f.calls, f2.calls...) {
		if strings.Contains(c, "connection add") || strings.Contains(c, "connection delete") {
			t.Fatalf("saved profile must be reused, got: %s", c)
		}
	}
	has := func(calls []string, s string) bool {
		for _, c := range calls {
			if strings.Contains(c, s) {
				return true
			}
		}
		return false
	}
	if !has(f.calls, "connection up id Home:5G") || has(f.calls, "passwd-file") {
		t.Fatalf("no-password reuse: %v", f.calls)
	}
	if !has(f2.calls, "connection modify id Home:5G") || !has(f2.calls, "passwd-file") {
		t.Fatalf("password change on saved profile: %v", f2.calls)
	}
}
