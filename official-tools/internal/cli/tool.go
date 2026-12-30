package cli

import (
	"bytes"
	"encoding/json"
	"fmt"
	"sort"
	"strings"

	"ledgerloom-official-tools/internal/mcpclient"
	"ledgerloom-official-tools/internal/version"
	"ledgerloom-official-tools/internal/workflow"
)

// toolEnvelope is the stable machine result returned by Go-native management tools.
// It intentionally matches the Product Result shape consumed by workflows/agents.
type toolEnvelope struct {
	SchemaVersion string         `json:"schemaVersion"`
	Tool          toolIdentity   `json:"tool"`
	Command       string         `json:"command"`
	OK            bool           `json:"ok"`
	State         string         `json:"state"`
	Data          any            `json:"data"`
	Error         map[string]any `json:"error,omitempty"`
}

type toolIdentity struct {
	Name    string `json:"name"`
	Version string `json:"version"`
}

func (a *App) emitToolResult(command string, ok bool, data any, errInfo map[string]any) int {
	env := toolEnvelope{
		SchemaVersion: "1.0",
		Tool:          toolIdentity{Name: "ledgerloom", Version: version.Version},
		Command:       command,
		OK:            ok,
		State:         "completed",
		Data:          data,
		Error:         errInfo,
	}
	if !ok {
		env.State = "failed"
	}
	enc := json.NewEncoder(a.Stdout)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(env); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	if !ok {
		if code, ok := errInfo["exit_code"].(int); ok && code != 0 {
			return code
		}
		return ExitRuntime
	}
	return ExitOK
}

func normalizeToolData(v any) any {
	if arr, ok := v.([]any); ok {
		return map[string]any{"items": arr}
	}
	return v
}

func hasFlag(args []string, name string) bool {
	for _, arg := range args {
		if arg == name || strings.HasPrefix(arg, name+"=") {
			return true
		}
	}
	return false
}

// runChildKernel executes a kernel subcommand in this process through App.Run,
// capturing its JSON stdout. It is not a subprocess and never enters Python.
func (a *App) runChildKernel(args []string) (any, string, int) {
	var out, errb bytes.Buffer
	child := &App{
		Stdout:          &out,
		Stderr:          &errb,
		Workspace:       a.Workspace,
		WorkflowCatalog: a.WorkflowCatalog,
	}
	code := child.Run(args)
	raw := strings.TrimSpace(out.String())
	var parsed any
	if raw != "" {
		if err := json.Unmarshal([]byte(raw), &parsed); err != nil {
			parsed = nil
		}
	}
	msg := strings.TrimSpace(errb.String())
	if msg == "" && parsed == nil {
		msg = raw
	}
	return parsed, msg, code
}

// cmdTool is the Executor's Go-native Tool Runtime entry for management tools.
// project.* / workflow.* / extension.list are handled in-process; other domains
// are delegated to LedgerLoom Runtime Provider (page/http/doc/DB/MQ/MCP ...).
func (a *App) cmdTool(args []string) int {
	if len(args) == 0 {
		fmt.Fprintln(a.Stderr, "用法: ledgerloom <tool-id> [参数]")
		return ExitNotFound
	}
	domain := args[0]
	rest := args[1:]
	switch domain {
	case "project":
		return a.toolProject(rest)
	case "workflow":
		return a.toolWorkflow(rest)
	case "extension":
		return a.toolExtension(rest)
	case "catalog":
		return a.toolCatalog(rest)
	case "http":
		return a.toolMCPDomain("http", "ledgerloom-http", rest)
	case "doc":
		return a.toolMCPDomain("doc", "ledgerloom-doc", rest)
	case "mysql-test":
		return a.toolMCPDomain("mysql-test", "ledgerloom-mysql-test", rest)
	case "page":
		return a.toolMCPDomain("page", "ledgerloom-page", rest)
	case "endpoint", "fn", "lint", "pool", "calls", "resources", "run", "help", "external":
		return a.toolMCPDomain(domain, "ledgerloom-runtime-tools", rest)
	default:
		return a.emitToolResult("tool."+domain, false, nil, map[string]any{"kind": "usage", "message": "未知工具领域: " + domain, "exit_code": ExitNotFound})
	}
}

