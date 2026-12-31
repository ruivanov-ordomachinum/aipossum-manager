package runtime

import (
	"bufio"
	"bytes"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
	"golang.org/x/sys/unix"
)

// GB10 (unified memory): CUDA при создании контекста и аллокациях берёт только по-настоящему свободную память
// (MemFree), страничный кэш ей не отдаётся — после скачивания весов MemAvailable большой, а запуск падает с
// «CUDA error: out of memory» на первом же вызове. Перед запуском агент вытесняет из кэша файлы весов модели
// (posix_fadvise DONTNEED — без root), а если и этого мало, отказывает с понятной причиной.

// MemFree — MemFree и Cached из /proc/meminfo, байты.
func MemFree() (free, cached int64, ok bool) {
	b, err := os.ReadFile("/proc/meminfo")
	if err != nil {
		return 0, 0, false
	}
	return parseFree(b)
}

func parseFree(b []byte) (free, cached int64, ok bool) {
	sc := bufio.NewScanner(bytes.NewReader(b))
	for sc.Scan() {
		f := strings.Fields(sc.Text())
		if len(f) < 2 {
			continue
		}
		v, err := strconv.ParseInt(f[1], 10, 64)
		if err != nil {
			continue
		}
		switch f[0] {
		case "MemFree:":
			free, ok = v*1024, true
		case "Cached:":
			cached = v * 1024
		}
	}
	return free, cached, ok
}

// EvictCache вытесняет из страничного кэша файлы под каталогами (симлинки не раскрываются, до maxFiles файлов).
func EvictCache(dirs []string) {
	const maxFiles = 200000
	// грязные страницы (только что скопированные rsync/docker load веса) FADV_DONTNEED не сбрасывает — сначала на диск
	unix.Sync()
	n := 0
	for _, d := range dirs {
		_ = filepath.WalkDir(d, func(p string, e fs.DirEntry, err error) error {
			if err != nil || n >= maxFiles {
				return nil
			}
			if !e.Type().IsRegular() {
				return nil
			}
			n++
			if f, err := os.Open(p); err == nil {
				_ = unix.Fadvise(int(f.Fd()), 0, 0, unix.FADV_DONTNEED)
				_ = f.Close()
			}
			return nil
		})
	}
}

// cacheDirs — что вытеснять перед запуском: веса и драфт модели, ro-монтирования, весь кэш hub (там всё скачанное).
func cacheDirs(spec *pb.ModelSpec) []string {
	var out []string
	add := func(p string) {
		if p == "" || !filepath.IsAbs(p) {
			return
		}
		if fi, err := os.Stat(p); err == nil && !fi.IsDir() {
			p = filepath.Dir(p)
		}
		if i := strings.Index(p, "/hub/"); i > 0 {
			p = p[:i+len("/hub")]
		}
		for _, x := range out {
			if x == p || strings.HasPrefix(p, x+"/") {
				return
			}
		}
		out = append(out, p)
	}
	add(spec.GetWeights().GetLocalPath())
	add(spec.GetDraftWeights().GetLocalPath())
	for _, m := range spec.GetMounts() {
		if m.ReadOnly {
			add(m.Source)
		}
	}
	return out
}

func gib(n int64) string { return fmt.Sprintf("%.1f GiB", float64(n)/(1<<30)) }

// ensureFree — перед docker run: MemFree ≥ бюджета модели, иначе вытеснить кэш весов и проверить снова.
func (d *Docker) ensureFree(spec *pb.ModelSpec, progress func(uint32, string)) error {
	if d.MemFree == nil || spec.BudgetBytes <= 0 {
		return nil
	}
	free, _, ok := d.MemFree()
	if !ok || free >= spec.BudgetBytes {
		return nil
	}
	progress(2, fmt.Sprintf("свободно %s из нужных %s — освобождаю страничный кэш весов", gib(free), gib(spec.BudgetBytes)))
	if d.Evict != nil {
		d.Evict(cacheDirs(spec))
	}
	free, cached, ok := d.MemFree()
	if !ok || free >= spec.BudgetBytes {
		return nil
	}
	// кэша самой модели мало — вытесняем кэш всех весов узла (другие модели, скачанное, скопированное rsync).
	// Файлы работающих моделей не страдают: страницы, отображённые процессом (mmap), FADV_DONTNEED не трогает
	if d.Evict != nil && len(spec.GetEvictDirs()) > 0 {
		progress(2, fmt.Sprintf("свободно %s из нужных %s — освобождаю страничный кэш всех весов узла", gib(free), gib(spec.BudgetBytes)))
		d.Evict(spec.GetEvictDirs())
		if free, cached, ok = d.MemFree(); !ok || free >= spec.BudgetBytes {
			return nil
		}
	}
	return fmt.Errorf("на узле по-настоящему свободно %s, а модели нужно %s (веса + KV + накладные); страничный кэш "+
		"занимает %s — CUDA на GB10 его не использует. Освободите кэш на узле: "+
		"sync && echo 3 | sudo tee /proc/sys/vm/drop_caches — или остановите другую модель", gib(free),
		gib(spec.BudgetBytes), gib(cached))
}
