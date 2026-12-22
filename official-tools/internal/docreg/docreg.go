// Package docreg 提供工作区文档的稳定 ID 注册表。
//
// 文档通过 Markdown frontmatter 声明 id/kind/version/status 等元数据；
// 注册表在 workflow validate/lint/render/show 时按需扫描，不维护手工路径表或索引文件。
// workflow 只引用稳定 ID，由本包解析当前物理路径。
package docreg

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// DefaultRoots 是默认扫描的文档根目录（相对工作区）。
var DefaultRoots = []string{"规范", "知识库/手册"}

var (
	reDocID     = regexp.MustCompile(`^[a-z][a-z0-9-]*(?:/[a-z0-9][a-z0-9._-]*)+$`)
	validStatus = map[string]bool{"active": true, "draft": true, "deprecated": true}
)

var (
	// ErrNotFound 表示文档 ID 不存在。
	ErrNotFound = errors.New("文档 ID 不存在")
	// ErrAmbiguous 表示文档 ID 重复/歧义。
	ErrAmbiguous = errors.New("文档 ID 重复")
)

// Doc 是一个已注册文档的元数据与当前物理路径。
type Doc struct {
	ID      string   `json:"id"`
	Kind    string   `json:"kind"`
	Title   string   `json:"title,omitempty"`
	Version string   `json:"version,omitempty"`
	Status  string   `json:"status,omitempty"`
	Owner   string   `json:"owner,omitempty"`
	Scope   string   `json:"scope,omitempty"`
	Path    string   `json:"path"`
	Aliases []string `json:"aliases,omitempty"`
}

// AbsPath 返回文档在当前工作区的绝对路径。
func (d Doc) AbsPath(workspace string) string {
	return filepath.Join(workspace, filepath.FromSlash(d.Path))
}

// Issue 是一条注册表校验问题。
type Issue struct {
	Code    string `json:"code"`
	Field   string `json:"field,omitempty"`
	Message string `json:"message"`
}

// Store 是一次扫描得到的文档注册表。
type Store struct {
	Workspace string
	Roots     []string
	Docs      []Doc
	ByID      map[string]Doc
	ByAlias   map[string]string
	Issues    []Issue
	counts    map[string]int
}

type frontmatter struct {
	Fields  map[string]string
	Aliases []string
	Body    string
}

// Load 扫描工作区中的规范/与知识库/手册/，读取带 frontmatter id 的文档。
func Load(workspace string) *Store {
	s := &Store{
		Workspace: workspace,
		Roots:     append([]string(nil), DefaultRoots...),
		ByID:      map[string]Doc{},
		ByAlias:   map[string]string{},
		counts:    map[string]int{},
	}
	if strings.TrimSpace(workspace) == "" {
		s.Issues = append(s.Issues, Issue{Code: "workspace_unavailable", Field: "workspace", Message: "未配置工作区，无法扫描文档注册表"})
		return s
	}
	for _, root := range s.Roots {
		base := filepath.Join(workspace, filepath.FromSlash(root))
		if st, err := os.Stat(base); err != nil || !st.IsDir() {
			continue
		}
		_ = filepath.WalkDir(base, func(path string, d os.DirEntry, err error) error {
			if err != nil {
				return nil
			}
			name := d.Name()
			if d.IsDir() {
				if name != "." && (strings.HasPrefix(name, ".") || name == "_archive" || name == "__pycache__") {
					return filepath.SkipDir
				}
				return nil
			}
			if !strings.HasSuffix(strings.ToLower(name), ".md") {
				return nil
			}
			raw, err := os.ReadFile(path)
			if err != nil {
				s.Issues = append(s.Issues, Issue{Code: "doc_unreadable", Field: path, Message: "读取文档失败: " + err.Error()})
				return nil
			}
			fm := parseFrontmatter(string(raw))
			id := strings.TrimSpace(fm.Fields["id"])
			if id == "" {
				return nil
			}
			rel, err := filepath.Rel(workspace, path)
			if err != nil {
				return nil
			}
			title := strings.TrimSpace(fm.Fields["title"])
			if title == "" {
				title = firstHeading(fm.Body)
			}
			status := strings.TrimSpace(fm.Fields["status"])
			if status == "" {
				status = "active"
			}
			doc := Doc{
				ID: id, Kind: strings.TrimSpace(fm.Fields["kind"]), Title: title,
				Version: strings.TrimSpace(fm.Fields["version"]), Status: status,
				Owner: strings.TrimSpace(fm.Fields["owner"]), Scope: "workspace",
				Path: filepath.ToSlash(rel), Aliases: fm.Aliases,
			}
			s.Docs = append(s.Docs, doc)
			s.counts[id]++
			if _, exists := s.ByID[id]; !exists {
				s.ByID[id] = doc
			}
			return nil
		})
	}
	sort.SliceStable(s.Docs, func(i, j int) bool { return s.Docs[i].ID < s.Docs[j].ID })
	// 校验与别名映射
	for _, doc := range s.Docs {
		if !reDocID.MatchString(doc.ID) {
			s.Issues = append(s.Issues, Issue{Code: "invalid_doc_id", Field: "id", Message: fmt.Sprintf("文档 ID 格式非法: %q（%s）", doc.ID, doc.Path)})
		}
		if doc.Kind == "" {
			s.Issues = append(s.Issues, Issue{Code: "missing_doc_kind", Field: "kind", Message: fmt.Sprintf("文档 %s 缺少 kind", doc.ID)})
		}
		if !validStatus[doc.Status] {
			s.Issues = append(s.Issues, Issue{Code: "invalid_doc_status", Field: "status", Message: fmt.Sprintf("文档 %s 的 status 非法: %q", doc.ID, doc.Status)})
		}
	}
	for id, n := range s.counts {
		if n > 1 {
			s.Issues = append(s.Issues, Issue{Code: "duplicate_doc_id", Field: "id", Message: fmt.Sprintf("文档 ID 重复 %d 次: %s", n, id)})
		}
	}
	for _, doc := range s.Docs {
		for _, alias := range doc.Aliases {
			alias = strings.TrimSpace(alias)
			if alias == "" {
				continue
			}
			if _, exists := s.ByID[alias]; exists {
				s.Issues = append(s.Issues, Issue{Code: "duplicate_doc_alias", Field: "aliases", Message: fmt.Sprintf("别名 %q 与文档 ID 冲突（%s）", alias, doc.ID)})
				continue
			}
			if prev, exists := s.ByAlias[alias]; exists && prev != doc.ID {
				s.Issues = append(s.Issues, Issue{Code: "duplicate_doc_alias", Field: "aliases", Message: fmt.Sprintf("别名 %q 被多个文档使用: %s / %s", alias, prev, doc.ID)})
				continue
			}
			s.ByAlias[alias] = doc.ID
		}
	}
	sort.SliceStable(s.Issues, func(i, j int) bool {
		if s.Issues[i].Code != s.Issues[j].Code {
			return s.Issues[i].Code < s.Issues[j].Code
		}
		return s.Issues[i].Message < s.Issues[j].Message
	})
	return s
}

