package runtime

import (
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

// PerfCPUs — производительные ядра узла для движков llama.cpp ("5-9,15-19" на GB10), PerfThreads — их число.
// Пусто — ядра однородные или отключено (DGX_AGENT_PERF_CORES=off). GB10: 10×Cortex-X925 3.9 ГГц + 10×A725 2.8 ГГц;
// пул потоков ggml (по умолчанию = все 20 ядер) синхронизируется после каждой операции на CPU (у qwen-flash —
// per_layer_token_embd на CPU), и шаг ждёт поток на медленном ядре: 2026-11-22 декод 43.5 → 49.5 tok/s
// с -t 10 + cpuset на X925. Только cpuset без -t (20 потоков на 10 ядер) давал 44.
var PerfCPUs string
var PerfThreads int

func init() {
	if strings.EqualFold(os.Getenv("DGX_AGENT_PERF_CORES"), "off") {
		return
	}
	PerfCPUs, PerfThreads = DetectPerfCPUs("/sys/devices/system/cpu")
}

// DetectPerfCPUs — ядра с максимальной cpuinfo_max_freq, если частоты различаются (big.LITTLE).
func DetectPerfCPUs(root string) (string, int) {
	paths, _ := filepath.Glob(filepath.Join(root, "cpu[0-9]*", "cpufreq", "cpuinfo_max_freq"))
	freq := map[int]int64{}
	var top int64
	for _, p := range paths {
		n, err := strconv.Atoi(strings.TrimPrefix(filepath.Base(filepath.Dir(filepath.Dir(p))), "cpu"))
		if err != nil {
			continue
		}
		b, err := os.ReadFile(p)
		if err != nil {
			continue
		}
		f, err := strconv.ParseInt(strings.TrimSpace(string(b)), 10, 64)
		if err != nil {
			continue
		}
		freq[n] = f
		if f > top {
			top = f
		}
	}
	var fast []int
	for n, f := range freq {
		if f == top {
			fast = append(fast, n)
		}
	}
	if len(fast) == 0 || len(fast) == len(freq) {
		return "", 0
	}
	sort.Ints(fast)
	return cpuList(fast), len(fast)
}

// cpuList — [5 6 7 9] → "5-7,9".
func cpuList(c []int) string {
	var parts []string
	for i := 0; i < len(c); {
		j := i
		for j+1 < len(c) && c[j+1] == c[j]+1 {
			j++
		}
		if i == j {
			parts = append(parts, strconv.Itoa(c[i]))
		} else {
			parts = append(parts, strconv.Itoa(c[i])+"-"+strconv.Itoa(c[j]))
		}
		i = j + 1
	}
	return strings.Join(parts, ",")
}

// hasThreadsArg — пользователь сам задал потоки/ядра в extra_args: тогда агент их не трогает.
func hasThreadsArg(extra []string) bool {
	for _, a := range extra {
		k, _, _ := strings.Cut(a, "=")
		switch k {
		case "-t", "--threads", "-tb", "--threads-batch", "-C", "--cpu-mask", "-Cr", "--cpu-range":
			return true
		}
	}
	return false
}
