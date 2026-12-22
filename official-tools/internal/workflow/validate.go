package workflow

import (
	"errors"
	"fmt"
	"os"
	"regexp"
	"strings"

	"ledgerloom-official-tools/internal/docreg"
)

var (
	reWorkflowID = regexp.MustCompile(`^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$`)
	reSemver     = regexp.MustCompile(`^v?[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$`)
	reRole       = regexp.MustCompile(`^[a-z][a-z0-9_]*$`)
	reSpecFamily = regexp.MustCompile(`^spec/[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*$`)
	reSpecLeaf   = regexp.MustCompile(`^spec/[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*$`)
	reSkillID    = regexp.MustCompile(`^skill-only/[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*$`)
	reOperation  = regexp.MustCompile(`^[a-z0-9][a-z0-9-]*$`)
)

var validRisks = map[string]bool{"read": true, "write": true, "execute": true, "local": true, "unknown": true}

var validInputTypes = map[string]bool{
	"string": true, "integer": true, "number": true,
	"boolean": true, "array": true, "object": true,
}

// WorkflowResolver 解析工作流引用（用于 kind=workflow 绑定）。
type WorkflowResolver interface {
	Resolve(id string) (*Resolved, error)
}

// ValidateOptions 是校验依赖的目录/工作流解析器。
type ValidateOptions struct {
	Catalog   CatalogChecker
	Workflows WorkflowResolver
	Workspace string
	Lookup    func(string) (*CatalogInfo, error)
}

func (o ValidateOptions) lookup() func(string) (*CatalogInfo, error) {
	if o.Lookup != nil {
		return o.Lookup
	}
	if o.Catalog == nil {
		return func(string) (*CatalogInfo, error) {
			return nil, &CatalogUnavailableError{Err: errors.New("未配置 ledgerloom_runtime 工具目录查询器")}
		}
	}
	return o.Catalog.Show
}

// Validate 校验工作流对象结构、文件与工具绑定（兼容旧调用）。
func Validate(res *Resolved, checker CatalogChecker) []Issue {
	return ValidateWithOptions(res, ValidateOptions{Catalog: checker})
}

// ValidateWithOptions 校验工作流对象：JSON Schema + 语义 + 绑定 + 依赖。
func ValidateWithOptions(res *Resolved, opts ValidateOptions) []Issue {
	if res == nil || res.Workflow == nil {
		return []Issue{{Code: "invalid", Field: "workflow", Message: "工作流对象为空"}}
	}
	var issues []Issue
	if len(res.Raw) > 0 {
		issues = append(issues, validateSchema(res.Raw)...)
	}
	issues = append(issues, validateReservedNamespace(res)...)
	issues = append(issues, validateProvenance(res.Workflow)...)
	issues = append(issues, validatePackProvenance(res)...)
	issues = append(issues, validateStructure(res.Workflow, res.Dir, opts.Workspace)...)
	if opts.Lookup == nil && opts.Catalog != nil {
		if lister, ok := opts.Catalog.(CatalogLister); ok {
			if items, err := lister.List(); err == nil {
				opts.Lookup = func(id string) (*CatalogInfo, error) {
					if info, ok := items[id]; ok {
						return info, nil
					}
					return opts.Catalog.Show(id) // legacy ownership aliases resolved by catalog
				}
			}
		}
	}
	_, bindingIssues := ResolveBindingsWithOptions(res.Workflow, opts)
	issues = append(issues, bindingIssues...)
	issues = append(issues, validateDependencies(res.Workflow, opts.lookup())...)
	return issues
}

// Validate 使用 Store 的目录与工作流解析器校验对象。
func (s *Store) Validate(res *Resolved) []Issue {
	return ValidateWithOptions(res, ValidateOptions{Catalog: s.Catalog, Workflows: s, Workspace: s.Workspace})
}

