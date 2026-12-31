package runtime

import (
	"context"
	"fmt"
	"net"
	"net/http"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestSplitRef(t *testing.T) {
	for in, want := range map[string][2]string{
		"vllm/vllm-openai:v0.31.0":            {"vllm/vllm-openai", "v0.31.0"},
		"ghcr.io/berriai/litellm@sha256:abcd": {"ghcr.io/berriai/litellm", "sha256:abcd"},
		"registry:5000/x/y":                   {"registry:5000/x/y", "latest"},
		"registry:5000/x/y:1":                 {"registry:5000/x/y", "1"},
		"postgres":                            {"postgres", "latest"},
	} {
		r, tag := splitRef(in)
		if r != want[0] || tag != want[1] {
			t.Errorf("splitRef(%q) = %q, %q", in, r, tag)
		}
	}
}

// Поддельный Docker Engine API на unix-сокете: поток событий pull по двум слоям.
func TestPullAPIProgress(t *testing.T) {
	sock := filepath.Join(t.TempDir(), "d.sock")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	var query string
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		query = r.URL.RawQuery
		f := w.(http.Flusher)
		for _, ev := range []string{
			`{"status":"Pulling from vllm/vllm-openai","id":"v1"}`,
			`{"status":"Pulling fs layer","id":"a"}`,
			`{"status":"Already exists","id":"b"}`,
			`{"status":"Downloading","progressDetail":{"current":536870912,"total":1073741824},"id":"a"}`,
		} {
			fmt.Fprintln(w, ev)
			f.Flush()
		}
		time.Sleep(150 * time.Millisecond)
		fmt.Fprintln(w, `{"status":"Download complete","id":"a"}`)
		fmt.Fprintln(w, `{"status":"Pull complete","id":"a"}`)
		fmt.Fprintln(w, `{"status":"Digest: sha256:x"}`)
	})}
	go srv.Serve(ln) //nolint:errcheck
	defer srv.Close()

	var mu sync.Mutex
	var msgs []string
	var pcts []uint32
	err = pullAPI(context.Background(), sock, "vllm/vllm-openai:v1", func(p uint32, m string) {
		mu.Lock()
		defer mu.Unlock()
		pcts, msgs = append(pcts, p), append(msgs, m)
	}, 50*time.Millisecond)
	if err != nil {
		t.Fatal(err)
	}
	if query != "fromImage=vllm%2Fvllm-openai&tag=v1" {
		t.Errorf("query %q", query)
	}
	mu.Lock()
	defer mu.Unlock()
	joined := strings.Join(msgs, "\n")
	if !strings.Contains(joined, "слоёв 1/2 · 0.5 / 1.0 ГиБ") {
		t.Errorf("нет прогресса по байтам: %s", joined)
	}
	if len(pcts) == 0 || pcts[0] < 5 || pcts[len(pcts)-1] > 75 {
		t.Errorf("проценты %v", pcts)
	}
}

func TestPullAPIError(t *testing.T) {
	sock := filepath.Join(t.TempDir(), "d.sock")
	ln, _ := net.Listen("unix", sock)
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintln(w, `{"error":"pull access denied for x","errorDetail":{"message":"denied"}}`)
	})}
	go srv.Serve(ln) //nolint:errcheck
	defer srv.Close()
	err := pullAPI(context.Background(), sock, "x", func(uint32, string) {}, time.Second)
	if err == nil || !strings.Contains(err.Error(), "pull access denied") {
		t.Fatalf("err = %v", err)
	}
}
