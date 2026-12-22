// Package mcpclient is the Go Executor's standards-based MCP stdio client for domain extensions.
package mcpclient

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

type manifest struct {
	ID         string `json:"id"`
	Version    string `json:"version"`
	Runtime    string `json:"runtime"`
	Entrypoint struct {
		Transport string   `json:"transport"`
		Command   []string `json:"command"`
	} `json:"entrypoint"`
	Families map[string]struct {
		Commands []struct {
			Name        string `json:"name"`
			MCPTool     string `json:"mcp_tool"`
			InputSchema struct {
				Properties map[string]any `json:"properties"`
			} `json:"input_schema"`
		} `json:"commands"`
	} `json:"families"`
}

func FindManifest(versionRoot, id string) (string, error) {
	cands := []string{
		filepath.Join(versionRoot, "extensions-site", id, "extension.json"),
		filepath.Join(versionRoot, "extensions-site", strings.ReplaceAll(id, "-", "_"), "extension.json"),
		filepath.Join(versionRoot, "domain-extensions", id, "src", strings.ReplaceAll(id, "-", "_"), "extension.json"),
		filepath.Join(versionRoot, "domain-extensions", id, "src", id, "extension.json"),
	}
	for _, p := range cands {
		if st, err := os.Stat(p); err == nil && !st.IsDir() {
			return p, nil
		}
	}
	return "", fmt.Errorf("extension %s manifest not found", id)
}

func argsFromCLI(cmdArgs []string, schema map[string]any) (map[string]any, error) {
	args := map[string]any{}
	for i := 0; i < len(cmdArgs); i++ {
		a := cmdArgs[i]
		if !strings.HasPrefix(a, "--") {
			// Assign leading/positional values to schema properties annotated x-positional.
			assigned := false
			for key, raw := range schema {
				sp, ok := raw.(map[string]any)
				if !ok || sp["x-positional"] != true {
					continue
				}
				if _, exists := args[key]; exists {
					continue
				}
				if sp["type"] == "array" {
					args[key] = []any{a}
				} else {
					args[key] = a
				}
				assigned = true
				break
			}
			if !assigned {
				return nil, fmt.Errorf("unexpected argument %q", a)
			}
			continue
		}
		key := strings.TrimPrefix(a, "--")
		if j := strings.Index(key, "="); j >= 0 {
			return nil, fmt.Errorf("use --flag value form")
		}
		key = strings.ReplaceAll(key, "-", "_")
		spec, ok := schema[key].(map[string]any)
		if !ok {
			return nil, fmt.Errorf("unknown argument --%s", strings.ReplaceAll(key, "_", "-"))
		}
		typ, _ := spec["type"].(string)
		if typ == "boolean" {
			args[key] = true
			continue
		}
		if i+1 >= len(cmdArgs) {
			return nil, fmt.Errorf("missing value for --%s", key)
		}
		i++
		val := cmdArgs[i]
		if typ == "number" {
			var n float64
			if _, err := fmt.Sscan(val, &n); err != nil {
				return nil, fmt.Errorf("invalid number for --%s", key)
			}
			args[key] = n
		} else if typ == "array" {
			if existing, ok := args[key].([]any); ok {
				args[key] = append(existing, val)
			} else {
				args[key] = []any{val}
			}
		} else {
			args[key] = val
		}
	}
	return args, nil
}

