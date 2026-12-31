package runtime

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"strings"
	"sync"
	"time"
)

// pullImage — docker pull с прогрессом: через Docker Engine API (/images/create отдаёт поток JSON с байтами по
// слоям) — процент, ГиБ, скорость и слои; если API недоступен или отказал (сокета нет, приватный реестр без
// учётных данных у API), — docker pull CLI с подсчётом готовых слоёв.
func (d *Docker) pullImage(ctx context.Context, image string, progress func(uint32, string)) error {
	if sock := dockerSocket(); sock != "" {
		err := pullAPI(ctx, sock, image, progress, 3*time.Second)
		if err == nil || ctx.Err() != nil {
			return err
		}
		slog.Warn("docker pull через API не удался — повтор через docker CLI", "image", image, "err", err)
	}
	return pullCLI(ctx, image, progress)
}

func dockerSocket() string {
	if h := os.Getenv("DOCKER_HOST"); h != "" {
		if p, ok := strings.CutPrefix(h, "unix://"); ok {
			return p
		}
		return "" // tcp/ssh — только CLI
	}
	if _, err := os.Stat("/var/run/docker.sock"); err == nil {
		return "/var/run/docker.sock"
	}
	return ""
}

// splitRef: "repo:tag" / "repo@sha256:…" / "host:5000/repo" → (repo, tag|digest).
func splitRef(ref string) (string, string) {
	if i := strings.Index(ref, "@"); i >= 0 {
		return ref[:i], ref[i+1:]
	}
	slash := strings.LastIndex(ref, "/")
	if i := strings.LastIndex(ref, ":"); i > slash {
		return ref[:i], ref[i+1:]
	}
	return ref, "latest"
}

// pullState — сводка потока событий pull по слоям.
type pullState struct {
	mu     sync.Mutex
	layers map[string]*layerState
	order  []string
}

type layerState struct {
	total, current int64
	done           bool
}

func (s *pullState) event(id, status string, cur, total int64) {
	if id == "" || strings.HasPrefix(status, "Pulling from") || strings.HasPrefix(status, "Digest") ||
		strings.HasPrefix(status, "Status") {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	l := s.layers[id]
	if l == nil {
		l = &layerState{}
		s.layers[id] = l
		s.order = append(s.order, id)
	}
	switch {
	case status == "Downloading":
		if total > 0 {
			l.total = total
		}
		l.current = cur
	case status == "Download complete" || status == "Verifying Checksum":
		if l.total > 0 {
			l.current = l.total
		}
	case status == "Pull complete" || status == "Already exists":
		l.done = true
		if l.total > 0 {
			l.current = l.total
		}
	}
}

// snapshot → (готово слоёв, всего, скачано байт, известный объём, доля 0..1).
func (s *pullState) snapshot() (done, n int, got, known int64, frac float64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	n = len(s.order)
	for _, id := range s.order {
		l := s.layers[id]
		got += l.current
		known += l.total
		switch {
		case l.done:
			done++
			frac++
		case l.total > 0:
			frac += 0.9 * float64(l.current) / float64(l.total) // распаковка — последние 10 % слоя
		}
	}
	if n > 0 {
		frac /= float64(n)
	}
	return
}

const gibF = float64(1 << 30)

func pullAPI(ctx context.Context, sock, image string, progress func(uint32, string), every time.Duration) error {
	tr := &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "unix", sock)
	}}
	defer tr.CloseIdleConnections()
	repo, tag := splitRef(image)
	q := url.Values{"fromImage": {repo}, "tag": {tag}}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, "http://docker/images/create?"+q.Encode(), nil)
	if err != nil {
		return err
	}
	resp, err := (&http.Client{Transport: tr}).Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		b, _ := io.ReadAll(io.LimitReader(resp.Body, 2048))
		return fmt.Errorf("docker API %d: %s", resp.StatusCode, strings.TrimSpace(string(b)))
	}
	st := &pullState{layers: map[string]*layerState{}}
	stop := make(chan struct{})
	defer close(stop)
	go reportPull(st, image, progress, every, stop)
	dec := json.NewDecoder(resp.Body)
	for {
		var ev struct {
			ID             string `json:"id"`
			Status         string `json:"status"`
			Error          string `json:"error"`
			ProgressDetail struct {
				Current int64 `json:"current"`
				Total   int64 `json:"total"`
			} `json:"progressDetail"`
		}
		if err := dec.Decode(&ev); err != nil {
			if errors.Is(err, io.EOF) {
				return nil
			}
			return fmt.Errorf("поток docker pull: %w", err)
		}
		if ev.Error != "" {
			return errors.New(ev.Error)
		}
		st.event(ev.ID, ev.Status, ev.ProgressDetail.Current, ev.ProgressDetail.Total)
	}
}

func reportPull(st *pullState, image string, progress func(uint32, string), every time.Duration, stop <-chan struct{}) {
	t := time.NewTicker(every)
	defer t.Stop()
	var last int64
	lastT := time.Now()
	for {
		select {
		case <-stop:
			return
		case now := <-t.C:
			done, n, got, known, frac := st.snapshot()
			if n == 0 {
				progress(5, "docker pull "+image+": манифест")
				continue
			}
			speed := float64(got-last) / now.Sub(lastT).Seconds()
			last, lastT = got, now
			msg := fmt.Sprintf("docker pull: слоёв %d/%d · %.1f / %.1f ГиБ", done, n, float64(got)/gibF, float64(known)/gibF)
			if speed > 0 {
				msg += fmt.Sprintf(" · %.0f МБ/с", speed/1e6)
			}
			progress(5+uint32(70*frac), msg)
		}
	}
}

// pullCLI — запасной путь: docker pull без TTY пишет строки «<слой>: Pull complete»; считаем готовые слои.
func pullCLI(ctx context.Context, image string, progress func(uint32, string)) error {
	progress(5, "docker pull "+image)
	cmd := exec.CommandContext(ctx, "docker", "pull", image)
	out, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	var stderr strings.Builder
	cmd.Stderr = &stderr
	if err := cmd.Start(); err != nil {
		return err
	}
	st := &pullState{layers: map[string]*layerState{}}
	sc := bufio.NewScanner(out)
	var tail []string
	lastT := time.Time{}
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		tail = append(tail, line)
		if len(tail) > 3 {
			tail = tail[1:]
		}
		if id, status, ok := strings.Cut(line, ": "); ok && !strings.Contains(id, " ") {
			st.event(id, status, 0, 0)
		}
		if time.Since(lastT) > 2*time.Second {
			lastT = time.Now()
			done, n, _, _, frac := st.snapshot()
			if n > 0 {
				progress(5+uint32(70*frac), fmt.Sprintf("docker pull: слоёв %d/%d", done, n))
			}
		}
	}
	if err := cmd.Wait(); err != nil {
		return fmt.Errorf("docker pull %s: %w: %s", image, err, strings.TrimSpace(stderr.String()+" "+strings.Join(tail, " ")))
	}
	return nil
}
