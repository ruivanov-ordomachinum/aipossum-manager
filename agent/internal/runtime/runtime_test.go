package runtime

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dgx-kit/agent/internal/policy"
	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

func ornith() *pb.ModelSpec {
	return &pb.ModelSpec{
		ModelId: "m1", Name: "ornith-1-5", EnvKey: "vllm:0.29-gb10", Image: "dgx-kit/vllm:0.29-gb10",
		Weights:       &pb.WeightsSpec{SourceKind: "local", LocalPath: "/home/rend/models/vllm/ornith-abl-dflash"},
		ContextLength: 262144, KvCacheBytes: 18000000000, KvCacheDtype: "fp8", NParallel: 8,
		SpeculativeJson: `{"model":"/home/rend/models/vllm/ornith-dflash2","num_speculative_tokens":4}`,
		ExtraArgs:       []string{"--enable-auto-tool-choice"}, ServingPort: 18000, BudgetBytes: 44, StartTimeoutS: 5,
		Mounts: []*pb.Mount{{Source: "/home/rend/models/vllm/ornith-abl-dflash", Target: "/home/rend/models/vllm/ornith-abl-dflash", ReadOnly: true},
			{Source: "/home/rend/.cache/flashinfer", Target: "/root/.cache/flashinfer"}},
		Env: map[string]string{"NVCC_THREADS": "1", "MAX_JOBS": "2"},
	}
}

func TestRunArgs(t *testing.T) {
	got := strings.Join(RunArgs(ornith(), false), " ")
	for _, want := range []string{
		"run -d --name dgx-model-ornith-1-5 --label dgx.managed=1 --label dgx.model_id=m1 --label dgx.budget_bytes=44",
		"--gpus all --network host --restart no",
		"-v /home/rend/models/vllm/ornith-abl-dflash:/home/rend/models/vllm/ornith-abl-dflash:ro",
		"-v /home/rend/.cache/flashinfer:/root/.cache/flashinfer -e MAX_JOBS=2 -e NVCC_THREADS=1",
		"--entrypoint vllm dgx-kit/vllm:0.29-gb10 serve /home/rend/models/vllm/ornith-abl-dflash --served-model-name ornith-1-5 --host 127.0.0.1 --port 18000",
		"--max-model-len 262144 --kv-cache-memory-bytes 18000000000 --kv-cache-dtype fp8 --max-num-seqs 8",
		`--speculative-config {"model":"/home/rend/models/vllm/ornith-dflash2","num_speculative_tokens":4} --enable-auto-tool-choice`,
	} {
		if !strings.Contains(got, want) {
			t.Errorf("нет %q в\n%s", want, got)
		}
	}
}

// fakeDocker имитирует docker CLI.
type fakeDocker struct {
	mu         sync.Mutex
	calls      []string
	image      bool
	running    map[string]bool // имя → running
	healthyAt  int
	health     int
	exitOnPoll bool
	quietLogs  bool // docker logs --since … пусто: движок молчит
}

func (f *fakeDocker) exec(_ context.Context, name string, args ...string) ([]byte, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls = append(f.calls, args[0]+" "+args[1])
	switch {
	case args[0] == "image":
		if !f.image {
			return nil, errors.New("No such image")
		}
		return []byte("sha256:abc\n"), nil
	case args[0] == "ps":
		var b strings.Builder
		for n, r := range f.running {
			st := "exited"
			if r {
				st = "running"
			}
			b.WriteString("m1|44|" + n + "|" + st + "\n")
		}
		return []byte(b.String()), nil
	case args[0] == "run":
		f.running["dgx-model-ornith-1-5"] = true
	case args[0] == "inspect":
		if f.exitOnPoll {
			f.running["dgx-model-ornith-1-5"] = false
			return []byte("false"), nil
		}
		return []byte("true"), nil
	case args[0] == "logs":
		if f.quietLogs && args[1] == "--since" {
			return nil, nil
		}
		return []byte("line1\nCUDA out of memory\n"), nil
	case args[0] == "stop", args[0] == "rm":
		delete(f.running, args[len(args)-1])
	}
	return nil, nil
}

