package cli

import (
	"os"
	"path/filepath"
	"strings"
)

// seedDir 定位随包分发的「规范种子」目录：$LG_SEED_DIR → 可执行文件向上找 seed/规范。
// 分发包布局：<dist>/lg、<dist>/seed/规范/…；源码仓布局：<repo>/lg、<repo>/seed/规范/…。
func seedDir() string {
	if v := strings.TrimSpace(os.Getenv("LG_SEED_DIR")); v != "" {
		return v
	}
	if exe, err := os.Executable(); err == nil {
		if resolved, err := filepath.EvalSymlinks(exe); err == nil {
			exe = resolved
		}
		dir := filepath.Dir(exe)
		for i := 0; i < 8; i++ {
			cand := filepath.Join(dir, "seed", "规范")
			if isDir(cand) {
				return cand
			}
			parent := filepath.Dir(dir)
			if parent == dir {
				break
			}
			dir = parent
		}
	}
	return ""
}

// seedNorms 把种子里的 .md 复制到 <ws>/规范；已存在的文件不覆盖（幂等）。返回本次复制的文件名。
func seedNorms(ws, src string) ([]string, error) {
	if src == "" || !isDir(src) {
		return nil, nil
	}
	dst := filepath.Join(ws, "规范")
	if err := os.MkdirAll(dst, 0o755); err != nil {
		return nil, err
	}
	entries, err := os.ReadDir(src)
	if err != nil {
		return nil, err
	}
	var copied []string
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".md") {
			continue
		}
		target := filepath.Join(dst, e.Name())
		if _, err := os.Stat(target); err == nil {
			continue // 已有内容保留，不用种子覆盖用户改过的规范
		}
		b, err := os.ReadFile(filepath.Join(src, e.Name()))
		if err != nil {
			return copied, err
		}
		if err := os.WriteFile(target, b, 0o644); err != nil {
			return copied, err
		}
		copied = append(copied, e.Name())
	}
	return copied, nil
}
