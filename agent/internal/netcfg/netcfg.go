// Package netcfg — сеть узла через NetworkManager (nmcli и D-Bus через busctl), без root: права даёт правило polkit
// (scripts/network-admin.sh). Каждое изменение идёт через checkpoint NM с откатом по таймеру: если администратор не
// подтвердил его (связь с узлом потеряна), NM сам возвращает прежние настройки интерфейса.
package netcfg

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

// Run выполняет команду и возвращает stdout (в тестах — фейк).
type Run func(ctx context.Context, name string, args ...string) (string, error)

// noiseRe — отладочные строки GLib в stderr nmcli: к причине отношения не имеют.
var noiseRe = regexp.MustCompile(`(?m)^.*-(CRITICAL|WARNING) \*\*:.*\n?`)

func execRun(ctx context.Context, name string, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Env = append(os.Environ(), "LC_ALL=C")
	out, err := cmd.Output()
	if err != nil {
		var ee *exec.ExitError
		if errors.As(err, &ee) {
			return string(out), fmt.Errorf("%s: %s", name, strings.TrimSpace(noiseRe.ReplaceAllString(string(ee.Stderr), "")))
		}
		return string(out), err
	}
	return string(out), nil
}

// Manager — NetworkManager узла.
type Manager struct {
	Run      Run
	TmpDir   string // каталог для временного файла пароля Wi-Fi (0700, состояние агента)
	CPAddr   string // host:port gRPC CP: его интерфейс без force не меняется
	LinkName string // имя соединения прямого линка (по умолчанию dgx-link): только чтение
	Now      func() time.Time
}

func New(tmpDir, cpAddr string) *Manager {
	return &Manager{Run: execRun, TmpDir: tmpDir, CPAddr: cpAddr, LinkName: "dgx-link", Now: time.Now}
}

// Iface — интерфейс для UI.
type Iface struct {
	Device     string   `json:"device"`
	Type       string   `json:"type"` // ethernet|wifi
	State      string   `json:"state"`
	Connection string   `json:"connection,omitempty"`
	Method     string   `json:"method,omitempty"` // auto|manual
	Addresses  []string `json:"addresses,omitempty"`
	Gateway    string   `json:"gateway,omitempty"`
	DNS        []string `json:"dns,omitempty"`
	SSID       string   `json:"ssid,omitempty"`
	HWAddr     string   `json:"hwaddr,omitempty"`
	Locked     string   `json:"locked,omitempty"` // почему менять нельзя без force: link|cp
}

type Network struct {
	SSID     string `json:"ssid"`
	Signal   int    `json:"signal"`
	Security string `json:"security,omitempty"`
	InUse    bool   `json:"in_use,omitempty"`
}

// splitT — строка nmcli -t: поля через ':', экранирование '\:' и '\\'.
func splitT(line string) []string {
	var out []string
	var b strings.Builder
	esc := false
	for _, r := range line {
		switch {
		case esc:
			b.WriteRune(r)
			esc = false
		case r == '\\':
			esc = true
		case r == ':':
			out = append(out, b.String())
			b.Reset()
		default:
			b.WriteRune(r)
		}
	}
	return append(out, b.String())
}

func (m *Manager) Handle(ctx context.Context, op *pb.NetOp) (any, error) {
	if op == nil {
		return nil, errors.New("нет NetOp")
	}
	switch op.Action {
	case "list":
		return m.List(ctx)
	case "wifi_scan":
		return m.Scan(ctx, op.Device)
	case "wifi_connect":
		return m.WifiConnect(ctx, op)
	case "ipv4":
		return m.IPv4(ctx, op)
	case "confirm":
		return m.checkpointCall(ctx, "CheckpointDestroy", op.Checkpoint)
	case "rollback":
		return m.checkpointCall(ctx, "CheckpointRollback", op.Checkpoint)
	}
	return nil, fmt.Errorf("неизвестное действие %q", op.Action)
}