func newFake() (*fakeDocker, *Docker) {
	f := &fakeDocker{image: true, running: map[string]bool{}, healthyAt: 2}
	d := &Docker{Exec: f.exec, Poll: time.Millisecond, Health: func(context.Context, int32) bool {
		f.mu.Lock()
		defer f.mu.Unlock()
		f.health++
		return f.health >= f.healthyAt
	}}
	return f, d
}

func TestStartHappyAndIdempotent(t *testing.T) {
	f, d := newFake()
	var msgs []string
	if err := d.Start(context.Background(), ornith(), func(_ uint32, m string) { msgs = append(msgs, m) }); err != nil {
		t.Fatal(err)
	}
	if len(msgs) == 0 || !f.running["dgx-model-ornith-1-5"] {
		t.Fatal(msgs, f.running)
	}
	if !strings.Contains(strings.Join(f.calls, ","), "update --restart") {
		t.Fatal("после health контейнеру нужна политика unless-stopped", f.calls)
	}
	runs := strings.Count(strings.Join(f.calls, ","), "run -d")
	if err := d.Start(context.Background(), ornith(), func(uint32, string) {}); err != nil {
		t.Fatal(err)
	}
	if strings.Count(strings.Join(f.calls, ","), "run -d") != runs {
		t.Fatal("повторный Start не должен создавать второй контейнер")
	}
	if ids := d.RunningModelIDs(context.Background()); len(ids) != 1 || ids[0] != "m1" || d.ManagedBytes(context.Background()) != 44 {
		t.Fatal(ids)
	}
	if err := d.Stop(context.Background(), "m1"); err != nil || len(f.running) != 0 {
		t.Fatal(err, f.running)
	}
}

func TestStartMissingImage(t *testing.T) {
	f, d := newFake()
	f.image = false
	err := d.Start(context.Background(), ornith(), func(uint32, string) {})
	if err == nil || !strings.Contains(err.Error(), "установите окружение vllm:0.29-gb10") {
		t.Fatal(err)
	}
}

func TestStartContainerExits(t *testing.T) {
	f, d := newFake()
	f.healthyAt, f.exitOnPoll = 1000, true
	err := d.Start(context.Background(), ornith(), func(uint32, string) {})
	if !errors.Is(err, ErrExited) || !strings.Contains(err.Error(), "CUDA out of memory") {
		t.Fatal(err)
	}
}

func TestStartTimeout(t *testing.T) {
	f, d := newFake()
	f.healthyAt = 1 << 30
	f.quietLogs = true
	s := ornith()
	s.StartTimeoutS = 1
	d.Poll = 100 * time.Millisecond
	t0 := time.Now()
	err := d.Start(context.Background(), s, func(uint32, string) {})
	if err == nil || !strings.Contains(err.Error(), "health не ответил") {
		t.Fatal(err)
	}
	if el := time.Since(t0); el > 1800*time.Millisecond {
		t.Fatal("молчащий движок не продлевается", el)
	}
}

func TestStartTimeoutExtendedWhileLogging(t *testing.T) {
	f, d := newFake()
	s := ornith()
	s.StartTimeoutS = 1
	d.Poll = 100 * time.Millisecond
	// health приходит на ~1.5 с — после срока 1 с, но движок пишет в журнал: срок продлён, старт успешен
	f.healthyAt = 15
	var msgs []string
	if err := d.Start(context.Background(), s, func(_ uint32, m string) { msgs = append(msgs, m) }); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(strings.Join(msgs, "\n"), "ещё пишет в журнал") {
		t.Fatal("нет сообщения о продлении", msgs)
	}
	// жёсткий предел: 2×срок (до +30 мин) — бесконечные строки в журнале не держат старт вечно
	f2, d2 := newFake()
	f2.healthyAt = 1 << 30
	d2.Poll = 100 * time.Millisecond
	t0 := time.Now()
	if err := d2.Start(context.Background(), s, func(uint32, string) {}); err == nil || !strings.Contains(err.Error(), "health не ответил") {
		t.Fatal(err)
	}
	if el := time.Since(t0); el < 1900*time.Millisecond || el > 3*time.Second {
		t.Fatal("жёсткий предел 2×срок", el)
	}
}