// ValidateAll 校验工作流库中所有作用域扫描到的工作流（包含被覆盖项）与已发布版本。
func (s *Store) ValidateAll() ([]ValidationResult, []Issue, error) {
	all, scanIssues, err := s.Scan()
	if err != nil {
		return nil, nil, err
	}
	releases, err := s.ScanReleases()
	if err != nil {
		return nil, nil, err
	}
	all = append(all, releases...)
	seen := map[string][]string{}
	for _, r := range all {
		key := string(r.Scope) + "|" + r.Workflow.ID
		if r.Release != nil {
			key += "|" + r.Workflow.Version
		}
		seen[key] = append(seen[key], r.Dir)
	}
	for key, dirs := range seen {
		if len(dirs) > 1 {
			scanIssues = append(scanIssues, Issue{
				Code: "duplicate_id", Field: "id",
				Message: fmt.Sprintf("同一作用域重复 ID/版本 (%s): %s", key, strings.Join(dirs, ", ")),
			})
		}
	}
	results := make([]ValidationResult, 0, len(all))
	for _, r := range all {
		issues := s.Validate(r)
		vr := ValidationResult{ID: r.Workflow.ID, Scope: r.Scope, Dir: r.Dir, OK: len(issues) == 0, Issues: issues}
		if r.Release != nil {
			vr.Release = r.Release.Version
		}
		results = append(results, vr)
	}
	return results, scanIssues, nil
}

