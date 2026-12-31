package weights

import (
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"time"

	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

// Библиотека весов: что лежит на узле под разрешёнными корнями (mount_allowed_roots) и в кэше hub.
// Запись — каталог модели (config.json / *.safetensors), каталог кэша HF ({owner}--{name}@{rev}),
// файл кэша URL (hub/url/{hash}/{file}) или файл .gguf (первый шард, размер — всех шардов).

const (
	MaxEntries = 2000
	maxDepth   = 6
)

var (
	libShardRe = regexp.MustCompile(`^(.*)-(\d{5})-of-(\d{5})\.gguf$`)
	hubDirRe   = regexp.MustCompile(`^([A-Za-z0-9][A-Za-z0-9._-]*)--([A-Za-z0-9][A-Za-z0-9._-]*)@(.+)$`)
)

// Scan обходит корни (симлинки не раскрывает) и возвращает записи библиотеки.
func Scan(roots []string, cacheDir string) *pb.WeightsInventory { return ScanAll(roots, cacheDir, "") }

// ScanAll — Scan и модели ComfyUI (comfyDir/<категория>/…, см. comfy.go); каталог ComfyUI в общем обходе
// корней пропускается, даже если лежит под ними — иначе папка категории выглядела бы «каталогом модели».
func ScanAll(roots []string, cacheDir, comfyDir string) *pb.WeightsInventory {
	inv := &pb.WeightsInventory{ScannedAtMs: time.Now().UnixMilli()}
	comfy := ""
	if comfyDir != "" && filepath.IsAbs(comfyDir) {
		comfy = filepath.Clean(comfyDir)
	}
	seen := map[string]bool{}
	add := func(e *pb.WeightsEntry) bool {
		if seen[e.Path] {
			return true
		}
		if len(inv.Entries) >= MaxEntries {
			inv.Truncated = true
			return false
		}
		seen[e.Path] = true
		inv.Entries = append(inv.Entries, e)
		return true
	}
	cache := filepath.Clean(cacheDir)
	walkRoots := append([]string{}, roots...)
	if cacheDir != "" {
		walkRoots = append(walkRoots, cache)
	}
	for _, root := range walkRoots {
		root = filepath.Clean(root)
		if !filepath.IsAbs(root) || (comfy != "" && (root == comfy || strings.HasPrefix(root, comfy+string(filepath.Separator)))) {
			continue
		}
		_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
			if err != nil || inv.Truncated {
				if d != nil && d.IsDir() && p != root {
					return filepath.SkipDir
				}
				return nil
			}
			rel, _ := filepath.Rel(root, p)
			depth := strings.Count(rel, string(filepath.Separator)) + 1
			if d.IsDir() {
				if p == root {
					return nil
				}
				if p == comfy || strings.HasPrefix(d.Name(), ".") || depth > maxDepth {
					return filepath.SkipDir
				}
				if e := dirEntry(p, cache); e != nil {
					add(e)
					return filepath.SkipDir
				}
				return nil
			}
			if d.Type().IsRegular() && strings.HasSuffix(d.Name(), ".gguf") {
				if m := libShardRe.FindStringSubmatch(d.Name()); m != nil && m[2] != "00001" {
					return nil // не первый шард — учтён в первом
				}
				size, mt := ggufGroup(p)
				add(&pb.WeightsEntry{Path: p, Kind: "gguf", Format: "gguf", SizeBytes: size, Complete: true, MtimeMs: mt})
			}
			return nil
		})
	}
	if comfy != "" {
		scanComfy(comfy, add)
		inv.ComfyWorkflows = comfyWorkflows(comfy)
	}
	sort.Slice(inv.Entries, func(i, j int) bool { return inv.Entries[i].Path < inv.Entries[j].Path })
	return inv
}

// dirEntry — запись для каталога или nil, если это просто папка (спускаемся дальше).
func dirEntry(p, cache string) *pb.WeightsEntry {
	parent := filepath.Dir(p)
	if cache != "" && parent == filepath.Join(cache, "url") {
		// hub/url/{hash}/{file}: запись — файл (каталог хэша служебный)
		ents, _ := os.ReadDir(p)
		for _, f := range ents {
			n := f.Name()
			if f.Type().IsRegular() && !strings.HasSuffix(n, ".dgx-ok") && !strings.HasSuffix(n, ".part") {
				size, mt := du(p)
				_, okErr := os.Stat(filepath.Join(p, n+".dgx-ok"))
				return &pb.WeightsEntry{Path: filepath.Join(p, n), Kind: "url", Format: format(p), SizeBytes: size,
					Complete: okErr == nil, MtimeMs: mt}
			}
		}
		if len(ents) > 0 { // только .part — недокачанный
			size, mt := du(p)
			return &pb.WeightsEntry{Path: p, Kind: "url", Format: "other", SizeBytes: size, MtimeMs: mt}
		}
		return nil
	}
	if cache != "" && parent == cache {
		if m := hubDirRe.FindStringSubmatch(filepath.Base(p)); m != nil {
			size, mt := du(p)
			return &pb.WeightsEntry{Path: p, Kind: "hf", Format: format(p), SizeBytes: size, Complete: hubComplete(p),
				MtimeMs: mt, Repo: m[1] + "/" + m[2], Revision: strings.ReplaceAll(m[3], "--", "/"), GgufFiles: ggufInside(p)}
		}
		return nil
	}
	if _, err := os.Stat(filepath.Join(p, "config.json")); err == nil || hasExt(p, ".safetensors") {
		size, mt := du(p)
		return &pb.WeightsEntry{Path: p, Kind: "dir", Format: format(p), SizeBytes: size, Complete: true, MtimeMs: mt}
	}
	return nil
}

