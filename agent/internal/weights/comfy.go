package weights

import (
	"encoding/json"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

// Модели ComfyUI: <comfyDir>/<категория>/[подпапки/]<файл>. Категория — папка первого уровня (checkpoints, loras,
// vae, diffusion_models, text_encoders…); запись — файл модели. Скрытые папки (.cache от `hf download`) и
// недокачанные .part пропускаются. Сохранённые workflows (<comfyDir>/../user/*/workflows/*.json) разбираются,
// чтобы показать, какие модели они используют и какие объявляют со ссылкой для загрузки.

const (
	comfyMaxDepth     = 5
	maxWorkflows      = 500
	maxWorkflowBytes  = 20 << 20
	maxWorkflowModels = 200
)

var comfyExt = map[string]bool{".safetensors": true, ".sft": true, ".ckpt": true, ".pt": true, ".pt2": true,
	".pth": true, ".bin": true, ".gguf": true, ".onnx": true}

// IsComfyModel — имя файла модели ComfyUI (по расширению, как folder_paths.supported_pt_extensions).
func IsComfyModel(name string) bool { return comfyExt[strings.ToLower(filepath.Ext(name))] }

func scanComfy(dir string, add func(*pb.WeightsEntry) bool) {
	_ = filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			if d != nil && d.IsDir() && p != dir {
				return filepath.SkipDir
			}
			return nil
		}
		if p == dir {
			return nil
		}
		rel, _ := filepath.Rel(dir, p)
		parts := strings.Split(rel, string(filepath.Separator))
		if d.IsDir() {
			if strings.HasPrefix(d.Name(), ".") || len(parts) > comfyMaxDepth {
				return filepath.SkipDir
			}
			return nil
		}
		if len(parts) < 2 || !IsComfyModel(d.Name()) { // файлы в корне models/ — не модели категории
			return nil
		}
		fi, err := os.Stat(p) // симлинк на файл — размер цели (удалять такую запись Delete откажется)
		if err != nil || !fi.Mode().IsRegular() {
			return nil
		}
		if !add(&pb.WeightsEntry{Path: p, Kind: "comfy", Category: parts[0], SizeBytes: fi.Size(), Complete: true,
			MtimeMs: fi.ModTime().UnixMilli(), Format: strings.TrimPrefix(strings.ToLower(filepath.Ext(p)), ".")}) {
			return fs.SkipAll
		}
		return nil
	})
}

