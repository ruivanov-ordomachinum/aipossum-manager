// Package runtime запускает модели в контейнерах движка через docker CLI (ADR-001 §2):
// контейнер на модель, метки dgx.managed/dgx.model_id/dgx.budget_bytes, health по HTTP, stop с возвратом памяти.
package runtime

import (
	"context"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dgx-kit/agent/internal/policy"
	"github.com/dgx-kit/agent/internal/weights"
	pb "github.com/dgx-kit/agent/proto/dgxv1"
	"golang.org/x/sys/unix"
)

const (
	LabelManaged = "dgx.managed"
	LabelModel   = "dgx.model_id"
	LabelBudget  = "dgx.budget_bytes"
	LabelScope   = "dgx.scope"
)

// BindHost — адрес, на котором слушает движок. На узле CP — 127.0.0.1 (шлюз рядом); на втором Spark — его адрес,
// который видит CP (DGX_AGENT_BIND, обычно IP прямого QSFP-линка): туда ходят шлюз, Prometheus, чат и бенчмарк.
var BindHost = "127.0.0.1"

// Exec — запуск команды; подменяется в тестах.
type Exec func(ctx context.Context, name string, args ...string) ([]byte, error)

func realExec(ctx context.Context, name string, args ...string) ([]byte, error) {
	out, err := exec.CommandContext(ctx, name, args...).CombinedOutput()
	if err != nil {
		msg := strings.TrimSpace(lastLines(string(out), 5))
		return out, fmt.Errorf("%s %s: %w: %s%s", name, args[0], err, msg, dockerHint(name, msg))
	}
	return out, nil
}

// dockerHint — подсказка для частой ошибки свежего узла: пользователь агента не в группе docker, или добавлен
// туда после старта user@UID (systemd --user держит группы с момента запуска; shell при этом docker видит).
func dockerHint(name, out string) string {
	if name != "docker" || !strings.Contains(out, "permission denied") || !strings.Contains(out, "docker.sock") {
		return ""
	}
	return " — у агента нет доступа к docker: sudo usermod -aG docker $USER, затем перезагрузка" +
		" (или sudo systemctl restart user@$(id -u))"
}

type Docker struct {
	Exec   Exec
	Health func(ctx context.Context, port int32) bool
	Poll   time.Duration
	// LogQuiet — окно «движок жив, раз пишет в журнал» для продления срока старта (0 — 10 мин).
	LogQuiet time.Duration
	// Fetch — скачать веса hf/url в кэш узла перед запуском (nil — только локальные веса).
	Fetch func(ctx context.Context, w *pb.WeightsSpec, progress func(uint32, string)) error
	// MemFree/Evict — проверка MemFree перед запуском и вытеснение кэша весов (nil — без проверки, в тестах)
	MemFree func() (free, cached int64, ok bool)
	Evict   func(dirs []string)
	// PathExists — проверка локальных весов до docker run (nil — без проверки, в тестах). Без неё docker -v
	// молча создал бы пустой каталог от root на месте весов.
	PathExists func(path string) bool
	// MkdirRW — создать недостающий rw-каталог монтирования от пользователя агента (nil — не трогать, в тестах):
	// иначе docker -v создаст его от root, и ComfyUI (--user агента) не сможет писать в input/output.
	MkdirRW func(path string) error
	// LoadImage — забрать образ окружения source=build у CP (docker save → docker load), если его нет на узле.
	// ImageBase — адрес API CP (cfg.CPAPI), к нему добавляется путь из EnvInstallSpec.image_url.
	LoadImage func(ctx context.Context, url string, progress func(uint32, string)) error
	// Pull — docker pull с прогрессом по слоям (nil — просто Exec docker pull, в тестах).
	Pull      func(ctx context.Context, image string, progress func(uint32, string)) error
	ImageBase string
	// Policy — правила этого узла поверх проверок CP (nil — без них, в тестах).
	Policy  *policy.Policy
	ImageCA *x509.CertPool // CA кластера для https-адреса CP (nil — системные)

	mu      sync.Mutex
	lastIDs []string
}

func New() *Docker {
	d := &Docker{Exec: realExec, Health: httpHealth, Poll: 2 * time.Second, Fetch: weights.New().Ensure,
		MemFree: MemFree, Evict: EvictCache, PathExists: pathExists, MkdirRW: mkdirRW}
	d.LoadImage = d.loadImageHTTP
	d.Pull = d.pullImage
	return d
}