func hubComplete(p string) bool {
	if _, err := os.Stat(filepath.Join(p, ".dgx-complete")); err == nil {
		return true
	}
	ok := false
	_ = filepath.WalkDir(p, func(q string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() && strings.HasSuffix(q, ".dgx-ok") {
			ok = true
			return fs.SkipAll
		}
		return nil
	})
	return ok
}

func hasExt(dir, ext string) bool {
	ents, _ := os.ReadDir(dir)
	for _, e := range ents {
		if strings.HasSuffix(e.Name(), ext) {
			return true
		}
	}
	return false
}

func format(dir string) string {
	found := ""
	_ = filepath.WalkDir(dir, func(q string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return nil
		}
		switch {
		case strings.HasSuffix(q, ".safetensors"):
			found = "safetensors"
			return fs.SkipAll
		case strings.HasSuffix(q, ".gguf"):
			found = "gguf"
		}
		return nil
	})
	if found == "" {
		return "other"
	}
	return found
}

// du — размер всех файлов каталога и время последнего изменения (симлинки не раскрываются).
func du(dir string) (int64, int64) {
	var n, mt int64
	_ = filepath.WalkDir(dir, func(_ string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() {
			return nil
		}
		if fi, e := d.Info(); e == nil {
			n += fi.Size()
			if t := fi.ModTime().UnixMilli(); t > mt {
				mt = t
			}
		}
		return nil
	})
	return n, mt
}

// ggufGroup — файлы записи GGUF: сам файл или все шарды -0000N-of-0000M рядом.
func ggufGroup(first string) (int64, int64) {
	files := ggufFiles(first)
	var n, mt int64
	for _, f := range files {
		if fi, err := os.Lstat(f); err == nil && fi.Mode().IsRegular() {
			n += fi.Size()
			if t := fi.ModTime().UnixMilli(); t > mt {
				mt = t
			}
		}
	}
	return n, mt
}

func ggufFiles(first string) []string {
	m := libShardRe.FindStringSubmatch(filepath.Base(first))
	if m == nil {
		return []string{first}
	}
	dir := filepath.Dir(first)
	ents, _ := os.ReadDir(dir)
	var out []string
	for _, e := range ents {
		if s := libShardRe.FindStringSubmatch(e.Name()); s != nil && s[1] == m[1] && s[3] == m[3] {
			out = append(out, filepath.Join(dir, e.Name()))
		}
	}
	return out
}

// Delete удаляет запись библиотеки: каталог целиком или файл(ы) GGUF/URL с отметками загрузки.
// Путь должен быть под одним из корней (не сам корень и не кэш hub) и быть записью Scan — иначе ошибка.
func Delete(roots []string, cacheDir, path string) error {
	p := filepath.Clean(path)
	if !filepath.IsAbs(p) || p != path {
		return fmt.Errorf("путь должен быть абсолютным и нормализованным: %q", path)
	}
	under := false
	for _, r := range append(append([]string{}, roots...), cacheDir) {
		r = filepath.Clean(r)
		if r == "" || !filepath.IsAbs(r) {
			continue
		}
		if p == r {
			return fmt.Errorf("нельзя удалить корень %s", r)
		}
		if strings.HasPrefix(p, r+string(filepath.Separator)) {
			under = true
		}
	}
	if !under || p == filepath.Join(filepath.Clean(cacheDir), "url") {
		return fmt.Errorf("%s вне разрешённых каталогов весов", p)
	}
	fi, err := os.Lstat(p)
	if err != nil {
		return err
	}
	if fi.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("%s — символическая ссылка, не удаляю", p)
	}
	if fi.IsDir() {
		if dirEntry(p, filepath.Clean(cacheDir)) == nil {
			return fmt.Errorf("%s — не каталог модели (нет config.json/safetensors), не удаляю", p)
		}
		return os.RemoveAll(p)
	}
	if filepath.Dir(filepath.Dir(p)) == filepath.Join(filepath.Clean(cacheDir), "url") { // файл кэша URL — весь каталог хэша
		return os.RemoveAll(filepath.Dir(p))
	}
	if !strings.HasSuffix(p, ".gguf") {
		return fmt.Errorf("%s — не запись библиотеки", p)
	}
	for _, f := range ggufFiles(p) {
		if err := os.Remove(f); err != nil && !os.IsNotExist(err) {
			return err
		}
		_ = os.Remove(f + ".dgx-ok")
	}
	return nil
}

// ggufInside — файлы GGUF внутри каталога hub (скачан целиком): первые шарды и одиночные файлы, без mmproj-*,
// чтобы форма модели llama.cpp могла подсказать путь к файлу.
func ggufInside(dir string) []string {
	var out []string
	_ = filepath.WalkDir(dir, func(q string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if d.IsDir() {
			if q != dir && strings.HasPrefix(d.Name(), ".") {
				return filepath.SkipDir
			}
			return nil
		}
		n := d.Name()
		if !strings.HasSuffix(n, ".gguf") || strings.HasPrefix(strings.ToLower(n), "mmproj") {
			return nil
		}
		if m := libShardRe.FindStringSubmatch(n); m != nil && m[2] != "00001" {
			return nil
		}
		if len(out) < 64 {
			out = append(out, q)
		}
		return nil
	})
	return out
}
