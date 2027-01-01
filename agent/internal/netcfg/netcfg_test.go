package netcfg

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"
	"time"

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
	return &Manager{Run: f.run, TmpDir: t.TempDir(), CPAddr: "10.10.10.1:18443", LinkName: "dgx-link", Now: time.Now}, f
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

// failing — NetworkManager, у которого не поднимается соединение, а откат отвечает так, как задано.
func failing(t *testing.T, rollbackOut string, rollbackErr error) (*Manager, *fake) {
	m, f := newFake(t)
	added := false
	m.Run = func(ctx context.Context, name string, args ...string) (string, error) {
		line := name + " " + strings.Join(args, " ")
		out, err := f.run(ctx, name, args...)
		switch {
		case strings.Contains(line, "connection add"):
			added = true
			return "Connection 'dgx-wifi-Expo' (" + newUUID + ") successfully added.\n", nil
		case strings.Contains(line, "-f UUID connection show") && added:
			return "11111111-2222-3333-4444-555555555555\n" + newUUID + "\n", nil
		case strings.Contains(line, "connection up"):
			return "", errors.New("nmcli: Secrets were required, but not provided")
		case strings.Contains(line, "CheckpointRollback"):
			return rollbackOut, rollbackErr
		}
		return out, err
	}
	return m, f
}

const newUUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

func called(f *fake, s string) bool {
	for _, c := range f.calls {
		if strings.Contains(c, s) {
			return true
		}
	}
	return false
}

func TestRollbackReportedAsItHappened(t *testing.T) {
	dev := `a{su} 1 "/org/freedesktop/NetworkManager/Devices/3" `
	for _, c := range []struct {
		name, out string
		err       error
		want      string
	}{
		{"откат прошёл", dev + "0\n", nil, "изменение откачено"},
		{"откат не принят", "", errors.New("busctl: Access denied"), "сам вернёт прежние настройки"},
		{"таймер успел раньше", "", errors.New("busctl: Call failed: The checkpoint /org/…/1 does not exist"), "изменение уже откачено по таймеру"},
		{"откат не удался на интерфейсе", dev + "3\n", nil, "проверьте сеть узла"},
	} {
		t.Run(c.name, func(t *testing.T) {
			m, _ := failing(t, c.out, c.err)
			_, werr := m.WifiConnect(context.Background(), &pb.NetOp{Device: "wlP9s9", Ssid: "Expo", Psk: "s3cret-pass"})
			m, _ = failing(t, c.out, c.err)
			_, ierr := m.IPv4(context.Background(), &pb.NetOp{Device: "enP7s7", Method: "auto"})
			for _, err := range []error{werr, ierr} {
				if err == nil || !strings.Contains(err.Error(), c.want) {
					t.Fatalf("%v", err)
				}
				if c.want != "изменение откачено" && strings.Contains(err.Error(), "изменение откачено") {
					t.Fatalf("неправда об откате: %v", err)
				}
			}
		})
	}
	m, _ := failing(t, dev+"3\n", nil)
	if _, err := m.Handle(context.Background(), &pb.NetOp{Action: "rollback",
		Checkpoint: "/org/freedesktop/NetworkManager/Checkpoint/7"}); err == nil {
		t.Fatal("неудачный откат по кнопке выдан за успех")
	}
}

func TestNewWifiProfileRemovedOnFailure(t *testing.T) {
	m, f := failing(t, `a{su} 1 "/org/freedesktop/NetworkManager/Devices/3" 0`, nil)
	if _, err := m.WifiConnect(context.Background(), &pb.NetOp{Device: "wlP9s9", Ssid: "Expo", Psk: "s3cret-pass"}); err == nil {
		t.Fatal("ожидалась ошибка")
	}
	if !called(f, "connection delete uuid "+newUUID) {
		t.Fatalf("новый профиль остался: %v", f.calls)
	}
	// откат по таймеру делает сам NetworkManager: флаг 2 — DELETE_NEW_CONNECTIONS
	if !called(f, `CheckpointCreate aouu 1 /org/freedesktop/NetworkManager/Devices/3 90 2`) {
		t.Fatalf("checkpoint без удаления новых профилей: %v", f.calls)
	}
	// сохранённый профиль при неудаче не удаляется
	m, f = failing(t, `a{su} 1 "/org/freedesktop/NetworkManager/Devices/3" 0`, nil)
	_, _ = m.WifiConnect(context.Background(), &pb.NetOp{Device: "wlP9s9", Ssid: "Home:5G", Psk: "new-pass-123"})
	if called(f, "connection delete") {
		t.Fatalf("удалён сохранённый профиль: %v", f.calls)
	}
}

