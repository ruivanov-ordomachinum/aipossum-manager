// Package selfupdate заменяет бинарник агента по команде CP и возвращает прежний, если новый не вышел на связь.
//
// Порядок: старый агент скачивает новый бинарник по mTLS-каналу, сверяет sha256 и ответ `version`, сохраняет себя
// как dgx-agent.prev и запускает его же сторожем (`update-guard`) в отдельном юните systemd. Сторож подменяет файл,
// перезапускает агента и ждёт, пока новый агент получит Welcome от CP. Не дождался — возвращает прежний файл.
// Возврат выполняет старый, заведомо рабочий код в своей cgroup: он не зависит от того, как именно сломан новый.
//
// Контейнеры моделей не затрагиваются: ими управляет docker, агент их после перезапуска находит.
package selfupdate

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

const (
	markerFile = "update.json"
	maxSize    = 256 << 20

	phaseStarted    = "started"     // сторож запущен, файл ещё прежний
	phaseSwapped    = "swapped"     // на месте новый файл, ждём связи с CP
	phaseConfirmed  = "confirmed"   // новый агент получил Welcome
	phaseRolledBack = "rolled_back" // возвращён прежний файл, причина — в Error
)

// marker — состояние обновления в state-dir: переживает перезапуск агента. По нему агент отвечает на ту же команду,
// которую CP повторяет после переподключения.
type marker struct {
	ID       string `json:"id"` // id команды (= операции CP)
	From     string `json:"from"`
	To       string `json:"to"`
	Exe      string `json:"exe"`
	Unit     string `json:"unit"`
	User     bool   `json:"user"` // systemctl --user
	TimeoutS int    `json:"timeout_s"`
	Phase    string `json:"phase"`
	Error    string `json:"error,omitempty"`
}

// Updater — обновление этого процесса. Fetch задаёт channel (поток FetchAgent).
type Updater struct {
	Dir     string // state-dir
	Version string
	Allowed func() error // правила узла (policy.json); nil — без них
	Fetch   func(ctx context.Context, sha256 string, w io.Writer) error
	Timeout time.Duration // сколько сторож ждёт связи нового агента с CP

	exe    string
	unit   string
	user   bool
	reason string // почему обновляться нельзя; пусто — можно
	poll   time.Duration
}

// New определяет, может ли агент обновить себя: он запущен юнитом systemd, а каталог бинарника доступен на запись.
func New(dir, version string) *Updater {
	u := &Updater{Dir: dir, Version: version, Timeout: 60 * time.Second, poll: 500 * time.Millisecond, user: os.Geteuid() != 0}
	if n, err := strconv.Atoi(os.Getenv("DGX_AGENT_UPDATE_TIMEOUT_S")); err == nil && n > 0 {
		u.Timeout = time.Duration(n) * time.Second // проверки: не ждать минуту
	}
	if a, err := filepath.Abs(dir); err == nil {
		u.Dir = a // сторож работает из другого каталога
	}
	exe, err := os.Executable()
	if err != nil {
		u.reason = "не удалось определить путь агента: " + err.Error()
		return u
	}
	if u.exe, err = filepath.EvalSymlinks(exe); err != nil {
		u.exe = exe // файл уже заменён на диске: os.Executable отдаёт прежний путь
	}
	u.unit = os.Getenv("DGX_AGENT_UNIT")
	if u.unit == "" && os.Getenv("INVOCATION_ID") != "" {
		b, _ := os.ReadFile("/proc/self/cgroup")
		u.unit = unitFromCgroup(string(b))
	}
	switch {
	case u.unit == "":
		u.reason = "агент запущен не службой systemd"
	case !hasTool("systemd-run") || !hasTool("systemctl"):
		u.reason = "на узле нет systemd-run"
	case !writable(filepath.Dir(u.exe)):
		u.reason = "каталог агента недоступен на запись: " + filepath.Dir(u.exe)
	}
	return u
}

// Can → может ли агент обновить себя и, если нет, почему.
func (u *Updater) Can() (bool, string) {
	if u.reason == "" && u.Allowed != nil {
		if err := u.Allowed(); err != nil {
			return false, err.Error()
		}
	}
	return u.reason == "", u.reason
}

func hasTool(n string) bool { _, err := exec.LookPath(n); return err == nil }

func writable(dir string) bool {
	f, err := os.CreateTemp(dir, ".dgx-agent-write-*")
	if err != nil {
		return false
	}
	f.Close()
	return os.Remove(f.Name()) == nil
}

// unitFromCgroup: «0::/user.slice/…/app.slice/dgx-agent.service» → dgx-agent.service. user@1000.service — это сам
// менеджер пользователя: агент, запущенный руками в сессии, службой не считается.
func unitFromCgroup(s string) string {
	for _, l := range strings.Split(strings.TrimSpace(s), "\n") {
		n := l[strings.LastIndex(l, "/")+1:]
		if strings.HasSuffix(n, ".service") && !strings.HasPrefix(n, "user@") {
			return n
		}
	}
	return ""
}

