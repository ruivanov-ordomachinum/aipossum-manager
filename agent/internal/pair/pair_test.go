package pair

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/dgx-kit/agent/internal/state"
)

const code = "ABCDEFGHJKLMNPQRSTUVWXYZ"

// Тот же пример проверяет cp/tests/test_nodes.py (test_proof_vector): CP и агент считают подпись одинаково.
func TestProofVector(t *testing.T) {
	if got := proof(code, "agent", "PUB", "host"); got != "999e073944ad10e8a51f82a7eca4fbd175c18cc8db82535cdf264edcc923b617" {
		t.Errorf("agent: %s", got)
	}
	if got := proof(code, "cp", "PUB", "node-1", "CERT", "CA"); got != "081cefa8778bdfa267885cfa3a3795df93d1c3a629faf1553ed097a213aa1224" {
		t.Errorf("cp: %s", got)
	}
}

func join(t *testing.T, o Options, reply func(req map[string]string, resp map[string]any)) (string, state.Store, error) {
	t.Helper()
	var sent string
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		sent = string(b)
		var q map[string]string
		_ = json.Unmarshal(b, &q)
		resp := map[string]any{"node_id": "node-1", "cert_pem": "CERT", "ca_pem": "CA",
			"proof": proof(code, "cp", q["public_key_pem"], "node-1", "CERT", "CA")}
		if q["proof"] != proof(code, "agent", q["public_key_pem"], q["hostname"]) {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		if reply != nil {
			reply(q, resp)
		}
		w.WriteHeader(http.StatusCreated)
		_ = json.NewEncoder(w).Encode(resp)
	}))
	defer s.Close()
	o.CPURL, o.Store = s.URL, state.Store{Dir: t.TempDir()}
	_, err := Join(context.Background(), o)
	return sent, o.Store, err
}

func TestCodeIsNotSent(t *testing.T) {
	sent, _, err := join(t, Options{Code: " " + strings.ToLower(code) + "\n"}, nil)
	if sent == "" || strings.Contains(strings.ToUpper(sent), code) || strings.Contains(sent, "pairing_code") {
		t.Fatalf("код ушёл по сети: %s", sent)
	}
	// «CERT» — не сертификат, сохранить его нельзя; важно, что ответ CP признан настоящим
	if err != nil && strings.Contains(err.Error(), "did not prove") {
		t.Fatal(err)
	}
}

func TestStrangerInTheMiddleIsRefused(t *testing.T) {
	for name, change := range map[string]func(map[string]string, map[string]any){
		"чужой корень":     func(_ map[string]string, r map[string]any) { r["ca_pem"] = "EVIL" },
		"чужой сертификат": func(_ map[string]string, r map[string]any) { r["cert_pem"] = "EVIL" },
		"нет подписи":      func(_ map[string]string, r map[string]any) { delete(r, "proof") },
		"наша же подпись":  func(q map[string]string, r map[string]any) { r["proof"] = q["proof"] },
	} {
		_, st, err := join(t, Options{Code: code}, change)
		if err == nil || !strings.Contains(err.Error(), "did not prove") || st.Exists() {
			t.Errorf("%s: %v", name, err)
		}
		if _, e := st.LoadCA(); e == nil {
			t.Errorf("%s: корень сохранён", name)
		}
	}
}

func TestOldManagerIsNamed(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusBadRequest)
		_, _ = w.Write([]byte(`{"error":{"code":"bad_request","message":"pairing_code: Field required"}}`))
	}))
	defer s.Close()
	_, err := Join(context.Background(), Options{CPURL: s.URL, Code: code, Store: state.Store{Dir: t.TempDir()}})
	if err == nil || !strings.Contains(err.Error(), "update the manager") {
		t.Fatal(err)
	}
}
