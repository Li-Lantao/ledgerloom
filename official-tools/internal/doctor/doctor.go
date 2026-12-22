// Package doctor 提供本机环境自检（不依赖网络、不修改外部状态）。
package doctor

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"

	"ledgerloom-official-tools/internal/workflow"
)

// Check 表示一条自检结果。
type Check struct {
	Name   string `json:"name"`
	OK     bool   `json:"ok"`
	Detail string `json:"detail"`
}

// Workspace 是部署目录的默认位置（数据与运行态）。
const Workspace = "LedgerLoom"

// workspaceMarkers 是"这是一个 LedgerLoom 工作区"的最小证据（`lg init` 会创建）。
// 只有目录存在不算数：运行态目录 `.ledgerloom` 可能由自检自身创建出来，避免假阳性。
var workspaceMarkers = []string{"projects", "README.md"}

// Run 对 `home/LedgerLoom` 执行全部自检。home 为空时使用当前用户家目录。
func Run(home string) []Check {
	if home == "" {
		h, err := os.UserHomeDir()
		if err != nil {
			return []Check{{Name: "home", OK: false, Detail: err.Error()}}
		}
		home = h
	}
	return RunWorkspace(filepath.Join(home, Workspace))
}

func selfCheck() Check {
	self, err := os.Executable()
	if err != nil {
		return Check{"self", false, err.Error()}
	}
	return Check{"self", true, self}
}

// RunWorkspace 对指定部署目录执行全部自检（`$LEDGERLOOM_WORKSPACE` 可覆盖默认位置）。
// 只读：工作区不存在时不会创建任何目录。
func RunWorkspace(ws string) []Check {
	checks := []Check{}
	if strings.TrimSpace(ws) == "" {
		checks = append(checks,
			Check{"workspace", false, "工作区未设置：HOME 不可用且未指定 LEDGERLOOM_WORKSPACE"},
			Check{"runtime_dir", false, "跳过：工作区未设置"},
			selfCheck())
		return checks
	}
	if abs, err := filepath.Abs(ws); err == nil {
		ws = abs
	}

	// 1) 部署目录存在，且带工作区标记（projects/ 或 README.md）
	exists, ready := false, false
	if st, err := os.Stat(ws); err == nil && st.IsDir() {
		exists = true
		for _, m := range workspaceMarkers {
			if _, err := os.Stat(filepath.Join(ws, m)); err == nil {
				ready = true
				break
			}
		}
	}
	switch {
	case !exists:
		checks = append(checks, Check{"workspace", false, ws + " 不存在（先 lg init）"})
	case !ready:
		checks = append(checks, Check{"workspace", false,
			ws + " 存在但不是 LedgerLoom 工作区（缺 projects/ 或 README.md；先 lg init）"})
	default:
		checks = append(checks, Check{"workspace", true, ws})
	}

	// 2) 运行态目录可写（工作区未就绪时跳过，避免自检把目录"创建出来"造成假阳性）
	if ready {
		runDir := filepath.Join(ws, ".ledgerloom")
		if err := os.MkdirAll(runDir, 0o755); err == nil {
			f, err := os.CreateTemp(runDir, "probe-*")
			if err == nil {
				name := f.Name()
				_ = f.Close()
				_ = os.Remove(name)
				checks = append(checks, Check{"runtime_dir", true, runDir})
			} else {
				checks = append(checks, Check{"runtime_dir", false, err.Error()})
			}
		} else {
			checks = append(checks, Check{"runtime_dir", false, err.Error()})
		}
	} else {
		checks = append(checks, Check{"runtime_dir", false, "跳过：工作区未就绪（先 lg init）"})
	}

	// 3) 可执行文件位置 + 可选扩展包状态（不导入扩展代码，不触网）
	checks = append(checks, selfCheck())
	checks = append(checks, extensionChecks()...)
	return checks
}

