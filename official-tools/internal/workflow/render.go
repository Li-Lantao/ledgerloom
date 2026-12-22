package workflow

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"ledgerloom-official-tools/internal/docreg"
)

var placeholderRE = regexp.MustCompile(`\{\{\s*([A-Za-z0-9_.:-]+)\s*\}\}`)

// RenderOptions 是渲染选项。
type RenderOptions struct {
	ProjectID string
	Inputs    map[string]any
	// allowPackTemplate 只供离线 eval 检查只读模板；普通 render/start 必须拒绝。
	allowPackTemplate bool
}

// Render 校验工作流、输入并生成带上下文的 prompt。
func Render(store *Store, res *Resolved, opts RenderOptions) (*RenderResult, error) {
	if res == nil || res.Workflow == nil {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid", Field: "workflow", Message: "工作流对象为空"}}}
	}
	if res.Scope == ScopePack && !opts.allowPackTemplate {
		return nil, &ValidationError{Issues: []Issue{{Code: "workflow_pack_template_read_only", Field: "scope", Message: "Workflow Pack 只读模板不能直接 render/start/release；请先 lg workflow fork " + res.Workflow.ID + " 到工作区"}}}
	}
	issues := store.Validate(res)
	if len(issues) > 0 {
		return nil, &ValidationError{Issues: issues}
	}
	wf := res.Workflow
	inputs, inputIssues := ValidateInputs(wf, opts.Inputs)
	if len(inputIssues) > 0 {
		return nil, &ValidationError{Issues: inputIssues}
	}
	var project *ProjectContext
	if strings.TrimSpace(opts.ProjectID) != "" {
		p, err := store.ProjectContext(opts.ProjectID)
		if err != nil {
			return nil, err
		}
		project = p
	}
	bindings, _ := ResolveBindingsWithOptions(wf, ValidateOptions{Catalog: store.Catalog, Workflows: store, Workspace: store.Workspace})
	capabilityTexts := map[string]string{}
	for role, rb := range bindings {
		text := formatCapabilityContract(role, rb)
		if (rb.Kind == "command" || rb.Kind == "tool") && store.Catalog != nil {
			if info, err := store.Catalog.Show(rb.Resolved); err == nil && info != nil && info.Family != "" && info.Subcommand != "" {
				text += " cmd=ledgerloom_runtime " + info.Family + " " + info.Subcommand
			}
		}
		capabilityTexts[role] = text
	}
	promptPath, err := safePath(res.Dir, wf.Execution.Prompt)
	if err != nil {
		return nil, &ValidationError{Issues: []Issue{{Code: "unsafe_path", Field: "execution.prompt", Message: err.Error()}}}
	}
	raw, err := os.ReadFile(promptPath)
	if err != nil {
		return nil, fmt.Errorf("读取 prompt 失败: %w", err)
	}
	body, issues := renderPlaceholders(string(raw), wf, res, project, inputs, capabilityTexts)
	if len(issues) > 0 {
		return nil, &ValidationError{Issues: issues}
	}
	resolvedDocs := make([]ResolvedDoc, 0, len(wf.Execution.DocRefs))
	if len(wf.Execution.DocRefs) > 0 {
		ds := docreg.Load(store.Workspace)
		for _, id := range wf.Execution.DocRefs {
			doc, err := ds.Resolve(id)
			if err != nil {
				code := "doc_ref_not_found"
				if errors.Is(err, docreg.ErrAmbiguous) {
					code = "doc_ref_ambiguous"
				}
				return nil, &ValidationError{Issues: []Issue{{Code: code, Field: "execution.doc_refs", Message: "无法解析文档 ID: " + id}}}
			}
			resolvedDocs = append(resolvedDocs, ResolvedDoc{
				ID: doc.ID, Kind: doc.Kind, Version: doc.Version, Status: doc.Status,
				Scope: doc.Scope, Path: doc.AbsPath(store.Workspace),
			})
		}
	}
	header := buildPromptHeader(wf, res, project, inputs, bindings, resolvedDocs)
	knowledgeText, err := renderKnowledgeSources(store.Workspace, wf.Execution.KnowledgeRefs)
	if err != nil {
		return nil, err
	}
	skillText, err := renderSkillSources(store.Workspace, wf.Execution.SkillRefs)
	if err != nil {
		return nil, err
	}
	refs := append([]string(nil), wf.Execution.References...)
	helpers := append([]string(nil), wf.Execution.Helpers...)
	return &RenderResult{
		Workflow: WorkflowRef{
			ID: wf.ID, Namespace: WorkflowNamespace(wf.ID), Name: wf.Name, Version: wf.Version,
			Scope: res.Scope, Status: wf.Status, Digest: res.Digest,
			BundleDigest: res.BundleDigest, Labels: res.Labels,
		},
		Project: project, Inputs: inputs, Bindings: bindings,
		Prompt: header + knowledgeText + skillText + body, References: refs, Helpers: helpers,
		Docs:         append([]string(nil), wf.Execution.Docs...),
		DocRefs:      append([]string(nil), wf.Execution.DocRefs...),
		ResolvedDocs: resolvedDocs, Dir: res.Dir,
	}, nil
}

