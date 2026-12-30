// Package executor is the minimal LedgerLoom CLI runtime. It only contains
// Bootstrap surfaces, installed-extension discovery, and MCP invocation.
// Official/business implementation code must never be imported here.
package executor

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"ledgerloom/internal/mcpclient"
	"ledgerloom/internal/version"
)

type resultEnvelope struct {
	SchemaVersion string         `json:"schemaVersion"`
	Tool          map[string]any `json:"tool"`
	Command       string         `json:"command"`
	OK            bool           `json:"ok"`
	State         string         `json:"state"`
	Data          any            `json:"data"`
	Error         map[string]any `json:"error"`
}

func emit(out io.Writer, id string, ok bool, data any, errInfo map[string]any) int {
	code := 2
	if !ok && errInfo != nil {
		if v, ok := errInfo["exit_code"].(int); ok && v > 0 && v < 256 {
			code = v
		}
	}
	env := resultEnvelope{SchemaVersion: "1.0", Tool: map[string]any{"name": "ledgerloom", "version": version.Version}, Command: id, OK: ok, State: "completed", Data: data, Error: errInfo}
	if !ok {
		env.State = "failed"
	}
	enc := json.NewEncoder(out)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(env)
	if ok {
		return 0
	}
	return code
}

func emitError(out io.Writer, id string, err error) int {
	var te *mcpclient.ToolError
	if errors.As(err, &te) {
		return emit(out, id, false, nil, te.Map())
	}
	return emit(out, id, false, nil, map[string]any{"exit_code": 2, "kind": "tool_error", "message": err.Error()})
}

func versionRoot() string {
	if v := strings.TrimSpace(os.Getenv("LEDGERLOOM_VERSION_ROOT")); v != "" {
		return filepath.Clean(v)
	}
	if exe, err := os.Executable(); err == nil {
		if r, err := filepath.EvalSymlinks(exe); err == nil {
			exe = r
		}
		return filepath.Dir(exe)
	}
	return ""
}

// Run is the public Executor entry: Bootstrap or ledgerloom <tool-id>.
func Run(args []string, stdout, stderr io.Writer) int {
	if len(args) == 0 {
		printRootHelp(stdout)
		return 0
	}
	if args[0] == "help" || args[0] == "--help" || args[0] == "-h" {
		if len(args) >= 2 && !strings.HasPrefix(args[1], "-") {
			return runToolHelp(versionRoot(), args[1], stdout)
		}
		printRootHelp(stdout)
		return 0
	}
	first := args[0]
	switch first {
	case "version", "--version", "-v":
		if len(args) > 1 {
			fmt.Fprintln(stderr, "用法: lg version（不接受额外参数）")
			return 2
		}
		fmt.Fprintln(stdout, version.String())
		fmt.Fprintln(stdout, "role     minimal executor (bootstrap + extension discovery + MCP client)")
		return 0
	case "init":
		return runInit(args[1:], stdout, stderr)
	case "doctor":
		if len(args) > 1 {
			fmt.Fprintln(stderr, "用法: lg doctor（不接受额外参数）")
			return 2
		}
		return runDoctor(stdout, stderr)
	case "tool", "kernel":
		fmt.Fprintf(stderr, "`ledgerloom %s` 已移除；请直接调用 ledgerloom <tool-id>，业务/管理能力由已安装 MCP 扩展提供。\n", first)
		return 2
	}
	if !strings.Contains(first, ".") || strings.HasPrefix(first, "-") {
		if len(args) >= 2 && !strings.HasPrefix(args[1], "-") {
			suggestion := first + "." + args[1]
			fmt.Fprintf(stderr, "未知命令或旧 CLI 形式: %s %s；请使用带点号的工具 ID，例如 `lg %s ...`（帮助: `lg %s --help`），或运行 `lg help`。\n", first, args[1], suggestion, suggestion)
		} else {
			fmt.Fprintf(stderr, "未知命令: %s；请使用 `<tool-id>`（带点号，如 project.list / workflow.validate / page.list）或 Bootstrap init|doctor|version|help；运行 `lg help` 查看总览。\n", first)
		}
		return 2
	}
	root := versionRoot()
	for _, arg := range args[1:] {
		if arg == "--help" || arg == "-h" {
			return runToolHelp(root, first, stdout)
		}
	}
	extID, domain, sub, err := mcpclient.FindExtensionForCommand(root, first)
	if err != nil {
		return emitError(stdout, first, err)
	}
	cliArgs := args[1:]
	if sub != "" {
		cliArgs = append([]string{sub}, cliArgs...)
	}
	data, err := mcpclient.InvokeDomain(root, filepath.Join(root, "py", "ledgerloom_runtime"), extID, domain, cliArgs)
	if err != nil {
		var te *mcpclient.ToolError
		if errors.As(err, &te) {
			return emitError(stdout, first, err)
		}
		message := err.Error()
		if strings.Contains(message, "flag provided but not defined") {
			message += fmt.Sprintf("\n运行 `lg %s --help` 查看完整用法", first)
		}
		return emit(stdout, first, false, nil, map[string]any{"exit_code": 2, "kind": "tool_error", "message": message})
	}
	return emit(stdout, first, true, data, nil)
}