func TestRestartingCountsAsRunning(t *testing.T) {
	d := &Docker{Exec: func(context.Context, string, ...string) ([]byte, error) {
		return []byte("m1|10|dgx-model-a|restarting\nm2|20|dgx-model-b|exited\n"), nil
	}}
	if ids := d.RunningModelIDs(context.Background()); len(ids) != 1 || ids[0] != "m1" {
		t.Fatal("restarting — docker поднимает контейнер сам, модель не в error", ids)
	}
}

func TestRunArgsLlamaCpp(t *testing.T) {
	defer func(c string) { PerfCPUs = c }(PerfCPUs)
	PerfCPUs = "" // однородные ядра (big.LITTLE — TestPerfCores)
	spec := &pb.ModelSpec{ModelId: "m2", Name: "swift", EnvKey: "llama.cpp:gb10", Image: "dgx-kit/llamacpp:gb10",
		Weights:     &pb.WeightsSpec{LocalPath: "/home/rend/models/gguf/swift/model-IQ3.gguf"},
		ServingPort: 18001, ContextLength: 32768, NParallel: 4, KvCacheDtype: "q8_0", BudgetBytes: 40,
		ExtraArgs: []string{"--flash-attn", "on"},
		Mounts:    []*pb.Mount{{Source: "/home/rend/models/gguf/swift", Target: "/home/rend/models/gguf/swift", ReadOnly: true}}}
	got := strings.Join(RunArgs(spec, false), " ")
	want := "-v /home/rend/models/gguf/swift:/home/rend/models/gguf/swift:ro dgx-kit/llamacpp:gb10" +
		" -m /home/rend/models/gguf/swift/model-IQ3.gguf --alias swift --host 127.0.0.1 --port 18001 -ngl 999 --metrics --jinja" +
		" -c 32768 -np 4 --cache-type-k q8_0 --cache-type-v q8_0 --flash-attn on"
	if !strings.Contains(got, want) || strings.Contains(got, "--entrypoint") {
		t.Fatalf("got\n%s\nwant suffix\n%s", got, want)
	}
	spec.NGpuLayers, spec.ChatTemplate = 20, "/t/chat.jinja"
	if got = strings.Join(RunArgs(spec, false), " "); !strings.Contains(got, "-ngl 20") || !strings.Contains(got, "--chat-template-file /t/chat.jinja") {
		t.Fatal(got)
	}
}

func TestRunArgsComfyUI(t *testing.T) {
	spec := &pb.ModelSpec{ModelId: "c1", Name: "comfy", EnvKey: "comfyui:0.9.2-gb10.1", Image: "dgx-kit/comfyui:0.9.2-gb10.1",
		Weights: &pb.WeightsSpec{LocalPath: "/home/rend/comfiUI/ComfyUI/models"}, ServingPort: 18005,
		ExtraArgs: []string{"--preview-method", "auto"},
		Mounts:    []*pb.Mount{{Source: "/home/rend/comfiUI/ComfyUI/models", Target: "/opt/ComfyUI/models", ReadOnly: true}}}
	got := strings.Join(RunArgs(spec, false), " ")
	want := fmt.Sprintf("-v /home/rend/comfiUI/ComfyUI/models:/opt/ComfyUI/models:ro --user %d:%d -e HOME=/tmp --stop-signal SIGINT "+
		"dgx-kit/comfyui:0.9.2-gb10.1 --listen 127.0.0.1 --port 18005 --temp-directory /tmp --preview-method auto", os.Getuid(), os.Getgid())
	if !strings.HasSuffix(got, want) || strings.Contains(got, "--entrypoint") || strings.Contains(got, "serve") {
		t.Fatalf("got\n%s\nwant suffix\n%s", got, want)
	}
}

func TestHealthFallsBackToSystemStats(t *testing.T) {
	for _, tc := range []struct {
		health, stats int
		ok            bool
	}{{200, 0, true}, {503, 200, false}, {404, 200, true}, {404, 500, false}} {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path == "/health" {
				w.WriteHeader(tc.health)
			} else {
				w.WriteHeader(tc.stats)
			}
		}))
		port, _ := strconv.Atoi(srv.URL[strings.LastIndex(srv.URL, ":")+1:])
		if got := httpHealth(context.Background(), int32(port)); got != tc.ok {
			t.Errorf("health %d stats %d: %v", tc.health, tc.stats, got)
		}
		srv.Close()
	}
}