// comfyWorkflows — сохранённые workflows ComfyUI рядом с каталогом моделей: <comfyDir>/../user/<кто>/workflows.
func comfyWorkflows(dir string) []*pb.ComfyWorkflow {
	users, _ := filepath.Glob(filepath.Join(filepath.Dir(dir), "user", "*", "workflows"))
	var out []*pb.ComfyWorkflow
	for _, wd := range users {
		_ = filepath.WalkDir(wd, func(p string, d fs.DirEntry, err error) error {
			if err != nil || len(out) >= maxWorkflows {
				return nil
			}
			if d.IsDir() {
				if p != wd && strings.HasPrefix(d.Name(), ".") {
					return filepath.SkipDir
				}
				return nil
			}
			if !strings.HasSuffix(strings.ToLower(d.Name()), ".json") || !d.Type().IsRegular() {
				return nil
			}
			if fi, e := d.Info(); e != nil || fi.Size() > maxWorkflowBytes {
				return nil
			}
			b, e := os.ReadFile(p)
			if e != nil {
				return nil
			}
			uses, models, e := WorkflowRefs(b)
			if e != nil {
				return nil
			}
			rel, _ := filepath.Rel(filepath.Dir(filepath.Dir(wd)), p) // <кто>/workflows/<файл>
			out = append(out, &pb.ComfyWorkflow{Name: filepath.ToSlash(rel), Uses: uses, Models: models})
			return nil
		})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out
}

// WorkflowRefs — какие файлы моделей упоминает workflow (формат UI, включая подграфы): строки с расширением
// модели в widgets_values и properties.models[] {name, directory, url} — последнее ComfyUI использует для
// «скачать недостающие модели».
func WorkflowRefs(b []byte) ([]string, []*pb.ComfyModelRef, error) {
	var root any
	if err := json.Unmarshal(b, &root); err != nil {
		return nil, nil, err
	}
	if _, ok := root.(map[string]any); !ok {
		return nil, nil, fmt.Errorf("не workflow")
	}
	uses := map[string]bool{}
	seenModel := map[string]bool{}
	var models []*pb.ComfyModelRef
	addUse := func(s string) {
		s = strings.TrimSpace(strings.ReplaceAll(s, "\\", "/"))
		if s != "" && !strings.Contains(s, "\n") && len(s) < 512 && IsComfyModel(s) && len(uses) < maxWorkflowModels {
			uses[s] = true
		}
	}
	var walk func(v any)
	walk = func(v any) {
		switch x := v.(type) {
		case map[string]any:
			if wv, ok := x["widgets_values"]; ok {
				strs(wv, addUse)
			}
			if props, ok := x["properties"].(map[string]any); ok {
				if ms, ok := props["models"].([]any); ok {
					for _, m := range ms {
						mm, ok := m.(map[string]any)
						if !ok {
							continue
						}
						name, _ := mm["name"].(string)
						dir, _ := mm["directory"].(string)
						u, _ := mm["url"].(string)
						key := dir + "/" + name
						if name == "" || seenModel[key] || len(models) >= maxWorkflowModels {
							continue
						}
						seenModel[key] = true
						addUse(name)
						models = append(models, &pb.ComfyModelRef{Name: name, Directory: dir, Url: u})
					}
				}
			}
			for k, c := range x {
				if k != "widgets_values" {
					walk(c)
				}
			}
		case []any:
			for _, c := range x {
				walk(c)
			}
		}
	}
	walk(root)
	out := make([]string, 0, len(uses))
	for u := range uses {
		out = append(out, u)
	}
	sort.Strings(out)
	return out, models, nil
}

// strs — строковые значения виджетов (список или объект у некоторых узлов).
func strs(v any, f func(string)) {
	switch x := v.(type) {
	case string:
		f(x)
	case []any:
		for _, c := range x {
			strs(c, f)
		}
	case map[string]any:
		for _, c := range x {
			strs(c, f)
		}
	}
}

// DeleteComfy удаляет файл модели ComfyUI: обычный файл (не симлинк) с расширением модели внутри папки
// категории под comfyDir, вместе с отметкой загрузки <файл>.dgx-ok.
func DeleteComfy(comfyDir, path string) error {
	dir := filepath.Clean(comfyDir)
	p := filepath.Clean(path)
	if comfyDir == "" || !filepath.IsAbs(dir) || !filepath.IsAbs(p) || p != path {
		return fmt.Errorf("путь должен быть абсолютным и нормализованным: %q", path)
	}
	rel, err := filepath.Rel(dir, p)
	if err != nil || strings.HasPrefix(rel, "..") || !strings.Contains(rel, string(filepath.Separator)) {
		return fmt.Errorf("%s — не файл модели в папке категории ComfyUI", p)
	}
	if !IsComfyModel(p) {
		return fmt.Errorf("%s — не файл модели ComfyUI", p)
	}
	fi, err := os.Lstat(p)
	if err != nil {
		return err
	}
	if !fi.Mode().IsRegular() {
		return fmt.Errorf("%s — не обычный файл (симлинк?), не удаляю", p)
	}
	if err := os.Remove(p); err != nil {
		return err
	}
	_ = os.Remove(p + ".dgx-ok")
	return nil
}

// UnderComfy — путь внутри каталога моделей ComfyUI.
func UnderComfy(comfyDir, path string) bool {
	if comfyDir == "" {
		return false
	}
	d := filepath.Clean(comfyDir)
	return filepath.IsAbs(d) && strings.HasPrefix(filepath.Clean(path), d+string(filepath.Separator))
}
