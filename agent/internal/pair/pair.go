// Package pair — dgx-agent join: обмен одноразового pairing_code на leaf (ADR-000 B3, POST /api/v1/pair).
//
// Сопряжение идёт по HTTP прямого линка, поэтому доверие даёт не TLS, а сам код (120 бит, одноразовый): узел и CP
// подписывают им свои данные (proof), а код по сети не передаётся. Без кода нельзя ни подставить свой ключ вместо ключа
// узла, ни подсунуть узлу чужой корень кластера.
package pair

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/dgx-kit/agent/internal/state"
)

type Options struct {
	CPURL      string // https://cp:8443
	GRPCAddr   string // по умолчанию host(CPURL):18443
	Code       string
	CACertFile string // сертификат nginx CP для первого контакта
	Store      state.Store
}

type pairResponse struct {
	NodeID    string `json:"node_id"`
	CertPEM   string `json:"cert_pem"`
	CAPEM     string `json:"ca_pem"`
	ExpiresMS int64  `json:"expires_ms"`
	Proof     string `json:"proof"`
}

type apiError struct {
	Error struct {
		Code    string `json:"code"`
		Message string `json:"message"`
	} `json:"error"`
}

// proof — то же, что _proof в cp/dgx_cp/routes/nodes.py.
func proof(code, who string, fields ...string) string {
	key := sha256.Sum256([]byte(code))
	m := hmac.New(sha256.New, key[:])
	m.Write([]byte(strings.Join(append([]string{"dgx-pair-v1", who}, fields...), "\x00")))
	return hex.EncodeToString(m.Sum(nil))
}

func httpClient(o Options) (*http.Client, error) {
	tc := &tls.Config{MinVersion: tls.VersionTLS12}
	if o.CACertFile != "" {
		b, err := os.ReadFile(o.CACertFile)
		if err != nil {
			return nil, err
		}
		p := x509.NewCertPool()
		if !p.AppendCertsFromPEM(b) {
			return nil, errors.New("--cacert cannot be parsed")
		}
		tc.RootCAs = p
	} else {
		tc.InsecureSkipVerify = true //nolint:gosec // ответ CP проверяется по proof; корень дашборда узлу неизвестен
	}
	return &http.Client{Timeout: 30 * time.Second, Transport: &http.Transport{TLSClientConfig: tc}}, nil
}

func Join(ctx context.Context, o Options) (state.Config, error) {
	var cfg state.Config
	u, err := url.Parse(strings.TrimRight(o.CPURL, "/"))
	if err != nil || u.Host == "" {
		return cfg, fmt.Errorf("--cp: expected http://host:8080 or https://host:8443")
	}
	if o.GRPCAddr == "" {
		o.GRPCAddr = net.JoinHostPort(u.Hostname(), "18443")
	}
	key, pubPEM, err := state.NewKey()
	if err != nil {
		return cfg, err
	}
	host, _ := os.Hostname()
	code := strings.ToUpper(strings.TrimSpace(o.Code))
	body, _ := json.Marshal(map[string]string{"public_key_pem": string(pubPEM), "hostname": host,
		"proof": proof(code, "agent", string(pubPEM), host)})
	c, err := httpClient(o)
	if err != nil {
		return cfg, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, u.String()+"/api/v1/pair", bytes.NewReader(body))
	if err != nil {
		return cfg, err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.Do(req)
	if err != nil {
		return cfg, err
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode != http.StatusCreated {
		var e apiError
		_ = json.Unmarshal(raw, &e)
		if strings.Contains(e.Error.Message, "pairing_code") && resp.StatusCode == http.StatusBadRequest {
			return cfg, errors.New("the manager on the first node is older than this agent: update the manager first (0.4.3 or newer)")
		}
		return cfg, fmt.Errorf("pair: HTTP %d %s: %s", resp.StatusCode, e.Error.Code, e.Error.Message)
	}
	var pr pairResponse
	if err := json.Unmarshal(raw, &pr); err != nil {
		return cfg, fmt.Errorf("pair: cannot parse the answer: %w", err)
	}
	if !hmac.Equal([]byte(pr.Proof), []byte(proof(code, "cp", string(pubPEM), pr.NodeID, pr.CertPEM, pr.CAPEM))) {
		return cfg, errors.New("the answer did not prove that it knows the code: this is not your manager, or the answer was changed on the way. " +
			"Nothing was saved; check the address and the direct link cable, then get a new code")
	}
	if err := o.Store.SaveCA([]byte(pr.CAPEM)); err != nil {
		return cfg, err
	}
	if _, err := o.Store.SaveCredential(key, []byte(pr.CertPEM)); err != nil {
		return cfg, err
	}
	cfg = state.Config{NodeID: pr.NodeID, CPGRPC: o.GRPCAddr, CPAPI: u.String(), Hostname: host}
	return cfg, o.Store.SaveConfig(cfg)
}