func TestScopeSeparatesAgents(t *testing.T) {
	ps := "m1|44|dgx-model-ornith-1-5|running|\nm2|10|dgx-model-gguf-spark-2|running|spark-2\nm3|5|dgx-model-old|running\n"
	d := &Docker{Exec: func(_ context.Context, _ string, args ...string) ([]byte, error) {
		if args[0] == "ps" {
			return []byte(ps), nil
		}
		return nil, nil
	}}
	defer func() { Scope = "" }()
	ids := func() string {
		ms, _ := d.List(context.Background())
		s := ""
		for _, m := range ms {
			s += m.ModelID
		}
		return s
	}
	if got := ids(); got != "m1m3" {
		t.Fatalf("без scope: %s", got)
	}
	Scope = "spark-2"
	if got := ids(); got != "m2" {
		t.Fatalf("scope spark-2: %s", got)
	}
	args := strings.Join(RunArgs(ornith(), false), " ")
	if !strings.Contains(args, "--name dgx-model-ornith-1-5-spark-2") || !strings.Contains(args, "--label dgx.scope=spark-2") {
		t.Fatal(args)
	}
}

func TestStartFetchesHFWeightsBeforeRun(t *testing.T) {
	f, d := newFake()
	var order []string
	d.Fetch = func(_ context.Context, w *pb.WeightsSpec, _ func(uint32, string)) error {
		order = append(order, "fetch:"+w.HfRepo)
		return nil
	}
	s := ornith()
	s.Weights = &pb.WeightsSpec{SourceKind: "hf", HfRepo: "org/m", LocalPath: "/w/org--m@main"}
	if err := d.Start(context.Background(), s, func(uint32, string) {}); err != nil {
		t.Fatal(err)
	}
	if len(order) != 1 || !f.running["dgx-model-ornith-1-5"] {
		t.Fatal(order)
	}
	d.Fetch = func(context.Context, *pb.WeightsSpec, func(uint32, string)) error {
		return errors.New("нет сети")
	}
	_ = d.Stop(context.Background(), "m1")
	err := d.Start(context.Background(), s, func(uint32, string) {})
	if err == nil || !strings.Contains(err.Error(), "веса: нет сети") || f.running["dgx-model-ornith-1-5"] {
		t.Fatal(err)
	}
}

func TestStartFetchesDraftWeights(t *testing.T) {
	_, d := newFake()
	var order, msgs []string
	d.Fetch = func(_ context.Context, w *pb.WeightsSpec, p func(uint32, string)) error {
		order = append(order, w.HfRepo)
		p(10, "x")
		return nil
	}
	s := ornith()
	s.DraftWeights = &pb.WeightsSpec{SourceKind: "hf", HfRepo: "z/draft", LocalPath: "/w/z--draft@main"}
	if err := d.Start(context.Background(), s, func(_ uint32, m string) { msgs = append(msgs, m) }); err != nil {
		t.Fatal(err)
	}
	if strings.Join(order, ",") != "z/draft" || msgs[0] != "драфт: x" { // основные веса local — не качаются
		t.Fatal(order, msgs)
	}
}

func TestDraftMismatch(t *testing.T) {
	dir := t.TempDir()
	write := func(name, cfg string) string {
		p := filepath.Join(dir, name)
		_ = os.MkdirAll(p, 0o755)
		_ = os.WriteFile(filepath.Join(p, "config.json"), []byte(cfg), 0o644)
		return p
	}
	s := ornith()
	s.Weights.LocalPath = write("m", `{"text_config":{"vocab_size":248320}}`)
	s.DraftWeights = &pb.WeightsSpec{SourceKind: "local", LocalPath: write("d", `{"vocab_size":248320}`)}
	if DraftMismatch(s) != "" {
		t.Fatal("совпадает")
	}
	s.DraftWeights.LocalPath = write("d2", `{"vocab_size":151936}`)
	if !strings.Contains(DraftMismatch(s), "248320") {
		t.Fatal(DraftMismatch(s))
	}
	s.DraftWeights.LocalPath = filepath.Join(dir, "none")
	if DraftMismatch(s) != "" {
		t.Fatal("нет конфига")
	}
}

