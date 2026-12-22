package workflow

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

// ProjectWorkflowInfo 是项目本地工作流对象的摘要（不受公共资产管理）。
type ProjectWorkflowInfo struct {
	Name       string `json:"name"`
	ID         string `json:"id"`
	Version    string `json:"version,omitempty"`
	Summary    string `json:"summary,omitempty"`
	Dir        string `json:"dir"`
	PromptPath string `json:"prompt_path"`
	HasMeta    bool   `json:"has_meta"`
}

func projectWorkflowRoot(store *Store, projectID string) (string, error) {
	projectDir, err := store.ProjectDir(projectID)
	if err != nil {
		return "", err
	}
	return filepath.Join(projectDir, "workflows"), nil
}

func validProjectWorkflowName(name string) bool {
	name = strings.TrimSpace(name)
	if name == "" || name == "." || name == ".." {
		return false
	}
	if strings.ContainsAny(name, `/\`) {
		return false
	}
	return true
}

// ListProjectWorkflows 列出 projects/<id>/workflows/<name>/ 下的项目本地 prompt 对象。
func ListProjectWorkflows(store *Store, projectID string) ([]ProjectWorkflowInfo, error) {
	root, err := projectWorkflowRoot(store, projectID)
	if err != nil {
		return nil, err
	}
	entries, err := os.ReadDir(root)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}
	var out []ProjectWorkflowInfo
	for _, e := range entries {
		if !e.IsDir() || strings.HasPrefix(e.Name(), ".") || strings.HasPrefix(e.Name(), "_") {
			continue
		}
		dir := filepath.Join(root, e.Name())
		promptPath := filepath.Join(dir, "prompt.md")
		if st, err := os.Stat(promptPath); err != nil || !st.Mode().IsRegular() {
			continue
		}
		info := ProjectWorkflowInfo{Name: e.Name(), ID: "project." + e.Name(), Dir: dir, PromptPath: promptPath}
		if raw, err := os.ReadFile(filepath.Join(dir, "workflow.json")); err == nil {
			var wf Workflow
			if json.Unmarshal(raw, &wf) == nil {
				info.HasMeta = true
				if wf.ID != "" {
					info.ID = wf.ID
				}
				if wf.Name != "" {
					info.Name = wf.Name
				}
				info.Version = wf.Version
				info.Summary = wf.Summary
			}
		}
		out = append(out, info)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out, nil
}

// ResolveProjectWorkflow 解析项目本地工作流；只支持显式 project 上下文，不进入公共 catalog。
func (s *Store) ResolveProjectWorkflow(projectID, ref string) (*Resolved, error) {
	name := strings.TrimSpace(ref)
	if strings.HasPrefix(name, "project.") {
		name = strings.TrimPrefix(name, "project.")
	}
	if !validProjectWorkflowName(name) {
		return nil, &NotFoundError{Kind: "项目工作流", ID: ref}
	}
	root, err := projectWorkflowRoot(s, projectID)
	if err != nil {
		return nil, err
	}
	dir := filepath.Join(root, name)
	promptPath := filepath.Join(dir, "prompt.md")
	if st, err := os.Stat(promptPath); err != nil || !st.Mode().IsRegular() {
		return nil, &NotFoundError{Kind: "项目工作流", ID: ref}
	}
	if _, err := os.Stat(filepath.Join(dir, "workflow.json")); err == nil {
		res, issues := LoadDir(dir, ScopeProject)
		if len(issues) > 0 {
			return nil, &ValidationError{Issues: issues}
		}
		if res.Workflow.ID == "" {
			res.Workflow.ID = "project." + name
		}
		res.PromptPath = promptPath
		return res, nil
	}
	wf := &Workflow{
		SchemaVersion: SchemaVersion,
		ID:            "project." + name,
		Name:          name,
		Version:       "0.0.0",
		Status:        StatusActive,
		Owner:         "project",
		Summary:       "项目本地工作流（不受公共资产管理）",
		Execution:     Execution{Prompt: "prompt.md"},
	}
	return &Resolved{
		Workflow: wf, Dir: dir, Scope: ScopeProject,
		MetaPath: filepath.Join(dir, "workflow.json"), PromptPath: promptPath,
	}, nil
}

func projectWorkflowDisplayID(name string) string { return fmt.Sprintf("project.%s", name) }
