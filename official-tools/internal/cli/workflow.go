package cli

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"text/tabwriter"

	"ledgerloom-official-tools/internal/contract"
	"ledgerloom-official-tools/internal/docreg"
	"ledgerloom-official-tools/internal/workflow"
)

type stringListFlag []string

func (s *stringListFlag) String() string { return strings.Join(*s, ",") }
func (s *stringListFlag) Set(v string) error {
	*s = append(*s, v)
	return nil
}

func (a *App) extensionVersionRoot() string {
	// Installed layout: <version-root>/lg + extensions-site/ + config/.
	// Source checkout: ./lg at repo root + packages/ + py/ (dev extensions auto-trusted by workflow layer).
	if v := strings.TrimSpace(os.Getenv("LEDGERLOOM_VERSION_ROOT")); v != "" {
		return filepath.Clean(v)
	}
	if exe, err := os.Executable(); err == nil {
		if resolved, err := filepath.EvalSymlinks(exe); err == nil {
			exe = resolved
		}
		return filepath.Dir(exe)
	}
	if prefix := strings.TrimSpace(os.Getenv("LEDGERLOOM_PREFIX")); prefix != "" {
		return filepath.Join(prefix, "current")
	}
	return ""
}

func (a *App) workflowStore() *workflow.Store {
	cat := a.WorkflowCatalog
	if cat == nil {
		cat = workflow.NewNativeCatalog(a.pythonLibPath(), a.extensionVersionRoot())
	}
	versionRoot := a.extensionVersionRoot()
	store := workflow.NewStore(a.workspacePath(), cat)
	sources, issues := workflow.DiscoverWorkflowPacks(versionRoot)
	store.Packs = sources
	store.PackIssues = issues
	return store
}

func workflowErrCode(err error) int {
	var nf *workflow.NotFoundError
	if errors.As(err, &nf) {
		return ExitNotFound
	}
	var ve *workflow.ValidationError
	if errors.As(err, &ve) {
		if ve.HasCode("catalog_unavailable") {
			return ExitRuntime
		}
		return ExitInvalid
	}
	var cu *workflow.CatalogUnavailableError
	if errors.As(err, &cu) {
		return ExitRuntime
	}
	return ExitRuntime
}

func (a *App) workflowError(err error) int {
	fmt.Fprintf(a.Stderr, "❌ %v\n", err)
	return workflowErrCode(err)
}

func (a *App) cmdWorkflow(args []string) int {
	if len(args) == 0 {
		a.workflowUsage()
		return ExitNotFound
	}
	if _, ok := a.requireWorkspace(); !ok {
		return ExitRuntime
	}
	switch args[0] {
	case "list":
		return a.cmdWorkflowList(args[1:])
	case "show":
		return a.cmdWorkflowShow(args[1:])
	case "validate":
		return a.cmdWorkflowValidate(args[1:])
	case "check":
		return a.cmdWorkflowCheck(args[1:])
	case "render":
		return a.cmdWorkflowRender(args[1:])
	case "start":
		return a.cmdWorkflowStart(args[1:])
	case "finish":
		return a.cmdWorkflowFinish(args[1:])
	case "runs":
		return a.cmdWorkflowRuns(args[1:])
	case "inspect":
		return a.cmdWorkflowInspect(args[1:])
	case "release":
		return a.cmdWorkflowRelease(args[1:])
	case "rollback":
		return a.cmdWorkflowRollback(args[1:])
	case "diff":
		return a.cmdWorkflowDiff(args[1:])
	case "fork":
		return a.cmdWorkflowFork(args[1:])
	case "upgrade":
		return a.cmdWorkflowUpgrade(args[1:])
	case "env":
		return a.cmdWorkflowEnv(args[1:])
	case "calls":
		return a.cmdWorkflowCalls(args[1:])
	case "pack":
		return a.cmdWorkflowPack(args[1:])
	case "pack-list":
		return a.cmdWorkflowPack(append([]string{"list"}, args[1:]...))
	case "eval":
		return a.cmdWorkflowEval(args[1:])
	case "lint":
		return a.cmdWorkflowLint(args[1:])
	case "help", "--help", "-h":
		a.workflowUsage()
		return ExitOK
	default:
		fmt.Fprintf(a.Stderr, "未知 workflow 子命令: %s\n\n", args[0])
		a.workflowUsage()
		return ExitNotFound
	}
}