// Страница ждёт ответа узла 60 с, а nmcli по умолчанию ждёт подключения 90 с: при неверном пароле администратор видел
// «агент не ответил» вместо причины (2027-01-01, spark-2). И ждать дольше отката по таймеру бессмысленно.
func TestConnectionUpIsBounded(t *testing.T) {
	for _, c := range []struct {
		rollback uint32
		wait     string
	}{{0, "40"}, {90, "40"}, {30, "20"}} {
		m, f := newFake(t)
		ctx := context.Background()
		if _, err := m.WifiConnect(ctx, &pb.NetOp{Device: "wlP9s9", Ssid: "Expo", Psk: "s3cret-pass", RollbackS: c.rollback}); err != nil {
			t.Fatal(err)
		}
		if _, err := m.IPv4(ctx, &pb.NetOp{Device: "enP7s7", Method: "auto", RollbackS: c.rollback}); err != nil {
			t.Fatal(err)
		}
		n := 0
		for _, call := range f.calls {
			if strings.Contains(call, "connection up") {
				n++
				if !strings.HasPrefix(call, "nmcli --wait "+c.wait+" connection up") {
					t.Fatalf("без срока: %s", call)
				}
			}
		}
		if n != 2 {
			t.Fatalf("подъёмов соединения: %d", n)
		}
	}
}

// Отсчёт до отката идёт с создания checkpoint, а не с ответа: на странице — сколько осталось на самом деле.
func TestRollbackCountdownIsWhatIsLeft(t *testing.T) {
	m, f := newFake(t)
	now := time.Unix(1000, 0)
	m.Now = func() time.Time { return now }
	m.Run = func(ctx context.Context, name string, args ...string) (string, error) {
		if strings.Contains(strings.Join(args, " "), "connection up") {
			now = now.Add(25 * time.Second)
		}
		return f.run(ctx, name, args...)
	}
	r, err := m.IPv4(context.Background(), &pb.NetOp{Device: "enP7s7", Method: "auto", RollbackS: 90})
	if err != nil || r["rollback_s"] != uint32(65) {
		t.Fatalf("%v %v", r, err)
	}
}

// Ответы настоящего NetworkManager на неверный пароль (spark-2, 2027-01-01): причины в них нет.
func TestWrongPasswordIsExplained(t *testing.T) {
	for _, out := range []string{"nmcli: Error: Timeout expired (40 seconds)",
		"nmcli: Error: Connection activation failed: Secrets were required, but not provided"} {
		m, _ := failing(t, "", nil)
		run := m.Run
		m.Run = func(ctx context.Context, name string, args ...string) (string, error) {
			r, err := run(ctx, name, args...)
			if strings.Contains(strings.Join(args, " "), "connection up") {
				err = errors.New(out)
			}
			return r, err
		}
		_, err := m.WifiConnect(context.Background(), &pb.NetOp{Device: "wlP9s9", Ssid: "Expo", Psk: "s3cret-pass"})
		if err == nil || !strings.Contains(err.Error(), "проверьте пароль") || strings.Contains(err.Error(), "s3cret") {
			t.Fatalf("%v", err)
		}
	}
}

func TestExecErrorWithoutLibraryNoise(t *testing.T) {
	_, err := execRun(context.Background(), "sh", "-c",
		"echo '(process:1): nm-CRITICAL **: 13:10:42.1: ((connections.c:2803)): assertion <dropped> failed' >&2; echo 'Error: no luck.' >&2; exit 4")
	if err == nil || err.Error() != "sh: Error: no luck." {
		t.Fatalf("%v", err)
	}
}