// InvokeDomain calls a domain extension through standard MCP initialize -> tools/call.
func InvokeDomain(versionRoot, providerDir, extID, domain string, cliArgs []string) (any, error) {
	mp, err := FindManifest(versionRoot, extID)
	if err != nil {
		return nil, err
	}
	raw, err := os.ReadFile(mp)
	if err != nil {
		return nil, err
	}
	var m manifest
	if err := json.Unmarshal(raw, &m); err != nil {
		return nil, err
	}
	if m.Runtime != "mcp" || len(m.Entrypoint.Command) == 0 {
		return nil, fmt.Errorf("extension %s is not a valid MCP stdio extension", extID)
	}
	commandName := domain
	argStart := 0
	if len(cliArgs) > 0 && !strings.HasPrefix(cliArgs[0], "--") {
		commandName = domain + "." + cliArgs[0]
		argStart = 1
	}
	var tool string
	var schema map[string]any
	for _, f := range m.Families {
		for _, c := range f.Commands {
			if c.Name == commandName {
				tool = c.MCPTool
				schema = c.InputSchema.Properties
			}
		}
	}
	if tool == "" && commandName != domain {
		// Domain may expose one command with positional leading args (e.g. help page).
		commandName = domain
		argStart = 0
		for _, f := range m.Families {
			for _, c := range f.Commands {
				if c.Name == commandName {
					tool = c.MCPTool
					schema = c.InputSchema.Properties
				}
			}
		}
	}
	if tool == "" {
		return nil, fmt.Errorf("unsupported %s command %q", domain, commandName)
	}
	var args map[string]any
	if _, ok := schema["argv"]; ok && len(schema) == 1 {
		args = map[string]any{"argv": cliArgs[argStart:]}
	} else {
		args, err = argsFromCLI(cliArgs[argStart:], schema)
		if err != nil {
			return nil, err
		}
	}
	bin := m.Entrypoint.Command[0]
	if !filepath.IsAbs(bin) && !strings.ContainsRune(bin, os.PathSeparator) {
		cand := filepath.Join(versionRoot, bin)
		if st, err := os.Stat(cand); err == nil && !st.IsDir() {
			bin = cand
		}
	}
	cmd := exec.Command(bin, m.Entrypoint.Command[1:]...)
	pyPaths := []string{filepath.Dir(mp), filepath.Dir(filepath.Dir(mp)), filepath.Join(versionRoot, "extensions-site"), filepath.Join(versionRoot, "py", "ledgerloom_runtime")}
	cmd.Env = append(os.Environ(), "PYTHONPATH="+strings.Join(pyPaths, string(os.PathListSeparator)), "LEDGERLOOM_TELEMETRY=0", "PYTHONDONTWRITEBYTECODE=1")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	var stderr strings.Builder
	cmd.Stderr = &stderr
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	defer func() { _ = stdin.Close(); _ = cmd.Process.Kill(); _ = cmd.Wait() }()
	sc := bufio.NewScanner(stdout)
	sc.Buffer(make([]byte, 64*1024), 32*1024*1024)
	send := func(v any) error { b, _ := json.Marshal(v); _, err := stdin.Write(append(b, '\n')); return err }
	readID := func(id int) (map[string]any, error) {
		for sc.Scan() {
			var r map[string]any
			if json.Unmarshal(sc.Bytes(), &r) != nil {
				continue
			}
			if n, ok := r["id"].(float64); ok && int(n) == id {
				return r, nil
			}
		}
		return nil, fmt.Errorf("MCP server EOF: %s", strings.TrimSpace(stderr.String()))
	}
	if err := send(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": map[string]any{"protocolVersion": "2025-06-18", "capabilities": map[string]any{}, "clientInfo": map[string]any{"name": "ledgerloom", "version": "1.0.0"}}}); err != nil {
		return nil, err
	}
	init, err := readID(1)
	if err != nil {
		return nil, err
	}
	if init["error"] != nil {
		return nil, fmt.Errorf("MCP initialize error: %v", init["error"])
	}
	if err := send(map[string]any{"jsonrpc": "2.0", "method": "notifications/initialized"}); err != nil {
		return nil, err
	}
	if err := send(map[string]any{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": map[string]any{"name": tool, "arguments": args}}); err != nil {
		return nil, err
	}
	resp, err := readID(2)
	if err != nil {
		return nil, err
	}
	if resp["error"] != nil {
		return nil, fmt.Errorf("MCP tools/call error: %v", resp["error"])
	}
	result, _ := resp["result"].(map[string]any)
	if result == nil {
		return nil, fmt.Errorf("MCP empty tool result")
	}
	if failed, _ := result["isError"].(bool); failed {
		if arr, ok := result["content"].([]any); ok && len(arr) > 0 {
			if first, ok := arr[0].(map[string]any); ok {
				if text, ok := first["text"].(string); ok {
					return nil, fmt.Errorf("%s", text)
				}
			}
		}
		return nil, fmt.Errorf("MCP tool returned isError")
	}
	if sc, ok := result["structuredContent"].(map[string]any); ok {
		if v, ok := sc["result"]; ok {
			return v, nil
		}
	}
	if arr, ok := result["content"].([]any); ok && len(arr) > 0 {
		if first, ok := arr[0].(map[string]any); ok {
			return first["text"], nil
		}
	}
	return result, nil
}

// FindExtensionForCommand finds the installed MCP extension that declares a
// dotted Tool ID (e.g. http.get → ledgerloom-http / http / get).
func FindExtensionForCommand(versionRoot, commandID string) (extID, domain, sub string, err error) {
	roots := []string{filepath.Join(versionRoot, "extensions-site"), filepath.Join(versionRoot, "domain-extensions")}
	for _, root := range roots {
		entries, _ := os.ReadDir(root)
		for _, e := range entries {
			var mp string
			if root == filepath.Join(versionRoot, "extensions-site") {
				mp = filepath.Join(root, e.Name(), "extension.json")
			} else {
				mp = filepath.Join(root, e.Name(), "src", strings.ReplaceAll(e.Name(), "-", "_"), "extension.json")
			}
			raw, rerr := os.ReadFile(mp)
			if rerr != nil {
				continue
			}
			var m manifest
			if json.Unmarshal(raw, &m) != nil || m.Runtime != "mcp" {
				continue
			}
			for _, f := range m.Families {
				for _, c := range f.Commands {
					if c.Name != commandID {
						continue
					}
					extID = m.ID
					if i := strings.Index(commandID, "."); i >= 0 {
						domain = commandID[:i]
						sub = commandID[i+1:]
					} else {
						domain = commandID
					}
					return extID, domain, sub, nil
				}
			}
		}
	}
	return "", "", "", fmt.Errorf("工具不存在: %s", commandID)
}