// resolveSkillRef 解析外部 skill 路径：支持绝对路径、~/ 和相对工作区路径；入口可以是 skill 目录或 SKILL.md。
func resolveSkillRef(workspace, ref string) (string, string, error) {
	raw := strings.TrimSpace(ref)
	if raw == "" {
		return "", "", fmt.Errorf("skill 路径不能为空")
	}
	if strings.HasPrefix(raw, "~/") {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", "", err
		}
		raw = filepath.Join(home, raw[2:])
	}
	if !filepath.IsAbs(raw) {
		raw = filepath.Join(workspace, raw)
	}
	raw = filepath.Clean(raw)
	st, err := os.Stat(raw)
	if err != nil {
		return "", "", fmt.Errorf("skill 路径不存在: %s", ref)
	}
	var dir, skillMD string
	if st.IsDir() {
		dir = raw
		skillMD = filepath.Join(raw, "SKILL.md")
	} else {
		if filepath.Base(raw) != "SKILL.md" {
			return "", "", fmt.Errorf("skill 入口必须是目录或 SKILL.md: %s", ref)
		}
		dir = filepath.Dir(raw)
		skillMD = raw
	}
	if st2, err := os.Stat(skillMD); err != nil || !st2.Mode().IsRegular() {
		return "", "", fmt.Errorf("skill 缺少 SKILL.md: %s", ref)
	}
	return dir, skillMD, nil
}

func renderSkillSources(workspace string, refs []string) (string, error) {
	if len(refs) == 0 {
		return "", nil
	}
	var b strings.Builder
	b.WriteString("## External Skills (path-defined entries)\n\n")
	for _, ref := range refs {
		dir, skillMD, err := resolveSkillRef(workspace, ref)
		if err != nil {
			return "", &ValidationError{Issues: []Issue{{Code: "missing_file", Field: "execution.skill_refs", Message: err.Error()}}}
		}
		fmt.Fprintf(&b, "### %s\n\n- skill_dir: %s\n- skill_md: %s\n- 按该 skill 的 SKILL.md 规则执行；外部 skill 规则不覆盖 LedgerLoom 授权/写门禁/证据要求。\n\n", ref, dir, skillMD)
	}
	b.WriteString("---\n\n")
	return b.String(), nil
}

func renderKnowledgeSources(workspace string, refs []string) (string, error) {
	if len(refs) == 0 {
		return "", nil
	}
	var b strings.Builder
	b.WriteString("## Knowledge Sources (prompt-defined entries)\n\n")
	for _, ref := range refs {
		p, err := safePath(workspace, ref)
		if err != nil {
			return "", &ValidationError{Issues: []Issue{{Code: "unsafe_path", Field: "execution.knowledge_refs", Message: err.Error()}}}
		}
		raw, err := os.ReadFile(p)
		if err != nil {
			return "", &ValidationError{Issues: []Issue{{Code: "missing_file", Field: "execution.knowledge_refs", Message: "知识库入口 prompt 不存在: " + ref}}}
		}
		fmt.Fprintf(&b, "### %s\n\n%s\n\n", ref, strings.TrimSpace(string(raw)))
	}
	b.WriteString("---\n\n")
	return b.String(), nil
}