func markerPath(dir string) string { return filepath.Join(dir, markerFile) }

func load(dir string) (marker, error) {
	var m marker
	b, err := os.ReadFile(markerPath(dir))
	if err != nil {
		return m, err
	}
	return m, json.Unmarshal(b, &m)
}

func (m marker) save(dir string) error {
	b, err := json.Marshal(m)
	if err != nil {
		return err
	}
	return writeAtomic(markerPath(dir), 0o600, func(w io.Writer) error { _, err := w.Write(b); return err })
}

// writeAtomic: временный файл рядом → fsync → rename; обрыв питания не оставляет половину файла.
func writeAtomic(path string, mode os.FileMode, fill func(io.Writer) error) error {
	f, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	err = fill(f)
	if err == nil {
		err = f.Chmod(mode)
	}
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), path)
}

// Handle выполняет AGENT_UPDATE. При успехе старый процесс до ответа не доживает: его завершает сторож, а на
// повтор той же команды отвечает уже новый агент (или вернувшийся старый — с причиной).
func (u *Updater) Handle(ctx context.Context, id string, s *pb.AgentUpdateSpec, progress func(uint32, string)) error {
	if m, err := load(u.Dir); err == nil && m.ID == id {
		return u.await(ctx, id, s.GetVersion())
	}
	if s.GetVersion() == u.Version {
		return nil
	}
	if ok, why := u.Can(); !ok {
		return errors.New("агент не может обновить себя: " + why)
	}
	if s.GetSizeBytes() <= 0 || s.GetSizeBytes() > maxSize || len(s.GetSha256()) != 64 {
		return errors.New("неполное описание новой версии")
	}
	progress(10, "скачивание новой версии")
	next := u.exe + ".new"
	defer os.Remove(next) // при успехе файл уже переименован сторожем
	if err := u.download(ctx, next, s); err != nil {
		return err
	}
	progress(50, "проверка новой версии")
	vctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	out, err := exec.CommandContext(vctx, next, "version").Output() //nolint:gosec // файл сверен с sha256 от CP
	if err != nil {
		return fmt.Errorf("новая версия не запускается: %w", err)
	}
	if got := strings.TrimSpace(string(out)); got != s.GetVersion() {
		return fmt.Errorf("новая версия называет себя %q, ожидалась %q", got, s.GetVersion())
	}
	// копия работающего кода, а не файла: на узле CP файл на диске уже мог заменить установщик
	prev := u.exe + ".prev"
	if err := writeAtomic(prev, 0o755, func(w io.Writer) error {
		f, err := os.Open("/proc/self/exe")
		if err != nil {
			return err
		}
		defer f.Close()
		_, err = io.Copy(w, f)
		return err
	}); err != nil {
		return fmt.Errorf("не удалось сохранить прежнюю версию: %w", err)
	}
	m := marker{ID: id, From: u.Version, To: s.GetVersion(), Exe: u.exe, Unit: u.unit, User: u.user,
		TimeoutS: int(u.Timeout.Seconds()), Phase: phaseStarted}
	if err := m.save(u.Dir); err != nil {
		return err
	}
	progress(70, "перезапуск агента")
	args := []string{"--collect", "--quiet", "--unit=" + strings.TrimSuffix(u.unit, ".service") + "-update-" + short(id),
		prev, "update-guard", "--state-dir", u.Dir}
	if u.user {
		args = append([]string{"--user"}, args...)
	}
	if out, err := exec.CommandContext(ctx, "systemd-run", args...).CombinedOutput(); err != nil { //nolint:gosec
		_ = os.Remove(markerPath(u.Dir))
		return fmt.Errorf("systemd-run: %w: %s", err, strings.TrimSpace(string(out)))
	}
	return u.await(ctx, id, s.GetVersion())
}

func short(id string) string { return id[:min(8, len(id))] }

func (u *Updater) download(ctx context.Context, path string, s *pb.AgentUpdateSpec) error {
	h := sha256.New()
	var n int64
	err := writeAtomic(path, 0o755, func(w io.Writer) error {
		c := &limited{w: io.MultiWriter(w, h), left: s.GetSizeBytes()}
		err := u.Fetch(ctx, s.GetSha256(), c)
		n = s.GetSizeBytes() - c.left
		if err != nil {
			return fmt.Errorf("скачивание новой версии: %w", err)
		}
		if n != s.GetSizeBytes() || !strings.EqualFold(hex.EncodeToString(h.Sum(nil)), s.GetSha256()) {
			return fmt.Errorf("скачанный файл не совпадает с ожидаемым (%d байт)", n)
		}
		return nil
	})
	return err
}

