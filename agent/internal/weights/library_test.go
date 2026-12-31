package weights

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func mk(t *testing.T, p string, size int) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, make([]byte, size), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestScanAndDelete(t *testing.T) {
	root := t.TempDir()
	hub := filepath.Join(root, "hub")
	mk(t, filepath.Join(root, "vllm/ornith/config.json"), 10)
	mk(t, filepath.Join(root, "vllm/ornith/model.safetensors"), 100)
	mk(t, filepath.Join(root, "vllm/ornith/sub/config.json"), 1) // внутри записи — не отдельная запись
	mk(t, filepath.Join(root, "gguf/q/m-00001-of-00002.gguf"), 30)
	mk(t, filepath.Join(root, "gguf/q/m-00002-of-00002.gguf"), 20)
	mk(t, filepath.Join(root, "gguf/single.gguf"), 5)
	mk(t, filepath.Join(hub, "Qwen--Qwen3-0.6B@main/config.json"), 7)
	mk(t, filepath.Join(hub, "Qwen--Qwen3-0.6B@main/.dgx-complete"), 1)
	mk(t, filepath.Join(hub, "org--m@abc/x.safetensors.part"), 9) // недокачан
	mk(t, filepath.Join(hub, "url/0123abcd/w.gguf"), 4)
	mk(t, filepath.Join(hub, "url/0123abcd/w.gguf.dgx-ok"), 1)
	mk(t, filepath.Join(root, ".cache/x/config.json"), 1) // скрытые каталоги пропускаются
	mk(t, filepath.Join(root, "notes/readme.txt"), 1)

	inv := Scan([]string{root}, hub)
	got := map[string]string{}
	for _, e := range inv.Entries {
		rel, _ := filepath.Rel(root, e.Path)
		got[rel] = e.Kind + ":" + e.Format + ":" + map[bool]string{true: "ok", false: "part"}[e.Complete] + ":" +
			e.Repo + "@" + e.Revision
		switch rel {
		case "vllm/ornith":
			if e.SizeBytes != 111 {
				t.Fatal(e.SizeBytes)
			}
		case "gguf/q/m-00001-of-00002.gguf":
			if e.SizeBytes != 50 {
				t.Fatal(e.SizeBytes)
			}
		}
	}
	want := map[string]string{
		"vllm/ornith":                  "dir:safetensors:ok:@",
		"gguf/q/m-00001-of-00002.gguf": "gguf:gguf:ok:@",
		"gguf/single.gguf":             "gguf:gguf:ok:@",
		"hub/Qwen--Qwen3-0.6B@main":    "hf:other:ok:Qwen/Qwen3-0.6B@main",
		"hub/org--m@abc":               "hf:other:part:org/m@abc",
		"hub/url/0123abcd/w.gguf":      "url:gguf:ok:@",
	}
	if len(got) != len(want) {
		t.Fatalf("%v", got)
	}
	for k, v := range want {
		if got[k] != v {
			t.Fatalf("%s: %q, want %q (all %v)", k, got[k], v, got)
		}
	}

	for _, bad := range []string{root, hub, filepath.Join(hub, "url"), "/etc/passwd", filepath.Join(root, "notes"),
		root + "/vllm/../vllm/ornith", filepath.Join(root, "notes/readme.txt")} {
		if err := Delete([]string{root}, hub, bad); err == nil {
			t.Fatalf("удалил %s", bad)
		}
	}
	for _, p := range []string{"vllm/ornith", "gguf/q/m-00001-of-00002.gguf", "hub/url/0123abcd/w.gguf", "hub/org--m@abc"} {
		if err := Delete([]string{root}, hub, filepath.Join(root, p)); err != nil {
			t.Fatal(p, err)
		}
	}
	left := Scan([]string{root}, hub)
	var names []string
	for _, e := range left.Entries {
		rel, _ := filepath.Rel(root, e.Path)
		names = append(names, rel)
	}
	if strings.Join(names, ",") != "gguf/single.gguf,hub/Qwen--Qwen3-0.6B@main" {
		t.Fatal(names)
	}
	if _, err := os.Stat(filepath.Join(root, "gguf/q/m-00002-of-00002.gguf")); !os.IsNotExist(err) {
		t.Fatal("второй шард остался")
	}
}

func TestScanHubGGUFFiles(t *testing.T) {
	root := t.TempDir()
	hub := filepath.Join(root, "hub")
	d := filepath.Join(hub, "org--Coder-GGUF@main")
	mk(t, filepath.Join(d, "IQ2_XXS/m-00001-of-00002.gguf"), 3)
	mk(t, filepath.Join(d, "IQ2_XXS/m-00002-of-00002.gguf"), 3)
	mk(t, filepath.Join(d, "Q4/m.gguf"), 3)
	mk(t, filepath.Join(d, "mmproj-F16.gguf"), 1)
	mk(t, filepath.Join(d, ".cache/x.gguf"), 1)
	mk(t, filepath.Join(d, ".dgx-complete"), 1)
	inv := Scan([]string{root}, hub)
	if len(inv.Entries) != 1 || inv.Entries[0].Kind != "hf" {
		t.Fatalf("%v", inv.Entries)
	}
	got := strings.Join(inv.Entries[0].GgufFiles, ",")
	want := filepath.Join(d, "IQ2_XXS/m-00001-of-00002.gguf") + "," + filepath.Join(d, "Q4/m.gguf")
	if got != want {
		t.Fatalf("%s, want %s", got, want)
	}
}
