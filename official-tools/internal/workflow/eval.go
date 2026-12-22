package workflow

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

// EvalCase 是工作流的一个离线评估样例：输入 + 期望绑定/提示词内容。
type EvalCase struct {
	Name                 string         `json:"name"`
	ProjectID            string         `json:"project,omitempty"`
	Inputs               map[string]any `json:"inputs,omitempty"`
	ExpectBindings       []string       `json:"expect_bindings,omitempty"`
	ExpectPromptContains []string       `json:"expect_prompt_contains,omitempty"`
	ExpectError          bool           `json:"expect_error,omitempty"`
}

// EvalResult 是单个评估样例的结果。
type EvalResult struct {
	File   string  `json:"file"`
	Name   string  `json:"name"`
	OK     bool    `json:"ok"`
	Issues []Issue `json:"issues,omitempty"`
}

// RunEvals 执行工作流声明的离线评估（不访问网络、不执行工具）。
func RunEvals(store *Store, res *Resolved) ([]EvalResult, error) {
	if res == nil || res.Workflow == nil {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid", Field: "workflow", Message: "工作流对象为空"}}}
	}
	if issues := store.Validate(res); len(issues) > 0 {
		return nil, &ValidationError{Issues: issues}
	}
	var files []string
	for _, e := range res.Workflow.Evals {
		p, err := safePath(res.Dir, e)
		if err != nil {
			return nil, &ValidationError{Issues: []Issue{{Code: "unsafe_path", Field: "evals", Message: err.Error()}}}
		}
		st, err := os.Stat(p)
		if err != nil {
			return nil, &ValidationError{Issues: []Issue{{Code: "missing_file", Field: "evals", Message: "eval 不存在: " + e}}}
		}
		if st.IsDir() {
			entries, err := os.ReadDir(p)
			if err != nil {
				return nil, err
			}
			for _, ent := range entries {
				if !ent.IsDir() && strings.HasSuffix(ent.Name(), ".json") {
					files = append(files, filepath.Join(p, ent.Name()))
				}
			}
		} else {
			files = append(files, p)
		}
	}
	sort.Strings(files)
	var results []EvalResult
	for _, f := range files {
		b, err := os.ReadFile(f)
		if err != nil {
			return nil, err
		}
		var cases []EvalCase
		if err := json.Unmarshal(b, &cases); err != nil {
			var one EvalCase
			if err2 := json.Unmarshal(b, &one); err2 != nil {
				return nil, fmt.Errorf("解析 eval %s: %w", f, err)
			}
			cases = []EvalCase{one}
		}
		for i, c := range cases {
			name := c.Name
			if name == "" {
				name = fmt.Sprintf("case-%d", i+1)
			}
			rr := EvalResult{File: f, Name: name, OK: true}
			rendered, err := Render(store, res, RenderOptions{ProjectID: c.ProjectID, Inputs: c.Inputs, allowPackTemplate: true})
			if err != nil {
				if !c.ExpectError {
					rr.OK = false
					rr.Issues = append(rr.Issues, Issue{Code: "render_error", Message: err.Error()})
				}
				results = append(results, rr)
				continue
			}
			if c.ExpectError {
				rr.OK = false
				rr.Issues = append(rr.Issues, Issue{Code: "expected_error", Message: "期望渲染失败但实际成功"})
			}
			for _, role := range c.ExpectBindings {
				if _, ok := rendered.Bindings[role]; !ok {
					rr.OK = false
					rr.Issues = append(rr.Issues, Issue{Code: "missing_binding", Message: "渲染结果缺少绑定角色: " + role})
				}
			}
			for _, want := range c.ExpectPromptContains {
				if !strings.Contains(rendered.Prompt, want) {
					rr.OK = false
					rr.Issues = append(rr.Issues, Issue{Code: "prompt_mismatch", Message: "渲染 prompt 缺少: " + want})
				}
			}
			results = append(results, rr)
		}
	}
	return results, nil
}