func (a *App) workflowUsage() {
	fmt.Fprintln(a.Stderr, `用法（默认轻量 prompt 模式）:
  lg workflow list [--scope workspace|pack|all] [--pack PACK-ID] [--namespace NS] [--status active|draft|deprecated|all] [--tag TAG] [--json]
  lg workflow list --source pack --pack <pack-id> [--json]  显式查看已安装 Workflow Pack 的只读工作流模板（默认 all 不含 pack）
  lg workflow list --project ID [--json]      列出项目本地工作流（不受公共资产管理）
  lg workflow show <workflow-id> [--project ID] [--json] [--prompt]      默认入口：读 prompt/元数据；--project 优先解析项目本地工作流
  lg workflow render <workflow-id> [--project ID] [--input key=value ...] [--json]  默认入口：渲染 prompt + 上下文 + 契约
  lg workflow validate [<workflow-id>] [--json]
  lg workflow check <workflow-id> [--json]      作者/发布门禁：validate + lint --strict + eval
  lg workflow release <workflow-id> [--label LABEL ...] [--json]  发布前自动执行 check
  lg workflow rollback <workflow-id> <version> [--json]
  lg workflow diff <workflow-id> <from-version> <to-version> [--json]
  lg workflow fork <workflow-pack-template-id> [--as <new-id>] [--force] [--json]  从 Workflow Pack 只读模板创建/覆盖工作区 fork
  lg workflow upgrade <fork-id> [--dry-run] [--json]  按 base_digest 从当前 Workflow Pack 上游模板升级 fork（冲突不覆盖）
  lg workflow pack list [--json]  Workflow Pack 模板只读列表；安装/卸载使用 LedgerLoom Package
  lg workflow eval <workflow-id> [--json]
  lg workflow lint [<workflow-id>] [--strict] [--json]

可选受管运行（不执行 prompt；仅建运行上下文/证据收口，按需使用）:
  lg workflow start <workflow-id> --project ID [--input key=value ...] [--allow-draft] [--allow-deprecated] [--yes] [--json]  自动 check + release 基线 + report 骨架
  lg workflow finish <run-id> --project ID --status completed|partial|failed|abandoned [--artifact PATH ...] [--note TEXT ...] [--takeover TEXT ...] [--summary TEXT] [--json]
  lg workflow runs <project-id> [--json]
  lg workflow inspect <run-id> --project ID [--json]  聚合查看 manifest/env/calls

工作流对象：workflows/<id>/workflow.json + prompt.md（最佳/默认形式）+ 可选 references/ scripts/ helpers。
工作流属于 LedgerLoom 工作流库（可执行工作区实例 + 已安装 Workflow Pack 的只读上游模板），不属于某个项目；默认用 show/render 读取 prompt，由 Agent/Harness 执行。
Workflow Pack 只读模板可 list/show/check，不能直接 render/start/release；必须 fork 到工作区后治理。
prompt 由 Agent/Harness 执行，lg 不执行自然语言；start/finish 只是可选受管运行，不是默认必需步骤。`)
}

func parseInputFlags(values []string) (map[string]any, error) {
	out := map[string]any{}
	for _, raw := range values {
		idx := strings.Index(raw, "=")
		if idx <= 0 {
			return nil, fmt.Errorf("--input 需要 key=value: %q", raw)
		}
		key := strings.TrimSpace(raw[:idx])
		valText := raw[idx+1:]
		var val any
		if err := json.Unmarshal([]byte(valText), &val); err != nil {
			val = valText
		}
		out[key] = val
	}
	return out, nil
}

