// Package weights скачивает веса моделей из Hugging Face и по URL в кэш узла (ADR-001 §10) перед запуском контейнера.
//
// Путь назначает CP (WeightsSpec.local_path): hf snapshot — каталог {repo}@{rev}, hf file / url — файл.
// Докачка: файл качается в <имя>.part с Range от уже скачанного; после — проверка sha256 (LFS-хэш из HF API
// или WeightsSpec.sha256) и rename. Готовность — маркер (.dgx-complete в каталоге snapshot, <файл>.dgx-ok),
// повторный запуск модели сеть не трогает. Токен HF только в заголовке запроса к HF, в ошибки и логи не попадает.
package weights

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

// File — что качать: путь в репозитории (или имя для url), размер и ожидаемый sha256 (может быть пуст).
type File struct {
	Name   string
	Size   int64
	SHA256 string
	URL    string
}

type Fetcher struct {
	Client     *http.Client
	HFEndpoint string
	Every      time.Duration // как часто слать прогресс

	mu    sync.Mutex
	locks map[string]*sync.Mutex
}

func New() *Fetcher {
	ep := os.Getenv("HF_ENDPOINT")
	if ep == "" {
		ep = "https://huggingface.co"
	}
	return &Fetcher{Client: &http.Client{CheckRedirect: keepAuth, Transport: &http.Transport{Proxy: http.ProxyFromEnvironment,
		ResponseHeaderTimeout: 60 * time.Second}}, HFEndpoint: strings.TrimRight(ep, "/"), Every: 2 * time.Second}
}

func (f *Fetcher) lock(key string) func() {
	f.mu.Lock()
	if f.locks == nil {
		f.locks = map[string]*sync.Mutex{}
	}
	l := f.locks[key]
	if l == nil {
		l = &sync.Mutex{}
		f.locks[key] = l
	}
	f.mu.Unlock()
	l.Lock()
	return l.Unlock
}

