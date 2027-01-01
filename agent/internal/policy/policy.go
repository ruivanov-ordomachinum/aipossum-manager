// Package policy — что агент разрешает менеджеру делать на этом узле.
//
// Команды приходят от CP, и он их уже проверил. Но CP могут и взломать, поэтому узел проверяет их сам: какие каталоги
// можно монтировать в контейнеры и перезаписывать, какие образы запускать. Правила хозяина узла — в policy.json каталога
// состояния агента; CP его не видит и изменить не может. Файл читается при каждой команде, перезапуск агента не нужен.
//
//	{"roots": ["/home/me/models"], "images": ["dgx-kit/", "vllm/vllm-openai"], "agent_update": false}
//
// Без файла: каталоги — домашний и /mnt, /media, /srv, /data; образы — любые; обновление агента кнопкой — да.
package policy

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

const File = "policy.json"

type Policy struct {
	StateDir string // каталог состояния агента: ключ узла и policy.json
	Home     string // домашний каталог пользователя агента
}

type rules struct {
	Roots   []string `json:"roots"`
	Images  []string `json:"images"`
	Update  *bool    `json:"agent_update"`
	Relaxed bool     `json:"relaxed_containers"` // запускать движки как до 0.4.3: --ipc host, права docker по умолчанию
}

func New(stateDir string) *Policy {
	home, _ := os.UserHomeDir()
	if abs, err := filepath.Abs(stateDir); err == nil {
		stateDir = abs
	}
	return &Policy{StateDir: stateDir, Home: home}
}

func (p *Policy) file() string { return filepath.Join(p.StateDir, File) }

// load — правила узла. Файл с ошибкой — отказ на любую команду: опечатка не должна открыть узел.
func (p *Policy) load() (rules, error) {
	var r rules
	b, err := os.ReadFile(p.file())
	switch {
	case errors.Is(err, os.ErrNotExist):
	case err != nil:
		return rules{}, fmt.Errorf("политика узла не читается: %w", err)
	default:
		d := json.NewDecoder(bytes.NewReader(b))
		d.DisallowUnknownFields()
		if err := d.Decode(&r); err != nil {
			return rules{}, fmt.Errorf("политика узла %s: %w", p.file(), err)
		}
	}
	if r.Roots == nil {
		r.Roots = []string{"/mnt", "/media", "/srv", "/data"}
		if p.Home != "" && p.Home != "/" {
			r.Roots = append([]string{p.Home}, r.Roots...)
		}
	}
	for _, x := range r.Roots {
		if !filepath.IsAbs(x) {
			return rules{}, fmt.Errorf("политика узла %s: roots — нужны полные пути, а не %q", p.file(), x)
		}
	}
	return r, nil
}

func within(path, root string) bool {
	return path == root || strings.HasPrefix(path, strings.TrimSuffix(root, "/")+"/")
}

// real — путь без симлинков; ещё не созданный хвост остаётся как есть.
func real(path string) string {
	rest := ""
	for p := path; ; p = filepath.Dir(p) {
		if r, err := filepath.EvalSymlinks(p); err == nil {
			return filepath.Join(r, rest)
		} else if p == "/" || !errors.Is(err, os.ErrNotExist) {
			return path
		}
		if fi, err := os.Lstat(p); err == nil && fi.Mode()&os.ModeSymlink != 0 {
			return "" // ссылка в никуда: куда попадёт запись, неизвестно
		}
		rest = filepath.Join(filepath.Base(p), rest)
	}
}

// secret — каталоги, которые закрыты при любых правилах: сама установка менеджера с ключами и скрытые файлы
// домашнего каталога (.ssh, .config, .bashrc …), кроме .cache с кэшами движков.
func (p *Policy) secret(path string) bool {
	install := real(p.StateDir)
	if up := filepath.Dir(install); !within(real(p.Home), up) {
		install = up
	}
	if within(path, install) || within(install, path) {
		return true
	}
	home := real(p.Home)
	if home == "" || home == "/" {
		return false
	}
	if within(home, path) { // сам домашний каталог или выше: внутри — ключи
		return true
	}
	rel, ok := strings.CutPrefix(path, home+"/")
	return ok && strings.HasPrefix(rel, ".") && !within("/"+rel, "/.cache")
}

// Path — можно ли отдать путь контейнеру, писать в него и удалять.
func (p *Policy) Path(path string) error {
	r, err := p.load()
	if err != nil {
		return err
	}
	if !filepath.IsAbs(path) || strings.ContainsAny(path, ":,\n\x00") {
		return fmt.Errorf("узел не принимает путь %q", path)
	}
	to := real(filepath.Clean(path))
	if to == "" || p.secret(to) {
		return fmt.Errorf("узел не отдаёт %s: там ключи или настройки самого узла", path)
	}
	if !r.allows(to) {
		return fmt.Errorf("путь %s вне каталогов, разрешённых на узле (%s); разрешить — roots в %s", path,
			strings.Join(r.Roots, ", "), p.file())
	}
	return nil
}

func (r rules) allows(path string) bool {
	for _, x := range r.Roots {
		if x = real(filepath.Clean(x)); x != "" && within(path, x) {
			return true
		}
	}
	return false
}

// Readable — каталоги, где узел согласен искать веса. Запрещённые, которые на узле есть, — в ошибке.
func (p *Policy) Readable(dirs []string) ([]string, error) {
	r, err := p.load()
	if err != nil {
		return nil, err
	}
	var ok, no []string
	for _, d := range dirs {
		if filepath.IsAbs(d) && r.allows(real(filepath.Clean(d))) {
			ok = append(ok, d)
		} else if _, err := os.Stat(d); err == nil {
			no = append(no, d)
		}
	}
	if no != nil {
		err = fmt.Errorf("узел не ищет веса в %s: вне разрешённых каталогов; разрешить — roots в %s", strings.Join(no, ", "), p.file())
	}
	return ok, err
}

var imageRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._/:@-]*$`)

// Image — можно ли запускать образ. Имя с «-» в начале docker принял бы за свой флаг (--privileged).
func (p *Policy) Image(ref string) error {
	r, err := p.load()
	if err != nil {
		return err
	}
	if !imageRe.MatchString(ref) || strings.HasSuffix(ref, "\n") {
		return fmt.Errorf("узел не принимает имя образа %q", ref)
	}
	if len(r.Images) == 0 {
		return nil
	}
	for _, x := range r.Images {
		if rest, ok := strings.CutPrefix(ref, x); ok && (rest == "" || strings.HasSuffix(x, "/") || strings.ContainsAny(rest[:1], ":@/")) {
			return nil
		}
	}
	return fmt.Errorf("образ %s не из разрешённых на узле (%s); разрешить — images в %s", ref, strings.Join(r.Images, ", "), p.file())
}

// AgentUpdate — разрешено ли менеджеру заменить агента (новый агент — новые правила).
func (p *Policy) AgentUpdate() error {
	r, err := p.load()
	if err == nil && r.Update != nil && !*r.Update {
		err = fmt.Errorf("обновление агента кнопкой запрещено на узле (agent_update в %s) — обновите его на самом узле", p.file())
	}
	return err
}

// Relaxed — запускать движки без урезания прав: для образа, который с ними не работает.
func (p *Policy) Relaxed() bool {
	r, err := p.load()
	return err == nil && r.Relaxed
}