func (a *App) cmdWorkflowList(args []string) int {
	fs := flag.NewFlagSet("workflow list", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	scope := fs.String("scope", "all", "workspace|pack|all（all 默认只列 workspace，不含 Workflow Pack 只读模板）")
	sourceAlias := fs.String("source", "", "来源别名，如 pack（等价 --scope pack）")
	packFilter := fs.String("pack", "", "只列出指定 Workflow Pack ID 提供的只读工作流模板")
	project := fs.String("project", "", "项目/需求 ID：列出项目本地工作流（不受公共资产管理）")
	status := fs.String("status", "active", "active|draft|deprecated|all")
	ns := fs.String("namespace", "", "按命名空间过滤（ID 前缀）")
	tag := fs.String("tag", "", "按标签过滤")
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) > 0 {
		fmt.Fprintf(a.Stderr, "workflow list 不接受位置参数: %v\n", positionals)
		return ExitNotFound
	}
	if strings.TrimSpace(*project) != "" {
		items, err := workflow.ListProjectWorkflows(a.workflowStore(), *project)
		if err != nil {
			return a.workflowError(err)
		}
		if *asJSON {
			return a.writeJSON(items)
		}
		if len(items) == 0 {
			fmt.Fprintln(a.Stdout, "（项目没有本地工作流）")
			return ExitOK
		}
		tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
		fmt.Fprintln(tw, "ID\tNAME\tVERSION\tSCOPE\tPROMPT")
		for _, it := range items {
			fmt.Fprintf(tw, "%s\t%s\t%s\tproject\t%s\n", it.ID, it.Name, dash(it.Version), it.PromptPath)
		}
		tw.Flush()
		return ExitOK
	}
	if strings.TrimSpace(*sourceAlias) != "" {
		*scope = strings.TrimSpace(*sourceAlias)
	}
	switch *scope {
	case "workspace", "pack", "all":
	default:
		fmt.Fprintf(a.Stderr, "scope 取值非法: %q\n", *scope)
		return ExitInvalid
	}
	switch *status {
	case "active", "draft", "deprecated", "all":
	default:
		fmt.Fprintf(a.Stderr, "status 取值非法: %q\n", *status)
		return ExitInvalid
	}
	entries, issues, err := a.workflowStore().ListCatalog()
	if err != nil {
		return a.workflowError(err)
	}
	for _, it := range issues {
		fmt.Fprintf(a.Stderr, "⚠️  %s: %s\n", it.Field, it.Message)
	}
	filtered := make([]workflow.CatalogEntry, 0, len(entries))
	packIDFilter := strings.TrimSpace(*packFilter)
	for _, e := range entries {
		if packIDFilter != "" && *scope == "all" {
			// --pack 显式点名时，即使默认 all 也只展示匹配的只读模板。
			if e.Scope != workflow.ScopePack || e.PackID != packIDFilter {
				continue
			}
		} else {
			if *scope == "all" {
				if e.Scope == workflow.ScopePack {
					continue
				}
			} else if string(e.Scope) != *scope {
				continue
			}
			if packIDFilter != "" && (e.Scope != workflow.ScopePack || e.PackID != packIDFilter) {
				continue
			}
		}
		if *status != "all" && string(e.Status) != *status {
			continue
		}
		if *ns != "" && e.Namespace != *ns {
			continue
		}
		if *tag != "" && !hasString(e.Tags, *tag) {
			continue
		}
		filtered = append(filtered, e)
	}
	if *asJSON {
		if filtered == nil {
			filtered = []workflow.CatalogEntry{}
		}
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(filtered); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}
	if len(filtered) == 0 {
		fmt.Fprintln(a.Stdout, "（无匹配工作流）")
		return ExitOK
	}
	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "ID\tNAMESPACE\tNAME\tVERSION\tSTATUS\tSCOPE\tSUMMARY")
	for _, e := range filtered {
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%s\t%s\n", e.ID, e.Namespace, e.Name, e.Version, e.Status, e.Scope, e.Summary)
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

func (a *App) cmdWorkflowShow(args []string) int {
	fs := flag.NewFlagSet("workflow show", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	withPrompt := fs.Bool("prompt", false, "输出 prompt 正文")
	project := fs.String("project", "", "项目/需求 ID：优先解析项目本地工作流")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow show <workflow-id> [--project ID] [--json] [--prompt]")
		return ExitNotFound
	}
	store := a.workflowStore()
	var res *workflow.Resolved
	if strings.TrimSpace(*project) != "" {
		res, err = store.ResolveProjectWorkflow(*project, positionals[0])
		if err != nil {
			var nf *workflow.NotFoundError
			if !errors.As(err, &nf) {
				return a.workflowError(err)
			}
			res, err = store.Resolve(positionals[0])
		}
	} else {
		res, err = store.Resolve(positionals[0])
	}
	if err != nil {
		return a.workflowError(err)
	}
	var prompt string
	if *withPrompt {
		b, err := os.ReadFile(res.PromptPath)
		if err != nil {
			fmt.Fprintf(a.Stderr, "读取 prompt 失败: %v\n", err)
			return ExitRuntime
		}
		prompt = string(b)
	}
	resolvedDocs := []workflow.ResolvedDoc{}
	if len(res.Workflow.Execution.DocRefs) > 0 {
		ds := docreg.Load(a.workspacePath())
		for _, id := range res.Workflow.Execution.DocRefs {
			if doc, err := ds.Resolve(id); err == nil {
				resolvedDocs = append(resolvedDocs, workflow.ResolvedDoc{
					ID: doc.ID, Kind: doc.Kind, Version: doc.Version, Status: doc.Status,
					Scope: doc.Scope, Path: doc.AbsPath(a.workspacePath()),
				})
			}
		}
	}
	if *asJSON {
		out := map[string]any{
			"workflow": res.Workflow, "namespace": workflow.WorkflowNamespace(res.Workflow.ID),
			"scope": res.Scope, "dir": res.Dir,
			"prompt_path": res.PromptPath, "digest": res.Digest,
			"bundle_digest": res.BundleDigest, "labels": res.Labels,
			"resolved_docs": resolvedDocs,
		}
		if res.PackID != "" {
			out["pack_id"] = res.PackID
			out["pack_version"] = res.PackVersion
		}
		if res.Release != nil {
			out["release"] = res.Release
		}
		if len(res.Shadowed) > 0 {
			out["shadowed"] = res.Shadowed
		}
		if *withPrompt {
			out["prompt"] = prompt
		}
		return a.writeJSON(out)
	}
	if *withPrompt {
		fmt.Fprint(a.Stdout, prompt)
		return ExitOK
	}
	wf := res.Workflow
	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	row := func(k, v string) { fmt.Fprintf(tw, "%s\t%s\n", k, dash(v)) }
	row("ID", wf.ID)
	row("命名空间", workflow.WorkflowNamespace(wf.ID))
	row("名称", wf.Name)
	row("版本", wf.Version)
	row("状态", string(wf.Status))
	row("作用域", string(res.Scope))
	if res.PackID != "" {
		row("Workflow Pack", res.PackID+"@"+res.PackVersion+"（只读模板；先 fork 到工作区）")
	}
	row("负责人", wf.Owner)
	row("摘要", wf.Summary)
	row("适用", strings.Join(wf.WhenToUse, "；"))
	row("不适用", strings.Join(wf.NotFor, "；"))
	row("标签", strings.Join(wf.Tags, ", "))
	row("目录", res.Dir)
	row("Prompt", res.PromptPath)
	row("摘要值", res.Digest)
	row("Bundle 摘要", res.BundleDigest)
	row("发布标签", strings.Join(res.Labels, ", "))
	row("文档引用", strings.Join(wf.Execution.DocRefs, ", "))
	if res.Release != nil {
		row("发布版本", res.Release.Version)
	}
	if len(res.Shadowed) > 0 {
		var parts []string
		for _, s := range res.Shadowed {
			parts = append(parts, string(s.Scope)+":"+s.Dir)
		}
		row("覆盖", strings.Join(parts, "；"))
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

func (a *App) cmdWorkflowValidate(args []string) int {
	fs := flag.NewFlagSet("workflow validate", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) > 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow validate [<workflow-id>] [--json]")
		return ExitNotFound
	}
	store := a.workflowStore()
	var results []workflow.ValidationResult
	var scanIssues []workflow.Issue
	if len(positionals) == 1 {
		res, err := store.Resolve(positionals[0])
		if err != nil {
			return a.workflowError(err)
		}
		issues := store.Validate(res)
		results = []workflow.ValidationResult{{
			ID: res.Workflow.ID, Scope: res.Scope, Dir: res.Dir, OK: len(issues) == 0, Issues: issues,
		}}
	} else {
		results, scanIssues, err = store.ValidateAll()
		if err != nil {
			return a.workflowError(err)
		}
	}
	ok := len(scanIssues) == 0
	hasCatalogUnavailable := false
	for _, r := range results {
		if !r.OK {
			ok = false
		}
		if workflow.HasIssueCode(r.Issues, "catalog_unavailable") {
			hasCatalogUnavailable = true
		}
	}
	if *asJSON {
		if results == nil {
			results = []workflow.ValidationResult{}
		}
		out := map[string]any{"ok": ok, "results": results}
		if len(scanIssues) > 0 {
			out["scan_issues"] = scanIssues
		}
		if code := a.writeJSON(out); code != ExitOK {
			return code
		}
	} else {
		for _, it := range scanIssues {
			fmt.Fprintf(a.Stdout, "❌ 扫描问题: %s: %s\n", it.Field, it.Message)
		}
		for _, r := range results {
			if r.OK {
				fmt.Fprintf(a.Stdout, "✅ %s (%s)\n", r.ID, r.Scope)
				continue
			}
			fmt.Fprintf(a.Stdout, "❌ %s (%s)\n", r.ID, r.Scope)
			for _, it := range r.Issues {
				fmt.Fprintf(a.Stdout, "   - %s: %s\n", it.Field, it.Message)
			}
		}
		if len(results) == 0 && len(scanIssues) == 0 {
			fmt.Fprintln(a.Stdout, "（未发现工作流）")
		}
	}
	if hasCatalogUnavailable {
		return ExitRuntime
	}
	if !ok {
		return ExitInvalid
	}
	return ExitOK
}

func (a *App) cmdWorkflowRender(args []string) int {
	fs := flag.NewFlagSet("workflow render", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	project := fs.String("project", "", "项目/需求 ID")
	asJSON := fs.Bool("json", false, "输出 JSON")
	var inputFlags stringListFlag
	fs.Var(&inputFlags, "input", "输入 key=value（可重复）")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow render <workflow-id> [--project ID] [--input key=value ...] [--json]")
		return ExitNotFound
	}
	inputs, err := parseInputFlags(inputFlags)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitNotFound
	}
	store := a.workflowStore()
	res, err := store.Resolve(positionals[0])
	if strings.TrimSpace(*project) != "" {
		if local, lerr := store.ResolveProjectWorkflow(*project, positionals[0]); lerr == nil {
			res = local
			err = nil
		} else {
			var nf *workflow.NotFoundError
			if !errors.As(lerr, &nf) {
				return a.workflowError(lerr)
			}
		}
	}
	if err != nil {
		return a.workflowError(err)
	}
	rendered, err := workflow.Render(store, res, workflow.RenderOptions{ProjectID: *project, Inputs: inputs})
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(rendered)
	}
	fmt.Fprint(a.Stdout, rendered.Prompt)
	return ExitOK
}

