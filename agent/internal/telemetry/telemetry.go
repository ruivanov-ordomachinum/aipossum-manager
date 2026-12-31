// Package telemetry собирает метрики узла: /proc/meminfo, statfs, nvidia-smi (GB10: unified memory,
// поля памяти GPU часто [N/A] — тогда память GPU = память ОС, ADR-001 §6).
package telemetry

import (
	"bufio"
	"bytes"
	"context"
	"math"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

type MemInfo struct{ Total, Available, SwapTotal, SwapFree int64 }

// ParseMeminfo разбирает /proc/meminfo (значения в kB).
func ParseMeminfo(b []byte) MemInfo {
	var m MemInfo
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
		v *= 1024
		switch strings.TrimSuffix(f[0], ":") {
		case "MemTotal":
			m.Total = v
		case "MemAvailable":
			m.Available = v
		case "SwapTotal":
			m.SwapTotal = v
		case "SwapFree":
			m.SwapFree = v
		}
	}
	return m
}

type GPU struct {
	Index               int32
	UUID, Name          string
	UtilPct             float64
	TempC               int32
	MemUsed, MemTotal   int64 // байты; 0 если [N/A]
	PowerW, PowerLimitW int32
	Driver, ComputeCap  string
}

// SmiQuery — поля для nvidia-smi --query-gpu, порядок важен для ParseSMI.
const SmiQuery = "index,uuid,name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw,power.limit,driver_version,compute_cap"

func num(s string) (float64, bool) {
	s = strings.TrimSpace(s)
	v, err := strconv.ParseFloat(s, 64)
	return v, err == nil
}

// ParseSMI разбирает csv,noheader,nounits; значения "[N/A]" дают 0.
func ParseSMI(out []byte) []GPU {
	var gs []GPU
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		f := strings.Split(line, ",")
		if len(f) < 11 {
			continue
		}
		for i := range f {
			f[i] = strings.TrimSpace(f[i])
		}
		g := GPU{UUID: f[1], Name: f[2], Driver: f[9], ComputeCap: f[10]}
		if v, ok := num(f[0]); ok {
			g.Index = int32(v)
		}
		if v, ok := num(f[3]); ok {
			g.UtilPct = v
		}
		if v, ok := num(f[4]); ok {
			g.TempC = int32(v)
		}
		if v, ok := num(f[5]); ok {
			g.MemUsed = int64(v) << 20
		}
		if v, ok := num(f[6]); ok {
			g.MemTotal = int64(v) << 20
		}
		if v, ok := num(f[7]); ok {
			g.PowerW = int32(v + 0.5)
		}
		if v, ok := num(f[8]); ok {
			g.PowerLimitW = int32(v + 0.5)
		}
		gs = append(gs, g)
	}
	return gs
}

// Source — источники данных; подменяются в тестах.
type Source struct {
	ReadFile func(string) ([]byte, error)
	Run      func(ctx context.Context, name string, args ...string) ([]byte, error)
	DiskPath string
	// ManagedBytes — бюджеты запущенных моделей; остальная занятая память — «чужая» (прототип и пр.).
	ManagedBytes func(ctx context.Context) int64
	// Glob — поиск thermal zones; nil → температура SoC не собирается.
	Glob func(pattern string) ([]string, error)
}

// SocTempC — максимум по /sys/class/thermal/thermal_zone*/temp (м°C). На GB10 все зоны — acpitz
// (по типу CPU/SoC не отличить), поэтому берётся максимум по всем; 0 — зон нет.
func (s Source) SocTempC() int32 {
	if s.Glob == nil {
		return 0
	}
	zones, _ := s.Glob("/sys/class/thermal/thermal_zone*/temp")
	var best int64
	for _, z := range zones {
		b, err := s.ReadFile(z)
		if err != nil {
			continue
		}
		if v, err := strconv.ParseInt(strings.TrimSpace(string(b)), 10, 64); err == nil && v > best && v < 200000 {
			best = v
		}
	}
	return int32((best + 500) / 1000)
}

func runCmd(ctx context.Context, name string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	return exec.CommandContext(ctx, name, args...).Output()
}

func Default(read func(string) ([]byte, error)) Source {
	return Source{ReadFile: read, Run: runCmd, DiskPath: "/", Glob: filepath.Glob}
}

func (s Source) gpus(ctx context.Context) []GPU {
	out, err := s.Run(ctx, "nvidia-smi", "--query-gpu="+SmiQuery, "--format=csv,noheader,nounits")
	if err != nil {
		return nil
	}
	return ParseSMI(out)
}

