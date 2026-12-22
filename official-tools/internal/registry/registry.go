// Package registry 负责需求目录的发现与 meta.json 的读写。
//
// 目录布局（两套并存，迁移期间都认）：
//
//	<root>/<YYYY-MM>/<需求>/meta.json
//	<root>/projects/<YYYY-MM>/<需求>/meta.json
//
// meta.json 是人工唯一真源；写入前先做契约校验，落盘用「临时文件 + rename」保证原子性。
// 未声明字段由 contract 包原样保留，改状态之类的写入不会丢扩展字段。
package registry

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"

	"ledgerloom-official-tools/internal/contract"
)

// MetaName 是需求目录内的契约文件名。
const MetaName = "meta.json"

var (
	reBucket = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}$`)
	// 迁移期临时目录/模板/归档不是需求。
	skipDirs = map[string]struct{}{
		"_template": {}, "_审计": {}, "_散落待归-20261127": {},
		"分类": {}, "规范": {}, "共享资产": {}, "学习笔记沉淀": {},
		"archive": {}, "docs": {}, "projects": {},
	}
)

// Store 绑定一个部署目录（`~/LedgerLoom`）。
type Store struct {
	Root string
}

// New 创建 Store；root 为空时使用 `~/LedgerLoom`。
func New(root string) *Store {
	if root == "" {
		root = defaultRoot()
	}
	return &Store{Root: filepath.Clean(root)}
}

func defaultRoot() string {
	home, err := os.UserHomeDir()
	if err != nil {
		return "LedgerLoom"
	}
	return filepath.Join(home, "LedgerLoom")
}

// Entry 是一个候选需求目录（可能还没有 meta.json）。
type Entry struct {
	Bucket   string // 批次目录名，如 2026-11
	Dir      string // 需求目录绝对路径
	MetaPath string // meta.json 绝对路径

	// Legacy 标记该条目来自迁移前的根目录布局（<root>/<YYYY-MM>/）。
	Legacy bool
}

// HasMeta 报告 meta.json 是否存在。
func (e Entry) HasMeta() bool {
	st, err := os.Stat(e.MetaPath)
	return err == nil && !st.IsDir()
}

// Load 读取并校验 meta.json；文件缺失或校验失败都返回错误。
func (e Entry) Load() (*contract.Meta, error) {
	b, err := os.ReadFile(e.MetaPath)
	if err != nil {
		return nil, err
	}
	var m contract.Meta
	if err := json.Unmarshal(b, &m); err != nil {
		return nil, fmt.Errorf("解析 %s: %w", e.MetaPath, err)
	}
	if err := m.Validate(); err != nil {
		return nil, fmt.Errorf("校验 %s: %w", e.MetaPath, err)
	}
	return &m, nil
}

// Roots 返回实际参与扫描的批次根目录（存在的才返回）。
func (s *Store) Roots() []string {
	candidates := []string{s.Root, filepath.Join(s.Root, "projects")}
	roots := make([]string, 0, len(candidates))
	for _, dir := range candidates {
		if st, err := os.Stat(dir); err == nil && st.IsDir() {
			roots = append(roots, dir)
		}
	}
	return roots
}

// Scan 返回全部候选需求目录，按批次 + 目录名排序。
// 只列一层：`<批次根>/<YYYY-MM>/<需求>/`，不递归。
func (s *Store) Scan() ([]Entry, error) {
	if s.Root == "" {
		return nil, errors.New("registry: Root 为空")
	}
	if st, err := os.Stat(s.Root); err != nil || !st.IsDir() {
		return nil, fmt.Errorf("部署目录不存在: %s", s.Root)
	}
	var entries []Entry
	for _, base := range s.Roots() {
		buckets, err := os.ReadDir(base)
		if err != nil {
			return nil, err
		}
		for _, bucket := range buckets {
			if !bucket.IsDir() || !reBucket.MatchString(bucket.Name()) {
				continue
			}
			bucketDir := filepath.Join(base, bucket.Name())
			children, err := os.ReadDir(bucketDir)
			if err != nil {
				return nil, err
			}
			for _, child := range children {
				name := child.Name()
				if !child.IsDir() || strings.HasPrefix(name, ".") || strings.HasPrefix(name, "_") {
					continue
				}
				if _, skip := skipDirs[name]; skip {
					continue
				}
				dir := filepath.Join(bucketDir, name)
				entries = append(entries, Entry{
					Bucket:   bucket.Name(),
					Dir:      dir,
					MetaPath: filepath.Join(dir, MetaName),
					Legacy:   base == s.Root,
				})
			}
		}
	}
	sort.Slice(entries, func(i, j int) bool {
		if entries[i].Bucket != entries[j].Bucket {
			return entries[i].Bucket < entries[j].Bucket
		}
		return entries[i].Dir < entries[j].Dir
	})
	return entries, nil
}

// Get 按 meta.id 查找需求；找不到返回 (Entry{}, nil)。
// 同一 ID 出现在多个目录时报错（ID 必须唯一）。
func (s *Store) Get(id string) (Entry, error) {
	entries, err := s.Scan()
	if err != nil {
		return Entry{}, err
	}
	var found []Entry
	for _, e := range entries {
		if !e.HasMeta() {
			continue
		}
		m, err := e.Load()
		if err != nil {
			continue // 坏 meta 不参与查找；check 命令负责报告
		}
		if m.ID == id {
			found = append(found, e)
		}
	}
	switch len(found) {
	case 0:
		return Entry{}, nil
	case 1:
		return found[0], nil
	default:
		return Entry{}, fmt.Errorf("需求 ID %q 重复：%s 与 %s", id, found[0].Dir, found[1].Dir)
	}
}

// Save 校验并原子写入 meta.json；dir 不存在时自动创建。
// 输出为 2 空格缩进 + 末尾换行，未声明字段原样保留。
func Save(dir string, m *contract.Meta) error {
	if m == nil {
		return errors.New("registry: meta 为 nil")
	}
	if err := m.Validate(); err != nil {
		return err
	}
	b, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return fmt.Errorf("序列化 meta: %w", err)
	}
	b = append(b, '\n')

	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(dir, ".meta-*.json")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer func() { _ = os.Remove(tmpName) }()
	if _, err := tmp.Write(b); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Chmod(tmpName, 0o644); err != nil {
		return err
	}
	return os.Rename(tmpName, filepath.Join(dir, MetaName))
}