func (a *App) cmdWorkflowStart(args []string) int {
	fs := flag.NewFlagSet("workflow start", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	project := fs.String("project", "", "项目/需求 ID（必填）")
	asJSON := fs.Bool("json", false, "输出 JSON")
	allowDraft := fs.Bool("allow-draft", false, "允许启动 draft 工作流")
	allowDeprecated := fs.Bool("allow-deprecated", false, "允许启动 deprecated 工作流")
	confirmed := fs.Bool("yes", false, "确认启动 requires_confirmation 的工作流")
	var inputFlags stringListFlag
	fs.Var(&inputFlags, "input", "输入 key=value（可重复）")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 || strings.TrimSpace(*project) == "" {
		fmt.Fprintln(a.Stderr, "用法（可选受管运行，不执行 prompt）: lg workflow start <workflow-id> --project ID [--input key=value ...] [--allow-draft] [--allow-deprecated] [--yes] [--json]  自动 check + release 基线 + report 骨架")
		return ExitNotFound
	}
	inputs, err := parseInputFlags(inputFlags)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitNotFound
	}
	store := a.workflowStore()
	res, err := store.Resolve(positionals[0])
	if local, lerr := store.ResolveProjectWorkflow(*project, positionals[0]); lerr == nil {
		res = local
		err = nil
	} else {
		var nf *workflow.NotFoundError
		if !errors.As(lerr, &nf) {
			return a.workflowError(lerr)
		}
	}
	if err != nil {
		return a.workflowError(err)
	}
	result, err := workflow.Start(store, res, workflow.StartOptions{
		ProjectID: *project, Inputs: inputs, AllowDraft: *allowDraft, AllowDeprecated: *allowDeprecated,
		Confirmed: *confirmed,
	})
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(result)
	}
	fmt.Fprintf(a.Stdout, "workflow run %s\n  workflow %s@%s\n  status   %s\n  run_dir  %s\n  manifest %s\n  prompt   %s\n  report   %s\n",
		result.RunID, res.Workflow.ID, res.Workflow.Version, result.Manifest.Status,
		result.RunDir, result.ManifestPath, result.PromptPath, result.ReportPath)
	for _, k := range []string{"LG_RUN_ID", "LG_RUN_DIR", "LG_WORKFLOW_RUN_ID", "LG_TRACE_ID", "LG_SPAN_ID", "TRACEPARENT"} {
		if v := result.Env[k]; v != "" {
			fmt.Fprintf(a.Stdout, "  export %s=%s\n", k, v)
		}
	}
	fmt.Fprintf(a.Stdout, "\n%s", result.Render.Prompt)
	return ExitOK
}

