package telemetry

import (
	"context"
	"errors"
	"testing"
)

const meminfo = `MemTotal:       127535056 kB
MemFree:        100000000 kB
MemAvailable:   120000000 kB
SwapTotal:       16777212 kB
SwapFree:        16777212 kB
`

// Вывод nvidia-smi на GB10: память GPU — [N/A] (unified memory).
const smiGB10 = "0, GPU-1234, NVIDIA GB10, 3, 41, [N/A], [N/A], 11.52, [N/A], 580.178.04, 12.1\n"

func TestParseMeminfo(t *testing.T) {
	m := ParseMeminfo([]byte(meminfo))
	if m.Total != 127535056*1024 || m.Available != 120000000*1024 || m.SwapTotal != m.SwapFree {
		t.Fatalf("%+v", m)
	}
}

func TestParseSMI(t *testing.T) {
	gs := ParseSMI([]byte(smiGB10))
	if len(gs) != 1 {
		t.Fatal(gs)
	}
	g := gs[0]
	if g.Name != "NVIDIA GB10" || g.ComputeCap != "12.1" || g.Driver != "580.178.04" || g.TempC != 41 ||
		g.MemTotal != 0 || g.PowerW != 12 || g.PowerLimitW != 0 || g.UtilPct != 3 {
		t.Fatalf("%+v", g)
	}
}

func fake() Source {
	return Source{
		ReadFile: func(string) ([]byte, error) { return []byte(meminfo), nil },
		Run: func(_ context.Context, name string, _ ...string) ([]byte, error) {
			if name == "nvidia-smi" {
				return []byte(smiGB10), nil
			}
			return nil, errors.New("no docker")
		},
	}
}

func TestCollectUnifiedMemory(t *testing.T) {
	ev := fake().Collect(context.Background(), "n1")
	total := int64(127535056 * 1024)
	used := total - 120000000*1024
	if ev.MemTotal != total || ev.MemUsed != used || ev.GpuMemTotal != total || ev.GpuFree != total-used {
		t.Fatalf("%+v", ev)
	}
	if len(ev.Gpus) != 1 || ev.Gpus[0].MemTotal != total || ev.GpuTempC != 41 {
		t.Fatalf("%+v", ev.Gpus)
	}
}

func TestCapabilities(t *testing.T) {
	c := fake().Capabilities(context.Background())
	if c.GpuCapability != "12.1" || c.DriverVersion != "580.178.04" || c.MemTotalBytes != 127535056*1024 || c.DockerVersion != "" {
		t.Fatalf("%+v", c)
	}
}

func TestSocTempMaxOfZones(t *testing.T) {
	zones := map[string]string{
		"/sys/class/thermal/thermal_zone0/temp": "37500\n",
		"/sys/class/thermal/thermal_zone1/temp": "40800\n",
		"/sys/class/thermal/thermal_zone2/temp": "garbage",
	}
	s := fake()
	s.Glob = func(string) ([]string, error) {
		return []string{"/sys/class/thermal/thermal_zone0/temp", "/sys/class/thermal/thermal_zone1/temp",
			"/sys/class/thermal/thermal_zone2/temp", "/sys/class/thermal/thermal_zone3/temp"}, nil
	}
	s.ReadFile = func(p string) ([]byte, error) {
		if v, ok := zones[p]; ok {
			return []byte(v), nil
		}
		if p == "/proc/meminfo" {
			return []byte(meminfo), nil
		}
		return nil, errors.New("nope")
	}
	if ev := s.Collect(context.Background(), "n1"); ev.SocTempC != 41 {
		t.Fatalf("soc %d", ev.SocTempC)
	}
	if fake().SocTempC() != 0 {
		t.Fatal("без Glob — 0")
	}
}

func TestParseProcStatAndCPUUtil(t *testing.T) {
	busy, total, ok := ParseProcStat([]byte("cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 2 3 4\n"))
	if !ok || busy != 200 || total != 1000 {
		t.Fatal(busy, total, ok)
	}
	stat := "cpu  100 0 100 700 100 0 0 0 0 0\n"
	s := Source{ReadFile: func(p string) ([]byte, error) {
		if p == "/proc/loadavg" {
			return []byte("3.25 2.00 1.00 2/300 123\n"), nil
		}
		return []byte(stat), nil
	}}
	if v := s.cpuUtil(); v != 0 {
		t.Fatal("первый отсчёт — 0", v)
	}
	stat = "cpu  400 0 100 800 100 0 0 0 0 0\n" // +300 busy, +400 всего
	if v := s.cpuUtil(); v != 75 {
		t.Fatal(v)
	}
	if s.load1() != 3.25 {
		t.Fatal(s.load1())
	}
}
