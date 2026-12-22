package workflow

// CheckResult 是 lg workflow check 的聚合结果：validate + lint + eval。
type CheckResult struct {
	ID             string       `json:"id"`
	OK             bool         `json:"ok"`
	ValidateIssues []Issue      `json:"validate_issues,omitempty"`
	Lint           LintResult   `json:"lint"`
	Evals          []EvalResult `json:"evals,omitempty"`
	EvalError      string       `json:"eval_error,omitempty"`
}

// Check 执行工作流的完整发布前门禁：结构/绑定/依赖校验、静态 lint、离线 eval。
func Check(store *Store, res *Resolved) (*CheckResult, error) {
	if res == nil || res.Workflow == nil {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid", Field: "workflow", Message: "工作流对象为空"}}}
	}
	out := &CheckResult{ID: res.Workflow.ID}
	out.ValidateIssues = store.Validate(res)
	out.Lint = Lint(store, res)
	if len(out.ValidateIssues) == 0 {
		evals, err := RunEvals(store, res)
		if err != nil {
			out.EvalError = err.Error()
		} else {
			out.Evals = evals
		}
	}
	ok := len(out.ValidateIssues) == 0 && out.Lint.OK && out.EvalError == ""
	for _, ev := range out.Evals {
		if !ev.OK {
			ok = false
		}
	}
	out.OK = ok
	return out, nil
}

// Issues 把聚合检查失败项展开为统一 Issue 列表。
func (r *CheckResult) Issues() []Issue {
	if r == nil {
		return nil
	}
	var issues []Issue
	issues = append(issues, r.ValidateIssues...)
	issues = append(issues, r.Lint.Issues...)
	for _, ev := range r.Evals {
		for _, it := range ev.Issues {
			issues = append(issues, Issue{Code: it.Code, Field: "eval:" + ev.Name, Message: it.Message})
		}
	}
	if r.EvalError != "" {
		issues = append(issues, Issue{Code: "eval_error", Field: "eval", Message: r.EvalError})
	}
	return issues
}