func (a *App) toolProject(args []string) int {
	if len(args) == 0 {
		return a.emitToolResult("project", false, nil, map[string]any{"kind": "usage", "message": "需要子命令 types|list|show|create|update", "exit_code": ExitNotFound})
	}
	sub := args[0]
	kernelArgs := []string{"project"}
	command := "project." + sub
	switch sub {
	case "types", "list", "show":
		kernelArgs = append(kernelArgs, args...)
	case "create":
		kernelArgs = append(kernelArgs, "add")
		kernelArgs = append(kernelArgs, args[1:]...)
	case "update":
		kernelArgs = append(kernelArgs, args...)
	default:
		return a.emitToolResult(command, false, nil, map[string]any{"kind": "usage", "message": "未知 project 工具: " + sub, "exit_code": ExitNotFound})
	}
	if !hasFlag(kernelArgs, "--json") {
		kernelArgs = append(kernelArgs, "--json")
	}
	data, msg, code := a.runChildKernel(kernelArgs)
	if code != ExitOK {
		return a.emitToolResult(command, false, nil, map[string]any{"kind": "project_kernel_error", "message": msg, "exit_code": code})
	}
	if data == nil {
		return a.emitToolResult(command, false, nil, map[string]any{"kind": "project_kernel_output", "message": "Loom Kernel 未返回合法 JSON", "exit_code": ExitRuntime})
	}
	return a.emitToolResult(command, true, normalizeToolData(data), nil)
}

func (a *App) toolWorkflow(args []string) int {
	if len(args) == 0 {
		return a.emitToolResult("workflow", false, nil, map[string]any{"kind": "usage", "message": "需要子命令 list|show|validate|check|diff|pack-list|fork|release|rollback|upgrade", "exit_code": ExitNotFound})
	}
	sub := args[0]
	command := "workflow." + sub
	kernelArgs := []string{"workflow"}
	if sub == "pack-list" {
		command = "workflow.pack.list"
		kernelArgs = append(kernelArgs, "pack", "list")
		kernelArgs = append(kernelArgs, args[1:]...)
	} else {
		kernelArgs = append(kernelArgs, args...)
	}
	if !hasFlag(kernelArgs, "--json") {
		kernelArgs = append(kernelArgs, "--json")
	}
	data, msg, code := a.runChildKernel(kernelArgs)
	if code != ExitOK {
		errInfo := map[string]any{"kind": "workflow_kernel_error", "message": msg, "exit_code": code}
		if data != nil {
			errInfo["details"] = data
		}
		return a.emitToolResult(command, false, nil, errInfo)
	}
	if data == nil {
		return a.emitToolResult(command, false, nil, map[string]any{"kind": "workflow_kernel_output", "message": "Loom Kernel 未返回合法 JSON", "exit_code": ExitRuntime})
	}
	return a.emitToolResult(command, true, normalizeToolData(data), nil)
}

func (a *App) toolExtension(args []string) int {
	if len(args) == 0 || args[0] != "list" || len(args) > 1 {
		return a.emitToolResult("extension.list", false, nil, map[string]any{"kind": "usage", "message": "仅支持 extension list（只读诊断；安装/信任属于 Bootstrap）", "exit_code": ExitNotFound})
	}
	data, msg, code := a.runChildKernel([]string{"doctor", "--json"})
	if code != ExitOK {
		return a.emitToolResult("extension.list", false, nil, map[string]any{"kind": "kernel_error", "message": msg, "exit_code": code})
	}
	rows, ok := data.([]any)
	if !ok {
		return a.emitToolResult("extension.list", false, nil, map[string]any{"kind": "kernel_output", "message": "doctor 非 JSON 数组", "exit_code": ExitRuntime})
	}
	exts := make([]map[string]any, 0, 1)
	for _, item := range rows {
		row, _ := item.(map[string]any)
		if row != nil && row["name"] == "extension" {
			exts = append(exts, map[string]any{"status": row["detail"], "ok": row["ok"]})
		}
	}
	return a.emitToolResult("extension.list", true, map[string]any{"extensions": exts, "runtime": "managed by Loom Kernel installer"}, nil)
}

func (a *App) printProductVersion() int {
	fmt.Fprintln(a.Stdout, version.String())
	fmt.Fprintln(a.Stdout, "tools    builtin + MCP domain extensions")
	fmt.Fprintln(a.Stdout, "entry    ledgerloom")
	return ExitOK
}

