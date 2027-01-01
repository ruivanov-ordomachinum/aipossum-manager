package weights

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

func sum(b []byte) string { h := sha256.Sum256(b); return hex.EncodeToString(h[:]) }

type fakeHF struct {
	files    map[string][]byte
	token    string
	gets     atomic.Int32
	breakAt  int // первый ответ на файл обрывается после стольких байт (0 — нет)
	broken   map[string]bool
	sawToken []string
}

func (h *fakeHF) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	h.sawToken = append(h.sawToken, r.Header.Get("Authorization"))
	if h.token != "" && r.Header.Get("Authorization") != "Bearer "+h.token {
		w.WriteHeader(401)
		return
	}
	if strings.HasPrefix(r.URL.Path, "/api/models/") {
		var sib []map[string]any
		for n, b := range h.files {
			sib = append(sib, map[string]any{"rfilename": n, "size": len(b),
				"lfs": map[string]any{"size": len(b), "sha256": sum(b)}})
		}
		sib = append(sib, map[string]any{"rfilename": "original/x.pth", "size": 3})
		_ = json.NewEncoder(w).Encode(map[string]any{"sha": "abc", "siblings": sib})
		return
	}
	i := strings.Index(r.URL.Path, "/resolve/")
	name := r.URL.Path[i+len("/resolve/"):]
	name = name[strings.Index(name, "/")+1:]
	b, ok := h.files[name]
	if !ok {
		w.WriteHeader(404)
		return
	}
	h.gets.Add(1)
	var off int
	if rg := r.Header.Get("Range"); rg != "" {
		off, _ = strconv.Atoi(strings.TrimSuffix(strings.TrimPrefix(rg, "bytes="), "-"))
		w.Header().Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", off, len(b)-1, len(b)))
		w.WriteHeader(206)
	}
	if h.breakAt > 0 && !h.broken[name] {
		h.broken[name] = true
		w.Header().Set("Content-Length", strconv.Itoa(len(b)-off))
		w.WriteHeader(200)
		_, _ = w.Write(b[off : off+h.breakAt])
		if hj, ok := w.(http.Hijacker); ok {
			c, _, _ := hj.Hijack()
			c.Close()
		}
		return
	}
	_, _ = w.Write(b[off:])
}

func fetcher(srv *httptest.Server) *Fetcher {
	return &Fetcher{Client: srv.Client(), HFEndpoint: srv.URL, Every: time.Millisecond}
}

func TestSnapshotDownloadResumeAndMarker(t *testing.T) {
	h := &fakeHF{files: map[string][]byte{
		"config.json":        []byte(`{"a":1}`),
		"model.safetensors":  []byte(strings.Repeat("w", 300_000)),
		"sub/tokenizer.json": []byte("tok"),
		"pytorch_model.bin":  []byte("dup"),
	}, token: "hf_secret", breakAt: 1000, broken: map[string]bool{}}
	srv := httptest.NewServer(h)
	defer srv.Close()
	dir := filepath.Join(t.TempDir(), "org--m@main")
	w := &pb.WeightsSpec{SourceKind: "hf", HfRepo: "org/m", HfRevision: "main", HfMode: "snapshot",
		HfToken: "hf_secret", LocalPath: dir}
	var msgs []string
	err := fetcher(srv).Ensure(context.Background(), w, func(_ uint32, m string) { msgs = append(msgs, m) })
	if err != nil {
		t.Fatal(err)
	}
	for n, b := range h.files {
		got, err := os.ReadFile(filepath.Join(dir, n))
		if n == "pytorch_model.bin" {
			if err == nil {
				t.Fatal("дубль .bin при наличии safetensors скачан")
			}
			continue
		}
		if err != nil || string(got) != string(b) {
			t.Fatalf("%s: %v", n, err)
		}
	}
	if _, err := os.Stat(filepath.Join(dir, "original")); err == nil {
		t.Fatal("original/ скачан")
	}
	if _, err := os.Stat(filepath.Join(dir, ".dgx-complete")); err != nil {
		t.Fatal("нет маркера")
	}
	if len(msgs) == 0 || !strings.Contains(msgs[len(msgs)-1], "скачивание весов") {
		t.Fatalf("прогресс: %v", msgs)
	}
	for _, m := range msgs {
		if strings.Contains(m, "hf_secret") {
			t.Fatal("токен в прогрессе")
		}
	}
	n := h.gets.Load()
	if err := fetcher(srv).Ensure(context.Background(), w, nil); err != nil || h.gets.Load() != n {
		t.Fatalf("повтор при маркере: err=%v gets %d→%d", err, n, h.gets.Load())
	}
}