func TestEnvRemove(t *testing.T) {
	f, d := newFake()
	if err := d.EnvRemove(context.Background(), &pb.EnvInstallSpec{Image: "dgx-kit/vllm:0.29-gb10"}); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(strings.Join(f.calls, ","), "image rm") {
		t.Fatal(f.calls)
	}
	f.image = false
	n := len(f.calls)
	if err := d.EnvRemove(context.Background(), &pb.EnvInstallSpec{Image: "x"}); err != nil || strings.Contains(strings.Join(f.calls[n:], ","), "image rm") {
		t.Fatal("нет образа — нечего удалять", err, f.calls[n:])
	}
}

func TestExplainFindsRootCause(t *testing.T) {
	var b strings.Builder
	b.WriteString("INFO start\n(EngineCore pid=200) Traceback (most recent call last):\n")
	b.WriteString("(EngineCore pid=200) ValueError: Unknown quantization method: modelopt_fp4\n")
	for i := 0; i < 40; i++ {
		b.WriteString("(APIServer pid=1)   File x\n")
	}
	b.WriteString("(APIServer pid=1) RuntimeError: Engine core initialization failed. See root cause above. Failed core proc(s): {}\n")
	got := Explain(b.String())
	if !strings.HasPrefix(got, "причина: ") || !strings.Contains(got, "Unknown quantization method") ||
		!strings.Contains(got, "Engine core initialization failed") {
		t.Fatal(got)
	}
	if Explain("a\nb") != "a\nb" {
		t.Fatal("без ошибки — хвост")
	}
}

func TestEnsureFreeEvictsThenRefuses(t *testing.T) {
	f, d := newFake()
	free := int64(10 << 30)
	var evicted []string
	d.MemFree = func() (int64, int64, bool) { return free, 50 << 30, true }
	d.Evict = func(dirs []string) { evicted = dirs; free = 60 << 30 }
	s := ornith()
	s.BudgetBytes = 40 << 30
	s.Weights.LocalPath = "/home/rend/models/hub/org--m@main"
	s.DraftWeights = &pb.WeightsSpec{LocalPath: "/home/rend/models/hub/org--d@main"}
	if err := d.Start(context.Background(), s, func(uint32, string) {}); err != nil {
		t.Fatal(err)
	}
	if len(evicted) == 0 || evicted[0] != "/home/rend/models/hub" || !f.running["dgx-model-ornith-1-5"] {
		t.Fatal(evicted)
	}
	_ = d.Stop(context.Background(), "m1")
	free = 10 << 30
	d.Evict = func([]string) {}
	err := d.Start(context.Background(), s, func(uint32, string) {})
	if err == nil || !strings.Contains(err.Error(), "drop_caches") || f.running["dgx-model-ornith-1-5"] {
		t.Fatal(err)
	}
}

func TestEnsureFreeEvictsAllWeightRoots(t *testing.T) {
	f, d := newFake()
	free := int64(10 << 30)
	var calls [][]string
	d.MemFree = func() (int64, int64, bool) { return free, 50 << 30, true }
	d.Evict = func(dirs []string) {
		calls = append(calls, dirs)
		if len(calls) == 2 { // кэш модели не помог — помогли остальные веса узла
			free = 60 << 30
		}
	}
	s := ornith()
	s.BudgetBytes = 40 << 30
	s.Weights.LocalPath = "/home/rend/models/hub/org--m@main"
	s.EvictDirs = []string{"/home/rend/models", "/home/rend/vllm-patches"}
	if err := d.Start(context.Background(), s, func(uint32, string) {}); err != nil {
		t.Fatal(err)
	}
	if len(calls) != 2 || strings.Join(calls[1], ",") != "/home/rend/models,/home/rend/vllm-patches" ||
		!f.running["dgx-model-ornith-1-5"] {
		t.Fatal(calls)
	}
}

func TestParseFree(t *testing.T) {
	free, cached, ok := parseFree([]byte("MemTotal: 100 kB\nMemFree:   17 kB\nCached:  55 kB\n"))
	if !ok || free != 17*1024 || cached != 55*1024 {
		t.Fatal(free, cached, ok)
	}
}