// toolCatalog is the Go-native Tool Registry view. It aggregates the built-in
// tool contract and trusted extension manifests without starting Python.
func (a *App) toolCatalog(args []string) int {
	if len(args) == 0 {
		return a.emitToolResult("catalog", false, nil, map[string]any{"kind": "usage", "message": "需要子命令 groups|list|show|validate|export", "exit_code": ExitNotFound})
	}
	sub := args[0]
	cmd := "catalog." + sub
	cat := workflow.NewNativeCatalog(a.pythonLibPath(), a.extensionVersionRoot())
	items, err := cat.List()
	if err != nil {
		return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "catalog_unavailable", "message": err.Error(), "exit_code": ExitRuntime})
	}
	switch sub {
	case "validate":
		return a.emitToolResult(cmd, true, map[string]any{"ok": true, "stats": map[string]any{"spec_commands": len(items)}}, nil)
	case "list":
		category, retired, code := catalogCategoryArg(args[1:], cmd, a)
		if code != ExitOK {
			return code
		}
		if retired {
			return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "invalid_arguments", "message": "skill-only catalog 已退役；Agent Skill 请用 external add skill 登记或用工作流的 execution.skill_refs 引用，受管执行请沉淀为 MCP 扩展/工作流", "exit_code": ExitNotFound})
		}
		_ = category
		ids := make([]string, 0, len(items))
		for id := range items {
			ids = append(ids, id)
		}
		sort.Strings(ids)
		rows := make([]*workflow.CatalogInfo, 0, len(ids))
		for _, id := range ids {
			rows = append(rows, items[id])
		}
		return a.emitToolResult(cmd, true, map[string]any{"items": rows}, nil)
	case "show":
		if len(args) != 2 {
			return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "usage", "message": "用法: catalog show <spec-id>", "exit_code": ExitNotFound})
		}
		if strings.HasPrefix(args[1], "skill-only/") {
			return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "not_found", "message": "skill-only catalog 已退役；请改用 external show <id> 或 execution.skill_refs", "exit_code": ExitNotFound})
		}
		it := items[args[1]]
		if it == nil {
			return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "not_found", "message": "工具不存在: " + args[1], "exit_code": ExitNotFound})
		}
		return a.emitToolResult(cmd, true, it, nil)
	case "groups":
		category, retired, code := catalogCategoryArg(args[1:], cmd, a)
		if code != ExitOK {
			return code
		}
		if retired {
			return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "invalid_arguments", "message": "skill-only catalog 已退役；Agent Skill 请用 external add skill 登记或用工作流的 execution.skill_refs 引用", "exit_code": ExitNotFound})
		}
		groups := []map[string]any{}
		if category == "" || category == "spec" {
			counts := map[string]int{}
			for id := range items {
				group, _ := splitSpecID(id)
				if group != "" {
					counts[group]++
				}
			}
			ids := make([]string, 0, len(counts))
			for id := range counts {
				ids = append(ids, id)
			}
			sort.Strings(ids)
			for _, id := range ids {
				groups = append(groups, map[string]any{
					"id": id, "kind": "native-group", "category": "spec",
					"name": id, "description": "LedgerLoom spec 工具组（Go NativeCatalog 汇总）",
					"command_count": counts[id],
				})
			}
		}
		return a.emitToolResult(cmd, true, map[string]any{"count": len(groups), "items": groups}, nil)
	case "export":
		if len(args) > 1 && !(len(args) == 3 && args[1] == "--format" && args[2] == "mcp") && !(len(args) == 2 && args[1] == "--format=mcp") {
			return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "usage", "message": "用法: catalog.export [--format mcp]", "exit_code": ExitNotFound})
		}
		ids := make([]string, 0, len(items))
		for id := range items {
			ids = append(ids, id)
		}
		sort.Strings(ids)
		tools := make([]map[string]any, 0, len(ids))
		for _, id := range ids {
			it := items[id]
			group, name := splitSpecID(id)
			title := name
			if title == "" {
				title = id
			}
			risk := it.Risk
			tools = append(tools, map[string]any{
				"name":        name,
				"title":       title,
				"description": "",
				"inputSchema": map[string]any{"type": "object", "properties": map[string]any{}, "additionalProperties": true},
				"annotations": map[string]any{
					"title":           title,
					"readOnlyHint":    risk == "read",
					"destructiveHint": risk == "write" || risk == "execute" || risk == "unknown",
					"idempotentHint":  risk == "read" || risk == "local",
					"openWorldHint":   risk != "local",
				},
				"_meta": map[string]any{
					"ledgerloom_runtime/id":           id,
					"ledgerloom_runtime/group":        group,
					"ledgerloom_runtime/family":       it.Family,
					"ledgerloom_runtime/subcommand":   it.Subcommand,
					"ledgerloom_runtime/risk":         risk,
					"ledgerloom_runtime/spec_version": it.SpecVersion,
					"ledgerloom_runtime/origin":       "extension",
				},
			})
		}
		return a.emitToolResult(cmd, true, map[string]any{"count": len(tools), "tools": tools}, nil)
	default:
		return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "usage", "message": "未知 catalog 工具: " + sub, "exit_code": ExitNotFound})
	}
}

