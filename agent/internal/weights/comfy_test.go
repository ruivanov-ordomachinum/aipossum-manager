package weights

import (
	"context"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

func write(t *testing.T, p, s string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(s), 0o644); err != nil {
		t.Fatal(err)
	}
}

const wf = `{"nodes":[
 {"type":"UNETLoader","widgets_values":["wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors","default"],
  "properties":{"models":[{"name":"wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors","directory":"diffusion_models",
   "url":"https://huggingface.co/Comfy-Org/Wan_2.2/resolve/main/split_files/diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors"}]}},
 {"type":"LoraLoader","widgets_values":["wan\\lightx2v.safetensors",1.0,1.0]},
 {"type":"CLIPTextEncode","widgets_values":["a cat, 4k"]}],
 "definitions":{"subgraphs":[{"nodes":[{"type":"VAELoader","widgets_values":["wan_2.1_vae.safetensors"]}]}]}}`

func TestComfyScanWorkflowsDelete(t *testing.T) {
	home := t.TempDir()
	root := filepath.Join(home, "models")             // корень весов LLM
	comfy := filepath.Join(home, "ComfyUI", "models") // модели ComfyUI — НЕ под корнем
	inner := filepath.Join(root, "comfyui")           // и второй вариант: под корнем (не должен стать «каталогом модели»)
	write(t, filepath.Join(root, "llm", "config.json"), "{}")
	write(t, filepath.Join(comfy, "diffusion_models", "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors"), "12345")
	write(t, filepath.Join(comfy, "loras", "wan", "lightx2v.safetensors"), "12")
	write(t, filepath.Join(comfy, "vae", "x.safetensors.part"), "1")                   // недокачан — не запись
	write(t, filepath.Join(comfy, "diffusion_models", ".cache", "h.safetensors"), "1") // скрытая — нет
	write(t, filepath.Join(comfy, "put_checkpoints_here"), "")                         // файл в корне — нет
	write(t, filepath.Join(comfy, "..", "user", "default", "workflows", "wan.json"), wf)
	write(t, filepath.Join(comfy, "..", "user", "default", "workflows", "broken.json"), "{")
	write(t, filepath.Join(inner, "vae", "v.safetensors"), "1")

	inv := ScanAll([]string{root}, filepath.Join(root, "hub"), comfy)
	got := map[string]string{}
	for _, e := range inv.Entries {
		got[strings.TrimPrefix(e.Path, home+"/")] = e.Kind + ":" + e.Category
	}
	want := map[string]string{
		"models/llm": "dir:",
		"ComfyUI/models/diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors": "comfy:diffusion_models",
		"ComfyUI/models/loras/wan/lightx2v.safetensors":                                    "comfy:loras",
		"models/comfyui/vae": "dir:", // без comfy_dir=inner — обычный каталог с safetensors
	}
	for k, v := range want {
		if got[k] != v {
			t.Errorf("%s: %q, want %q (all %v)", k, got[k], v, got)
		}
	}
	if len(got) != len(want) {
		t.Errorf("лишние записи: %v", got)
	}
	if len(inv.ComfyWorkflows) != 1 || inv.ComfyWorkflows[0].Name != "default/workflows/wan.json" {
		t.Fatalf("workflows: %v", inv.ComfyWorkflows)
	}
	w := inv.ComfyWorkflows[0]
	if strings.Join(w.Uses, ",") != "wan/lightx2v.safetensors,wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors,wan_2.1_vae.safetensors" {
		t.Errorf("uses: %v", w.Uses)
	}
	if len(w.Models) != 1 || w.Models[0].Directory != "diffusion_models" || !strings.HasPrefix(w.Models[0].Url, "https://") {
		t.Errorf("models: %v", w.Models)
	}

	// comfy_dir под корнем: папки категорий не попадают в записи "dir"
	inv = ScanAll([]string{root}, filepath.Join(root, "hub"), inner)
	for _, e := range inv.Entries {
		if e.Kind == "dir" && strings.HasPrefix(e.Path, inner) {
			t.Errorf("каталог ComfyUI как модель: %s", e.Path)
		}
	}

	// удаление: только файл модели внутри категории, не симлинк, не каталог
	f := filepath.Join(comfy, "loras", "wan", "lightx2v.safetensors")
	write(t, f+".dgx-ok", "ok")
	link := filepath.Join(comfy, "loras", "link.safetensors")
	_ = os.Symlink(f, link)
	for _, bad := range []string{filepath.Join(comfy, "loras"), filepath.Join(comfy, "put_checkpoints_here"), link,
		filepath.Join(comfy, "..", "user", "default", "workflows", "wan.json"), comfy + "/../x.safetensors"} {
		if err := DeleteComfy(comfy, bad); err == nil {
			t.Errorf("удалил %s", bad)
		}
	}
	if err := DeleteComfy(comfy, f); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(f + ".dgx-ok"); err == nil {
		t.Error("маркер не удалён")
	}
	if !UnderComfy(comfy, f) || UnderComfy(comfy, comfy) || UnderComfy("", f) {
		t.Error("UnderComfy")
	}
}

// hf file из подкаталога репозитория ложится ровно в local_path (раньше — <dir>/<подкаталог>/<файл>).
func TestFetchNestedFileFlat(t *testing.T) {
	h := &fakeHF{files: map[string][]byte{"split_files/vae/wan_2.1_vae.safetensors": []byte("vae")}, broken: map[string]bool{}}
	srv := httptest.NewServer(h)
	defer srv.Close()
	dst := filepath.Join(t.TempDir(), "vae", "wan_2.1_vae.safetensors")
	w := &pb.WeightsSpec{SourceKind: "hf", HfRepo: "Comfy-Org/Wan", HfRevision: "main", HfMode: "file",
		HfFile: "split_files/vae/wan_2.1_vae.safetensors", LocalPath: dst}
	if err := fetcher(srv).Ensure(context.Background(), w, nil); err != nil {
		t.Fatal(err)
	}
	if b, err := os.ReadFile(dst); err != nil || string(b) != "vae" {
		t.Fatalf("%q %v", b, err)
	}
	if _, err := os.Stat(dst + ".dgx-ok"); err != nil {
		t.Fatal("нет маркера")
	}
}

// url с выбранным токеном (Civitai) — Bearer уходит; без токена — нет.
func TestURLToken(t *testing.T) {
	h := &fakeHF{files: map[string][]byte{"m.safetensors": []byte("m")}, token: "civ", broken: map[string]bool{}}
	srv := httptest.NewServer(h)
	defer srv.Close()
	dir := t.TempDir()
	u := &pb.WeightsSpec{SourceKind: "url", Url: srv.URL + "/x/resolve/main/m.safetensors", LocalPath: filepath.Join(dir, "a", "m.safetensors")}
	if err := fetcher(srv).Ensure(context.Background(), u, nil); err == nil {
		t.Fatal("без токена скачал")
	}
	u.HfToken = "civ"
	u.LocalPath = filepath.Join(dir, "b", "m.safetensors")
	if err := fetcher(srv).Ensure(context.Background(), u, nil); err != nil {
		t.Fatal(err)
	}
}