func (a *App) cmdWorkflowFinish(args []string) int {
	fs := flag.NewFlagSet("workflow finish", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	project := fs.String("project", "", "项目/需求 ID（必填）")
	status := fs.String("status", "", "completed|partial|failed|abandoned（必填）")
	summary := fs.String("summary", "", "结果摘要")
	asJSON := fs.Bool("json", false, "输出 JSON")
	var artifacts, notes, takeovers, deviations stringListFlag
	fs.Var(&artifacts, "artifact", "产物路径（可重复）")
	fs.Var(&notes, "note", "备注（可重复）")
	fs.Var(&takeovers, "takeover", "接管/偏离说明（可重复）")
	fs.Var(&deviations, "deviation", "结构化偏离 JSON（可重复）：{step,reason,actual_command,evidence,operator}")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 || strings.TrimSpace(*project) == "" || strings.TrimSpace(*status) == "" {
		fmt.Fprintln(a.Stderr, "用法（可选受管运行）: lg workflow finish <run-id> --project ID --status completed|partial|failed|abandoned [--artifact PATH ...] [--note TEXT ...] [--takeover TEXT ...] [--deviation JSON ...] [--summary TEXT] [--json]")
		return ExitNotFound
	}
	var parsedDeviations []contract.WorkflowDeviation
	for _, raw := range deviations {
		var d contract.WorkflowDeviation
		if err := json.Unmarshal([]byte(raw), &d); err != nil {
			fmt.Fprintf(a.Stderr, "--deviation 需要 JSON 对象: %v\n", err)
			return ExitNotFound
		}
		parsedDeviations = append(parsedDeviations, d)
	}
	manifest, err := workflow.Finish(a.workflowStore(), workflow.FinishOptions{
		ProjectID: *project, RunID: positionals[0], Status: *status,
		Artifacts: artifacts, Notes: notes, Takeover: takeovers, Deviations: parsedDeviations, Summary: *summary,
	})
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(manifest)
	}
	fmt.Fprintf(a.Stdout, "workflow run %s\n  workflow %s@%s\n  status   %s（exit %d，%.1fs）\n  artifacts %d\n",
		manifest.RunID, manifest.Workflow.ID, manifest.Workflow.Version,
		manifest.Status, manifest.ExitCode, manifest.DurationS, len(manifest.Artifacts))
	if manifest.Summary != "" {
		fmt.Fprintf(a.Stdout, "  summary  %s\n", manifest.Summary)
	}
	return ExitOK
}

