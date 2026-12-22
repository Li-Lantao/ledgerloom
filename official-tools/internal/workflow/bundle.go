package workflow

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"ledgerloom-official-tools/internal/docreg"
)

// ComputeBundleDigest 计算工作流执行包的完整摘要：覆盖目录内所有普通文件
// （workflow.json、prompt.md、helpers、references、evals 等），按相对路径排序。
func ComputeBundleDigest(dir string) (string, map[string]string, error) {
	digests := map[string]string{}
	err := filepath.WalkDir(dir, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if path == dir {
			return nil
		}
		name := d.Name()
		if strings.HasPrefix(name, ".") {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		if d.IsDir() {
			return nil
		}
		if !d.Type().IsRegular() {
			return nil
		}
		rel, err := filepath.Rel(dir, path)
		if err != nil {
			return err
		}
		sum, err := hashFile(path)
		if err != nil {
			return err
		}
		digests[filepath.ToSlash(rel)] = sum
		return nil
	})
	if err != nil {
		return "", nil, err
	}
	return digestAssets(digests), digests, nil
}

func digestAssets(digests map[string]string) string {
	keys := make([]string, 0, len(digests))
	for k := range digests {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	h := sha256.New()
	for _, k := range keys {
		fmt.Fprintf(h, "%s\x00%s\n", k, digests[k])
	}
	return "sha256:" + hex.EncodeToString(h.Sum(nil))
}

// fillBundle 计算工作流目录的 bundle 摘要，并把工作区文档哈希记入 AssetDigests。
// 文档属于工作区知识，不进入不可变 bundle digest；运行 manifest 记录实际使用的文档哈希。
func (s *Store) fillBundle(res *Resolved) error {
	if res == nil || res.Workflow == nil {
		return nil
	}
	base, assets, err := ComputeBundleDigest(res.Dir)
	if err != nil {
		return err
	}
	for _, rel := range res.Workflow.Execution.Docs {
		if strings.TrimSpace(s.Workspace) == "" {
			continue
		}
		p, err := safePath(s.Workspace, rel)
		if err != nil {
			return err
		}
		sum, err := hashFile(p)
		if err != nil {
			continue
		}
		assets["docs/"+filepath.ToSlash(rel)] = sum
	}
	if len(res.Workflow.Execution.DocRefs) > 0 && strings.TrimSpace(s.Workspace) != "" {
		ds := docreg.Load(s.Workspace)
		for _, id := range res.Workflow.Execution.DocRefs {
			doc, err := ds.Resolve(id)
			if err != nil {
				continue
			}
			sum, err := hashFile(doc.AbsPath(s.Workspace))
			if err != nil {
				continue
			}
			assets["docs/"+doc.ID] = sum
		}
	}
	res.AssetDigests = assets
	res.BundleDigest = base
	return nil
}

func hashFile(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

// snapshotAssets 把工作流目录内的普通文件复制到运行目录（保持相对路径）。
func snapshotAssets(srcDir, dstDir string) error {
	return filepath.WalkDir(srcDir, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if path == srcDir {
			return nil
		}
		name := d.Name()
		if strings.HasPrefix(name, ".") {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		rel, err := filepath.Rel(srcDir, path)
		if err != nil {
			return err
		}
		target := filepath.Join(dstDir, rel)
		if d.IsDir() {
			return os.MkdirAll(target, 0o700)
		}
		if !d.Type().IsRegular() {
			return nil
		}
		if err := os.MkdirAll(filepath.Dir(target), 0o700); err != nil {
			return err
		}
		in, err := os.Open(path)
		if err != nil {
			return err
		}
		defer in.Close()
		out, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
		if err != nil {
			return err
		}
		if _, err := io.Copy(out, in); err != nil {
			_ = out.Close()
			return err
		}
		return out.Close()
	})
}

// copyTree 复制目录内容（用于发布快照）；跳过隐藏文件。
func copyTree(srcDir, dstDir string) error {
	return snapshotAssets(srcDir, dstDir)
}