func pathExists(p string) bool { _, err := os.Stat(p); return err == nil }

func mkdirRW(p string) error {
	if err := os.MkdirAll(p, 0o755); err != nil {
		return err
	}
	return unix.Access(p, unix.W_OK)
}

// prepareRW: rw-монтирования ComfyUI (input, output, user) — каталоги пользователя агента. Недостающие создаются,
// чужие (root после старого docker -v) — понятная ошибка вместо «Permission denied» внутри ComfyUI. Движки vLLM и
// llama.cpp работают в контейнере от root — им каталоги не готовим.
func (d *Docker) prepareRW(spec *pb.ModelSpec) error {
	if d.MkdirRW == nil || Engine(spec.EnvKey) != "comfyui" {
		return nil
	}
	for _, m := range spec.GetMounts() {
		if m.ReadOnly {
			continue
		}
		if err := d.MkdirRW(m.Source); err != nil {
			return fmt.Errorf("каталог %s недоступен на запись пользователю агента (%v) — исправьте владельца: "+
				"sudo chown -R %d:%d %s", m.Source, err, os.Getuid(), os.Getgid(), m.Source)
		}
	}
	return nil
}

// httpHealth — /health (vLLM, llama.cpp); у ComfyUI его нет (404) — тогда /api/system_stats (старые — /system_stats).
func httpHealth(ctx context.Context, port int32) bool {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	get := func(path string) int {
		req, _ := http.NewRequestWithContext(ctx, http.MethodGet, fmt.Sprintf("http://%s:%d%s", BindHost, port, path), nil)
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			return 0
		}
		resp.Body.Close()
		return resp.StatusCode
	}
	switch get("/health") {
	case http.StatusOK:
		return true
	case http.StatusNotFound:
		switch get("/api/system_stats") {
		case http.StatusOK:
			return true
		case http.StatusNotFound:
			return get("/system_stats") == http.StatusOK
		}
	}
	return false
}

func lastLines(s string, n int) string {
	l := strings.Split(strings.TrimRight(s, "\n"), "\n")
	if len(l) > n {
		l = l[len(l)-n:]
	}
	return strings.Join(l, "\n")
}

var (
	errLineRe = regexp.MustCompile(`\b[A-Za-z_.]*(Error|Exception)\b: .+`)
	wrapperRe = regexp.MustCompile(`Engine core initialization failed|EngineDeadError|Failed core proc|See root cause above`)
)

// Explain — коренная причина падения движка: первая строка «XxxError: …» (не обёртка vLLM «Engine core
// initialization failed») с несколькими строками до неё, затем хвост лога. Без такой строки — хвост 30 строк.
func Explain(logs string) string {
	l := strings.Split(strings.TrimRight(logs, "\n"), "\n")
	for i, s := range l {
		if errLineRe.MatchString(s) && !wrapperRe.MatchString(s) {
			from := max(0, i-8)
			cause := strings.Join(l[from:i+1], "\n")
			if i >= len(l)-12 {
				return lastLines(logs, 30)
			}
			return "причина: " + cause + "\n…\n" + lastLines(logs, 12)
		}
	}
	return lastLines(logs, 30)
}

// Scope — несколько агентов на одном docker (стенд «второй узел» на одном Spark, DGX_AGENT_SCOPE): каждый видит
// только контейнеры со своей меткой dgx.scope и именует их с суффиксом. Пусто — обычный узел (контейнеры без метки).
var Scope string

func ContainerName(spec *pb.ModelSpec) string {
	if Scope != "" {
		return "dgx-model-" + spec.Name + "-" + Scope
	}
	return "dgx-model-" + spec.Name
}

var nameRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]*$`)

// permitted — согласен ли узел запустить такую модель: образ, веса и всё, что увидит контейнер.
func (d *Docker) permitted(spec *pb.ModelSpec) error {
	if d.Policy == nil {
		return nil
	}
	if !nameRe.MatchString(spec.Name) {
		return fmt.Errorf("узел не принимает имя модели %q", spec.Name)
	}
	if err := d.Policy.Image(spec.Image); err != nil {
		return err
	}
	for _, m := range spec.Mounts {
		if !filepath.IsAbs(m.Target) || strings.ContainsAny(m.Target, ":,\n") {
			return fmt.Errorf("узел не принимает цель монтирования %q", m.Target)
		}
		if err := d.Policy.Path(m.Source); err != nil {
			return err
		}
	}
	for _, w := range []*pb.WeightsSpec{spec.Weights, spec.DraftWeights} {
		if w.GetLocalPath() != "" {
			if err := d.Policy.Path(w.LocalPath); err != nil {
				return err
			}
		}
	}
	return nil
}

// rights — права контейнера движка. Он слушает сеть и исполняет код модели, поэтому без привилегий, которые docker
// раздаёт по умолчанию. Движки vLLM и llama.cpp в контейнере — root, а каталоги кэшей на узле принадлежат пользователю:
// для записи туда оставлены DAC_OVERRIDE и FOWNER. relaxed — как до 0.4.3 (policy.json узла).
func rights(engine string, relaxed bool) []string {
	if relaxed {
		return []string{"--ipc", "host"}
	}
	a := []string{"--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--shm-size", "16g"}
	if engine != "comfyui" {
		a = append(a, "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER")
	}
	return a
}

// RunArgs — аргументы docker run для ModelSpec (чистая функция, покрыта тестом).
func RunArgs(spec *pb.ModelSpec, relaxed bool) []string {
	a := []string{"run", "-d", "--name", ContainerName(spec),
		"--label", LabelManaged + "=1", "--label", LabelModel + "=" + spec.ModelId,
		"--label", LabelBudget + "=" + strconv.FormatInt(spec.BudgetBytes, 10),
		"--gpus", "all", "--network", "host", "--restart", "no"}
	a = append(a, rights(Engine(spec.EnvKey), relaxed)...)
	if Scope != "" {
		a = append(a, "--label", LabelScope+"="+Scope)
	}
	if n := spec.MemoryLimitBytes; n > 0 { // перерасход убивает контейнер, а не весь узел (swap — тот же лимит)
		v := strconv.FormatInt(n, 10)
		a = append(a, "--memory", v, "--memory-swap", v)
	}
	for _, m := range spec.Mounts {
		v := m.Source + ":" + m.Target
		if m.ReadOnly {
			v += ":ro"
		}
		a = append(a, "-v", v)
	}
	for _, k := range sortedKeys(spec.Env) {
		a = append(a, "-e", k+"="+spec.Env[k])
	}
	if Engine(spec.EnvKey) == "comfyui" {
		// ComfyUI (docker/comfyui-gb10): от пользователя агента — выходы и workflows на хосте его, не root
		// SIGINT: python в контейнере — PID 1, SIGTERM до него не доходит, и docker stop ждал все 30 с (2027-01-01)
		// temp — в /tmp контейнера: /opt/ComfyUI образа принадлежит root, ComfyUI чистит temp при старте
		a = append(a, "--user", fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid()), "-e", "HOME=/tmp", "--stop-signal", "SIGINT", spec.Image,
			"--listen", BindHost, "--port", strconv.Itoa(int(spec.ServingPort)), "--temp-directory", "/tmp")
		return append(a, spec.ExtraArgs...)
	}
	if Engine(spec.EnvKey) == "llama.cpp" {
		if PerfCPUs != "" && !hasThreadsArg(spec.ExtraArgs) { // потоки ggml только на быстрых ядрах (perfcores.go)
			a = append(a, "--cpuset-cpus", PerfCPUs)
			return append(append(a, llamaArgs(spec)...), "-t", strconv.Itoa(PerfThreads))
		}
		return append(a, llamaArgs(spec)...)
	}
	a = append(a, "--entrypoint", "vllm", spec.Image, "serve", spec.Weights.LocalPath,
		"--served-model-name", spec.Name, "--host", BindHost, "--port", strconv.Itoa(int(spec.ServingPort)))
	if spec.ContextLength > 0 {
		a = append(a, "--max-model-len", strconv.Itoa(int(spec.ContextLength)))
	}
	if spec.KvCacheBytes > 0 {
		a = append(a, "--kv-cache-memory-bytes", strconv.FormatInt(spec.KvCacheBytes, 10))
	}
	if spec.KvCacheDtype != "" {
		a = append(a, "--kv-cache-dtype", spec.KvCacheDtype)
	}
	if spec.NParallel > 0 {
		a = append(a, "--max-num-seqs", strconv.Itoa(int(spec.NParallel)))
	}
	if spec.ChatTemplate != "" {
		a = append(a, "--chat-template", spec.ChatTemplate)
	}
	if spec.SpeculativeJson != "" {
		a = append(a, "--speculative-config", spec.SpeculativeJson)
	}
	return append(a, spec.ExtraArgs...)
}

// Engine — движок из env_key "{engine}:{version}".
func Engine(envKey string) string {
	e, _, _ := strings.Cut(envKey, ":")
	return e
}

// llamaArgs — образ и аргументы llama-server. ENTRYPOINT образа — llama-server (официальные server-образы и сборки
// по .devops/*.Dockerfile); EnvInstall проверяет это при установке окружения.
func llamaArgs(spec *pb.ModelSpec) []string {
	ngl := spec.NGpuLayers
	if ngl == 0 {
		ngl = 999 // всё на GPU: unified memory GB10, частичная выгрузка не нужна
	}
	a := []string{spec.Image, "-m", spec.Weights.LocalPath, "--alias", spec.Name,
		"--host", BindHost, "--port", strconv.Itoa(int(spec.ServingPort)),
		"-ngl", strconv.Itoa(int(ngl)), "--metrics", "--jinja"}
	if spec.ContextLength > 0 {
		a = append(a, "-c", strconv.Itoa(int(spec.ContextLength)))
	}
	if spec.NParallel > 0 {
		a = append(a, "-np", strconv.Itoa(int(spec.NParallel)))
	}
	if spec.BatchSize > 0 {
		a = append(a, "-b", strconv.Itoa(int(spec.BatchSize)))
	}
	if spec.KvCacheDtype != "" {
		a = append(a, "--cache-type-k", spec.KvCacheDtype, "--cache-type-v", spec.KvCacheDtype)
	}
	if strings.HasPrefix(spec.ChatTemplate, "/") {
		a = append(a, "--chat-template-file", spec.ChatTemplate)
	} else if spec.ChatTemplate != "" {
		a = append(a, "--chat-template", spec.ChatTemplate)
	}
	return append(a, spec.ExtraArgs...)
}

func sortedKeys(m map[string]string) []string {
	ks := make([]string, 0, len(m))
	for k := range m {
		ks = append(ks, k)
	}
	for i := 1; i < len(ks); i++ {
		for j := i; j > 0 && ks[j] < ks[j-1]; j-- {
			ks[j], ks[j-1] = ks[j-1], ks[j]
		}
	}
	return ks
}

// Managed — контейнер модели, найденный на узле.
type Managed struct {
	ModelID string
	Name    string
	Budget  int64
	Running bool
}

func (d *Docker) List(ctx context.Context) ([]Managed, error) {
	out, err := d.Exec(ctx, "docker", "ps", "-a", "--filter", "label="+LabelManaged+"=1",
		"--format", `{{.Label "`+LabelModel+`"}}|{{.Label "`+LabelBudget+`"}}|{{.Names}}|{{.State}}|{{.Label "`+LabelScope+`"}}`)
	if err != nil {
		return nil, err
	}
	var res []Managed
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		f := strings.Split(line, "|")
		if len(f) == 4 {
			f = append(f, "")
		}
		if len(f) != 5 || f[0] == "" || f[4] != Scope {
			continue
		}
		b, _ := strconv.ParseInt(f[1], 10, 64)
		res = append(res, Managed{ModelID: f[0], Budget: b, Name: f[2], Running: f[3] == "running" || f[3] == "restarting"})
	}
	return res, nil
}

func (d *Docker) find(ctx context.Context, modelID string) (*Managed, error) {
	ms, err := d.List(ctx)
	if err != nil {
		return nil, err
	}
	for i := range ms {
		if ms[i].ModelID == modelID {
			return &ms[i], nil
		}
	}
	return nil, nil
}

// ErrExited — контейнер завершился во время загрузки.
var ErrExited = errors.New("контейнер движка завершился")

// Start запускает модель и ждёт /health. Идемпотентен: живой контейнер этой модели считается успехом после health.
func (d *Docker) Start(ctx context.Context, spec *pb.ModelSpec, progress func(pct uint32, msg string)) error {
	cur, err := d.find(ctx, spec.ModelId)
	if err != nil {
		return err
	}
	if cur != nil && !cur.Running {
		_, _ = d.Exec(ctx, "docker", "rm", "-f", cur.Name)
		cur = nil
	}
	if cur == nil {
		if err := d.permitted(spec); err != nil {
			return err
		}
		if _, err := d.Exec(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", spec.Image); err != nil {
			return fmt.Errorf("образ %s не найден на узле — установите окружение %s: %w", spec.Image, spec.EnvKey, err)
		}
		if w := spec.GetWeights(); d.PathExists != nil && w.GetSourceKind() == "local" && w.GetLocalPath() != "" &&
			!d.PathExists(w.GetLocalPath()) {
			return fmt.Errorf("веса не найдены на узле: %s — скопируйте их на этот узел или выберите узел, где они есть",
				w.GetLocalPath())
		}
		// ro-монтирования (каталоги драфта -md, mmproj, патчей) тоже должны быть на узле: иначе docker -v создаст
		// пустой каталог от root на их месте, а потом и загрузка туда упадёт по правам. Веса hf/url ещё не скачаны —
		// их каталог проверяется после загрузки (docker run ниже).
		if d.PathExists != nil {
			for _, m := range spec.GetMounts() {
				if m.ReadOnly && !d.PathExists(m.Source) && !fetchedLater(spec, m.Source) {
					return fmt.Errorf("на узле нет %s (монтирование / файл из аргументов движка, например драфт -md) — "+
						"скачайте или скопируйте его на этот узел", m.Source)
				}
			}
		}
		if k := spec.GetWeights().GetSourceKind(); d.Fetch != nil && (k == "hf" || k == "url") {
			if err := d.Fetch(ctx, spec.Weights, progress); err != nil {
				return fmt.Errorf("веса: %w", err)
			}
		}
		if dw := spec.GetDraftWeights(); d.Fetch != nil && (dw.GetSourceKind() == "hf" || dw.GetSourceKind() == "url") {
			if err := d.Fetch(ctx, dw, func(p uint32, m string) { progress(p, "драфт: "+m) }); err != nil {
				return fmt.Errorf("веса драфта speculative: %w", err)
			}
		}
		if err := d.prepareRW(spec); err != nil {
			return err
		}
		if err := d.ensureFree(spec, progress); err != nil {
			return err
		}
		// чужой контейнер с тем же именем (остаток прошлой версии модели) — заменяем
		_, _ = d.Exec(ctx, "docker", "rm", "-f", ContainerName(spec))
		if _, err := d.Exec(ctx, "docker", RunArgs(spec, d.Policy != nil && d.Policy.Relaxed())...); err != nil {
			return err
		}
		progress(5, "контейнер запущен, загрузка модели")
	}
	timeout := time.Duration(spec.StartTimeoutS) * time.Second
	if timeout == 0 {
		timeout = 15 * time.Minute
	}
	deadline := time.Now().Add(timeout)
	// Движок, который ещё пишет в журнал (прогрев, autotune, компиляция ядер), не убиваем на сроке: продлеваем по
	// 5 мин, пока за последние LogQuiet были строки, но не дольше чем на min(timeout, 30 мин) сверх срока.
	// 2026-12-28: ornith при занятом GPU дошёл до конца autotune за секунды до 17-минутного срока и был остановлен.
	hard := deadline.Add(min(timeout, 30*time.Minute))
	started := time.Now()
	for {
		if d.Health(ctx, spec.ServingPort) {
			// Поднялась — теперь docker сам перезапустит её после падения или перезагрузки узла.
			// До первого health — restart=no, чтобы ошибка запуска не крутилась в цикле.
			_, err := d.Exec(ctx, "docker", "update", "--restart", "unless-stopped", ContainerName(spec))
			return err
		}
		st, err := d.Exec(ctx, "docker", "inspect", "-f", "{{.State.Running}}", ContainerName(spec))
		if err != nil || strings.TrimSpace(string(st)) != "true" {
			logs, _ := d.Exec(context.Background(), "docker", "logs", "--tail", "2000", ContainerName(spec))
			return fmt.Errorf("%w: %s%s", ErrExited, DraftMismatch(spec), Explain(string(logs)))
		}
		if time.Now().After(deadline) && time.Now().Before(hard) && d.loggedRecently(ctx, ContainerName(spec)) {
			deadline = time.Now().Add(min(5*time.Minute, time.Until(hard)))
			progress(95, fmt.Sprintf("загрузка %s — срок %s прошёл, движок ещё пишет в журнал: ждём до %s",
				time.Since(started).Round(time.Second), timeout, time.Until(hard).Round(time.Second)))
		}
		if time.Now().After(deadline) {
			logs, _ := d.Exec(context.Background(), "docker", "logs", "--tail", "2000", ContainerName(spec))
			_, _ = d.Exec(context.Background(), "docker", "stop", "-t", "10", ContainerName(spec))
			return fmt.Errorf("health не ответил за %s: %s", timeout, Explain(string(logs)))
		}
		el := time.Since(started)
		progress(uint32(min(95, 5+int(90*el/timeout))), fmt.Sprintf("загрузка %s", el.Round(time.Second)))
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(d.Poll):
		}
	}
}

// loggedRecently — писал ли контейнер в журнал за последние LogQuiet (по умолчанию 10 мин: у vLLM бывают
// паузы по 5–6 мин без строк во время прогрева).
func (d *Docker) loggedRecently(ctx context.Context, name string) bool {
	q := d.LogQuiet
	if q == 0 {
		q = 10 * time.Minute
	}
	out, err := d.Exec(ctx, "docker", "logs", "--since", fmt.Sprintf("%ds", int(q.Seconds())), "--tail", "1", name)
	return err == nil && strings.TrimSpace(string(out)) != ""
}

// Weights — библиотека весов: скачать заранее / удалить запись, затем (и для SCAN) — опись корней.
// Опись отправляется и при ошибке операции, чтобы CP видел фактическое состояние диска.
func (d *Docker) Weights(ctx context.Context, op pb.Command_Op, w *pb.WeightsOp, progress func(uint32, string)) (*pb.WeightsInventory, error) {
	if w == nil {
		return nil, errors.New("нет параметров операции с весами")
	}
	var err, refused error
	roots, cache, comfy := w.Roots, w.CacheDir, w.ComfyDir
	if d.Policy != nil {
		switch op {
		case pb.Command_WEIGHTS_FETCH:
			err = d.Policy.Path(w.GetFetch().GetLocalPath())
		case pb.Command_WEIGHTS_DELETE:
			err = d.Policy.Path(w.Path)
		}
		if err != nil {
			return nil, err
		}
		if roots, refused = d.Policy.Readable(w.Roots); roots == nil && refused != nil {
			return nil, refused
		}
		for _, x := range []*string{&cache, &comfy} {
			if ok, _ := d.Policy.Readable([]string{*x}); len(ok) == 0 {
				*x = ""
			}
		}
	}
	switch op {
	case pb.Command_WEIGHTS_FETCH:
		if d.Fetch == nil || w.GetFetch() == nil {
			err = errors.New("загрузка весов недоступна")
		} else {
			err = d.Fetch(ctx, w.Fetch, progress)
		}
	case pb.Command_WEIGHTS_DELETE:
		if weights.UnderComfy(w.ComfyDir, w.Path) {
			err = weights.DeleteComfy(w.ComfyDir, w.Path)
		} else {
			err = weights.Delete(w.Roots, w.CacheDir, w.Path)
		}
	}
	progress(99, "опись весов")
	return weights.ScanAll(roots, cache, comfy), errors.Join(err, refused)
}

// Logs — хвост лога контейнера модели и как он фактически запущен (entrypoint+cmd, монтирования).
func (d *Docker) Logs(ctx context.Context, modelID string, tail int) (*pb.ModelLogs, error) {
	if tail <= 0 || tail > 5000 {
		tail = 500
	}
	out := &pb.ModelLogs{ModelId: modelID}
	m, err := d.find(ctx, modelID)
	if err != nil || m == nil {
		return out, err
	}
	out.Found = true
	b, _ := d.Exec(ctx, "docker", "logs", "--tail", strconv.Itoa(tail), m.Name)
	out.Text = string(b)
	if b, err := d.Exec(ctx, "docker", "inspect", "-f",
		"{{.State.Status}}\t{{.State.StartedAt}}\t{{json .Config.Entrypoint}}\t{{json .Config.Cmd}}\t{{json .Mounts}}", m.Name); err == nil {
		f := strings.SplitN(strings.TrimSpace(string(b)), "\t", 5)
		if len(f) == 5 {
			out.ContainerStatus, out.StartedAt = f[0], f[1]
			var ep, cmd []string
			_ = json.Unmarshal([]byte(f[2]), &ep)
			_ = json.Unmarshal([]byte(f[3]), &cmd)
			q := make([]string, 0, len(ep)+len(cmd))
			for _, a := range append(ep, cmd...) {
				if strings.ContainsAny(a, " \"'{}") {
					a = "'" + strings.ReplaceAll(a, "'", `'\''`) + "'"
				}
				q = append(q, a)
			}
			out.Command = strings.Join(q, " ")
			var mounts []struct {
				Source, Destination string
				RW                  bool
			}
			_ = json.Unmarshal([]byte(f[4]), &mounts)
			for _, mt := range mounts {
				s := mt.Source + ":" + mt.Destination
				if !mt.RW {
					s += ":ro"
				}
				out.Mounts = append(out.Mounts, s)
			}
		}
	}
	return out, nil
}

// DraftMismatch — подсказка к ошибке запуска, если словарь драфта speculative не совпадает со словарём модели
// (config.json обоих каталогов на узле). Пусто, если драфта нет, конфиги не прочитать или vocab_size совпадает.
func DraftMismatch(spec *pb.ModelSpec) string {
	dw := spec.GetDraftWeights()
	if dw.GetLocalPath() == "" {
		return ""
	}
	a, b := vocabSize(spec.GetWeights().GetLocalPath()), vocabSize(dw.GetLocalPath())
	if a == 0 || b == 0 || a == b {
		return ""
	}
	return fmt.Sprintf("драфт speculative, похоже, не от этой модели: vocab_size %d у модели и %d у драфта. ", a, b)
}

func vocabSize(dir string) int64 {
	raw, err := os.ReadFile(filepath.Join(dir, "config.json"))
	if err != nil {
		return 0
	}
	var c struct {
		Vocab int64 `json:"vocab_size"`
		Text  struct {
			Vocab int64 `json:"vocab_size"`
		} `json:"text_config"`
	}
	if json.Unmarshal(raw, &c) != nil {
		return 0
	}
	if c.Vocab != 0 {
		return c.Vocab
	}
	return c.Text.Vocab
}

// Stop останавливает и удаляет контейнер модели (память возвращается после выхода процесса).
func (d *Docker) Stop(ctx context.Context, modelID string) error {
	cur, err := d.find(ctx, modelID)
	if err != nil || cur == nil {
		return err
	}
	if _, err := d.Exec(ctx, "docker", "stop", "-t", "30", cur.Name); err != nil {
		return err
	}
	_, err = d.Exec(ctx, "docker", "rm", cur.Name)
	return err
}

// StopAll — drain узла.
func (d *Docker) StopAll(ctx context.Context) error {
	ms, err := d.List(ctx)
	if err != nil {
		return err
	}
	var errs []error
	for _, m := range ms {
		errs = append(errs, d.Stop(ctx, m.ModelID))
	}
	return errors.Join(errs...)
}

// EnvInstall: pull (source=pull) или проверка локального образа (source=build), digest, verify.
func (d *Docker) EnvInstall(ctx context.Context, e *pb.EnvInstallSpec, progress func(uint32, string)) (*pb.EnvironmentInfo, error) {
	info := &pb.EnvironmentInfo{Key: e.Key, Image: e.Image, Status: pb.EnvironmentInfo_FAILED}
	if d.Policy != nil {
		if err := d.Policy.Image(e.Image); err != nil {
			return info, err
		}
	}
	if e.Source != "build" {
		progress(5, "docker pull "+e.Image)
		var err error
		if d.Pull != nil {
			err = d.Pull(ctx, e.Image, progress)
		} else {
			_, err = d.Exec(ctx, "docker", "pull", e.Image)
		}
		if err != nil {
			return info, err
		}
	}
	out, err := d.Exec(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", e.Image)
	if err != nil && e.Source == "build" && e.ImageUrl != "" && d.LoadImage != nil {
		// локальная сборка нигде не опубликована — копия с CP по каналу узла (docker save | docker load)
		url := e.ImageUrl
		if strings.HasPrefix(url, "/") {
			url = strings.TrimRight(d.ImageBase, "/") + url
		}
		progress(5, "копирование образа с CP")
		if lerr := d.LoadImage(ctx, url, progress); lerr != nil {
			return info, fmt.Errorf("образа %s нет на узле, копирование с CP не удалось: %w", e.Image, lerr)
		}
		out, err = d.Exec(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", e.Image)
	}
	if err != nil {
		return info, fmt.Errorf("образ %s не найден на узле: %w", e.Image, err)
	}
	info.ImageDigest = strings.TrimSpace(string(out))
	if e.ExpectedDigest != "" && info.ImageDigest != e.ExpectedDigest {
		return info, fmt.Errorf("digest образа %s ≠ ожидаемого %s", info.ImageDigest, e.ExpectedDigest)
	}
	progress(80, "проверка образа (verify: запуск движка в контейнере без сети)")
	var v []byte
	switch e.GetKey().GetEngine() {
	case "comfyui":
		v, err = d.Exec(ctx, "docker", "run", "--rm", "--network", "none", "--entrypoint", "python", e.Image, "-c",
			"import torch, comfy.options; print('comfyui', open('.dgx-commit').read().strip(), 'torch', torch.__version__, 'cuda', torch.version.cuda)")
	case "llama.cpp":
		ep, _ := d.Exec(ctx, "docker", "image", "inspect", "--format", "{{json .Config.Entrypoint}}", e.Image)
		if !strings.Contains(string(ep), "llama-server") {
			return info, fmt.Errorf("окружение llama.cpp, но ENTRYPOINT образа %s — %s, а не llama-server: при добавлении окружения выбран не тот движок?", e.Image, strings.TrimSpace(string(ep)))
		}
		v, err = d.Exec(ctx, "docker", "run", "--rm", "--network", "none", "--gpus", "all", e.Image, "--version")
	default:
		v, err = d.Exec(ctx, "docker", "run", "--rm", "--network", "none", "--entrypoint", "python3", e.Image, "-c",
			"import vllm, torch; print('vllm', vllm.__version__, 'torch', torch.__version__, 'cuda', torch.version.cuda)")
	}
	if err != nil {
		return info, fmt.Errorf("verify: %w", err)
	}
	info.VerifyOutput = strings.TrimSpace(lastLines(string(v), 1))
	info.Status = pb.EnvironmentInfo_INSTALLED
	info.InstalledAtMs = time.Now().UnixMilli()
	return info, nil
}

// EnvRemove удаляет образ окружения с узла. Образ, на котором есть контейнеры (даже остановленные), docker не
// удалит — это вторая защита после проверки CP «на окружении нет моделей».
func (d *Docker) EnvRemove(ctx context.Context, e *pb.EnvInstallSpec) error {
	if e.GetImage() == "" {
		return errors.New("не задан образ окружения")
	}
	if _, err := d.Exec(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", e.Image); err != nil {
		return nil // образа уже нет
	}
	_, err := d.Exec(ctx, "docker", "image", "rm", e.Image)
	return err
}

// RunningModelIDs — живые контейнеры моделей (для Hello/Heartbeat). CP по пустому списку переводит serving-модели
// в error, поэтому при сбое docker CLI отдаём последний успешный результат, а не пустоту.
func (d *Docker) RunningModelIDs(ctx context.Context) []string {
	ms, err := d.List(ctx)
	d.mu.Lock()
	defer d.mu.Unlock()
	if err != nil {
		return d.lastIDs
	}
	ids := []string{}
	for _, m := range ms {
		if m.Running {
			ids = append(ids, m.ModelID)
		}
	}
	d.lastIDs = ids
	return ids
}

// ManagedBytes — сумма бюджетов запущенных моделей (для mem_used_unmanaged, ADR-001 §6).
func (d *Docker) ManagedBytes(ctx context.Context) int64 {
	ms, _ := d.List(ctx)
	var s int64
	for _, m := range ms {
		if m.Running {
			s += m.Budget
		}
	}
	return s
}

// fetchedLater — каталог появится при загрузке весов/драфта модели (hf/url) перед запуском.
func fetchedLater(spec *pb.ModelSpec, src string) bool {
	for _, w := range []*pb.WeightsSpec{spec.GetWeights(), spec.GetDraftWeights()} {
		if k := w.GetSourceKind(); k != "hf" && k != "url" {
			continue
		}
		p := w.GetLocalPath()
		if p == src || strings.HasPrefix(p, src+"/") || strings.HasPrefix(src, p+"/") || filepath.Dir(p) == src {
			return true
		}
	}
	return false
}