func validateStructure(wf *Workflow, dir, workspace string) []Issue {
	var issues []Issue
	add := func(code, field, msg string) {
		issues = append(issues, Issue{Code: code, Field: field, Message: msg})
	}
	if wf.SchemaVersion != SchemaVersion {
		add("schema_version", "schema_version", fmt.Sprintf("必须为 %d", SchemaVersion))
	}
	if !reWorkflowID.MatchString(wf.ID) {
		add("invalid_id", "id", "ID 只允许小写字母/数字及 . _ -，且以字母开头")
	}
	if strings.TrimSpace(wf.Name) == "" {
		add("required", "name", "不能为空")
	}
	if !reSemver.MatchString(wf.Version) {
		add("invalid_version", "version", "必须为 semver，如 1.0.0")
	}
	if !wf.Status.Valid() {
		add("invalid_status", "status", "必须为 draft/active/deprecated")
	}
	if strings.TrimSpace(wf.Summary) == "" {
		add("required", "summary", "不能为空（用于模型语义选择工作流）")
	}
	for i, s := range wf.WhenToUse {
		if strings.TrimSpace(s) == "" {
			add("invalid_text", fmt.Sprintf("when_to_use[%d]", i), "不能为空")
		}
	}
	for i, s := range wf.NotFor {
		if strings.TrimSpace(s) == "" {
			add("invalid_text", fmt.Sprintf("not_for[%d]", i), "不能为空")
		}
	}
	for name, spec := range wf.Inputs {
		if !reRole.MatchString(name) {
			add("invalid_input", "inputs."+name, "输入名只允许小写字母/数字/下划线，且以字母开头")
		}
		if !validInputTypes[spec.Type] {
			add("invalid_input", "inputs."+name+".type", "类型必须为 string/integer/number/boolean/array/object")
		}
		if spec.Default != nil {
			if err := checkValueType(spec.Default, spec.Type); err != nil {
				add("invalid_input", "inputs."+name+".default", err.Error())
			}
		}
		for i, ev := range spec.Enum {
			if err := checkValueType(ev, spec.Type); err != nil {
				add("invalid_input", fmt.Sprintf("inputs.%s.enum[%d]", name, i), err.Error())
			}
		}
	}
	for name, spec := range wf.Outputs {
		if !reRole.MatchString(name) {
			add("invalid_output", "outputs."+name, "输出名只允许小写字母/数字/下划线，且以字母开头")
		}
		if !validInputTypes[spec.Type] {
			add("invalid_output", "outputs."+name+".type", "类型必须为 string/integer/number/boolean/array/object")
		}
	}
	if strings.TrimSpace(wf.Execution.Prompt) == "" {
		add("required", "execution.prompt", "prompt 是工作流最佳/默认形式，不能为空")
	} else if p, err := safePath(dir, wf.Execution.Prompt); err != nil {
		add("unsafe_path", "execution.prompt", err.Error())
	} else if st, err := os.Stat(p); err != nil {
		add("missing_file", "execution.prompt", "prompt 文件不存在: "+wf.Execution.Prompt)
	} else if !st.Mode().IsRegular() {
		add("invalid_file", "execution.prompt", "prompt 必须是普通文件")
	} else if st.Size() == 0 {
		add("empty_file", "execution.prompt", "prompt 文件不能为空")
	}
	for i, h := range wf.Execution.Helpers {
		field := fmt.Sprintf("execution.helpers[%d]", i)
		p, err := safePath(dir, h)
		if err != nil {
			add("unsafe_path", field, err.Error())
			continue
		}
		st, err := os.Stat(p)
		if err != nil {
			add("missing_file", field, "helper 文件不存在: "+h)
		} else if !st.Mode().IsRegular() {
			add("invalid_file", field, "helper 必须是普通文件")
		}
	}
	for i, r := range wf.Execution.References {
		field := fmt.Sprintf("execution.references[%d]", i)
		p, err := safePath(dir, r)
		if err != nil {
			add("unsafe_path", field, err.Error())
			continue
		}
		if _, err := os.Stat(p); err != nil {
			add("missing_file", field, "reference 不存在: "+r)
		}
	}
	if wf.Limits != nil && wf.Limits.MaxRuns < 0 {
		add("invalid_limit", "limits.max_runs", "不能为负数")
	}
	if wf.Evidence != nil {
		for i, a := range wf.Evidence.Artifacts {
			if strings.TrimSpace(a) == "" {
				add("invalid_evidence", fmt.Sprintf("evidence.artifacts[%d]", i), "不能为空")
			}
		}
	}
	if wf.Risk != "" && !validRisks[wf.Risk] {
		add("invalid_risk", "risk", "必须为 read/write/execute/local/unknown")
	}
	if wf.Limits != nil && wf.Limits.ReadOnly && wf.Risk != "" && wf.Risk != "read" {
		add("read_only_conflict", "risk", "工作流声明 read_only，但 risk="+wf.Risk)
	}
	if wf.OnFailure != "" && wf.OnFailure != "stop" && wf.OnFailure != "continue" && wf.OnFailure != "rollback" {
		add("invalid_on_failure", "on_failure", "必须为 stop/continue/rollback")
	}
	if wf.Permissions != nil {
		seen := map[string]bool{}
		for i, t := range wf.Permissions.AllowedTools {
			if strings.TrimSpace(t) == "" {
				add("invalid_permission", fmt.Sprintf("permissions.allowed_tools[%d]", i), "不能为空")
			}
			seen[t] = true
		}
		for i, t := range wf.Permissions.DeniedTools {
			if strings.TrimSpace(t) == "" {
				add("invalid_permission", fmt.Sprintf("permissions.denied_tools[%d]", i), "不能为空")
			}
			if seen[t] {
				add("permission_conflict", "permissions", "工具同时出现在 allowed_tools 与 denied_tools: "+t)
			}
		}
	}
	for i, d := range wf.Execution.Docs {
		field := fmt.Sprintf("execution.docs[%d]", i)
		if strings.TrimSpace(d) == "" {
			add("invalid_doc", field, "不能为空")
			continue
		}
		if strings.TrimSpace(workspace) == "" {
			add("workspace_unavailable", field, "未配置工作区，无法校验工作区文档")
			continue
		}
		p, err := safePath(workspace, d)
		if err != nil {
			add("unsafe_path", field, err.Error())
			continue
		}
		if _, err := os.Stat(p); err != nil {
			add("missing_file", field, "工作区文档不存在: "+d)
		}
	}
	for i, ref := range wf.Execution.KnowledgeRefs {
		field := fmt.Sprintf("execution.knowledge_refs[%d]", i)
		if strings.TrimSpace(ref) == "" {
			add("invalid_knowledge_ref", field, "知识库入口 prompt 路径不能为空")
			continue
		}
		if strings.TrimSpace(workspace) == "" {
			add("workspace_unavailable", field, "未配置工作区，无法校验知识库入口 prompt")
			continue
		}
		p, err := safePath(workspace, ref)
		if err != nil {
			add("unsafe_path", field, err.Error())
			continue
		}
		st, err := os.Stat(p)
		if err != nil {
			add("missing_file", field, "知识库入口 prompt 不存在: "+ref)
		} else if !st.Mode().IsRegular() {
			add("invalid_file", field, "知识库入口 prompt 必须是普通文件")
		}
	}
	for i, ref := range wf.Execution.SkillRefs {
		field := fmt.Sprintf("execution.skill_refs[%d]", i)
		if strings.TrimSpace(ref) == "" {
			add("invalid_skill_ref", field, "skill 路径不能为空")
			continue
		}
		if _, _, err := resolveSkillRef(workspace, ref); err != nil {
			add("missing_file", field, err.Error())
		}
	}
	for i, id := range wf.Execution.DocRefs {
		field := fmt.Sprintf("execution.doc_refs[%d]", i)
		if strings.TrimSpace(id) == "" {
			add("invalid_doc_ref", field, "文档 ID 不能为空")
			continue
		}
		if strings.TrimSpace(workspace) == "" {
			add("workspace_unavailable", field, "未配置工作区，无法解析文档 ID")
			continue
		}
		ds := docreg.Load(workspace)
		doc, err := ds.Resolve(id)
		if err != nil {
			if errors.Is(err, docreg.ErrAmbiguous) {
				add("doc_ref_ambiguous", field, "文档 ID 重复/歧义: "+id)
			} else {
				add("doc_ref_not_found", field, "文档 ID 不存在: "+id)
			}
			continue
		}
		if doc.Status == "deprecated" {
			add("doc_ref_deprecated", field, "引用了已废弃文档: "+id)
		}
		if _, err := os.Stat(doc.AbsPath(workspace)); err != nil {
			add("missing_file", field, "文档路径不存在: "+doc.Path)
		}
	}
	for i, e := range wf.Evals {
		field := fmt.Sprintf("evals[%d]", i)
		p, err := safePath(dir, e)
		if err != nil {
			add("unsafe_path", field, err.Error())
			continue
		}
		if _, err := os.Stat(p); err != nil {
			add("missing_file", field, "eval 文件不存在: "+e)
		}
	}
	return issues
}