func TestBadTokenAndChecksum(t *testing.T) {
	h := &fakeHF{files: map[string][]byte{"m.gguf": []byte("gguf-bytes")}, token: "right", broken: map[string]bool{}}
	srv := httptest.NewServer(h)
	defer srv.Close()
	dir := t.TempDir()
	w := &pb.WeightsSpec{SourceKind: "hf", HfRepo: "org/m", HfRevision: "main", HfMode: "file", HfFile: "m.gguf",
		HfToken: "wrong", LocalPath: filepath.Join(dir, "m.gguf")}
	err := fetcher(srv).Ensure(context.Background(), w, nil)
	if err == nil || !strings.Contains(err.Error(), "нет доступа") || strings.Contains(err.Error(), "wrong") {
		t.Fatalf("err=%v", err)
	}
	// url с неверным sha256 — файл удалён, маркера нет
	u := &pb.WeightsSpec{SourceKind: "url", Url: srv.URL + "/x/resolve/main/m.gguf", Sha256: strings.Repeat("0", 64),
		LocalPath: filepath.Join(dir, "u", "m.gguf")}
	h.token = ""
	err = fetcher(srv).Ensure(context.Background(), u, nil)
	if err == nil || !strings.Contains(err.Error(), "sha256") {
		t.Fatalf("err=%v", err)
	}
	if _, e := os.Stat(u.LocalPath + ".part"); e == nil {
		t.Fatal(".part с неверным хэшем не удалён")
	}
	u.Sha256 = sum([]byte("gguf-bytes"))
	if err := fetcher(srv).Ensure(context.Background(), u, nil); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(u.LocalPath); string(b) != "gguf-bytes" {
		t.Fatal("содержимое")
	}
	if _, e := os.Stat(u.LocalPath + ".dgx-ok"); e != nil {
		t.Fatal("нет маркера файла")
	}
	for _, a := range h.sawToken {
		if strings.Contains(a, "wrong") && !strings.Contains(a, "Bearer") {
			t.Fatal("странный заголовок")
		}
	}
}

func TestSelectShards(t *testing.T) {
	sib := []sibling{{RFilename: "q/a-00001-of-00002.gguf"}, {RFilename: "q/a-00002-of-00002.gguf"},
		{RFilename: "q/b-00001-of-00002.gguf"}, {RFilename: "c.gguf"}}
	got := Select(sib, "file", "q/a-00001-of-00002.gguf")
	if len(got) != 2 || got[1].Name != "q/a-00002-of-00002.gguf" {
		t.Fatalf("%v", got)
	}
	if got := Select(sib, "file", "c.gguf"); len(got) != 1 {
		t.Fatalf("%v", got)
	}
}

func TestRejectsTraversal(t *testing.T) {
	p := &meter{every: time.Hour}
	err := (&Fetcher{}).download(context.Background(), t.TempDir(), File{Name: "../etc/x"}, "", true, p)
	if err == nil || !strings.Contains(err.Error(), "недопустимое") {
		t.Fatalf("err=%v", err)
	}
}