func printRootHelp(stdout io.Writer) {
	fmt.Fprintln(stdout, "ledgerloom — LedgerLoom minimal Executor")
	fmt.Fprintln(stdout, "用法: ledgerloom <tool-id> [options] | ledgerloom init|doctor|version|help")
	fmt.Fprintln(stdout, "      ledgerloom <tool-id> --help | ledgerloom help <tool-id>")
	fmt.Fprintln(stdout, "      ledgerloom catalog.list --json")
	fmt.Fprintln(stdout, "工具调用统一经已安装 MCP 扩展执行；官方与第三方扩展同构。")
	fmt.Fprintln(stdout, "用 `ledgerloom <tool-id> --help` 查看单个工具的参数、风险与默认值。")
}

func runToolHelp(root, id string, stdout io.Writer) int {
	text, generic, err := mcpclient.CommandHelp(root, id)
	if err != nil {
		return emitError(stdout, id, err)
	}
	// Official-tools commands expose only the generic argv schema. Ask the
	// official CLI for its own flag usage without touching a real operation.
	if generic {
		extID, domain, sub, ferr := mcpclient.FindExtensionForCommand(root, id)
		if ferr == nil {
			cliArgs := []string{"--help"}
			if sub != "" {
				cliArgs = append([]string{sub}, cliArgs...)
			}
			data, ierr := mcpclient.InvokeDomain(root, filepath.Join(root, "py", "ledgerloom_runtime"), extID, domain, cliArgs)
			appended := false
			if ierr == nil {
				if s, ok := data.(string); ok && strings.TrimSpace(s) != "" {
					text += "\n" + strings.TrimSpace(s) + "\n"
					appended = true
				}
			} else {
				msg := ierr.Error()
				if strings.Contains(msg, "未知 project 子命令: create") {
					text += "\n注意：`project.create` 当前尚未实装（已知缺陷）；请按 `self.project-intake` 的故障降级流程处理。\n"
					appended = true
				} else if strings.Contains(msg, "Usage of ") || strings.Contains(msg, "usage:") || strings.Contains(msg, "用法") || strings.Contains(msg, "flag provided") {
					text += "\n" + strings.TrimSpace(msg) + "\n"
					appended = true
				}
			}
			if !appended {
				text += "\n该命令未返回原生 flag 用法；参数以扩展源码/文档为准（`lg catalog.list --json` 可查看工具清单）。\n"
			}
		}
	}
	fmt.Fprint(stdout, text)
	return 0
}

func runInit(args []string, stdout, stderr io.Writer) int {
	dir := "."
	jsonOut := false
	for i := 0; i < len(args); i++ {
		a := args[i]
		if a == "--json" {
			jsonOut = true
		} else if a == "--path" {
			if i+1 >= len(args) || strings.HasPrefix(args[i+1], "-") {
				fmt.Fprintln(stderr, "参数 --path 缺少目录值；用法: lg init [--path <dir>] [--json]")
				return 2
			}
			i++
			dir = args[i]
		} else if strings.HasPrefix(a, "--path=") {
			dir = strings.TrimPrefix(a, "--path=")
			if dir == "" {
				fmt.Fprintln(stderr, "参数 --path 缺少目录值；用法: lg init [--path <dir>] [--json]")
				return 2
			}
		} else {
			fmt.Fprintf(stderr, "未知参数: %s；用法: lg init [--path <dir>] [--json]\n", a)
			return 2
		}
	}
	dirs := []string{dir, "projects", "规范", "知识库/手册", "知识库/记录", "config", "docs", "_审计", "分类"}
	for i, d := range dirs {
		if i > 0 {
			d = filepath.Join(dir, d)
		}
		if err := os.MkdirAll(d, 0o755); err != nil {
			fmt.Fprintf(stderr, "初始化目录失败 %s: %v\n", d, err)
			return 2
		}
	}
	if jsonOut {
		_ = json.NewEncoder(stdout).Encode(map[string]any{"ok": true, "path": dir})
	} else {
		fmt.Fprintln(stdout, "已初始化 LedgerLoom 工作区骨架:", dir)
	}
	return 0
}

func runDoctor(stdout, stderr io.Writer) int {
	root := versionRoot()
	extRoot := filepath.Join(root, "extensions-site")
	exts, err := os.ReadDir(extRoot)
	if err != nil && !os.IsNotExist(err) {
		fmt.Fprintf(stderr, "读取扩展目录失败 %s: %v\n", extRoot, err)
		return 2
	}
	n := 0
	for _, e := range exts {
		if e.IsDir() {
			n++
		}
	}
	fmt.Fprintf(stdout, "executor %s\nversionRoot %s\nmcpExtensions %d\n", version.String(), root, n)
	if n == 0 {
		fmt.Fprintf(stderr, "未发现已安装 MCP 扩展（目录: %s）\n", extRoot)
		return 2
	}
	return 0
}