// ResolveBindings 校验并解析 bindings（兼容旧调用）。
func ResolveBindings(wf *Workflow, checker CatalogChecker) (map[string]ResolvedBinding, []Issue) {
	return ResolveBindingsWithOptions(wf, ValidateOptions{Catalog: checker})
}

// ResolveBindingsWithOptions 校验并解析 bindings；支持 command/tool/skill/workflow。
func ResolveBindingsWithOptions(wf *Workflow, opts ValidateOptions) (map[string]ResolvedBinding, []Issue) {
	out := map[string]ResolvedBinding{}
	var issues []Issue
	lookup := opts.lookup()
	if opts.Lookup == nil && opts.Catalog != nil {
		if lister, ok := opts.Catalog.(CatalogLister); ok {
			if items, err := lister.List(); err == nil {
				lookup = func(id string) (*CatalogInfo, error) {
					if info, ok := items[id]; ok {
						return info, nil
					}
					return opts.Catalog.Show(id) // legacy ownership aliases resolved by catalog
				}
			}
		}
	}
	add := func(code, field, msg string) {
		issues = append(issues, Issue{Code: code, Field: field, Message: msg})
	}
	for role, b := range wf.Bindings {
		field := "bindings." + role
		if !reRole.MatchString(role) {
			add("invalid_binding", field, "能力角色名只允许小写字母/数字/下划线，且以字母开头")
		}
		kind := strings.ToLower(strings.TrimSpace(b.Kind))
		ref := strings.TrimSpace(b.Ref)
		op := strings.TrimSpace(b.Operation)
		ver := strings.TrimSpace(b.Version)
		if ref == "" {
			add("invalid_binding", field+".ref", "不能为空")
			continue
		}
		var target string
		switch kind {
		case "command":
			if op != "" {
				add("invalid_binding", field+".operation", "command 绑定不允许 operation")
			}
			if !reSpecLeaf.MatchString(ref) {
				add("invalid_binding", field+".ref", "必须为规范叶子命令 ID，如 spec/ledgerloom-http/http.get")
				continue
			}
			target = ref
		case "tool":
			if !reSpecFamily.MatchString(ref) {
				add("invalid_binding", field+".ref", "必须为规范命令族 ID，如 spec/ledgerloom-http/http")
				continue
			}
			if op == "" || !reOperation.MatchString(op) {
				add("invalid_binding", field+".operation", "tool 绑定必须提供规范 operation（子命令名）")
				continue
			}
			target = ref + "." + op
		case "skill":
			if op != "" {
				add("invalid_binding", field+".operation", "skill 绑定不允许 operation")
			}
			if !reSkillID.MatchString(ref) {
				add("invalid_binding", field+".ref", "必须为规范 skill-only 声明 ID，如 skill-only/<source>/<skill>")
				continue
			}
			target = ref
		case "ledgerloom":
			if op != "" {
				add("invalid_binding", field+".operation", "ledgerloom 绑定不允许 operation")
			}
			if ver != "" {
				add("invalid_binding", field+".version", "ledgerloom 绑定不支持 version")
			}
			info, ok := LookupLedgerLoomCommand(ref)
			if !ok {
				add("binding_not_found", field, "LedgerLoom 控制面命令不在可绑定白名单: "+ref)
				continue
			}
			if wf.Limits != nil && wf.Limits.ReadOnly && info.Risk != "read" {
				add("read_only_conflict", field, fmt.Sprintf("工作流声明 read_only，但 %s 的 risk=%s", ref, info.Risk))
			}
			if code, msg := permissionViolation(wf, ref, ref); code != "" {
				add(code, field, msg)
			}
			out[role] = ResolvedBinding{Kind: kind, Ref: ref, Resolved: ref, Risk: info.Risk}
			continue
		case "workflow":
			if op != "" {
				add("invalid_binding", field+".operation", "workflow 绑定不允许 operation")
			}
			if !reWorkflowID.MatchString(ref) {
				add("invalid_binding", field+".ref", "workflow 绑定 ref 必须为工作流 ID")
				continue
			}
			if opts.Workflows == nil {
				add("workflow_resolver_unavailable", field, "未配置工作流解析器，无法校验 workflow 绑定")
				continue
			}
			sub, err := opts.Workflows.Resolve(ref)
			if err != nil {
				if _, ok := err.(*NotFoundError); ok {
					add("binding_not_found", field, fmt.Sprintf("工作流库中不存在 %s", ref))
				} else {
					add("workflow_binding_error", field, err.Error())
				}
				continue
			}
			if sub.Scope == ScopePack {
				add("workflow_template_not_forked", field, fmt.Sprintf("工作流绑定 %s 是扩展只读模板，不能直接调用；请先 lg workflow fork %s 到工作区", ref, ref))
				continue
			}
			if ver != "" && sub.Workflow.Version != ver {
				add("binding_version_mismatch", field, fmt.Sprintf("工作流 %s 当前版本 %s，不满足绑定版本 %s", ref, sub.Workflow.Version, ver))
				continue
			}
			risk := "execute"
			if sub.Workflow.Limits != nil && sub.Workflow.Limits.ReadOnly {
				risk = "read"
			}
			if wf.Limits != nil && wf.Limits.ReadOnly && risk != "read" {
				add("read_only_conflict", field, fmt.Sprintf("工作流声明 read_only，但子工作流 %s 不是只读", ref))
			}
			target = "workflow/" + ref + "@" + sub.Workflow.Version
			if code, msg := permissionViolation(wf, target, ref); code != "" {
				add(code, field, msg)
			}
			out[role] = ResolvedBinding{Kind: kind, Ref: ref, Version: ver, Resolved: target, Risk: risk}
			continue
		default:
			add("invalid_binding", field+".kind", "必须为 command/tool/skill/workflow")
			continue
		}
		if opts.Catalog == nil && opts.Lookup == nil {
			add("catalog_unavailable", field, "未配置 ledgerloom_runtime 工具目录查询器")
			continue
		}
		info, err := lookup(target)
		if err != nil {
			if errors.Is(err, ErrCatalogNotFound) {
				add("binding_not_found", field, fmt.Sprintf("工具目录中不存在 %s", target))
			} else {
				add("catalog_unavailable", field, err.Error())
			}
			continue
		}
		if kind == "skill" && info.Kind != "skill" {
			add("binding_kind_mismatch", field, fmt.Sprintf("%s 不是 skill-only 声明（kind=%s）", target, info.Kind))
			continue
		}
		if kind != "skill" && info.Kind != "command" {
			add("binding_kind_mismatch", field, fmt.Sprintf("%s 不是 spec 叶子命令（kind=%s）", target, info.Kind))
			continue
		}
		if ver != "" && info.SpecVersion != "" && !versionSatisfies(ver, info.SpecVersion) {
			add("binding_version_mismatch", field, fmt.Sprintf("%s 的 spec_version=%s，不满足绑定约束 %s", target, info.SpecVersion, ver))
			continue
		}
		if wf.Limits != nil && wf.Limits.ReadOnly && info.Risk != "read" {
			add("read_only_conflict", field, fmt.Sprintf("工作流声明 read_only，但 %s 的 risk=%s", target, riskLabel(info.Risk)))
		}
		if code, msg := permissionViolation(wf, target, ref); code != "" {
			add(code, field, msg)
		}
		out[role] = ResolvedBinding{
			Kind: kind, Ref: ref, Operation: op, Version: ver, Resolved: target, Risk: info.Risk,
		}
	}
	return out, issues
}

