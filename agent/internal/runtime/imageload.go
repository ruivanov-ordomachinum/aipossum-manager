package runtime

import (
	"context"
	"crypto/tls"
	"fmt"
	"io"
	"net/http"
	"os/exec"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
)

// loadImageHTTP: GET url (поток docker save на CP) → stdin `docker load`. Прогресс — по принятым байтам.
func (d *Docker) loadImageHTTP(ctx context.Context, url string, progress func(uint32, string)) error {
	tr := http.DefaultTransport.(*http.Transport).Clone()
	if d.ImageCA != nil {
		tr.TLSClientConfig = &tls.Config{RootCAs: d.ImageCA, MinVersion: tls.VersionTLS12}
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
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
		return fmt.Errorf("CP ответил %d: %s", resp.StatusCode, strings.TrimSpace(string(b)))
	}
	var n atomic.Int64
	size, _ := strconv.ParseInt(resp.Header.Get("X-Image-Size"), 10, 64) // CP ≥ c0ad72c+: размер образа
	stop := make(chan struct{})
	defer close(stop)
	go func() {
		t := time.NewTicker(3 * time.Second)
		defer t.Stop()
		var last int64
		lastT := time.Now()
		for {
			select {
			case <-stop:
				return
			case now := <-t.C:
				got := n.Load()
				speed := float64(got-last) / now.Sub(lastT).Seconds() / 1e6
				last, lastT = got, now
				pct := uint32(10)
				msg := fmt.Sprintf("копирование образа с CP: %.1f ГиБ", float64(got)/(1<<30))
				if size > 0 {
					pct = 5 + uint32(min(70*float64(got)/float64(size), 70))
					msg += fmt.Sprintf(" / %.1f ГиБ", float64(size)/(1<<30))
				}
				progress(pct, fmt.Sprintf("%s · %.0f МБ/с", msg, speed))
			}
		}
	}()
	cmd := exec.CommandContext(ctx, "docker", "load")
	cmd.Stdin = &countReader{r: resp.Body, n: &n}
	out, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("docker load: %w: %s", err, strings.TrimSpace(lastLines(string(out), 3)))
	}
	progress(75, "образ загружен: "+strings.TrimSpace(lastLines(string(out), 1)))
	return nil
}

type countReader struct {
	r io.Reader
	n *atomic.Int64
}

func (c *countReader) Read(p []byte) (int, error) {
	k, err := c.r.Read(p)
	c.n.Add(int64(k))
	return k, err
}