// Resolve 按稳定 ID（或别名）解析文档。
func (s *Store) Resolve(id string) (Doc, error) {
	id = strings.TrimSpace(id)
	if id == "" {
		return Doc{}, ErrNotFound
	}
	if s.counts[id] > 1 {
		return Doc{}, ErrAmbiguous
	}
	if doc, ok := s.ByID[id]; ok {
		return doc, nil
	}
	if canonical, ok := s.ByAlias[id]; ok {
		if doc, ok := s.ByID[canonical]; ok {
			return doc, nil
		}
	}
	return Doc{}, ErrNotFound
}

// List 返回注册文档；kind 非空时按 kind 过滤。
func (s *Store) List(kind string) []Doc {
	out := make([]Doc, 0, len(s.Docs))
	for _, d := range s.Docs {
		if kind == "" || d.Kind == kind {
			out = append(out, d)
		}
	}
	return out
}

// Validate 返回注册表问题。
func (s *Store) Validate() []Issue {
	return append([]Issue(nil), s.Issues...)
}

func parseFrontmatter(content string) frontmatter {
	fm := frontmatter{Fields: map[string]string{}}
	normalized := strings.ReplaceAll(content, "\r\n", "\n")
	if !strings.HasPrefix(normalized, "---\n") {
		fm.Body = normalized
		return fm
	}
	rest := normalized[4:]
	idx := strings.Index(rest, "\n---")
	if idx < 0 {
		fm.Body = normalized
		return fm
	}
	block := rest[:idx]
	body := rest[idx+4:]
	if strings.HasPrefix(body, "\n") {
		body = body[1:]
	}
	fm.Body = body
	listKey := ""
	for _, line := range strings.Split(block, "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			continue
		}
		if strings.HasPrefix(line, " ") || strings.HasPrefix(line, "\t") || strings.HasPrefix(trimmed, "- ") {
			if listKey == "aliases" {
				val := strings.TrimSpace(strings.TrimPrefix(trimmed, "- "))
				val = strings.Trim(val, `"'`)
				if val != "" {
					fm.Aliases = append(fm.Aliases, val)
				}
			}
			continue
		}
		colon := strings.Index(line, ":")
		if colon < 0 {
			continue
		}
		key := strings.TrimSpace(line[:colon])
		val := strings.TrimSpace(line[colon+1:])
		if val == "" {
			listKey = key
			continue
		}
		listKey = ""
		val = strings.Trim(val, `"'`)
		if key == "aliases" {
			val = strings.TrimSpace(val)
			val = strings.TrimPrefix(val, "[")
			val = strings.TrimSuffix(val, "]")
			for _, part := range strings.Split(val, ",") {
				part = strings.Trim(strings.TrimSpace(part), `"'`)
				if part != "" {
					fm.Aliases = append(fm.Aliases, part)
				}
			}
			continue
		}
		fm.Fields[key] = val
	}
	return fm
}

func firstHeading(body string) string {
	for _, line := range strings.Split(body, "\n") {
		if strings.HasPrefix(line, "# ") {
			return strings.TrimSpace(strings.TrimPrefix(line, "# "))
		}
	}
	return ""
}