func validateProvenance(wf *Workflow) []Issue {
	if wf == nil || wf.Provenance == nil {
		return nil
	}
	p := wf.Provenance
	var issues []Issue
	add := func(code, field, msg string) {
		issues = append(issues, Issue{Code: code, Field: field, Message: msg})
	}
	switch p.Origin {
	case "", "local", "workflow-pack":
	case "workflow-pack-template":
		for _, f := range []struct{ field, value, msg string }{
			{"forked_from", p.ForkedFrom, "Workflow Pack 模板 fork 必须记录 forked_from"},
			{"base_version", p.BaseVersion, "Workflow Pack 模板 fork 必须记录 base_version"},
			{"base_digest", p.BaseDigest, "Workflow Pack 模板 fork 必须记录 base_digest"},
			{"pack_id", p.PackID, "Workflow Pack 模板 fork 必须记录 pack_id"},
			{"pack_version", p.PackVersion, "Workflow Pack 模板 fork 必须记录 pack_version"},
			{"source_digest", p.SourceDigest, "Workflow Pack 模板 fork 必须记录 source_digest"},
		} {
			if strings.TrimSpace(f.value) == "" {
				add("invalid_provenance", "provenance."+f.field, f.msg)
			}
		}
	case "external":
		for _, f := range []struct{ field, value string }{
			{"source_ref", p.SourceRef}, {"source_version", p.SourceVersion},
			{"license", p.License}, {"trust", p.Trust},
		} {
			if strings.TrimSpace(f.value) == "" {
				add("provenance_incomplete", "provenance."+f.field, "外部来源必须提供 "+f.field)
			}
		}
	default:
		add("invalid_provenance", "provenance.origin", "必须为 local/external/workflow-pack/workflow-pack-template")
	}
	if p.Trust != "" && p.Trust != "trusted" && p.Trust != "review-required" {
		add("invalid_provenance", "provenance.trust", "必须为 trusted/review-required")
	}
	return issues
}

