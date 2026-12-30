// official-tools-mcp is an independent official MCP stdio extension binary.
// It links official implementation code directly (no ledgerloom kernel subprocess).
package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"ledgerloom-official-tools/internal/cli"
)

type command struct {
	Name        string `json:"name"`
	MCPTool     string `json:"mcp_tool"`
	Summary     string `json:"summary"`
	Help        string `json:"help,omitempty"`
	InputSchema any    `json:"input_schema"`
}
type manifest struct {
	Families map[string]struct {
		Commands []command `json:"commands"`
	} `json:"families"`
}

func findManifest() (manifest, error) {
	var m manifest
	exe, _ := os.Executable()
	if r, err := filepath.EvalSymlinks(exe); err == nil {
		exe = r
	}
	root := filepath.Dir(exe)
	cands := []string{
		filepath.Join(root, "extensions-site", "ledgerloom_official_tools", "extension.json"),
		filepath.Join(root, "domain-extensions", "ledgerloom-official-tools", "src", "ledgerloom_official_tools", "extension.json"),
	}
	for _, p := range cands {
		raw, err := os.ReadFile(p)
		if err == nil {
			if json.Unmarshal(raw, &m) == nil {
				return m, nil
			}
		}
	}
	return m, fmt.Errorf("official tools manifest not found next to %s", exe)
}

func invoke(c command, args map[string]any) (bool, map[string]any) {
	parts := strings.SplitN(c.Name, ".", 2)
	if len(parts) != 2 {
		return true, errResult("invalid official command name")
	}
	argv := []string{}
	if raw, ok := args["argv"].([]any); ok {
		for _, v := range raw {
			if s, ok := v.(string); ok {
				argv = append(argv, s)
			}
		}
	}
	for _, a := range argv {
		if a == "--help" || a == "-h" {
			if strings.TrimSpace(c.Help) != "" {
				help := strings.TrimSpace(c.Help)
				return false, map[string]any{
					"content":           []any{map[string]any{"type": "text", "text": help}},
					"structuredContent": map[string]any{"exit_code": 0, "result": help},
					"isError":           false,
				}
			}
			break
		}
	}
	if parts[0] == "project" || parts[0] == "workflow" {
		has := false
		for _, a := range argv {
			if a == "--json" {
				has = true
			}
		}
		if !has {
			argv = append(argv, "--json")
		}
	}
	var out, errb bytes.Buffer
	app := &cli.App{Stdout: &out, Stderr: &errb}
	runArgs := append([]string{parts[0], parts[1]}, argv...)
	if c.Name == "project.create" {
		// project.create 已迁到 Go 原生 tool 路由（映射到内核 project add）
		runArgs = append([]string{"tool", "project", "create"}, argv...)
	}
	rc := app.Run(runArgs)
	raw := strings.TrimSpace(out.String())
	var parsed any
	if raw != "" {
		if err := json.Unmarshal([]byte(raw), &parsed); err != nil {
			parsed = nil
		}
	}
	if parsed == nil {
		return true, errResult(strings.TrimSpace(errb.String() + " " + raw))
	}
	failed := rc != 0
	if obj, ok := parsed.(map[string]any); ok {
		if v, ok := obj["ok"].(bool); ok && !v {
			failed = true
		}
	}
	payload := parsed
	if obj, ok := parsed.(map[string]any); ok {
		if d, exists := obj["data"]; exists && obj["ok"] != nil {
			payload = d
		}
	}
	text, _ := json.Marshal(payload)
	return failed, map[string]any{"content": []any{map[string]any{"type": "text", "text": string(text)}}, "structuredContent": map[string]any{"exit_code": rc, "result": payload}, "isError": failed}
}

func errResult(msg string) map[string]any {
	return map[string]any{"content": []any{map[string]any{"type": "text", "text": msg}}, "isError": true}
}
func send(v any) { b, _ := json.Marshal(v); os.Stdout.Write(append(b, '\n')) }

func main() {
	// The official binary is a pure MCP stdio server. CLI/installer modes are intentionally unsupported.
	if len(os.Args) > 1 {
		fmt.Fprintln(os.Stderr, "official-tools-mcp 只提供标准 MCP stdio，不接受命令行参数或内部安装入口")
		os.Exit(2)
	}
	m, err := findManifest()
	tools := map[string]command{}
	if err == nil {
		for _, f := range m.Families {
			for _, c := range f.Commands {
				tools[c.MCPTool] = c
			}
		}
	}
	sc := bufio.NewScanner(os.Stdin)
	sc.Buffer(make([]byte, 64*1024), 16*1024*1024)
	for sc.Scan() {
		var req map[string]any
		if json.Unmarshal(sc.Bytes(), &req) != nil {
			continue
		}
		method, _ := req["method"].(string)
		id, hasID := req["id"]
		switch method {
		case "initialize":
			send(map[string]any{"jsonrpc": "2.0", "id": id, "result": map[string]any{"protocolVersion": "2025-06-18", "capabilities": map[string]any{"tools": map[string]any{}}, "serverInfo": map[string]any{"name": "ledgerloom-official-tools", "version": "0.1.1"}}})
		case "notifications/initialized":
		case "tools/list":
			list := []any{}
			for _, c := range tools {
				list = append(list, map[string]any{"name": c.MCPTool, "description": c.Summary, "inputSchema": c.InputSchema})
			}
			send(map[string]any{"jsonrpc": "2.0", "id": id, "result": map[string]any{"tools": list}})
		case "tools/call":
			params, _ := req["params"].(map[string]any)
			name, _ := params["name"].(string)
			args, _ := params["arguments"].(map[string]any)
			c, ok := tools[name]
			if err != nil || !ok {
				send(map[string]any{"jsonrpc": "2.0", "id": id, "result": errResult("unknown official MCP tool: " + name)})
				continue
			}
			failed, res := invoke(c, args)
			if failed {
				res["isError"] = true
			}
			send(map[string]any{"jsonrpc": "2.0", "id": id, "result": res})
		default:
			if hasID {
				send(map[string]any{"jsonrpc": "2.0", "id": id, "error": map[string]any{"code": -32601, "message": "method not found"}})
			}
		}
	}
}