// Токен уходит только по https (или на localhost) и не следует за редиректом на другой хост.
func TestTokenStaysWithItsHost(t *testing.T) {
	var cdnAuth, hostAuth string
	cdn := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		cdnAuth = "[" + r.Header.Get("Authorization") + "]"
		_, _ = w.Write([]byte("weights"))
	}))
	defer cdn.Close()
	host := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hostAuth = r.Header.Get("Authorization")
		http.Redirect(w, r, cdn.URL+"/file", http.StatusFound)
	}))
	defer host.Close()
	f, p := New(), filepath.Join(t.TempDir(), "m.safetensors")
	if err := f.Ensure(context.Background(), &pb.WeightsSpec{SourceKind: "url", LocalPath: p, Url: host.URL + "/m",
		HfToken: "SECRET"}, func(uint32, string) {}); err != nil {
		t.Fatal(err)
	}
	if hostAuth != "Bearer SECRET" || cdnAuth != "[]" {
		t.Fatalf("host %q, cdn %q", hostAuth, cdnAuth)
	}
	err := f.Ensure(context.Background(), &pb.WeightsSpec{SourceKind: "url", LocalPath: p + "2",
		Url: "http://files.example.invalid/m", HfToken: "SECRET"}, func(uint32, string) {})
	if err == nil || !strings.Contains(err.Error(), "https") || strings.Contains(err.Error(), "SECRET") {
		t.Fatalf("http с токеном: %v", err)
	}
	for _, c := range []struct {
		to   string
		keep bool
	}{{"https://a.example/x", true}, {"http://a.example/x", false}, {"https://cdn.a.example/x", false}} {
		from, _ := http.NewRequest(http.MethodGet, "https://a.example/", nil)
		to, _ := http.NewRequest(http.MethodGet, c.to, nil)
		to.Header.Set("Authorization", "Bearer SECRET")
		_ = keepAuth(to, []*http.Request{from})
		if got := to.Header.Get("Authorization") != ""; got != c.keep {
			t.Errorf("%s: токен остался=%v", c.to, got)
		}
	}
}

// Сервер отвечает 416, когда .part не короче файла: «целиком» это только при совпадении размера.
func TestRangeNotSatisfiable(t *testing.T) {
	body := "gguf-bytes"
	for _, c := range []struct {
		name, part, total string
		size              int64
		ok                bool
	}{
		{"полный", body, "bytes */10", 0, true},
		{"полный, размер знает только CP", body, "", 10, true},
		{"чужой хвост", "old-and-longer-bytes", "bytes */10", 0, false},
		{"размер неизвестен никому", "garbage-of-any-length", "", 0, false},
	} {
		t.Run(c.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("Range") == "" {
					_, _ = w.Write([]byte(body))
					return
				}
				if c.total != "" {
					w.Header().Set("Content-Range", c.total)
				}
				w.WriteHeader(http.StatusRequestedRangeNotSatisfiable)
			}))
			defer srv.Close()
			p := filepath.Join(t.TempDir(), "m.gguf")
			if err := os.WriteFile(p+".part", []byte(c.part), 0o600); err != nil {
				t.Fatal(err)
			}
			w := &pb.WeightsSpec{SourceKind: "url", Url: srv.URL + "/m.gguf", LocalPath: p, SizeBytes: c.size}
			if err := fetcher(srv).Ensure(context.Background(), w, nil); err != nil {
				t.Fatal(err)
			}
			if b, _ := os.ReadFile(p); string(b) != body {
				t.Fatalf("содержимое: %q", b)
			}
		})
	}
}

// Ошибка сети уходит в журнал операций: адрес в ней — без параметров, в том числе после редиректа на CDN.
func TestNetworkErrorHidesQuery(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/redirect" {
			http.Redirect(w, r, "/cdn/file?X-Sig=s3cret-cdn", http.StatusFound)
			return
		}
		c, _, _ := w.(http.Hijacker).Hijack()
		c.Close()
	}))
	defer srv.Close()
	for _, u := range []string{"/m.gguf?sig=s3cret-url", "/redirect?sig=s3cret-url"} {
		var off int64
		err := fetcher(srv).get(context.Background(), srv.URL+u, filepath.Join(t.TempDir(), "p"), &off, "", false, &meter{})
		if err == nil || strings.Contains(err.Error(), "s3cret") || !strings.Contains(err.Error(), "127.0.0.1") {
			t.Fatalf("%s: %v", u, err)
		}
	}
}