// validatePackProvenance 保证只读模板与工作区 fork 的 provenance 语义不混用：
// 只有 pack scope 可以使用 origin=workflow-pack；只有工作区 fork 可以使用 workflow-pack-template。
func validatePackProvenance(res *Resolved) []Issue {
	if res == nil || res.Workflow == nil {
		return nil
	}
	p := res.Workflow.Provenance
	origin := ""
	if p != nil {
		origin = p.Origin
	}
	var issues []Issue
	if res.Scope == ScopePack {
		if origin != "workflow-pack" {
			issues = append(issues, Issue{Code: "invalid_provenance", Field: "provenance.origin", Message: "Workflow Pack 只读模板必须声明 provenance.origin=workflow-pack"})
		}
		if res.PackID == "" || WorkflowNamespace(res.Workflow.ID) != res.PackID {
			issues = append(issues, Issue{Code: "pack_workflow_namespace", Field: "id", Message: "Workflow Pack 模板 ID 必须使用所属 Pack ID 作为命名空间"})
		}
	} else if origin == "workflow-pack" {
		issues = append(issues, Issue{Code: "invalid_provenance", Field: "provenance.origin", Message: "provenance.origin=workflow-pack 仅用于 Workflow Pack 只读模板；工作区使用请先 fork"})
	}
	if origin == "workflow-pack-template" && res.Scope != ScopeWorkspace {
		issues = append(issues, Issue{Code: "invalid_provenance", Field: "provenance.origin", Message: "workflow-pack-template 仅用于从 Workflow Pack 模板派生的工作区 fork"})
	}
	return issues
}