func TestEnvInstallBuildCopiesImageFromCP(t *testing.T) {
	f, d := newFake()
	f.image = false
	var got string
	d.ImageBase = "http://10.10.10.1:8080/"
	d.LoadImage = func(_ context.Context, url string, _ func(uint32, string)) error {
		got = url
		f.mu.Lock()
		f.image = true
		f.mu.Unlock()
		return nil
	}
	spec := &pb.EnvInstallSpec{Key: &pb.EnvironmentKey{Engine: "vllm", Version: "0.29-gb10"}, Image: "dgx-kit/vllm:0.29-gb10",
		Source: "build", ImageUrl: "/api/v1/engines/vllm/0.29-gb10/image?t=abc"}
	info, err := d.EnvInstall(context.Background(), spec, func(uint32, string) {})
	if err != nil || info.Status != pb.EnvironmentInfo_INSTALLED {
		t.Fatal(err, info)
	}
	if got != "http://10.10.10.1:8080/api/v1/engines/vllm/0.29-gb10/image?t=abc" {
		t.Fatal(got)
	}
	// образ уже есть — с CP не тянем; ошибка копирования — понятное сообщение
	got = ""
	if _, err := d.EnvInstall(context.Background(), spec, func(uint32, string) {}); err != nil || got != "" {
		t.Fatal("лишнее копирование", err, got)
	}
	f.image = false
	d.LoadImage = func(context.Context, string, func(uint32, string)) error { return errors.New("CP ответил 404") }
	if _, err := d.EnvInstall(context.Background(), spec, func(uint32, string) {}); err == nil ||
		!strings.Contains(err.Error(), "копирование с CP не удалось") {
		t.Fatal(err)
	}
}

func TestStartRefusesMissingLocalWeights(t *testing.T) {
	f, d := newFake()
	d.PathExists = func(string) bool { return false }
	err := d.Start(context.Background(), ornith(), func(uint32, string) {})
	if err == nil || !strings.Contains(err.Error(), "веса не найдены на узле") {
		t.Fatal(err)
	}
	if strings.Contains(strings.Join(f.calls, ","), "run ") {
		t.Fatal("docker run без весов", f.calls)
	}
}

func TestStartRefusesMissingMountSource(t *testing.T) {
	f, d := newFake()
	draft := "/home/rend/models/hub/naz--DFlash2-GGUF@main"
	d.PathExists = func(p string) bool { return p != draft }
	s := ornith()
	s.Mounts = append(s.Mounts, &pb.Mount{Source: draft, Target: draft, ReadOnly: true})
	err := d.Start(context.Background(), s, func(uint32, string) {})
	if err == nil || !strings.Contains(err.Error(), draft) {
		t.Fatal(err)
	}
	if strings.Contains(strings.Join(f.calls, ","), "run ") {
		t.Fatal("docker run без каталога монтирования", f.calls)
	}
	// каталог весов hf появится после загрузки — не мешает старту
	s = ornith()
	s.Weights = &pb.WeightsSpec{SourceKind: "hf", LocalPath: draft}
	s.Mounts = []*pb.Mount{{Source: draft, Target: draft, ReadOnly: true}}
	d.Fetch = func(context.Context, *pb.WeightsSpec, func(uint32, string)) error { return nil }
	if err := d.Start(context.Background(), s, func(uint32, string) {}); err != nil && strings.Contains(err.Error(), "на узле нет") {
		t.Fatal(err)
	}
}

func TestRunArgsMemoryLimit(t *testing.T) {
	s := ornith()
	if strings.Contains(strings.Join(RunArgs(s, false), " "), "--memory") {
		t.Fatal("без лимита — без --memory")
	}
	s.MemoryLimitBytes = 100
	if got := strings.Join(RunArgs(s, false), " "); !strings.Contains(got, "--memory 100 --memory-swap 100") {
		t.Fatal(got)
	}
}