type limited struct {
	w    io.Writer
	left int64
}

func (l *limited) Write(p []byte) (int, error) {
	if int64(len(p)) > l.left {
		return 0, errors.New("файл больше заявленного")
	}
	k, err := l.w.Write(p)
	l.left -= int64(k)
	return k, err
}

// await — итог команды id по состоянию на диске: новый агент отвечает сразу, старый ждёт сторожа.
func (u *Updater) await(ctx context.Context, id, want string) error {
	if u.Version == want {
		return nil
	}
	end := time.Now().Add(u.Timeout + 30*time.Second)
	for {
		m, err := load(u.Dir)
		switch {
		case err != nil:
			return fmt.Errorf("состояние обновления потеряно: %w", err)
		case m.ID != id:
			return errors.New("обновление заменено другим")
		case m.Phase == phaseRolledBack:
			return fmt.Errorf("новая версия %s не заработала, возвращена прежняя %s: %s", m.To, m.From, m.Error)
		case m.Phase == phaseConfirmed: // новая версия работала, но на узле снова прежняя (ручная замена файла)
			return fmt.Errorf("на узле снова версия %s вместо %s", u.Version, m.To)
		case time.Now().After(end):
			return errors.New("обновление не завершилось: журнал — journalctl --user -u '" +
				strings.TrimSuffix(m.Unit, ".service") + "*'")
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(u.poll):
		}
	}
}

// Confirm — агент получил Welcome: новая версия работает. Сторож увидит это и завершится.
func (u *Updater) Confirm() error {
	m, err := load(u.Dir)
	if err != nil || m.Phase != phaseSwapped || m.To != u.Version {
		return nil // обновления нет
	}
	m.Phase = phaseConfirmed
	return m.save(u.Dir)
}

// Guard — команда `dgx-agent update-guard` (её выполняет прежний бинарник, см. описание пакета).
func Guard(dir string, logf func(string, ...any)) error {
	m, err := load(dir)
	if err != nil {
		return err
	}
	if m.Phase != phaseStarted {
		return fmt.Errorf("обновление в состоянии %q — сторожу делать нечего", m.Phase)
	}
	if err := os.Rename(m.Exe+".new", m.Exe); err != nil {
		m.Phase, m.Error = phaseRolledBack, err.Error() // файл агента не тронут, перезапуск не нужен
		return errors.Join(err, m.save(dir))
	}
	m.Phase = phaseSwapped
	if err := m.save(dir); err != nil {
		return errors.Join(err, m.rollback(dir, "не удалось записать состояние: "+err.Error()))
	}
	logf("версия %s на месте, перезапуск %s", m.To, m.Unit)
	why := ""
	if err := m.restart(); err != nil {
		why = err.Error()
	}
	for end := time.Now().Add(time.Duration(m.TimeoutS) * time.Second); why == "" && time.Now().Before(end); time.Sleep(300 * time.Millisecond) {
		if c, err := load(dir); err == nil && c.Phase == phaseConfirmed {
			logf("версия %s на связи с CP", m.To)
			return nil
		}
	}
	if why == "" {
		why = fmt.Sprintf("нет связи с CP за %d с (служба: %s)", m.TimeoutS, m.state())
	}
	logf("версия %s не заработала: %s — возврат %s", m.To, why, m.From)
	return m.rollback(dir, why)
}

func (m marker) rollback(dir, why string) error {
	m.Phase, m.Error = phaseRolledBack, why
	// копия, а не rename: dgx-agent.prev остаётся на диске
	err := writeAtomic(m.Exe, 0o755, func(w io.Writer) error {
		f, err := os.Open(m.Exe + ".prev")
		if err != nil {
			return err
		}
		defer f.Close()
		_, err = io.Copy(w, f)
		return err
	})
	return errors.Join(err, m.save(dir), m.restart())
}

func (m marker) systemctl(args ...string) ([]byte, error) {
	if m.User {
		args = append([]string{"--user"}, args...)
	}
	return exec.Command("systemctl", args...).CombinedOutput() //nolint:gosec
}

func (m marker) restart() error {
	_, _ = m.systemctl("reset-failed", m.Unit) // после серии падений systemd иначе откажет в запуске
	if out, err := m.systemctl("restart", m.Unit); err != nil {
		return fmt.Errorf("systemctl restart %s: %w: %s", m.Unit, err, strings.TrimSpace(string(out)))
	}
	return nil
}

func (m marker) state() string {
	out, err := m.systemctl("show", "-p", "ActiveState,SubState,Result,ExecMainStatus", "--value", m.Unit)
	if err != nil {
		return "неизвестно"
	}
	return strings.Join(strings.Fields(string(out)), "/")
}
