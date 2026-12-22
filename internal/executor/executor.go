// Package executor is the minimal LedgerLoom CLI runtime. It only contains
// Bootstrap surfaces, installed-extension discovery, and MCP invocation.
// Official/business implementation code must never be imported here.
package executor

import (
	"encoding/json"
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
	return 2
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
	if len(args) == 0 || args[0] == "help" || args[0] == "--help" || args[0] == "-h" {
		fmt.Fprintln(stdout, "ledgerloom — LedgerLoom minimal Executor")
		fmt.Fprintln(stdout, "用法: ledgerloom <tool-id> [options] | ledgerloom init|doctor|version|help")
		fmt.Fprintln(stdout, "工具调用统一经已安装 MCP 扩展执行；官方与第三方扩展同构。")
		return 0
	}
	first := args[0]
	switch first {
	case "version", "--version", "-v":
		fmt.Fprintln(stdout, version.String())
		fmt.Fprintln(stdout, "role     minimal executor (bootstrap + extension discovery + MCP client)")
		return 0
	case "init":
		return runInit(args[1:], stdout, stderr)
	case "doctor":
		return runDoctor(stdout, stderr)
	case "tool", "kernel":
		fmt.Fprintf(stderr, "`ledgerloom %s` 已移除；请直接调用 ledgerloom <tool-id>，业务/管理能力由已安装 MCP 扩展提供。\n", first)
		return 2
	}
	if !strings.Contains(first, ".") || strings.HasPrefix(first, "-") {
		fmt.Fprintf(stderr, "未知命令或旧 CLI 形式: %s；请使用 ledgerloom <tool-id>（如 project.list / workflow.validate / http.get / page.list）或 Bootstrap init|doctor|version|help。\n", first)
		return 2
	}
	root := versionRoot()
	extID, domain, sub, err := mcpclient.FindExtensionForCommand(root, first)
	if err != nil {
		return emit(stdout, first, false, nil, map[string]any{"kind": "not_found", "message": err.Error(), "exit_code": 2})
	}
	cliArgs := args[1:]
	if sub != "" {
		cliArgs = append([]string{sub}, cliArgs...)
	}
	data, err := mcpclient.InvokeDomain(root, filepath.Join(root, "py", "ledgerloom_runtime"), extID, domain, cliArgs)
	if err != nil {
		return emit(stdout, first, false, nil, map[string]any{"kind": "mcp_domain_error", "message": err.Error(), "exit_code": 2})
	}
	return emit(stdout, first, true, data, nil)
}

func runInit(args []string, stdout, stderr io.Writer) int {
	dir := "."
	jsonOut := false
	for i := 0; i < len(args); i++ {
		if args[i] == "--json" {
			jsonOut = true
		} else if args[i] == "--path" && i+1 < len(args) {
			i++
			dir = args[i]
		}
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		fmt.Fprintln(stderr, err)
		return 2
	}
	for _, d := range []string{"projects", "规范", "知识库/手册", "知识库/记录", "config", "docs", "_审计", "分类"} {
		_ = os.MkdirAll(filepath.Join(dir, d), 0o755)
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
	exts, _ := os.ReadDir(filepath.Join(root, "extensions-site"))
	n := 0
	for _, e := range exts {
		if e.IsDir() {
			n++
		}
	}
	fmt.Fprintf(stdout, "executor %s\nversionRoot %s\nmcpExtensions %d\n", version.String(), root, n)
	if n == 0 {
		fmt.Fprintln(stderr, "未发现已安装 MCP 扩展")
		return 2
	}
	return 0
}