func TestPerfCores(t *testing.T) {
	root := t.TempDir()
	for i := 0; i < 20; i++ {
		f := "2808000"
		if (i >= 5 && i <= 9) || i >= 15 {
			f = "3900000"
		}
		d := filepath.Join(root, "cpu"+strconv.Itoa(i), "cpufreq")
		_ = os.MkdirAll(d, 0o755)
		_ = os.WriteFile(filepath.Join(d, "cpuinfo_max_freq"), []byte(f+"\n"), 0o644)
	}
	if l, n := DetectPerfCPUs(root); l != "5-9,15-19" || n != 10 {
		t.Fatal(l, n)
	}
	if l, _ := DetectPerfCPUs(t.TempDir()); l != "" {
		t.Fatal("нет cpufreq — без cpuset", l)
	}
	defer func(c string, n int) { PerfCPUs, PerfThreads = c, n }(PerfCPUs, PerfThreads)
	PerfCPUs, PerfThreads = "5-9,15-19", 10
	spec := &pb.ModelSpec{ModelId: "m2", Name: "q", EnvKey: "llama.cpp:x", Image: "img", ServingPort: 1,
		Weights: &pb.WeightsSpec{LocalPath: "/w.gguf"}, ExtraArgs: []string{"-fa", "on"}}
	got := strings.Join(RunArgs(spec, false), " ")
	if !strings.Contains(got, "--cpuset-cpus 5-9,15-19 img") || !strings.HasSuffix(got, "-fa on -t 10") {
		t.Fatal(got)
	}
	spec.ExtraArgs = []string{"-t", "20"}
	if got = strings.Join(RunArgs(spec, false), " "); strings.Contains(got, "--cpuset") || strings.HasSuffix(got, "-t 10") {
		t.Fatal("свой -t — агент не вмешивается", got)
	}
	spec.EnvKey, spec.ExtraArgs = "vllm:x", nil
	if strings.Contains(strings.Join(RunArgs(spec, false), " "), "--cpuset") {
		t.Fatal("vLLM без cpuset")
	}
}

func TestHealthComfyAPIPath(t *testing.T) {
	var seen []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seen = append(seen, r.URL.Path)
		if r.URL.Path == "/api/system_stats" {
			w.WriteHeader(200)
			return
		}
		w.WriteHeader(404)
	}))
	defer srv.Close()
	port, _ := strconv.Atoi(srv.URL[strings.LastIndex(srv.URL, ":")+1:])
	if !httpHealth(context.Background(), int32(port)) || strings.Join(seen, ",") != "/health,/api/system_stats" {
		t.Fatal(seen)
	}
}

func TestPrepareRWComfyUI(t *testing.T) {
	dir := t.TempDir()
	var made []string
	d := &Docker{MkdirRW: func(p string) error { made = append(made, p); return mkdirRW(p) }}
	spec := &pb.ModelSpec{EnvKey: "comfyui:0.50.0-gb10.1", Mounts: []*pb.Mount{
		{Source: dir + "/models", Target: "/opt/ComfyUI/models", ReadOnly: true},
		{Source: dir + "/output", Target: "/opt/ComfyUI/output"},
	}}
	if err := d.prepareRW(spec); err != nil || len(made) != 1 || !pathExists(dir+"/output") {
		t.Fatal(err, made)
	}
	if err := d.prepareRW(&pb.ModelSpec{EnvKey: "vllm:0.29", Mounts: spec.Mounts[1:]}); err != nil || len(made) != 1 {
		t.Fatal("vLLM работает от root — каталоги ему не готовим", made)
	}
	d.MkdirRW = func(string) error { return fmt.Errorf("permission denied") }
	if err := d.prepareRW(spec); err == nil || !strings.Contains(err.Error(), "sudo chown") {
		t.Fatal(err)
	}
}

func TestContainersRunWithReducedRights(t *testing.T) {
	got := strings.Join(RunArgs(ornith(), false), " ")
	for _, want := range []string{"--cap-drop ALL", "--security-opt no-new-privileges", "--shm-size 16g",
		"--cap-add DAC_OVERRIDE --cap-add FOWNER"} { // движок в контейнере — root, а кэши JIT принадлежат пользователю
		if !strings.Contains(got, want) {
			t.Errorf("нет %q в\n%s", want, got)
		}
	}
	if strings.Contains(got, "--ipc") || strings.Contains(got, "--privileged") {
		t.Error(got)
	}
	c := ornith()
	c.EnvKey, c.ExtraArgs = "comfyui:0.50", nil
	if got = strings.Join(RunArgs(c, false), " "); strings.Contains(got, "--cap-add") || !strings.Contains(got, "--cap-drop ALL") {
		t.Errorf("ComfyUI работает не от root, права не нужны: %s", got)
	}
	if got = strings.Join(RunArgs(ornith(), true), " "); !strings.Contains(got, "--ipc host") || strings.Contains(got, "--cap-drop") {
		t.Errorf("relaxed_containers: %s", got)
	}
}

