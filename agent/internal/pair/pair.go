// Package pair — dgx-agent join: обмен одноразового pairing_code на leaf (ADR-000 B3, POST /api/v1/pair).
package pair

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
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
	CPURL             string // https://cp:8443
	GRPCAddr          string // по умолчанию host(CPURL):18443
	Code              string
	CACertFile        string // сертификат nginx CP для первого контакта
	InsecureBootstrap bool   // только для стенда: не проверять TLS при первом контакте
	Store             state.Store
}

type pairResponse struct {
	NodeID    string `json:"node_id"`
	CertPEM   string `json:"cert_pem"`
	CAPEM     string `json:"ca_pem"`
	ExpiresMS int64  `json:"expires_ms"`
}

type apiError struct {
	Error struct {
		Code    string `json:"code"`
		Message string `json:"message"`
	} `json:"error"`
}

func httpClient(o Options) (*http.Client, error) {
	tc := &tls.Config{MinVersion: tls.VersionTLS12}
	switch {
	case o.CACertFile != "":
		b, err := os.ReadFile(o.CACertFile)
		if err != nil {
			return nil, err
		}
		p := x509.NewCertPool()
		if !p.AppendCertsFromPEM(b) {
			return nil, errors.New("--cacert не разобран")
		}
		tc.RootCAs = p
	case o.InsecureBootstrap:
		tc.InsecureSkipVerify = true //nolint:gosec // явный флаг стенда; дальше канал пиннингует CA из ответа
	}
	return &http.Client{Timeout: 30 * time.Second, Transport: &http.Transport{TLSClientConfig: tc}}, nil
}

func Join(ctx context.Context, o Options) (state.Config, error) {
	var cfg state.Config
	u, err := url.Parse(strings.TrimRight(o.CPURL, "/"))
	if err != nil || u.Host == "" {
		return cfg, fmt.Errorf("--cp: ожидается https://host:8443")
	}
	if u.Scheme != "https" && !o.InsecureBootstrap {
		return cfg, errors.New("--cp должен быть https (или --insecure-bootstrap на стенде)")
	}
	if o.GRPCAddr == "" {
		o.GRPCAddr = net.JoinHostPort(u.Hostname(), "18443")
	}
	key, pubPEM, err := state.NewKey()
	if err != nil {
		return cfg, err
	}
	host, _ := os.Hostname()
	body, _ := json.Marshal(map[string]string{"pairing_code": strings.TrimSpace(o.Code), "public_key_pem": string(pubPEM),
		"hostname": host})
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
		return cfg, fmt.Errorf("pair: HTTP %d %s: %s", resp.StatusCode, e.Error.Code, e.Error.Message)
	}
	var pr pairResponse
	if err := json.Unmarshal(raw, &pr); err != nil {
		return cfg, fmt.Errorf("pair: ответ не разобран: %w", err)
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