func permissionViolation(wf *Workflow, target, ref string) (string, string) {
	if wf.Permissions == nil {
		return "", ""
	}
	matches := func(list []string) bool {
		for _, x := range list {
			if x == target || x == ref {
				return true
			}
		}
		return false
	}
	if matches(wf.Permissions.DeniedTools) {
		return "permission_denied", "绑定目标被 permissions.denied_tools 拒绝: " + target
	}
	if len(wf.Permissions.AllowedTools) > 0 && !matches(wf.Permissions.AllowedTools) {
		return "permission_denied", "绑定目标不在 permissions.allowed_tools 白名单内: " + target
	}
	return "", ""
}

func riskLabel(risk string) string {
	if strings.TrimSpace(risk) == "" {
		return "unknown"
	}
	return risk
}

func validateDependencies(wf *Workflow, lookup func(string) (*CatalogInfo, error)) []Issue {
	var issues []Issue
	for i, dep := range wf.Dependencies {
		field := fmt.Sprintf("dependencies[%d].ref", i)
		ref := strings.TrimSpace(dep.Ref)
		if ref == "" {
			issues = append(issues, Issue{Code: "invalid_dependency", Field: field, Message: "不能为空"})
			continue
		}
		if !reSpecLeaf.MatchString(ref) && !reSkillID.MatchString(ref) {
			issues = append(issues, Issue{Code: "invalid_dependency", Field: field, Message: "必须为规范工具 ID"})
			continue
		}
		if lookup == nil {
			issues = append(issues, Issue{Code: "catalog_unavailable", Field: field, Message: "未配置 ledgerloom_runtime 工具目录查询器"})
			continue
		}
		info, err := lookup(ref)
		if err != nil {
			if errors.Is(err, ErrCatalogNotFound) {
				issues = append(issues, Issue{Code: "dependency_not_found", Field: field, Message: "工具目录中不存在 " + ref})
			} else {
				issues = append(issues, Issue{Code: "catalog_unavailable", Field: field, Message: err.Error()})
			}
			continue
		}
		constraint := strings.TrimSpace(dep.Version)
		if constraint != "" {
			if info.SpecVersion == "" {
				issues = append(issues, Issue{Code: "dependency_version_unavailable", Field: fmt.Sprintf("dependencies[%d].version", i), Message: "工具目录未提供版本，无法校验约束 " + constraint})
			} else if !versionSatisfies(constraint, info.SpecVersion) {
				issues = append(issues, Issue{Code: "dependency_version_mismatch", Field: fmt.Sprintf("dependencies[%d].version", i), Message: fmt.Sprintf("%s 的版本 %s 不满足约束 %s", ref, info.SpecVersion, constraint)})
			}
		}
	}
	return issues
}

// versionSatisfies 支持精确、*、>=/<=/>/<、^、~ 约束；版本按数字段比较。
func versionSatisfies(constraint, actual string) bool {
	constraint = strings.TrimSpace(constraint)
	if constraint == "" || constraint == "*" {
		return true
	}
	op := "="
	for _, p := range []string{">=", "<=", ">", "<", "^", "~", "="} {
		if strings.HasPrefix(constraint, p) {
			op = p
			constraint = strings.TrimSpace(strings.TrimPrefix(constraint, p))
			break
		}
	}
	want, ok1 := parseVersion(constraint)
	got, ok2 := parseVersion(actual)
	if !ok1 || !ok2 {
		return constraint == actual
	}
	cmp := compareVersion(got, want)
	switch op {
	case "=":
		return cmp == 0
	case ">=":
		return cmp >= 0
	case "<=":
		return cmp <= 0
	case ">":
		return cmp > 0
	case "<":
		return cmp < 0
	case "^":
		if got[0] != want[0] {
			return false
		}
		return cmp >= 0
	case "~":
		if got[0] != want[0] || got[1] != want[1] {
			return false
		}
		return cmp >= 0
	}
	return false
}