// Ensure — веса на месте (local — ничего не делает). progress(pct, msg) — доля скачанного.
func (f *Fetcher) Ensure(ctx context.Context, w *pb.WeightsSpec, progress func(uint32, string)) error {
	switch w.GetSourceKind() {
	case "", "local":
		return nil
	case "hf", "url":
	default:
		return fmt.Errorf("неизвестный source_kind %q", w.GetSourceKind())
	}
	if !filepath.IsAbs(w.LocalPath) {
		return fmt.Errorf("путь весов не абсолютный: %q", w.LocalPath)
	}
	dir, marker := w.LocalPath, filepath.Join(w.LocalPath, ".dgx-complete")
	if w.SourceKind == "url" || w.HfMode == "file" {
		dir, marker = filepath.Dir(w.LocalPath), w.LocalPath+".dgx-ok"
	}
	defer f.lock(dir)()
	if _, err := os.Stat(marker); err == nil {
		return nil
	}
	var files []File
	if w.SourceKind == "url" {
		files = []File{{Name: filepath.Base(w.LocalPath), Size: w.SizeBytes, SHA256: w.Sha256, URL: w.Url}}
	} else {
		sib, err := f.siblings(ctx, w)
		if err != nil {
			return err
		}
		files = Select(sib, w.HfMode, w.HfFile)
		if len(files) == 0 {
			return fmt.Errorf("HF %s@%s: нет файлов для загрузки (file=%q)", w.HfRepo, w.HfRevision, w.HfFile)
		}
		sub := path.Dir(w.HfFile) // file: кладём рядом с local_path, без подкаталогов репозитория
		for i := range files {
			files[i].URL = fmt.Sprintf("%s/%s/resolve/%s/%s", f.HFEndpoint, w.HfRepo,
				url.PathEscape(w.HfRevision), escapePath(files[i].Name))
			if w.HfMode == "file" && sub != "." {
				files[i].Name = strings.TrimPrefix(files[i].Name, sub+"/")
			}
		}
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	var total, have int64
	for _, fl := range files {
		total += fl.Size
		have += existing(filepath.Join(dir, filepath.FromSlash(fl.Name)), fl.Size)
	}
	if free, ok := freeBytes(dir); ok && total > 0 && total-have > free {
		return fmt.Errorf("на диске %s свободно %s, а докачать нужно %s", dir, gib(free), gib(total-have))
	}
	p := &meter{total: total, done: have, every: f.Every, report: progress}
	p.tick(true)
	for _, fl := range files {
		if err := f.download(ctx, dir, fl, w.HfToken, w.SourceKind == "hf", p); err != nil {
			return fmt.Errorf("%s: %w", fl.Name, err)
		}
	}
	p.tick(true)
	return os.WriteFile(marker, []byte(time.Now().UTC().Format(time.RFC3339)+"\n"), 0o644)
}

type sibling struct {
	RFilename string `json:"rfilename"`
	Size      int64  `json:"size"`
	LFS       *struct {
		Size   int64  `json:"size"`
		SHA256 string `json:"sha256"`
	} `json:"lfs"`
}

func (f *Fetcher) siblings(ctx context.Context, w *pb.WeightsSpec) ([]sibling, error) {
	rev := w.HfRevision
	if rev == "" {
		rev = "main"
	}
	u := fmt.Sprintf("%s/api/models/%s/revision/%s?blobs=true", f.HFEndpoint, w.HfRepo, url.PathEscape(rev))
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err := auth(req, w.HfToken); err != nil {
		return nil, err
	}
	resp, err := f.Client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("HF API недоступен: %w", hideQuery(err))
	}
	defer resp.Body.Close()
	switch {
	case resp.StatusCode == 401 || resp.StatusCode == 403:
		return nil, fmt.Errorf("HF %s: нет доступа (HTTP %d) — приватный/gated репозиторий, нужен токен", w.HfRepo, resp.StatusCode)
	case resp.StatusCode != 200:
		return nil, fmt.Errorf("HF %s@%s: HTTP %d", w.HfRepo, rev, resp.StatusCode)
	}
	var info struct {
		Siblings []sibling `json:"siblings"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 32<<20)).Decode(&info); err != nil {
		return nil, fmt.Errorf("HF API: %w", err)
	}
	return info.Siblings, nil
}

var shardRe = regexp.MustCompile(`^(.*)-\d{5}-of-(\d{5})\.gguf$`)

// Select — та же логика, что cp/dgx_cp/hf.py select_files: snapshot — всё, кроме original/ и .gitattributes
// (и .bin/.pt/.pth/.gguf, если есть safetensors); file — файл и остальные шарды того же GGUF.
func Select(sib []sibling, mode, file string) []File {
	conv := func(s sibling) File {
		f := File{Name: s.RFilename, Size: s.Size}
		if s.LFS != nil {
			f.Size, f.SHA256 = s.LFS.Size, s.LFS.SHA256
		}
		return f
	}
	var out []File
	if mode == "file" {
		var re *regexp.Regexp
		if m := shardRe.FindStringSubmatch(file); m != nil {
			re = regexp.MustCompile("^" + regexp.QuoteMeta(m[1]) + `-\d{5}-of-` + m[2] + `\.gguf$`)
		}
		for _, s := range sib {
			if s.RFilename == file || (re != nil && re.MatchString(s.RFilename)) {
				out = append(out, conv(s))
			}
		}
		return out
	}
	safe := false
	for _, s := range sib {
		safe = safe || strings.HasSuffix(s.RFilename, ".safetensors")
	}
	for _, s := range sib {
		n := s.RFilename
		if n == "" || n == ".gitattributes" || strings.HasPrefix(n, "original/") {
			continue
		}
		if safe && (strings.HasSuffix(n, ".bin") || strings.HasSuffix(n, ".pt") || strings.HasSuffix(n, ".pth") ||
			strings.HasSuffix(n, ".gguf")) {
			continue
		}
		out = append(out, conv(s))
	}
	return out
}

func (f *Fetcher) download(ctx context.Context, dir string, fl File, token string, hf bool, p *meter) error {
	clean := path.Clean("/" + fl.Name)[1:]
	if clean == "" || clean != fl.Name || strings.HasPrefix(clean, "../") {
		return fmt.Errorf("недопустимое имя файла")
	}
	dst := filepath.Join(dir, filepath.FromSlash(clean))
	if st, err := os.Stat(dst); err == nil && fl.Size > 0 && st.Size() == fl.Size {
		return nil // уже скачан целиком (маркера каталога ещё нет — прошлую загрузку прервали)
	}
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return err
	}
	part := dst + ".part"
	var off int64
	if st, err := os.Stat(part); err == nil {
		off = st.Size()
	}
	for attempt := 0; ; attempt++ {
		err := f.get(ctx, fl.URL, part, &off, token, hf, p)
		if errors.Is(err, errRange) {
			// .part не короче файла на сервере. Целиком он, только если сошёлся размер (или дальше проверит sha256);
			// иначе это остаток другого файла — качаем заново.
			var re rangeError
			_ = errors.As(err, &re)
			if off == re.total || off == fl.Size || (re.total < 0 && fl.Size == 0 && fl.SHA256 != "") {
				break
			}
			if err := os.Remove(part); err != nil {
				return err
			}
			p.add(-off)
			off = 0
			continue
		}
		if err == nil {
			break
		}
		if ctx.Err() != nil || attempt >= 4 || errors.Is(err, errFatal) {
			return err
		}
		select { // обрыв сети — докачка с того же места
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(time.Duration(2<<attempt) * time.Second):
		}
	}
	if fl.Size > 0 && off != fl.Size {
		return fmt.Errorf("размер %d ≠ ожидаемого %d", off, fl.Size)
	}
	if fl.SHA256 != "" {
		sum, err := fileSHA256(ctx, part)
		if err != nil {
			return err
		}
		if !strings.EqualFold(sum, fl.SHA256) {
			_ = os.Remove(part)
			return fmt.Errorf("%w: sha256 %s ≠ ожидаемого %s (файл удалён, повторите запуск)", errFatal, sum, fl.SHA256)
		}
	}
	return os.Rename(part, dst)
}

var errFatal = errors.New("загрузка невозможна")
var errRange = errors.New("HTTP 416")

// rangeError — 416: total — размер файла на сервере из Content-Range, −1 — не сообщил.
type rangeError struct{ total int64 }

func (e rangeError) Error() string        { return errRange.Error() }
func (e rangeError) Is(target error) bool { return target == errRange }

// hideQuery — ошибка HTTP-клиента без параметров адреса: в них бывают ключи и подписи CDN, а текст ошибки уходит
// в журнал операций.
func hideQuery(err error) error {
	var ue *url.Error
	if !errors.As(err, &ue) {
		return err
	}
	addr := "адрес скрыт"
	if u, perr := url.Parse(ue.URL); perr == nil {
		addr = u.Scheme + "://" + u.Host + u.Path
	}
	return fmt.Errorf("%s %q: %w", ue.Op, addr, ue.Err)
}

func (f *Fetcher) get(ctx context.Context, u, part string, off *int64, token string, hf bool, p *meter) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return fmt.Errorf("%w: неверный адрес", errFatal)
	}
	if hf || token != "" {
		// токен HF; для url — только если пользователь сам выбрал токен (Civitai: Bearer API key).
		// На CDN после редиректа токен не уходит (keepAuth).
		if err := auth(req, token); err != nil {
			return err
		}
	}
	if *off > 0 {
		req.Header.Set("Range", fmt.Sprintf("bytes=%d-", *off))
	}
	resp, err := f.Client.Do(req)
	if err != nil {
		return hideQuery(err)
	}
	defer resp.Body.Close()
	flags := os.O_WRONLY | os.O_CREATE
	switch resp.StatusCode {
	case http.StatusPartialContent:
		flags |= os.O_APPEND
	case http.StatusOK:
		flags |= os.O_TRUNC // сервер не умеет Range — заново
		p.add(-*off)
		*off = 0
	case http.StatusRequestedRangeNotSatisfiable:
		if *off == 0 {
			return fmt.Errorf("%w: HTTP %d", errFatal, resp.StatusCode)
		}
		total := int64(-1)
		if _, v, ok := strings.Cut(resp.Header.Get("Content-Range"), "*/"); ok {
			if n, err := strconv.ParseInt(v, 10, 64); err == nil {
				total = n
			}
		}
		return rangeError{total}
	case http.StatusUnauthorized, http.StatusForbidden, http.StatusNotFound:
		return fmt.Errorf("%w: HTTP %d", errFatal, resp.StatusCode)
	default:
		return fmt.Errorf("HTTP %d", resp.StatusCode)
	}
	out, err := os.OpenFile(part, flags, 0o644)
	if err != nil {
		return err
	}
	defer out.Close()
	buf := make([]byte, 1<<20)
	for {
		n, rerr := resp.Body.Read(buf)
		if n > 0 {
			if _, werr := out.Write(buf[:n]); werr != nil {
				return fmt.Errorf("%w: запись: %v", errFatal, werr)
			}
			*off += int64(n)
			p.add(int64(n))
		}
		if rerr == io.EOF {
			return out.Sync()
		}
		if rerr != nil {
			return rerr
		}
	}
}

func auth(req *http.Request, token string) error {
	req.Header.Set("User-Agent", "dgx-spark-manager")
	if token == "" {
		return nil
	}
	if !secureFor(req.URL) {
		return fmt.Errorf("%w: с токеном — только https (%s)", errFatal, req.URL.Host)
	}
	req.Header.Set("Authorization", "Bearer "+token)
	return nil
}

// secureFor — можно ли отправить токен по этому адресу: https или localhost (не покидает узел).
func secureFor(u *url.URL) bool {
	h := u.Hostname()
	return u.Scheme == "https" || h == "localhost" || h == "127.0.0.1" || h == "::1"
}

// keepAuth — токен остаётся только при редиректе на тот же хост по https. Сам Go передаёт Authorization и на
// поддомены, и на тот же хост по http.
func keepAuth(req *http.Request, via []*http.Request) error {
	if len(via) >= 10 {
		return errors.New("слишком много редиректов")
	}
	if req.URL.Host != via[0].URL.Host || !secureFor(req.URL) {
		req.Header.Del("Authorization")
	}
	return nil
}

func escapePath(p string) string {
	parts := strings.Split(p, "/")
	for i := range parts {
		parts[i] = url.PathEscape(parts[i])
	}
	return strings.Join(parts, "/")
}

func existing(p string, size int64) int64 {
	if st, err := os.Stat(p); err == nil && (size == 0 || st.Size() == size) {
		return st.Size()
	}
	if st, err := os.Stat(p + ".part"); err == nil {
		return st.Size()
	}
	return 0
}

func fileSHA256(ctx context.Context, p string) (string, error) {
	fh, err := os.Open(p)
	if err != nil {
		return "", err
	}
	defer fh.Close()
	h := sha256.New()
	buf := make([]byte, 4<<20)
	for {
		if ctx.Err() != nil {
			return "", ctx.Err()
		}
		n, err := fh.Read(buf)
		h.Write(buf[:n])
		if err == io.EOF {
			return hex.EncodeToString(h.Sum(nil)), nil
		}
		if err != nil {
			return "", err
		}
	}
}

func freeBytes(dir string) (int64, bool) {
	var st syscall.Statfs_t
	if syscall.Statfs(dir, &st) != nil {
		return 0, false
	}
	return int64(st.Bavail) * int64(st.Bsize), true
}

func gib(n int64) string { return fmt.Sprintf("%.1f GiB", float64(n)/(1<<30)) }

type meter struct {
	mu          sync.Mutex
	total, done int64
	last        time.Time
	lastDone    int64
	every       time.Duration
	report      func(uint32, string)
}

func (m *meter) add(n int64) {
	m.mu.Lock()
	m.done += n
	m.mu.Unlock()
	m.tick(false)
}

func (m *meter) tick(force bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	now := time.Now()
	if !force && now.Sub(m.last) < m.every {
		return
	}
	speed := ""
	if !m.last.IsZero() && now.After(m.last) {
		speed = fmt.Sprintf(", %.0f MiB/s", float64(m.done-m.lastDone)/(1<<20)/now.Sub(m.last).Seconds())
	}
	m.last, m.lastDone = now, m.done
	pct := uint32(0)
	if m.total > 0 {
		pct = uint32(min(100, m.done*100/m.total))
	}
	if m.report != nil {
		m.report(pct, fmt.Sprintf("скачивание весов %s / %s%s", gib(m.done), gib(m.total), speed))
	}
}