func (s Source) mem() MemInfo {
	b, err := s.ReadFile("/proc/meminfo")
	if err != nil {
		return MemInfo{}
	}
	return ParseMeminfo(b)
}

func (s Source) Capabilities(ctx context.Context) *pb.Capabilities {
	c := &pb.Capabilities{MemTotalBytes: s.mem().Total}
	if gs := s.gpus(ctx); len(gs) > 0 {
		c.GpuName, c.GpuCapability, c.DriverVersion = gs[0].Name, gs[0].ComputeCap, gs[0].Driver
	}
	if out, err := s.Run(ctx, "docker", "version", "--format", "{{.Server.Version}}"); err == nil {
		c.DockerVersion = strings.TrimSpace(string(out))
	}
	return c
}

// ParseProcStat — суммарные (busy, total) тики строки "cpu" из /proc/stat (idle+iowait — простой).
func ParseProcStat(b []byte) (busy, total uint64, ok bool) {
	line, _, _ := strings.Cut(string(b), "\n")
	f := strings.Fields(line)
	if len(f) < 5 || f[0] != "cpu" {
		return 0, 0, false
	}
	for i, x := range f[1:] {
		v, err := strconv.ParseUint(x, 10, 64)
		if err != nil {
			return 0, 0, false
		}
		if i >= 8 { // guest, guest_nice уже учтены в user/nice
			break
		}
		total += v
		if i != 3 && i != 4 { // idle, iowait
			busy += v
		}
	}
	return busy, total, true
}

var cpuPrev struct {
	sync.Mutex
	busy, total uint64
}

// cpuUtil — % загрузки CPU с прошлого вызова (первый вызов — 0).
func (s Source) cpuUtil() float64 {
	b, err := s.ReadFile("/proc/stat")
	if err != nil {
		return 0
	}
	busy, total, ok := ParseProcStat(b)
	if !ok {
		return 0
	}
	cpuPrev.Lock()
	defer cpuPrev.Unlock()
	db, dt := busy-cpuPrev.busy, total-cpuPrev.total
	first := cpuPrev.total == 0 || total < cpuPrev.total
	cpuPrev.busy, cpuPrev.total = busy, total
	if first || dt == 0 {
		return 0
	}
	return math.Round(float64(db)/float64(dt)*1000) / 10
}

func (s Source) load1() float64 {
	b, err := s.ReadFile("/proc/loadavg")
	if err != nil {
		return 0
	}
	f := strings.Fields(string(b))
	if len(f) == 0 {
		return 0
	}
	v, _ := strconv.ParseFloat(f[0], 64)
	return v
}

func (s Source) Collect(ctx context.Context, nodeID string) *pb.TelemetryEvent {
	m := s.mem()
	ev := &pb.TelemetryEvent{
		TsMs: time.Now().UnixMilli(), NodeId: nodeID,
		MemTotal: m.Total, MemUsed: m.Total - m.Available, SwapUsed: m.SwapTotal - m.SwapFree,
		MemUsedUnmanaged: m.Total - m.Available, SocTempC: s.SocTempC(),
		CpuUtilPct: s.cpuUtil(), Load1: s.load1(),
	}
	if s.ManagedBytes != nil {
		ev.MemUsedUnmanaged = max(0, ev.MemUsedUnmanaged-s.ManagedBytes(ctx))
	}
	var st syscall.Statfs_t
	if s.DiskPath != "" && syscall.Statfs(s.DiskPath, &st) == nil {
		ev.DiskTotal = int64(st.Blocks) * int64(st.Bsize)
		ev.DiskUsed = ev.DiskTotal - int64(st.Bavail)*int64(st.Bsize)
	}
	for _, g := range s.gpus(ctx) {
		total, used := g.MemTotal, g.MemUsed
		if total == 0 { // GB10: unified memory
			total, used = m.Total, m.Total-m.Available
		}
		ev.Gpus = append(ev.Gpus, &pb.GpuInfo{Index: g.Index, Uuid: g.UUID, Name: g.Name,
			MemFree: total - used, MemTotal: total, TempC: g.TempC})
		if g.Index == 0 {
			ev.GpuUtilPct, ev.GpuTempC, ev.PowerW, ev.PowerLimitW = g.UtilPct, g.TempC, g.PowerW, g.PowerLimitW
			ev.GpuMemUsed, ev.GpuMemTotal, ev.GpuFree = used, total, total-used
		}
	}
	return ev
}