func (a *App) cmdWorkflowRuns(args []string) int {
	fs := flag.NewFlagSet("workflow runs", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow runs <project-id> [--json]")
		return ExitNotFound
	}
	items, err := workflow.ListRuns(a.workflowStore(), positionals[0])
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		if items == nil {
			items = []*contract.Manifest{}
		}
		return a.writeJSON(items)
	}
	if len(items) == 0 {
		fmt.Fprintf(a.Stdout, "%s 暂无工作流运行记录\n", positionals[0])
		return ExitOK
	}
	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "RUN_ID\tWORKFLOW\tVERSION\tSTATUS\tSTARTED\tDURATION\tNOTES")
	for _, m := range items {
		notes := ""
		if m.Workflow != nil && len(m.Workflow.Notes) > 0 {
			notes = strings.Join(m.Workflow.Notes, "；")
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%.1fs\t%s\n",
			m.RunID, m.Workflow.ID, m.Workflow.Version, m.Status, m.StartedAt, m.DurationS, dash(notes))
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

func (a *App) cmdWorkflowRelease(args []string) int {
	fs := flag.NewFlagSet("workflow release", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	var labels stringListFlag
	fs.Var(&labels, "label", "发布标签（可重复，默认 active）")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow release <workflow-id> [--label LABEL ...] [--json]")
		return ExitNotFound
	}
	store := a.workflowStore()
	res, err := store.ResolveWorking(positionals[0])
	if err != nil {
		return a.workflowError(err)
	}
	rel, err := store.ReleaseWorkflow(res, labels, nil)
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(rel)
	}
	fmt.Fprintf(a.Stdout, "workflow release %s@%s\n  bundle %s\n  labels %s\n", rel.ID, rel.Version, rel.BundleDigest, strings.Join(rel.Labels, ", "))
	return ExitOK
}

func (a *App) cmdWorkflowRollback(args []string) int {
	fs := flag.NewFlagSet("workflow rollback", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 2 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow rollback <workflow-id> <version> [--json]")
		return ExitNotFound
	}
	rel, err := a.workflowStore().Rollback(positionals[0], positionals[1])
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(rel)
	}
	fmt.Fprintf(a.Stdout, "workflow rollback %s -> %s (active)\n", rel.ID, rel.Version)
	return ExitOK
}

func (a *App) cmdWorkflowDiff(args []string) int {
	fs := flag.NewFlagSet("workflow diff", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 3 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow diff <workflow-id> <from-version> <to-version> [--json]")
		return ExitNotFound
	}
	diff, err := a.workflowStore().DiffReleases(positionals[0], positionals[1], positionals[2])
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(diff)
	}
	fmt.Fprintf(a.Stdout, "workflow diff %s %s -> %s\n  from %s\n  to   %s\n", diff.ID, diff.From, diff.To, diff.FromDigest, diff.ToDigest)
	for _, p := range diff.Added {
		fmt.Fprintf(a.Stdout, "  + %s\n", p)
	}
	for _, p := range diff.Removed {
		fmt.Fprintf(a.Stdout, "  - %s\n", p)
	}
	for _, p := range diff.Changed {
		fmt.Fprintf(a.Stdout, "  ~ %s\n", p)
	}
	if len(diff.Added)+len(diff.Removed)+len(diff.Changed) == 0 {
		fmt.Fprintln(a.Stdout, "  （无资产差异）")
	}
	return ExitOK
}