// List — интерфейсы ethernet/wifi и право менять сеть (правило polkit).
func (m *Manager) List(ctx context.Context) (map[string]any, error) {
	out, err := m.Run(ctx, "nmcli", "-t", "-e", "yes", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status")
	if err != nil {
		return nil, err
	}
	cpDev := m.devFor(ctx, hostOf(m.CPAddr))
	var ifs []Iface
	for _, l := range strings.Split(strings.TrimSpace(out), "\n") {
		f := splitT(l)
		if len(f) < 4 || (f[1] != "ethernet" && f[1] != "wifi") || strings.HasPrefix(f[2], "unmanaged") {
			continue
		}
		it := Iface{Device: f[0], Type: f[1], State: f[2], Connection: f[3]}
		m.details(ctx, &it)
		if it.Connection == m.LinkName {
			it.Locked = "link"
		} else if cpDev != "" && cpDev == it.Device {
			it.Locked = "cp"
		}
		ifs = append(ifs, it)
	}
	return map[string]any{"interfaces": ifs, "writable": m.writable(ctx)}, nil
}

func (m *Manager) details(ctx context.Context, it *Iface) {
	out, err := m.Run(ctx, "nmcli", "-t", "-e", "yes", "-f", "GENERAL.HWADDR,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS",
		"device", "show", it.Device)
	if err == nil {
		for _, l := range strings.Split(out, "\n") {
			k, v, ok := strings.Cut(l, ":")
			if !ok {
				continue
			}
			v = strings.ReplaceAll(v, "\\:", ":")
			switch {
			case k == "GENERAL.HWADDR":
				it.HWAddr = v
			case strings.HasPrefix(k, "IP4.ADDRESS"):
				it.Addresses = append(it.Addresses, v)
			case k == "IP4.GATEWAY" && v != "" && v != "--":
				it.Gateway = v
			case strings.HasPrefix(k, "IP4.DNS"):
				it.DNS = append(it.DNS, v)
			}
		}
	}
	if it.Connection == "" || it.Connection == "--" {
		it.Connection = ""
		return
	}
	out, err = m.Run(ctx, "nmcli", "-t", "-e", "yes", "-f", "ipv4.method,802-11-wireless.ssid", "connection", "show",
		"id", it.Connection)
	if err == nil {
		for _, l := range strings.Split(out, "\n") {
			k, v, _ := strings.Cut(l, ":")
			switch k {
			case "ipv4.method":
				it.Method = v
			case "802-11-wireless.ssid":
				it.SSID = strings.ReplaceAll(v, "\\:", ":")
			}
		}
	}
}

func (m *Manager) writable(ctx context.Context) bool {
	out, err := m.Run(ctx, "nmcli", "-t", "general", "permissions")
	if err != nil {
		return false
	}
	need := map[string]bool{"org.freedesktop.NetworkManager.network-control": false,
		"org.freedesktop.NetworkManager.settings.modify.system": false,
		"org.freedesktop.NetworkManager.checkpoint-rollback":    false}
	for _, l := range strings.Split(out, "\n") {
		k, v, _ := strings.Cut(strings.TrimSpace(l), ":")
		if _, ok := need[k]; ok {
			need[k] = v == "yes"
		}
	}
	for _, ok := range need {
		if !ok {
			return false
		}
	}
	return true
}

// Scan — сети Wi-Fi (с пересканированием).
func (m *Manager) Scan(ctx context.Context, dev string) ([]Network, error) {
	args := []string{"-t", "-e", "yes", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "yes"}
	if dev != "" {
		if err := checkName(dev); err != nil {
			return nil, err
		}
		args = append(args, "ifname", dev)
	}
	out, err := m.Run(ctx, "nmcli", args...)
	if err != nil {
		return nil, err
	}
	best := map[string]Network{}
	for _, l := range strings.Split(strings.TrimSpace(out), "\n") {
		f := splitT(l)
		if len(f) < 4 || f[1] == "" {
			continue
		}
		n := Network{SSID: f[1], Security: f[3], InUse: f[0] == "*"}
		fmt.Sscan(f[2], &n.Signal)
		if o, ok := best[n.SSID]; !ok || n.Signal > o.Signal || n.InUse {
			n.InUse = n.InUse || o.InUse
			best[n.SSID] = n
		}
	}
	nets := make([]Network, 0, len(best))
	for _, n := range best {
		nets = append(nets, n)
	}
	return nets, nil
}

var nameRe = regexp.MustCompile(`^[A-Za-z0-9._-]{1,32}$`)

func checkName(dev string) error {
	if !nameRe.MatchString(dev) {
		return fmt.Errorf("недопустимое имя интерфейса %q", dev)
	}
	return nil
}

// guard — интерфейс линка не меняется никогда; интерфейс канала к CP и сессии администратора — только с force.
func (m *Manager) guard(ctx context.Context, op *pb.NetOp, connection string) error {
	if err := checkName(op.Device); err != nil {
		return err
	}
	if connection == m.LinkName {
		return fmt.Errorf("%s — прямой линк между узлами (%s): из UI не меняется", op.Device, m.LinkName)
	}
	if op.Force {
		return nil
	}
	if d := m.devFor(ctx, hostOf(m.CPAddr)); d == op.Device {
		return fmt.Errorf("через %s агент связан с CP — изменение может оборвать связь (подтвердите force)", op.Device)
	}
	if op.ClientIp != "" && m.devFor(ctx, op.ClientIp) == op.Device {
		return fmt.Errorf("через %s открыт ваш браузер — изменение может оборвать сессию (подтвердите force)", op.Device)
	}
	return nil
}

func hostOf(addr string) string {
	if h, _, err := net.SplitHostPort(addr); err == nil {
		return h
	}
	return addr
}

// devFor — интерфейс маршрута к адресу (ip route get); "" для loopback и при ошибке.
func (m *Manager) devFor(ctx context.Context, ip string) string {
	if net.ParseIP(ip) == nil {
		return ""
	}
	out, err := m.Run(ctx, "ip", "-o", "route", "get", ip)
	if err != nil {
		return ""
	}
	f := strings.Fields(out)
	for i := 0; i+1 < len(f); i++ {
		if f[i] == "dev" && f[i+1] != "lo" {
			return f[i+1]
		}
	}
	return ""
}

// savedWifi — имя сохранённого профиля Wi-Fi с этим SSID (сначала привязанный к dev или без привязки), "" — нет.
func (m *Manager) savedWifi(ctx context.Context, ssid, dev string) string {
	out, err := m.Run(ctx, "nmcli", "-t", "-e", "yes", "-f", "NAME,TYPE", "connection", "show")
	if err != nil {
		return ""
	}
	other := ""
	for _, l := range strings.Split(strings.TrimSpace(out), "\n") {
		f := splitT(l)
		if len(f) < 2 || f[1] != "802-11-wireless" {
			continue
		}
		d, err := m.Run(ctx, "nmcli", "-t", "-e", "yes", "-f", "802-11-wireless.ssid,connection.interface-name",
			"connection", "show", "id", f[0])
		if err != nil {
			continue
		}
		var s, ifn string
		for _, kv := range strings.Split(d, "\n") {
			k, v, _ := strings.Cut(kv, ":")
			switch k {
			case "802-11-wireless.ssid":
				s = strings.ReplaceAll(v, "\\:", ":")
			case "connection.interface-name":
				ifn = v
			}
		}
		if s != ssid {
			continue
		}
		if ifn == "" || ifn == dev {
			return f[0]
		}
		if other == "" {
			other = f[0]
		}
	}
	return other
}

func (m *Manager) connectionOf(ctx context.Context, dev string) string {
	out, err := m.Run(ctx, "nmcli", "-t", "-e", "yes", "-f", "GENERAL.CONNECTION", "device", "show", dev)
	if err != nil {
		return ""
	}
	_, v, _ := strings.Cut(strings.TrimSpace(out), ":")
	if v == "--" {
		return ""
	}
	return strings.ReplaceAll(v, "\\:", ":")
}

// deleteNewConnections — флаг CheckpointCreate: при откате, в том числе по таймеру, NM удаляет профили, созданные после
// checkpoint. Без него новый профиль Wi-Fi (autoconnect) пережил бы откат, и узел подключался бы к нему снова.
const deleteNewConnections = "2"

// rollbackS — через сколько секунд NM откатит изменение без подтверждения.
func rollbackS(s uint32) uint32 {
	if s == 0 {
		return 90
	}
	return s
}

// upWait — сколько ждать подключения, строкой для nmcli --wait. По умолчанию он ждёт 90 с — дольше, чем CP ждёт ответа
// (60 с), и до самого отката по таймеру: о неверном пароле администратор не узнавал.
func upWait(rollback uint32) string { return fmt.Sprint(min(40, rollbackS(rollback)-10)) }

// left — сколько секунд осталось до отката по таймеру.
func (m *Manager) left(deadline time.Time) uint32 {
	return uint32(max(0, deadline.Sub(m.Now())/time.Second))
}

// checkpoint создаёт checkpoint NM для интерфейса: без подтверждения через rollback_s NM откатит его сам.
func (m *Manager) checkpoint(ctx context.Context, dev string, rollback uint32) (string, time.Time, error) {
	deadline := m.Now().Add(time.Duration(rollbackS(rollback)) * time.Second)
	out, err := m.Run(ctx, "busctl", "call", "--system", "org.freedesktop.NetworkManager",
		"/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager", "GetDeviceByIpIface", "s", dev)
	if err != nil {
		return "", time.Time{}, fmt.Errorf("интерфейс %s в NetworkManager: %w", dev, err)
	}
	devPath := lastQuoted(out)
	out, err = m.Run(ctx, "busctl", "call", "--system", "org.freedesktop.NetworkManager",
		"/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager", "CheckpointCreate", "aouu",
		"1", devPath, fmt.Sprint(rollbackS(rollback)), deleteNewConnections)
	if err != nil {
		return "", time.Time{}, fmt.Errorf("checkpoint (откат) не создан — прежнее изменение ещё не подтверждено или нет прав: %w", err)
	}
	return lastQuoted(out), deadline, nil
}

func lastQuoted(s string) string {
	s = strings.TrimSpace(s)
	if i := strings.LastIndex(s, " "); i >= 0 {
		s = s[i+1:]
	}
	return strings.Trim(s, `"`)
}

var (
	errRollbackFailed = errors.New("NetworkManager не смог вернуть прежние настройки")
	resultRe          = regexp.MustCompile(`"/org/freedesktop/NetworkManager/Devices/[0-9]+" ([0-9]+)`)
	uuidRe            = regexp.MustCompile(`\(([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\)`)
)

var cpRe = regexp.MustCompile(`^/org/freedesktop/NetworkManager/Checkpoint/[0-9]+$`)

func (m *Manager) checkpointCall(ctx context.Context, method, path string) (map[string]any, error) {
	if !cpRe.MatchString(path) {
		return nil, fmt.Errorf("недопустимый checkpoint %q", path)
	}
	out, err := m.Run(ctx, "busctl", "call", "--system", "org.freedesktop.NetworkManager",
		"/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager", method, "o", path)
	if err != nil {
		return nil, fmt.Errorf("%s: %w (возможно, откат уже произошёл по таймеру)", method, err)
	}
	if method == "CheckpointRollback" {
		// a{su}: путь устройства → код; 0 — прежние настройки вернулись
		for _, r := range resultRe.FindAllStringSubmatch(out, -1) {
			if r[1] != "0" {
				return nil, fmt.Errorf("%w (код NetworkManager %s)", errRollbackFailed, r[1])
			}
		}
	}
	return map[string]any{"checkpoint": path, "done": method}, nil
}

// WifiConnect — подключение к сети Wi-Fi. Пароль — во временном файле 0600 (passwd-file), не в аргументах процесса.
func (m *Manager) WifiConnect(ctx context.Context, op *pb.NetOp) (map[string]any, error) {
	if op.Ssid == "" || len(op.Ssid) > 32 {
		return nil, errors.New("SSID: 1–32 байта")
	}
	if err := m.guard(ctx, op, m.connectionOf(ctx, op.Device)); err != nil {
		return nil, err
	}
	cp, deadline, err := m.checkpoint(ctx, op.Device, op.RollbackS)
	if err != nil {
		return nil, err
	}
	// Профиль этой сети уже есть (свой dgx-wifi-… или созданный раньше netplan/вручную) — используем его, а не плодим
	// дубли: без пароля просто поднимаем (сохранённый пароль), с паролем — меняем пароль в нём.
	name, created := m.savedWifi(ctx, op.Ssid, op.Device), ""
	isNew := name == ""
	var args []string
	switch {
	case name == "":
		name = "dgx-wifi-" + op.Ssid
		args = []string{"connection", "add", "type", "wifi", "ifname", op.Device, "con-name", name, "ssid", op.Ssid,
			"connection.autoconnect", "yes", "connection.autoconnect-priority", "10"}
		if op.Psk != "" {
			args = append(args, "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk-flags", "0")
		}
	case op.Psk != "":
		args = []string{"connection", "modify", "id", name, "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk-flags", "0"}
	}
	if args != nil {
		out, err := m.Run(ctx, "nmcli", args...)
		if err != nil {
			return nil, m.undo(cp, deadline, "", err)
		}
		if u := uuidRe.FindStringSubmatch(out); isNew && u != nil {
			created = u[1]
		}
	}
	up := []string{"--wait", upWait(op.RollbackS), "connection", "up", "id", name}
	if op.Psk != "" {
		f, err := os.CreateTemp(m.TmpDir, ".wifi-*")
		if err != nil {
			return nil, m.undo(cp, deadline, created, err)
		}
		defer os.Remove(f.Name())
		_ = f.Chmod(0o600)
		_, _ = f.WriteString("802-11-wireless-security.psk:" + op.Psk + "\n")
		_ = f.Close()
		up = append(up, "passwd-file", f.Name())
	}
	if _, err := m.Run(ctx, "nmcli", up...); err != nil {
		// при неверном пароле NM просто пробует снова, пока не выйдет срок
		if s := err.Error(); strings.Contains(s, "Timeout expired") || strings.Contains(s, "Secrets were required") {
			err = fmt.Errorf("узел не подключился — проверьте пароль и сигнал сети (%w)", err)
		}
		return nil, m.undo(cp, deadline, created, fmt.Errorf("подключение к %q: %w", op.Ssid, err))
	}
	return m.after(ctx, op.Device, cp, deadline)
}

// IPv4 — DHCP (auto) или статический адрес на соединении интерфейса.
func (m *Manager) IPv4(ctx context.Context, op *pb.NetOp) (map[string]any, error) {
	con := m.connectionOf(ctx, op.Device)
	if con == "" {
		return nil, fmt.Errorf("у %s нет активного соединения NetworkManager", op.Device)
	}
	if err := m.guard(ctx, op, con); err != nil {
		return nil, err
	}
	args := []string{"connection", "modify", "id", con}
	switch op.Method {
	case "auto":
		args = append(args, "ipv4.method", "auto", "ipv4.addresses", "", "ipv4.gateway", "", "ipv4.dns", "")
	case "manual":
		ip, _, err := net.ParseCIDR(op.Address)
		if err != nil || ip.To4() == nil {
			return nil, fmt.Errorf("адрес — IPv4 с маской, например 192.168.1.150/24: %q", op.Address)
		}
		if op.Gateway != "" && net.ParseIP(op.Gateway).To4() == nil {
			return nil, fmt.Errorf("шлюз — IPv4: %q", op.Gateway)
		}
		for _, d := range op.Dns {
			if net.ParseIP(d) == nil {
				return nil, fmt.Errorf("DNS — IP-адрес: %q", d)
			}
		}
		args = append(args, "ipv4.method", "manual", "ipv4.addresses", op.Address, "ipv4.gateway", op.Gateway,
			"ipv4.dns", strings.Join(op.Dns, ","))
	default:
		return nil, errors.New("method — auto или manual")
	}
	cp, deadline, err := m.checkpoint(ctx, op.Device, op.RollbackS)
	if err != nil {
		return nil, err
	}
	if _, err := m.Run(ctx, "nmcli", args...); err != nil {
		return nil, m.undo(cp, deadline, "", err)
	}
	if _, err := m.Run(ctx, "nmcli", "--wait", upWait(op.RollbackS), "connection", "up", "id", con, "ifname", op.Device); err != nil {
		return nil, m.undo(cp, deadline, "", fmt.Errorf("применение на %s: %w", op.Device, err))
	}
	return m.after(ctx, op.Device, cp, deadline)
}

// undo откатывает неудавшееся изменение и дополняет ошибку тем, что с сетью на самом деле. created — uuid профиля,
// созданного этим же вызовом: после отката его быть не должно.
func (m *Manager) undo(cp string, deadline time.Time, created string, cause error) error {
	ctx := context.Background() // запрос мог прерваться вместе со связью, а вернуть сеть всё равно нужно
	state := "изменение откачено"
	if _, err := m.checkpointCall(ctx, "CheckpointRollback", cp); errors.Is(err, errRollbackFailed) {
		state = err.Error() + " — проверьте сеть узла"
	} else if err != nil && strings.Contains(err.Error(), "does not exist") {
		state = "изменение уже откачено по таймеру"
	} else if err != nil {
		state = fmt.Sprintf("откатить сразу не удалось: %v; NetworkManager сам вернёт прежние настройки в течение %d с",
			err, m.left(deadline))
	}
	if created != "" {
		if out, err := m.Run(ctx, "nmcli", "-t", "-f", "UUID", "connection", "show"); err != nil || strings.Contains(out, created) {
			if _, err := m.Run(ctx, "nmcli", "connection", "delete", "uuid", created); err != nil {
				state += fmt.Sprintf("; новый профиль сети остался на узле, удалите: nmcli connection delete uuid %s", created)
			}
		}
	}
	return fmt.Errorf("%w (%s)", cause, state)
}

func (m *Manager) after(ctx context.Context, dev, cp string, deadline time.Time) (map[string]any, error) {
	it := Iface{Device: dev, Connection: m.connectionOf(ctx, dev)}
	m.details(ctx, &it)
	return map[string]any{"checkpoint": cp, "rollback_s": m.left(deadline), "interface": it}, nil
}

// JSON — результат для NetResult.
func JSON(v any) string {
	b, _ := json.Marshal(v)
	return string(b)
}

// TmpDirIn — каталог для временных файлов агента внутри state-dir.
func TmpDirIn(stateDir string) string {
	d := filepath.Join(stateDir, "tmp")
	_ = os.MkdirAll(d, 0o700)
	return d
}