func parseVersion(v string) ([3]int, bool) {
	v = strings.TrimPrefix(strings.TrimSpace(v), "v")
	if i := strings.IndexAny(v, "-+"); i >= 0 {
		v = v[:i]
	}
	parts := strings.Split(v, ".")
	if len(parts) > 3 {
		return [3]int{}, false
	}
	var out [3]int
	for i, p := range parts {
		n := 0
		if p == "" {
			return [3]int{}, false
		}
		for _, r := range p {
			if r < '0' || r > '9' {
				return [3]int{}, false
			}
			n = n*10 + int(r-'0')
		}
		out[i] = n
	}
	return out, true
}

func compareVersion(a, b [3]int) int {
	for i := 0; i < 3; i++ {
		if a[i] < b[i] {
			return -1
		}
		if a[i] > b[i] {
			return 1
		}
	}
	return 0
}

func checkValueType(v any, typ string) error {
	switch typ {
	case "string":
		if _, ok := v.(string); !ok {
			return fmt.Errorf("期望 string，实际 %T", v)
		}
	case "integer":
		switch n := v.(type) {
		case float64:
			if n != float64(int64(n)) {
				return fmt.Errorf("期望 integer，实际 %T", v)
			}
		case int, int8, int16, int32, int64, uint, uint8, uint16, uint32, uint64:
			// 合法整数
		default:
			return fmt.Errorf("期望 integer，实际 %T", v)
		}
	case "number":
		switch v.(type) {
		case float64, float32, int, int64:
		default:
			return fmt.Errorf("期望 number，实际 %T", v)
		}
	case "boolean":
		if _, ok := v.(bool); !ok {
			return fmt.Errorf("期望 boolean，实际 %T", v)
		}
	case "array":
		if _, ok := v.([]any); !ok {
			return fmt.Errorf("期望 array，实际 %T", v)
		}
	case "object":
		if _, ok := v.(map[string]any); !ok {
			return fmt.Errorf("期望 object，实际 %T", v)
		}
	default:
		return fmt.Errorf("未知类型 %q", typ)
	}
	return nil
}

// ValidateInputs 校验并规范化输入（应用默认值、拒绝未知/缺失/类型错误）。
func ValidateInputs(wf *Workflow, provided map[string]any) (map[string]any, []Issue) {
	var issues []Issue
	out := map[string]any{}
	for name, val := range provided {
		if _, ok := wf.Inputs[name]; !ok {
			issues = append(issues, Issue{Code: "unknown_input", Field: "inputs." + name, Message: "未在 inputs 中声明"})
			continue
		}
		out[name] = val
	}
	for name, spec := range wf.Inputs {
		val, ok := out[name]
		if !ok {
			if spec.Default != nil {
				out[name] = spec.Default
				continue
			}
			if spec.Required {
				issues = append(issues, Issue{Code: "missing_input", Field: "inputs." + name, Message: "必填输入缺失"})
			}
			continue
		}
		if err := checkValueType(val, spec.Type); err != nil {
			issues = append(issues, Issue{Code: "invalid_input", Field: "inputs." + name, Message: err.Error()})
			continue
		}
		if len(spec.Enum) > 0 {
			found := false
			for _, ev := range spec.Enum {
				if fmt.Sprint(ev) == fmt.Sprint(val) {
					found = true
					break
				}
			}
			if !found {
				issues = append(issues, Issue{Code: "invalid_input", Field: "inputs." + name, Message: "不在 enum 允许值内"})
			}
		}
	}
	return out, issues
}

// ValidationErrorFrom 将问题列表转为错误（空列表返回 nil）。
func ValidationErrorFrom(issues []Issue) error {
	if len(issues) == 0 {
		return nil
	}
	return &ValidationError{Issues: issues}
}

// HasIssueCode 报告问题列表是否包含指定 code。
func HasIssueCode(issues []Issue, code string) bool {
	for _, it := range issues {
		if it.Code == code {
			return true
		}
	}
	return false
}