// Команды CP, который узлу больше нельзя доверять: ни одна не доходит до docker и диска.
func TestPolicyStopsCommands(t *testing.T) {
	home, _ := filepath.EvalSymlinks(t.TempDir())
	_ = os.MkdirAll(filepath.Join(home, "models"), 0o755)
	secret := filepath.Join(home, ".ssh/id")
	_ = os.MkdirAll(filepath.Dir(secret), 0o755)
	_ = os.WriteFile(secret, []byte("k"), 0o600)
	var ran []string
	d := &Docker{Policy: &policy.Policy{StateDir: filepath.Join(home, "dgx/agent-state"), Home: home},
		Exec: func(_ context.Context, name string, a ...string) ([]byte, error) {
			if a[0] != "ps" {
				ran = append(ran, strings.Join(a, " "))
			}
			return nil, nil
		},
		Fetch: func(_ context.Context, w *pb.WeightsSpec, _ func(uint32, string)) error {
			ran = append(ran, "fetch "+w.LocalPath)
			return nil
		}}
	spec := func(change func(*pb.ModelSpec)) *pb.ModelSpec {
		s := ornith()
		s.Weights = &pb.WeightsSpec{SourceKind: "hf", LocalPath: home + "/models/a"}
		s.Mounts = []*pb.Mount{{Source: home + "/models/a", Target: "/m", ReadOnly: true}}
		s.SpeculativeJson = ""
		change(s)
		return s
	}
	nop := func(uint32, string) {}
	ctx := context.Background()
	for name, f := range map[string]func() error{
		"монтирование":      func() error { return d.Start(ctx, spec(func(s *pb.ModelSpec) { s.Mounts[0].Source = "/" }), nop) },
		"цель монтирования": func() error { return d.Start(ctx, spec(func(s *pb.ModelSpec) { s.Mounts[0].Target = "/m:rw,z" }), nop) },
		"веса": func() error {
			return d.Start(ctx, spec(func(s *pb.ModelSpec) { s.Weights.LocalPath = home + "/.ssh" }), nop)
		},
		"драфт": func() error {
			return d.Start(ctx, spec(func(s *pb.ModelSpec) { s.DraftWeights = &pb.WeightsSpec{SourceKind: "url", LocalPath: "/etc/x"} }), nop)
		},
		"образ": func() error { return d.Start(ctx, spec(func(s *pb.ModelSpec) { s.Image = "--privileged" }), nop) },
		"имя":   func() error { return d.Start(ctx, spec(func(s *pb.ModelSpec) { s.Name = "x --privileged" }), nop) },
		"env": func() error {
			_, err := d.EnvInstall(ctx, &pb.EnvInstallSpec{Image: "--privileged", Source: "pull"}, nop)
			return err
		},
		"загрузка": func() error {
			_, err := d.Weights(ctx, pb.Command_WEIGHTS_FETCH, &pb.WeightsOp{Fetch: &pb.WeightsSpec{SourceKind: "url", LocalPath: home + "/.ssh/authorized_keys"}}, nop)
			return err
		},
		"удаление": func() error {
			_, err := d.Weights(ctx, pb.Command_WEIGHTS_DELETE, &pb.WeightsOp{Roots: []string{home}, Path: secret}, nop)
			return err
		},
	} {
		if err := f(); err == nil || len(ran) > 0 {
			t.Errorf("%s: err=%v, выполнено: %v", name, err, ran)
		}
		ran = nil
	}
	if _, err := os.Stat(secret); err != nil {
		t.Error("файл удалён")
	}
	d.Health = func(context.Context, int32) bool { return true }
	if err := d.Start(ctx, spec(func(*pb.ModelSpec) {}), nop); err != nil || len(ran) == 0 {
		t.Errorf("обычная модель не запускается: %v", err)
	}
}