func buildPromptHeader(wf *Workflow, res *Resolved, project *ProjectContext,
	inputs map[string]any, bindings map[string]ResolvedBinding, resolvedDocs []ResolvedDoc) string {
	var b strings.Builder
	fmt.Fprintf(&b, "# Workflow: %s (%s@%s)\n\n", wf.Name, wf.ID, wf.Version)
	if project != nil {
		b.WriteString("## Project\n")
		fmt.Fprintf(&b, "- id: %s\n- title: %s\n- batch: %s\n- status: %s\n- path: %s\n\n",
			project.ID, project.Title, project.Batch, project.Status, project.Path)
	}
	if len(inputs) > 0 {
		b.WriteString("## Inputs\n")
		keys := sortedKeys(inputs)
		for _, k := range keys {
			fmt.Fprintf(&b, "- %s: %s\n", k, formatValue(inputs[k]))
		}
		b.WriteString("\n")
	}
	if len(bindings) > 0 {
		b.WriteString("## Bindings\n")
		roles := make([]string, 0, len(bindings))
		for role := range bindings {
			roles = append(roles, role)
		}
		sortStrings(roles)
		for _, role := range roles {
			rb := bindings[role]
			fmt.Fprintf(&b, "- %s: %s %s", role, rb.Kind, rb.Resolved)
			if rb.Risk != "" {
				fmt.Fprintf(&b, " (risk=%s)", rb.Risk)
			}
			b.WriteString("\n")
		}
		b.WriteString("\n")
	}
	if len(wf.Execution.References) > 0 {
		b.WriteString("## References (relative to workflow dir)\n")
		for _, r := range wf.Execution.References {
			fmt.Fprintf(&b, "- %s\n", r)
		}
		b.WriteString("\n")
	}
	if len(wf.Execution.Helpers) > 0 {
		b.WriteString("## Helpers (relative to workflow dir)\n")
		for _, h := range wf.Execution.Helpers {
			fmt.Fprintf(&b, "- %s\n", h)
		}
		b.WriteString("\n")
	}
	if len(wf.Execution.Docs) > 0 {
		b.WriteString("## Docs (relative to workspace)\n")
		for _, d := range wf.Execution.Docs {
			fmt.Fprintf(&b, "- %s\n", d)
		}
		b.WriteString("\n")
	}
	if len(resolvedDocs) > 0 {
		b.WriteString("## Doc Refs (resolved by id)\n")
		for _, d := range resolvedDocs {
			fmt.Fprintf(&b, "- %s → %s", d.ID, d.Path)
			if d.Kind != "" {
				fmt.Fprintf(&b, " (kind=%s", d.Kind)
				if d.Version != "" {
					fmt.Fprintf(&b, ", version=%s", d.Version)
				}
				if d.Status != "" {
					fmt.Fprintf(&b, ", status=%s", d.Status)
				}
				b.WriteString(")")
			}
			b.WriteString("\n")
		}
		b.WriteString("\n")
	}
	b.WriteString("---\n\n")
	return b.String()
}

func renderPlaceholders(body string, wf *Workflow, res *Resolved, project *ProjectContext, inputs map[string]any, capabilityTexts map[string]string) (string, []Issue) {
	var issues []Issue
	out := placeholderRE.ReplaceAllStringFunc(body, func(match string) string {
		parts := placeholderRE.FindStringSubmatch(match)
		if len(parts) < 2 {
			return match
		}
		key := parts[1]
		switch {
		case strings.HasPrefix(key, "inputs."):
			name := strings.TrimPrefix(key, "inputs.")
			if v, ok := inputs[name]; ok {
				return formatValue(v)
			}
			issues = append(issues, Issue{Code: "unresolved_placeholder", Field: "execution.prompt", Message: "未解析占位符 " + match})
			return match
		case key == "project.id" || key == "project.title" || key == "project.batch" || key == "project.status" || key == "project.path":
			if project == nil {
				issues = append(issues, Issue{Code: "unresolved_placeholder", Field: "execution.prompt", Message: "未提供 --project，无法解析 " + match})
				return match
			}
			switch key {
			case "project.id":
				return project.ID
			case "project.title":
				return project.Title
			case "project.batch":
				return project.Batch
			case "project.status":
				return project.Status
			default:
				return project.Path
			}
		case strings.HasPrefix(key, "capability:"):
			role := strings.TrimPrefix(key, "capability:")
			text, ok := capabilityTexts[role]
			if !ok {
				issues = append(issues, Issue{Code: "unresolved_capability", Field: "execution.prompt", Message: "未找到能力绑定 " + role})
				return match
			}
			return text
		case key == "workflow.id":
			return wf.ID
		case key == "workflow.name":
			return wf.Name
		case key == "workflow.version":
			return wf.Version
		case key == "workflow.dir":
			return res.Dir
		default:
			issues = append(issues, Issue{Code: "unresolved_placeholder", Field: "execution.prompt", Message: "未知占位符 " + match})
			return match
		}
	})
	return out, issues
}

func formatCapabilityContract(role string, rb ResolvedBinding) string {
	parts := []string{"role=" + role, "kind=" + rb.Kind, "ref=" + rb.Ref, "resolved=" + rb.Resolved}
	if rb.Risk != "" {
		parts = append(parts, "risk="+rb.Risk)
	}
	if rb.Version != "" {
		parts = append(parts, "version="+rb.Version)
	}
	if rb.Operation != "" {
		parts = append(parts, "operation="+rb.Operation)
	}
	return "[" + strings.Join(parts, " ") + "]"
}

func formatValue(v any) string {
	if s, ok := v.(string); ok {
		return strings.NewReplacer("\r", " ", "\n", " ").Replace(s)
	}
	b, err := json.Marshal(v)
	if err != nil {
		return fmt.Sprint(v)
	}
	return string(b)
}

func sortedKeys(m map[string]any) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sortStrings(out)
	return out
}

func sortStrings(s []string) {
	for i := 1; i < len(s); i++ {
		for j := i; j > 0 && s[j] < s[j-1]; j-- {
			s[j], s[j-1] = s[j-1], s[j]
		}
	}
}
