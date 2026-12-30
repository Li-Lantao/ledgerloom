// Package mcpclient is the Go Executor's standards-based MCP stdio client for domain extensions.
package mcpclient

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

type commandDef struct {
	Name        string `json:"name"`
	MCPTool     string `json:"mcp_tool"`
	Risk        string `json:"risk"`
	Summary     string `json:"summary"`
	InputSchema struct {
		Properties map[string]any `json:"properties"`
		Required   []string       `json:"required"`
	} `json:"input_schema"`
}

type familyDef struct {
	Summary  string       `json:"summary"`
	Commands []commandDef `json:"commands"`
}

type manifest struct {
	ID         string `json:"id"`
	Version    string `json:"version"`
	Runtime    string `json:"runtime"`
	Entrypoint struct {
		Transport string   `json:"transport"`
		Command   []string `json:"command"`
	} `json:"entrypoint"`
	Families map[string]familyDef `json:"families"`
}

type commandInfo struct {
	ExtensionID      string
	ExtensionVersion string
	Name             string
	Risk             string
	Summary          string
	Properties       map[string]any
	Required         []string
}

// ToolError is the structured error returned by the Executor for tool calls.
// It preserves the inner extension error kind/code/exit code when the MCP
// server returned a structured envelope in its text content.
type ToolError struct {
	Kind     string
	Code     string
	Message  string
	Hint     string
	ExitCode int
	Details  map[string]any
}

func (e *ToolError) Error() string {
	if e.Hint != "" {
		return e.Message + "；" + e.Hint
	}
	return e.Message
}

// Map converts the error to the JSON envelope error object.
func (e *ToolError) Map() map[string]any {
	code := e.ExitCode
	if code <= 0 {
		code = 2
	}
	kind := e.Kind
	if kind == "" {
		kind = "tool_error"
	}
	out := map[string]any{"exit_code": code, "kind": kind, "message": e.Message}
	if e.Code != "" {
		out["code"] = e.Code
	}
	if e.Hint != "" {
		out["hint"] = e.Hint
	}
	if len(e.Details) > 0 {
		out["details"] = e.Details
	}
	return out
}

func (c *commandInfo) genericArgv() bool {
	if len(c.Properties) != 1 {
		return false
	}
	_, ok := c.Properties["argv"]
	return ok
}

