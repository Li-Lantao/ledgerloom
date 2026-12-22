package workflow

import (
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"

	"ledgerloom-official-tools/internal/docreg"
)

var (
	reBacktickDoc          = regexp.MustCompile("`((?:规范|知识库)/[^`\\n]+\\.md)`")
	reLedgerloomRuntimeCmd = regexp.MustCompile("`?ledgerloom_runtime\\s+([a-z][a-z0-9-]+)\\s+([a-z][a-z0-9-]+)")
)

// LintResult 是单个工作流的静态一致性检查结果。
type LintResult struct {
	ID     string  `json:"id"`
	OK     bool    `json:"ok"`
	Issues []Issue `json:"issues,omitempty"`
}

// Lint 检查 prompt 中引用的工作区文档是否存在、ledgerloom_runtime 命令是否已声明绑定。
func Lint(store *Store, res *Resolved) LintResult {
	out := LintResult{ID: res.Workflow.ID, OK: true}
	raw, err := os.ReadFile(res.PromptPath)
	if err != nil {
		out.OK = false
		out.Issues = append(out.Issues, Issue{Code: "prompt_unreadable", Field: "execution.prompt", Message: err.Error()})
		return out
	}
	text := string(raw)
	seen := map[string]bool{}
	declared := map[string]bool{}
	for _, d := range res.Workflow.Execution.Docs {
		declared[d] = true
	}
	if len(res.Workflow.Execution.DocRefs) > 0 {
		if store.Workspace == "" {
			out.Issues = append(out.Issues, Issue{Code: "workspace_unavailable", Field: "execution.doc_refs", Message: "未配置工作区，无法解析文档 ID"})
		} else {
			ds := docreg.Load(store.Workspace)
			for _, id := range res.Workflow.Execution.DocRefs {
				doc, err := ds.Resolve(id)
				if err != nil {
					code := "doc_ref_not_found"
					if errors.Is(err, docreg.ErrAmbiguous) {
						code = "doc_ref_ambiguous"
					}
					out.Issues = append(out.Issues, Issue{Code: code, Field: "execution.doc_refs", Message: "无法解析文档 ID: " + id})
					continue
				}
				declared[doc.Path] = true
				if doc.Status == "deprecated" {
					out.Issues = append(out.Issues, Issue{Code: "doc_ref_deprecated", Field: "execution.doc_refs", Message: "引用了已废弃文档: " + id})
				}
			}
		}
	}
	for _, m := range reBacktickDoc.FindAllStringSubmatch(text, -1) {
		rel := m[1]
		if seen[rel] {
			continue
		}
		seen[rel] = true
		if !declared[rel] {
			out.Issues = append(out.Issues, Issue{Code: "undeclared_doc_ref", Field: "execution.docs", Message: "prompt 引用的文档未在 execution.docs 声明: " + rel})
		}
		if store.Workspace == "" {
			out.Issues = append(out.Issues, Issue{Code: "workspace_unavailable", Field: "execution.docs", Message: "未配置工作区，无法校验文档 " + rel})
			continue
		}
		p, err := safePath(store.Workspace, rel)
		if err != nil {
			out.Issues = append(out.Issues, Issue{Code: "unsafe_path", Field: "execution.docs", Message: err.Error()})
			continue
		}
		if _, err := os.Stat(p); err != nil {
			out.Issues = append(out.Issues, Issue{Code: "missing_doc_ref", Field: "execution.docs", Message: "prompt 引用的文档不存在: " + rel})
		}
	}
	bound := map[string]bool{}
	for _, b := range res.Workflow.Bindings {
		ref := strings.TrimSpace(b.Ref)
		op := strings.TrimSpace(b.Operation)
		if b.Kind == "command" {
			if i := strings.LastIndex(ref, "/"); i >= 0 {
				bound[ref[i+1:]] = true
			}
		} else if b.Kind == "tool" && op != "" {
			if i := strings.LastIndex(ref, "/"); i >= 0 {
				bound[ref[i+1:]+"."+op] = true
			}
		}
	}
	seenCmd := map[string]bool{}
	for _, m := range reLedgerloomRuntimeCmd.FindAllStringSubmatch(text, -1) {
		key := m[1] + "." + m[2]
		if seenCmd[key] {
			continue
		}
		seenCmd[key] = true
		// help/catalog/external are ledgerloom_runtime control-plane surfaces, not spec tools:
		// governance prompts may invoke them without declaring a tool binding.
		if m[1] == "help" || m[1] == "catalog" || m[1] == "external" {
			continue
		}
		if !bound[key] {
			out.Issues = append(out.Issues, Issue{Code: "unbound_command_mention", Field: "bindings", Message: "prompt 提到 ledgerloom_runtime " + m[1] + " " + m[2] + "，但 bindings 未声明对应命令"})
		}
	}
	sort.SliceStable(out.Issues, func(i, j int) bool { return out.Issues[i].Code < out.Issues[j].Code })
	out.OK = len(out.Issues) == 0
	return out
}

// LintAll 检查全部工作流（含被覆盖项）。
func (s *Store) LintAll() ([]LintResult, error) {
	all, _, err := s.Scan()
	if err != nil {
		return nil, err
	}
	out := make([]LintResult, 0, len(all))
	for _, r := range all {
		out = append(out, Lint(s, r))
	}
	return out, nil
}

// DocRefs 返回 prompt 中引用的工作区文档（去重排序），供迁移/校验辅助。
func DocRefs(promptPath string) []string {
	raw, err := os.ReadFile(promptPath)
	if err != nil {
		return nil
	}
	seen := map[string]bool{}
	for _, m := range reBacktickDoc.FindAllStringSubmatch(string(raw), -1) {
		seen[m[1]] = true
	}
	out := make([]string, 0, len(seen))
	for k := range seen {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// WorkspaceDocPath 返回工作区文档的绝对路径（供 CLI/测试使用）。
func WorkspaceDocPath(workspace, rel string) string {
	return filepath.Join(workspace, filepath.FromSlash(rel))
}