func (a *App) cmdWorkflowEnv(args []string) int {
	fs := flag.NewFlagSet("workflow env", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	project := fs.String("project", "", "项目/需求 ID（必填）")
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 || strings.TrimSpace(*project) == "" {
		fmt.Fprintln(a.Stderr, "用法: lg workflow env <run-id> --project ID [--json]")
		return ExitNotFound
	}
	env, err := workflow.RunEnv(a.workflowStore(), *project, positionals[0])
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(env)
	}
	keys := make([]string, 0, len(env))
	for k := range env {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		fmt.Fprintf(a.Stdout, "export %s=%s\n", k, env[k])
	}
	return ExitOK
}

func (a *App) cmdWorkflowCalls(args []string) int {
	fs := flag.NewFlagSet("workflow calls", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	project := fs.String("project", "", "项目/需求 ID（必填）")
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 || strings.TrimSpace(*project) == "" {
		fmt.Fprintln(a.Stderr, "用法: lg workflow calls <run-id> --project ID [--json]")
		return ExitNotFound
	}
	calls, err := workflow.ReadCalls(a.workflowStore(), *project, positionals[0])
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(calls)
	}
	if len(calls) == 0 {
		fmt.Fprintln(a.Stdout, "（暂无调用记录）")
		return ExitOK
	}
	for _, c := range calls {
		fmt.Fprintln(a.Stdout, string(c))
	}
	return ExitOK
}

func (a *App) cmdWorkflowCheck(args []string) int {
	fs := flag.NewFlagSet("workflow check", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow check <workflow-id> [--json]")
		return ExitNotFound
	}
	store := a.workflowStore()
	res, err := store.Resolve(positionals[0])
	if err != nil {
		return a.workflowError(err)
	}
	result, err := workflow.Check(store, res)
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		code := a.writeJSON(result)
		if !result.OK && code == ExitOK {
			return ExitInvalid
		}
		return code
	}
	if result.OK {
		fmt.Fprintf(a.Stdout, "✅ %s check 通过（validate/lint/eval）\n", result.ID)
		return ExitOK
	}
	fmt.Fprintf(a.Stderr, "❌ %s check 失败\n", result.ID)
	for _, it := range result.ValidateIssues {
		fmt.Fprintf(a.Stderr, "   - validate [%s] %s\n", it.Code, it.Message)
	}
	for _, it := range result.Lint.Issues {
		fmt.Fprintf(a.Stderr, "   - lint [%s] %s\n", it.Code, it.Message)
	}
	for _, ev := range result.Evals {
		if ev.OK {
			continue
		}
		for _, it := range ev.Issues {
			fmt.Fprintf(a.Stderr, "   - eval %s/%s [%s] %s\n", filepath.Base(ev.File), ev.Name, it.Code, it.Message)
		}
	}
	if result.EvalError != "" {
		fmt.Fprintf(a.Stderr, "   - eval [eval_error] %s\n", result.EvalError)
	}
	return ExitInvalid
}

func (a *App) cmdWorkflowInspect(args []string) int {
	fs := flag.NewFlagSet("workflow inspect", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	project := fs.String("project", "", "项目/需求 ID（必填）")
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 || strings.TrimSpace(*project) == "" {
		fmt.Fprintln(a.Stderr, "用法: lg workflow inspect <run-id> --project ID [--json]")
		return ExitNotFound
	}
	inspect, err := workflow.InspectRun(a.workflowStore(), *project, positionals[0])
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(inspect)
	}
	m := inspect.Manifest
	fmt.Fprintf(a.Stdout, "run %s  status=%s  project=%s\n", m.RunID, m.Status, m.ReqID)
	if m.Workflow != nil {
		fmt.Fprintf(a.Stdout, "workflow %s@%s\n", m.Workflow.ID, m.Workflow.Version)
	}
	keys := make([]string, 0, len(inspect.Env))
	for k := range inspect.Env {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		fmt.Fprintf(a.Stdout, "export %s=%s\n", k, inspect.Env[k])
	}
	fmt.Fprintf(a.Stdout, "calls %d\n", len(inspect.Calls))
	for _, c := range inspect.Calls {
		fmt.Fprintln(a.Stdout, string(c))
	}
	return ExitOK
}