// extensionChecks 只读取版本化安装目录的 extensions-site/*/extension.json 与信任清单。
// 仅核心安装也是合法状态（core-only）；不因缺少可选集成包报错。
func extensionChecks() []Check {
	self, err := os.Executable()
	if err != nil {
		return []Check{{Name: "extensions", OK: true, Detail: "core-only（无法定位安装目录，跳过可选扩展包检查）"}}
	}
	if resolved, err := filepath.EvalSymlinks(self); err == nil {
		self = resolved
	}
	root := filepath.Dir(self)
	return extensionChecksAt(root)
}

func extensionChecksAt(root string) []Check {
	site := filepath.Join(root, "extensions-site")
	entries, err := os.ReadDir(site)
	if err != nil {
		return []Check{{Name: "extensions", OK: true, Detail: "core-only（未安装可选扩展包）"}}
	}
	trusted := map[string]bool{}
	if raw, err := os.ReadFile(filepath.Join(root, "config", "trusted-extensions.json")); err == nil {
		var cfg struct {
			Extensions []string `json:"extensions"`
		}
		if json.Unmarshal(raw, &cfg) == nil {
			for _, id := range cfg.Extensions {
				trusted[id] = true
			}
		}
	}
	out := []Check{}
	found := 0
	type installedExt struct {
		ManifestVersion int    `json:"manifest_version"`
		ID              string `json:"id"`
		Version         string `json:"version"`
		Runtime         string `json:"runtime"`
		Entrypoint      struct {
			Transport string   `json:"transport"`
			Command   []string `json:"command"`
		} `json:"entrypoint"`
		Requires struct {
			Extensions []workflow.ExtensionDependency `json:"extensions"`
		} `json:"requires"`
	}
	var installed []installedExt
	nodes := map[string]workflow.ExtensionDependencyNode{}
	for _, ent := range entries {
		if !ent.IsDir() {
			continue
		}
		raw, err := os.ReadFile(filepath.Join(site, ent.Name(), "extension.json"))
		if err != nil {
			continue
		}
		var m installedExt
		if json.Unmarshal(raw, &m) != nil || m.ID == "" {
			continue
		}
		found++
		installed = append(installed, m)
		_, verr := workflow.CompareSemver(m.Version, m.Version)
		epOK := m.Runtime == "mcp" && m.Entrypoint.Transport == "stdio" && len(m.Entrypoint.Command) > 0
		invalid := !trusted[m.ID] || !epOK || m.ManifestVersion != 1 || verr != nil
		nodes[m.ID] = workflow.ExtensionDependencyNode{ID: m.ID, Version: m.Version, Requires: m.Requires.Extensions, Invalid: invalid}
	}
	if found == 0 {
		return []Check{{Name: "extensions", OK: true, Detail: "core-only（未安装可选扩展包）"}}
	}
	depIssues := workflow.CheckExtensionDependencies(nodes)
	for _, m := range installed {
		epOK := m.Runtime == "mcp" && m.Entrypoint.Transport == "stdio" && len(m.Entrypoint.Command) > 0
		baseOK := trusted[m.ID] && epOK && m.ManifestVersion == 1
		detail := m.ID + "@" + m.Version + " enabled"
		if !trusted[m.ID] {
			detail = m.ID + "@" + m.Version + " installed but disabled（写入 config/trusted-extensions.json 启用）"
		}
		if m.ManifestVersion != 1 {
			detail = m.ID + " manifest_version 不受支持（仅 1）"
		}
		if !epOK {
			detail = m.ID + " 需要 runtime=mcp 与 stdio entrypoint.command"
		}
		ok := baseOK
		if len(depIssues[m.ID]) > 0 {
			var msgs []string
			for _, issue := range depIssues[m.ID] {
				msgs = append(msgs, issue.Message)
			}
			detail = m.ID + "@" + m.Version + " disabled（extension_dependency_unmet: " + strings.Join(msgs, "; ") + "）"
			ok = false
		}
		out = append(out, Check{Name: "extension", OK: ok, Detail: detail})
	}
	return out
}
