// Package state хранит идентичность узла: ключ, leaf, pinned CA и адрес CP (protocol-mtls-grpc.md §1).
package state

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"os"
	"path/filepath"
)

const (
	credFile = "node.pem" // leaf + ключ в одном файле: замена одним rename, без рассинхрона пары
	caFile   = "ca.crt"
	confFile = "agent.json"
)

// Config — несекретная часть состояния.
type Config struct {
	NodeID   string `json:"node_id"`
	CPGRPC   string `json:"cp_grpc"` // host:18443
	CPAPI    string `json:"cp_api"`  // https://host:8443
	Hostname string `json:"hostname"`
}

type Store struct{ Dir string }

func (s Store) path(n string) string { return filepath.Join(s.Dir, n) }

// writeAtomic: tmp + rename, чтобы обрыв питания не оставил полу-записанный ключ.
func (s Store) writeAtomic(name string, data []byte, mode os.FileMode) error {
	if err := os.MkdirAll(s.Dir, 0o700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(s.Dir, "."+name+".*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if err := tmp.Chmod(mode); err != nil {
		tmp.Close()
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), s.path(name))
}

func (s Store) Exists() bool {
	_, err := os.Stat(s.path(confFile))
	return err == nil
}

// NewKey генерирует ECDSA P-256 (ADR-001 §8); ключ не покидает узел.
func NewKey() (*ecdsa.PrivateKey, []byte, error) {
	k, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, nil, err
	}
	der, err := x509.MarshalPKIXPublicKey(&k.PublicKey)
	if err != nil {
		return nil, nil, err
	}
	return k, pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der}), nil
}

// SaveCredential проверяет, что leaf соответствует ключу, и атомарно пишет пару (0600).
func (s Store) SaveCredential(k *ecdsa.PrivateKey, certPEM []byte) (tls.Certificate, error) {
	der, err := x509.MarshalPKCS8PrivateKey(k)
	if err != nil {
		return tls.Certificate{}, err
	}
	keyPEM := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: der})
	c, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		return c, fmt.Errorf("leaf не соответствует ключу: %w", err)
	}
	return c, s.writeAtomic(credFile, append(append([]byte{}, certPEM...), keyPEM...), 0o600)
}

func (s Store) SaveCA(caPEM []byte) error {
	if p := x509.NewCertPool(); !p.AppendCertsFromPEM(caPEM) {
		return errors.New("ca_pem не разобран")
	}
	return s.writeAtomic(caFile, caPEM, 0o644)
}

func (s Store) SaveConfig(c Config) error {
	b, err := json.MarshalIndent(c, "", "  ")
	if err != nil {
		return err
	}
	return s.writeAtomic(confFile, append(b, '\n'), 0o644)
}

func (s Store) LoadConfig() (Config, error) {
	var c Config
	b, err := os.ReadFile(s.path(confFile))
	if err != nil {
		return c, err
	}
	return c, json.Unmarshal(b, &c)
}

func (s Store) LoadCredential() (tls.Certificate, error) {
	return tls.LoadX509KeyPair(s.path(credFile), s.path(credFile))
}

func (s Store) LoadCA() (*x509.CertPool, error) {
	b, err := os.ReadFile(s.path(caFile))
	if err != nil {
		return nil, err
	}
	p := x509.NewCertPool()
	if !p.AppendCertsFromPEM(b) {
		return nil, errors.New("ca.crt не разобран")
	}
	return p, nil
}