func manifestPaths(versionRoot string) []string {
	roots := []string{filepath.Join(versionRoot, "extensions-site"), filepath.Join(versionRoot, "domain-extensions")}
	var paths []string
	for _, root := range roots {
		entries, _ := os.ReadDir(root)
		for _, e := range entries {
			var mp string
			if root == filepath.Join(versionRoot, "extensions-site") {
				mp = filepath.Join(root, e.Name(), "extension.json")
			} else {
				mp = filepath.Join(root, e.Name(), "src", strings.ReplaceAll(e.Name(), "-", "_"), "extension.json")
			}
			if st, err := os.Stat(mp); err == nil && !st.IsDir() {
				paths = append(paths, mp)
			}
		}
	}
	return paths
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

func flagName(key string) string { return "--" + strings.ReplaceAll(key, "_", "-") }

func availableFlags(schema map[string]any) []string {
	keys := make([]string, 0, len(schema))
	for key := range schema {
		if key == "argv" {
			continue
		}
		keys = append(keys, key)
	}
	sort.Strings(keys)
	out := make([]string, 0, len(keys))
	for _, key := range keys {
		out = append(out, flagName(key))
	}
	return out
}

func editDistance(a, b string) int {
	ar, br := []rune(a), []rune(b)
	dp := make([]int, len(br)+1)
	for j := range dp {
		dp[j] = j
	}
	for i := 1; i <= len(ar); i++ {
		prev := dp[0]
		dp[0] = i
		for j := 1; j <= len(br); j++ {
			cur := dp[j]
			cost := 1
			if ar[i-1] == br[j-1] {
				cost = 0
			}
			dp[j] = min3(dp[j]+1, dp[j-1]+1, prev+cost)
			prev = cur
		}
	}
	return dp[len(br)]
}

func min3(a, b, c int) int {
	if b < a {
		a = b
	}
	if c < a {
		a = c
	}
	return a
}

func closestKey(input string, schema map[string]any) string {
	best, bestDist := "", 1<<30
	for key := range schema {
		if key == "argv" {
			continue
		}
		d := editDistance(input, key)
		if d < bestDist || (d == bestDist && key < best) {
			best, bestDist = key, d
		}
	}
	if bestDist <= 2 {
		return best
	}
	return ""
}

func helpHint(commandID string) string {
	if commandID == "" {
		return ""
	}
	return fmt.Sprintf("运行 `lg %s --help` 查看用法", commandID)
}

func parseArgsForCommand(cmdArgs []string, schema map[string]any, commandID string) (map[string]any, error) {
	args := map[string]any{}
	flags := strings.Join(availableFlags(schema), ", ")
	if flags != "" {
		flags = "；可用参数: " + flags
	}
	for i := 0; i < len(cmdArgs); i++ {
		a := cmdArgs[i]
		if !strings.HasPrefix(a, "--") {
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
				return nil, &ToolError{Kind: "invalid_arguments", Message: fmt.Sprintf("多余的位置参数 %q；该命令不使用位置参数%s", a, flags), Hint: helpHint(commandID)}
			}
			continue
		}
		body := strings.TrimPrefix(a, "--")
		var inline string
		hasInline := false
		if j := strings.Index(body, "="); j >= 0 {
			inline, hasInline = body[j+1:], true
			body = body[:j]
		}
		if body == "" {
			return nil, &ToolError{Kind: "invalid_arguments", Message: fmt.Sprintf("参数格式错误: %q", a), Hint: helpHint(commandID)}
		}
		key := strings.ReplaceAll(body, "-", "_")
		spec, ok := schema[key].(map[string]any)
		if !ok {
			suggestion := ""
			if near := closestKey(key, schema); near != "" {
				suggestion = "；是否想用 " + flagName(near)
			}
			return nil, &ToolError{Kind: "invalid_arguments", Message: fmt.Sprintf("未知参数 --%s%s%s", body, suggestion, flags), Hint: helpHint(commandID)}
		}
		typ, _ := spec["type"].(string)
		if typ == "boolean" {
			if hasInline {
				v, err := strconv.ParseBool(inline)
				if err != nil {
					return nil, &ToolError{Kind: "invalid_arguments", Message: fmt.Sprintf("参数 --%s 的值 %q 不是合法布尔值（true/false）", body, inline), Hint: helpHint(commandID)}
				}
				args[key] = v
			} else {
				args[key] = true
			}
			continue
		}
		var val string
		if hasInline {
			val = inline
		} else {
			if i+1 >= len(cmdArgs) {
				return nil, &ToolError{Kind: "invalid_arguments", Message: fmt.Sprintf("参数 --%s 缺少值（需要 %s）", body, typ), Hint: helpHint(commandID)}
			}
			i++
			val = cmdArgs[i]
		}
		if typ == "integer" {
			n, err := strconv.ParseInt(val, 10, 64)
			if err != nil {
				return nil, &ToolError{Kind: "invalid_arguments", Message: fmt.Sprintf("参数 --%s 的值 %q 不是合法整数", body, val), Hint: helpHint(commandID)}
			}
			args[key] = n
		} else if typ == "number" {
			var n float64
			if _, err := fmt.Sscan(val, &n); err != nil {
				return nil, &ToolError{Kind: "invalid_arguments", Message: fmt.Sprintf("参数 --%s 的值 %q 不是合法数字", body, val), Hint: helpHint(commandID)}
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

func argsFromCLI(cmdArgs []string, schema map[string]any) (map[string]any, error) {
	return parseArgsForCommand(cmdArgs, schema, "")
}

func validateRequired(args map[string]any, required []string, commandID string) error {
	var missing []string
	for _, key := range required {
		if _, ok := args[key]; !ok {
			missing = append(missing, flagName(key))
		}
	}
	if len(missing) > 0 {
		return &ToolError{Kind: "missing_required_argument", Message: fmt.Sprintf("缺少必填参数: %s", strings.Join(missing, ", ")), Hint: helpHint(commandID)}
	}
	return nil
}

// InvokeDomain calls a domain extension through standard MCP initialize -> tools/call.
func InvokeDomain(versionRoot, providerDir, extID, domain string, cliArgs []string) (any, error) {
	mp, err := FindManifest(versionRoot, extID)
	if err != nil {
		return nil, &ToolError{Kind: "extension_invalid", Message: fmt.Sprintf("扩展 %s 不可用: %v", extID, err), Hint: "检查已安装扩展与 `lg doctor`", ExitCode: 2}
	}
	raw, err := os.ReadFile(mp)
	if err != nil {
		return nil, &ToolError{Kind: "extension_invalid", Message: fmt.Sprintf("读取扩展 %s manifest 失败: %v", extID, err), Hint: "检查扩展安装完整性或重新安装该扩展", ExitCode: 2}
	}
	var m manifest
	if err := json.Unmarshal(raw, &m); err != nil {
		return nil, &ToolError{Kind: "extension_invalid", Message: fmt.Sprintf("解析扩展 %s manifest 失败: %v", extID, err), Hint: "检查 extension.json 是否合法或重新安装该扩展", ExitCode: 2}
	}
	if m.Runtime != "mcp" || len(m.Entrypoint.Command) == 0 {
		return nil, &ToolError{Kind: "extension_invalid", Message: fmt.Sprintf("扩展 %s 不是有效的 MCP stdio 扩展（runtime=%q entrypoint.command=%v）", extID, m.Runtime, m.Entrypoint.Command), Hint: "检查扩展 manifest 的 runtime/entrypoint", ExitCode: 2}
	}
	commandName := domain
	argStart := 0
	if len(cliArgs) > 0 && !strings.HasPrefix(cliArgs[0], "--") {
		commandName = domain + "." + cliArgs[0]
		argStart = 1
	}
	var tool string
	var schema map[string]any
	var required []string
	for _, f := range m.Families {
		for _, c := range f.Commands {
			if c.Name == commandName {
				tool = c.MCPTool
				schema = c.InputSchema.Properties
				required = c.InputSchema.Required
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
					required = c.InputSchema.Required
				}
			}
		}
	}
	if tool == "" {
		return nil, &ToolError{Kind: "not_found", Message: fmt.Sprintf("工具不存在: %s", commandName), Hint: helpHint(commandName) + "；运行 `lg help` 或 `lg catalog.list --json` 查看可用工具", ExitCode: 2}
	}
	var args map[string]any
	if _, ok := schema["argv"]; ok && len(schema) == 1 {
		args = map[string]any{"argv": cliArgs[argStart:]}
	} else {
		args, err = parseArgsForCommand(cliArgs[argStart:], schema, commandName)
		if err != nil {
			return nil, err
		}
		if err := validateRequired(args, required, commandName); err != nil {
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
	pyPaths := []string{filepath.Dir(mp), filepath.Dir(filepath.Dir(mp)), filepath.Join(versionRoot, "extensions-site"), filepath.Join(versionRoot, "py", "ledgerloom_runtime"), providerDir}
	cmd.Env = append(os.Environ(), "PYTHONPATH="+strings.Join(uniquePaths(pyPaths), string(os.PathListSeparator)), "LEDGERLOOM_TELEMETRY=0", "PYTHONDONTWRITEBYTECODE=1", "LEDGERLOOM_VERSION_ROOT="+versionRoot)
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
		return nil, &ToolError{Kind: "extension_start_failed", Message: fmt.Sprintf("扩展 %s 启动失败: %v", m.ID, err), Hint: "检查扩展入口与依赖；运行 `lg doctor`", ExitCode: 2, Details: map[string]any{"extension": m.ID, "entrypoint": m.Entrypoint.Command}}
	}
	defer func() { _ = stdin.Close(); _ = cmd.Process.Kill(); _ = cmd.Wait() }()
	sc := bufio.NewScanner(stdout)
	sc.Buffer(make([]byte, 64*1024), 32*1024*1024)
	send := func(v any) error { b, _ := json.Marshal(v); _, err := stdin.Write(append(b, '\n')); return err }
	readID := func(id int, stage string) (map[string]any, error) {
		for sc.Scan() {
			var r map[string]any
			if json.Unmarshal(sc.Bytes(), &r) != nil {
				continue
			}
			if n, ok := r["id"].(float64); ok && int(n) == id {
				return r, nil
			}
		}
		detail := strings.TrimSpace(stderr.String())
		if detail == "" {
			detail = "无 stderr 输出"
		}
		return nil, &ToolError{
			Kind:     "mcp_transport_error",
			Message:  fmt.Sprintf("扩展 %s 在 %s 阶段退出（未返回 MCP 响应）：%s", m.ID, stage, detail),
			Hint:     "检查扩展入口/依赖与权限；运行 `lg doctor`",
			ExitCode: 2,
			Details:  map[string]any{"extension": m.ID, "entrypoint": m.Entrypoint.Command},
		}
	}
	if err := send(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": map[string]any{"protocolVersion": "2025-06-18", "capabilities": map[string]any{}, "clientInfo": map[string]any{"name": "ledgerloom", "version": "1.0.0"}}}); err != nil {
		return nil, err
	}
	init, err := readID(1, "initialize")
	if err != nil {
		return nil, err
	}
	if init["error"] != nil {
		return nil, &ToolError{
			Kind:     "mcp_protocol_error",
			Message:  fmt.Sprintf("MCP initialize 失败（扩展 %s）: %s", m.ID, rpcErrorMessage(init["error"])),
			Hint:     "检查扩展依赖与协议版本；运行 `lg doctor`",
			ExitCode: 2,
			Details:  map[string]any{"extension": m.ID, "rpc_error": init["error"]},
		}
	}
	if err := send(map[string]any{"jsonrpc": "2.0", "method": "notifications/initialized"}); err != nil {
		return nil, err
	}
	if err := send(map[string]any{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": map[string]any{"name": tool, "arguments": args}}); err != nil {
		return nil, err
	}
	resp, err := readID(2, "tools/call")
	if err != nil {
		return nil, err
	}
	if resp["error"] != nil {
		return nil, &ToolError{
			Kind:     "mcp_protocol_error",
			Message:  fmt.Sprintf("MCP tools/call 失败（扩展 %s）: %s", m.ID, rpcErrorMessage(resp["error"])),
			Hint:     "运行 `lg doctor` 或查看扩展日志",
			ExitCode: 2,
			Details:  map[string]any{"extension": m.ID, "rpc_error": resp["error"]},
		}
	}
	result, _ := resp["result"].(map[string]any)
	if result == nil {
		return nil, &ToolError{Kind: "mcp_protocol_error", Message: fmt.Sprintf("MCP tools/call 返回空结果（扩展 %s）", m.ID), Hint: "运行 `lg doctor` 或查看扩展日志", ExitCode: 2, Details: map[string]any{"extension": m.ID}}
	}
	if failed, _ := result["isError"].(bool); failed {
		text := ""
		if arr, ok := result["content"].([]any); ok && len(arr) > 0 {
			if first, ok := arr[0].(map[string]any); ok {
				if t, ok := first["text"].(string); ok {
					text = t
				}
			}
		}
		if text == "" {
			if sc, ok := result["structuredContent"].(map[string]any); ok {
				if errObj, ok := sc["error"].(map[string]any); ok {
					if msg, _ := errObj["message"].(string); msg != "" {
						text = msg
					}
				}
			}
		}
		if te := toolErrorFromContent(text, commandName, m.ID); te != nil {
			return nil, te
		}
		return nil, &ToolError{Kind: "tool_error", Message: "工具返回错误但未提供错误详情", Hint: helpHint(commandName), ExitCode: 2, Details: map[string]any{"extension": m.ID}}
	}
	if sc, ok := result["structuredContent"].(map[string]any); ok {
		if v, ok := sc["result"]; ok {
			return v, nil
		}
	}
	if arr, ok := result["content"].([]any); ok && len(arr) > 0 {
		if first, ok := arr[0].(map[string]any); ok {
			if text, ok := first["text"].(string); ok {
				return text, nil
			}
		}
	}
	return result, nil
}

func uniquePaths(paths []string) []string {
	seen := map[string]bool{}
	out := make([]string, 0, len(paths))
	for _, p := range paths {
		if p == "" || seen[p] {
			continue
		}
		seen[p] = true
		out = append(out, p)
	}
	return out
}

// FindExtensionForCommand finds the installed MCP extension that declares a
// dotted Tool ID (e.g. http.get → ledgerloom-http / http / get).
func FindExtensionForCommand(versionRoot, commandID string) (extID, domain, sub string, err error) {
	info, err := lookupCommand(versionRoot, commandID)
	if err != nil {
		return "", "", "", err
	}
	if i := strings.Index(commandID, "."); i >= 0 {
		domain = commandID[:i]
		sub = commandID[i+1:]
	} else {
		domain = commandID
	}
	return info.ExtensionID, domain, sub, nil
}

func lookupCommand(versionRoot, commandID string) (*commandInfo, error) {
	for _, mp := range manifestPaths(versionRoot) {
		raw, err := os.ReadFile(mp)
		if err != nil {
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
				return &commandInfo{
					ExtensionID:      m.ID,
					ExtensionVersion: m.Version,
					Name:             c.Name,
					Risk:             c.Risk,
					Summary:          c.Summary,
					Properties:       c.InputSchema.Properties,
					Required:         c.InputSchema.Required,
				}, nil
			}
		}
	}
	return nil, notFoundError(versionRoot, commandID)
}

func allCommandIDs(versionRoot string) []string {
	seen := map[string]bool{}
	for _, mp := range manifestPaths(versionRoot) {
		raw, err := os.ReadFile(mp)
		if err != nil {
			continue
		}
		var m manifest
		if json.Unmarshal(raw, &m) != nil || m.Runtime != "mcp" {
			continue
		}
		for _, f := range m.Families {
			for _, c := range f.Commands {
				if c.Name != "" {
					seen[c.Name] = true
				}
			}
		}
	}
	out := make([]string, 0, len(seen))
	for id := range seen {
		out = append(out, id)
	}
	sort.Strings(out)
	return out
}

func suggestCommands(versionRoot, query string) []string {
	type scored struct {
		id   string
		dist int
	}
	var candidates []scored
	for _, id := range allCommandIDs(versionRoot) {
		d := editDistance(query, id)
		if d <= 3 || strings.HasPrefix(id, query) || strings.HasPrefix(query, id) {
			candidates = append(candidates, scored{id, d})
		}
	}
	sort.Slice(candidates, func(i, j int) bool {
		if candidates[i].dist != candidates[j].dist {
			return candidates[i].dist < candidates[j].dist
		}
		return candidates[i].id < candidates[j].id
	})
	out := make([]string, 0, 3)
	for _, c := range candidates {
		if len(out) == 3 {
			break
		}
		out = append(out, c.id)
	}
	return out
}

func notFoundError(versionRoot, commandID string) error {
	hintParts := []string{}
	if suggestions := suggestCommands(versionRoot, commandID); len(suggestions) > 0 {
		hintParts = append(hintParts, "是否想用: "+strings.Join(suggestions, "、"))
	}
	hintParts = append(hintParts, "运行 `lg help` 或 `lg catalog.list --json` 查看可用工具")
	return &ToolError{Kind: "not_found", Message: fmt.Sprintf("工具不存在: %s", commandID), Hint: strings.Join(hintParts, "；"), ExitCode: 2}
}

func stringField(v any) string {
	if s, ok := v.(string); ok {
		return s
	}
	return ""
}

func firstString(values ...any) string {
	for _, v := range values {
		if s := stringField(v); s != "" {
			return s
		}
	}
	return ""
}

func firstInt(values ...any) int {
	for _, v := range values {
		switch n := v.(type) {
		case int:
			if n != 0 {
				return n
			}
		case int64:
			if n != 0 {
				return int(n)
			}
		case float64:
			if n != 0 {
				return int(n)
			}
		case json.Number:
			if i, err := n.Int64(); err == nil && i != 0 {
				return int(i)
			}
		}
	}
	return 0
}

func rpcErrorMessage(v any) string {
	if obj, ok := v.(map[string]any); ok {
		msg := firstString(obj["message"])
		code := firstInt(obj["code"])
		if msg != "" && code != 0 {
			return fmt.Sprintf("code=%d message=%s", code, msg)
		}
		if msg != "" {
			return msg
		}
	}
	return fmt.Sprint(v)
}

// toolErrorFromContent extracts structured error details from a text/JSON
// content block returned by an MCP tool. It accepts the common envelope shapes:
// {ok:false,error:{kind,message},exitCode}, {status:"failed",error:{code,message}},
// and package-tools' {ok:false,error:{kind,message}}.
func toolErrorFromContent(text, commandID, extID string) *ToolError {
	trimmed := strings.TrimSpace(text)
	if trimmed == "" {
		return nil
	}
	var obj map[string]any
	if json.Unmarshal([]byte(trimmed), &obj) == nil {
		if errObj, ok := obj["error"].(map[string]any); ok {
			msg := stringField(errObj["message"])
			if msg == "" {
				msg = fmt.Sprint(errObj)
			}
			kind := firstString(errObj["kind"], errObj["type"], errObj["code"])
			if kind == "" {
				kind = "tool_error"
			}
			code := firstString(errObj["code"], errObj["type"])
			exit := firstInt(obj["exitCode"], obj["exit_code"], errObj["exit_code"], errObj["exitCode"])
			if exit == 0 {
				exit = 2
			}
			hint := stringField(errObj["hint"])
			if hint == "" && (kind == "usage" || kind == "invalid_arguments" || kind == "missing_required_argument") {
				hint = helpHint(commandID)
			}
			te := &ToolError{Kind: kind, Code: code, Message: msg, Hint: hint, ExitCode: exit, Details: map[string]any{"extension": extID}}
			if id := stringField(errObj["kind"]); id != "" && id != kind {
				te.Details["inner_kind"] = id
			}
			if id := firstString(errObj["code"], errObj["type"]); id != "" {
				te.Details["inner_code"] = id
			}
			return te
		}
	}
	lower := strings.ToLower(trimmed)
	kind := "tool_error"
	if strings.Contains(trimmed, "未找到") || strings.Contains(lower, "not found") || strings.Contains(lower, "not exist") || strings.Contains(lower, "no such") {
		kind = "not_found"
	}
	return &ToolError{Kind: kind, Message: trimmed, Hint: "", ExitCode: 2, Details: map[string]any{"extension": extID}}
}

func sortedPropertyKeys(schema map[string]any) []string {
	keys := make([]string, 0, len(schema))
	for key := range schema {
		if key != "argv" {
			keys = append(keys, key)
		}
	}
	sort.Strings(keys)
	return keys
}

func defaultValueText(v any) string {
	if v == nil {
		return ""
	}
	if s, ok := v.(string); ok && s == "" {
		return ""
	}
	if b, ok := v.(bool); ok && !b {
		return ""
	}
	if f, ok := v.(float64); ok && f == 0 {
		return ""
	}
	return fmt.Sprint(v)
}

func formatCommandHelp(info *commandInfo) string {
	var b strings.Builder
	fmt.Fprintf(&b, "工具: %s\n", info.Name)
	if info.Summary != "" {
		fmt.Fprintf(&b, "说明: %s\n", info.Summary)
	}
	riskDesc := map[string]string{"read": "只读", "write": "写操作", "execute": "执行"}[info.Risk]
	if riskDesc != "" {
		fmt.Fprintf(&b, "风险: %s（%s）\n", info.Risk, riskDesc)
	} else if info.Risk != "" {
		fmt.Fprintf(&b, "风险: %s\n", info.Risk)
	}
	if info.ExtensionID != "" {
		fmt.Fprintf(&b, "扩展: %s@%s\n", info.ExtensionID, info.ExtensionVersion)
	}
	requiredSet := map[string]bool{}
	for _, r := range info.Required {
		requiredSet[r] = true
	}
	generic := info.genericArgv()
	b.WriteString("\n用法: lg " + info.Name)
	if generic {
		b.WriteString(" [参数]")
	} else {
		for _, key := range info.Required {
			spec, ok := info.Properties[key].(map[string]any)
			if !ok {
				continue
			}
			typ, _ := spec["type"].(string)
			if typ == "boolean" {
				b.WriteString(" " + flagName(key))
			} else if typ == "array" {
				b.WriteString(" " + flagName(key) + " <值> ...")
			} else {
				if typ == "" {
					typ = "string"
				}
				b.WriteString(" " + flagName(key) + " <" + typ + ">")
			}
		}
		if len(info.Properties) > 0 {
			b.WriteString(" [选项]")
		}
	}
	b.WriteString("\n")
	if generic {
		b.WriteString("\n该命令由官方工具 CLI 解析参数；扩展 manifest 未提供逐项参数 schema。\n")
		return b.String()
	}
	keys := sortedPropertyKeys(info.Properties)
	b.WriteString("\n参数:\n")
	if len(keys) == 0 {
		b.WriteString("  （无参数）\n")
	}
	for _, key := range keys {
		spec, _ := info.Properties[key].(map[string]any)
		flag := flagName(key)
		typ, _ := spec["type"].(string)
		label := flag
		if typ == "boolean" {
			// boolean flags take no value
		} else if typ == "array" {
			label += " <值> ..."
		} else {
			if typ == "" {
				typ = "string"
			}
			label += " <" + typ + ">"
		}
		detail := ""
		if requiredSet[key] {
			detail = "必填"
		}
		if desc, _ := spec["description"].(string); desc != "" {
			if detail != "" {
				detail += "；"
			}
			detail += desc
		}
		if enumArr, ok := spec["enum"].([]any); ok && len(enumArr) > 0 {
			vals := make([]string, 0, len(enumArr))
			for _, e := range enumArr {
				vals = append(vals, fmt.Sprint(e))
			}
			if detail != "" {
				detail += "；"
			}
			detail += "可选值: " + strings.Join(vals, "/")
		}
		if def := defaultValueText(spec["default"]); def != "" {
			if detail != "" {
				detail += "；"
			}
			detail += "默认: " + def
		}
		if detail != "" {
			fmt.Fprintf(&b, "  %-24s %s\n", label, detail)
		} else {
			fmt.Fprintf(&b, "  %s\n", label)
		}
	}
	return b.String()
}

// CommandHelp returns human-readable help for a dotted tool ID built from its
// installed extension manifest. The second result reports whether the command
// only exposes the generic argv schema (official-tools commands).
func CommandHelp(versionRoot, commandID string) (string, bool, error) {
	info, err := lookupCommand(versionRoot, commandID)
	if err != nil {
		return "", false, err
	}
	return formatCommandHelp(info), info.genericArgv(), nil
}