func (a *App) cmdWorkflowEval(args []string) int {
	fs := flag.NewFlagSet("workflow eval", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow eval <workflow-id> [--json]")
		return ExitNotFound
	}
	store := a.workflowStore()
	res, err := store.Resolve(positionals[0])
	if err != nil {
		return a.workflowError(err)
	}
	results, err := workflow.RunEvals(store, res)
	if err != nil {
		return a.workflowError(err)
	}
	ok := true
	for _, r := range results {
		if !r.OK {
			ok = false
		}
	}
	if *asJSON {
		out := map[string]any{"ok": ok, "results": results}
		if code := a.writeJSON(out); code != ExitOK {
			return code
		}
	} else {
		if len(results) == 0 {
			fmt.Fprintln(a.Stdout, "（未声明 eval）")
		}
		for _, r := range results {
			if r.OK {
				fmt.Fprintf(a.Stdout, "✅ %s / %s\n", filepath.Base(r.File), r.Name)
				continue
			}
			fmt.Fprintf(a.Stdout, "❌ %s / %s\n", filepath.Base(r.File), r.Name)
			for _, it := range r.Issues {
				fmt.Fprintf(a.Stdout, "   - %s: %s\n", it.Code, it.Message)
			}
		}
	}
	if !ok {
		return ExitInvalid
	}
	return ExitOK
}

func (a *App) cmdWorkflowLint(args []string) int {
	fs := flag.NewFlagSet("workflow lint", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	strict := fs.Bool("strict", false, "有问题时返回非零")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) > 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow lint [<workflow-id>] [--strict] [--json]")
		return ExitNotFound
	}
	store := a.workflowStore()
	var results []workflow.LintResult
	if len(positionals) == 1 {
		res, err := store.Resolve(positionals[0])
		if err != nil {
			return a.workflowError(err)
		}
		results = []workflow.LintResult{workflow.Lint(store, res)}
	} else {
		results, err = store.LintAll()
		if err != nil {
			return a.workflowError(err)
		}
	}
	ok := true
	for _, r := range results {
		if !r.OK {
			ok = false
		}
	}
	if *asJSON {
		out := map[string]any{"ok": ok, "results": results}
		if code := a.writeJSON(out); code != ExitOK {
			return code
		}
	} else {
		for _, r := range results {
			if r.OK {
				fmt.Fprintf(a.Stdout, "✅ %s\n", r.ID)
				continue
			}
			fmt.Fprintf(a.Stdout, "⚠️  %s\n", r.ID)
			for _, it := range r.Issues {
				fmt.Fprintf(a.Stdout, "   - %s: %s\n", it.Code, it.Message)
			}
		}
	}
	if *strict && !ok {
		return ExitInvalid
	}
	return ExitOK
}
func (a *App) cmdWorkflowFork(args []string) int {
	fs := flag.NewFlagSet("workflow fork", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	as := fs.String("as", "", "派生 fork 的新工作流 ID（默认同 ID 覆盖工作区）")
	force := fs.Bool("force", false, "覆盖已存在的工作区工作流")
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow fork <workflow-pack-template-id> [--as <new-id>] [--force] [--json]")
		return ExitNotFound
	}
	res, err := workflow.ForkWorkflow(a.workflowStore(), positionals[0], *as, *force, nil)
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		return a.writeJSON(res)
	}
	fmt.Fprintf(a.Stdout, "已 fork %s@%s → %s\n  dir: %s\n  base_digest: %s\n", res.SourceID, res.SourceVersion, res.TargetID, res.TargetDir, res.BaseDigest)
	if res.PackID != "" {
		fmt.Fprintf(a.Stdout, "  workflow pack: %s@%s (source_digest %s)\n", res.PackID, res.PackVersion, res.SourceDigest)
	}
	return ExitOK
}

func (a *App) cmdWorkflowUpgrade(args []string) int {
	fs := flag.NewFlagSet("workflow upgrade", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	dryRun := fs.Bool("dry-run", false, "只检查/报告，不写入")
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg workflow upgrade <fork-id> [--dry-run] [--json]")
		return ExitNotFound
	}
	res, err := workflow.UpgradeFork(a.workflowStore(), positionals[0], *dryRun, nil)
	if err != nil {
		return a.workflowError(err)
	}
	if *asJSON {
		a.writeJSON(res)
	} else {
		upstreamLabel := "workflow pack " + res.PackID
		fmt.Fprintf(a.Stdout, "upgrade %s: %s\n  fork: %s@%s (%s)\n  base: %s (%s)\n  %s: %s (%s)\n", res.ID, res.Status, res.ID, res.ForkVersion, res.ForkDigest, res.BaseVersion, res.BaseDigest, upstreamLabel, res.UpstreamVersion, res.UpstreamDigest)
		if len(res.ChangedFiles) > 0 {
			fmt.Fprintf(a.Stdout, "  changed: %s\n", strings.Join(res.ChangedFiles, ", "))
		}
	}
	if res.Status == "conflict" {
		return ExitInvalid
	}
	return ExitOK
}