// catalogCategoryArg 解析 catalog.groups/list 的 --category；skill-only 已退役，明确报错而不是静默返回空。
func catalogCategoryArg(args []string, cmd string, a *App) (category string, retired bool, code int) {
	for i := 0; i < len(args); i++ {
		arg := args[i]
		switch {
		case arg == "--category":
			if i+1 >= len(args) {
				return "", false, a.emitToolResult(cmd, false, nil, map[string]any{"kind": "usage", "message": "--category 缺少值（仅支持 spec）", "exit_code": ExitNotFound})
			}
			i++
			category = args[i]
		case strings.HasPrefix(arg, "--category="):
			category = strings.TrimPrefix(arg, "--category=")
		case arg == "--json":
			// 官方 MCP 桥可能附带 --json；catalog 输出本身已是结果结构。
		default:
			return "", false, a.emitToolResult(cmd, false, nil, map[string]any{"kind": "usage", "message": "未知参数: " + arg + "；用法: catalog.groups/list [--category spec]", "exit_code": ExitNotFound})
		}
	}
	if category == "skill-only" {
		return category, true, ExitOK
	}
	if category != "" && category != "spec" {
		return "", false, a.emitToolResult(cmd, false, nil, map[string]any{"kind": "invalid_arguments", "message": "--category 仅支持 spec；skill-only 已退役", "exit_code": ExitNotFound})
	}
	return category, false, ExitOK
}

func splitSpecID(id string) (group, name string) {
	rest := strings.TrimPrefix(id, "spec/")
	if i := strings.LastIndex(rest, "/"); i >= 0 {
		return rest[:i], rest[i+1:]
	}
	return "", rest
}

// cmdDottedTool is the public unified CLI: ledgerloom <tool-id> [arguments].
func (a *App) cmdDottedTool(args []string) int {
	id := args[0]
	rest := args[1:]
	// Every callable tool — including official project/workflow/catalog/extension
	// tools — is resolved from an installed MCP extension manifest.
	extID, domain, sub, err := mcpclient.FindExtensionForCommand(a.extensionVersionRoot(), id)
	if err != nil {
		return a.emitToolResult(id, false, nil, map[string]any{"kind": "not_found", "message": err.Error(), "exit_code": ExitNotFound})
	}
	cliArgs := rest
	if sub != "" {
		cliArgs = append([]string{sub}, rest...)
	}
	data, err := mcpclient.InvokeDomain(a.extensionVersionRoot(), a.pythonLibPath(), extID, domain, cliArgs)
	if err != nil {
		return a.emitToolResult(id, false, nil, map[string]any{"kind": "mcp_domain_error", "message": err.Error(), "exit_code": ExitRuntime})
	}
	return a.emitToolResult(id, true, data, nil)
}

// toolMCPDomain routes first-party domain tools through standard MCP stdio extensions.
func (a *App) toolMCPDomain(domain, extID string, args []string) int {
	cmd := domain
	if len(args) > 0 && !strings.HasPrefix(args[0], "--") {
		cmd = domain + "." + args[0]
	}
	data, err := mcpclient.InvokeDomain(a.extensionVersionRoot(), a.pythonLibPath(), extID, domain, args)
	if err != nil {
		return a.emitToolResult(cmd, false, nil, map[string]any{"kind": "mcp_domain_error", "message": err.Error(), "exit_code": ExitRuntime})
	}
	return a.emitToolResult(cmd, true, data, nil)
}
