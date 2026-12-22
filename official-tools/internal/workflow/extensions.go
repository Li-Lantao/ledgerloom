package workflow

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

// extensionManifest is the tool Extension metadata needed to resolve Workflow Pack tool dependencies.
// It models only tool fields; workflow objects belong to workflow-pack.json and are never read here.
type extensionManifest struct {
	ManifestVersion int    `json:"manifest_version"`
	ID              string `json:"id"`
	Version         string `json:"version"`
	Runtime         string `json:"runtime"`
	Entrypoint      struct {
		Transport string   `json:"transport"`
		Command   []string `json:"command"`
	} `json:"entrypoint"`
	Families map[string]json.RawMessage `json:"families"`
	Requires struct {
		Extensions []ExtensionDependency `json:"extensions"`
	} `json:"requires"`
}

type extensionManifestPath struct {
	Path     string
	DevTrust bool
}

func extIsDir(path string) bool {
	st, err := os.Stat(path)
	return err == nil && st.IsDir()
}

func envEnabled(name string) bool {
	v := strings.ToLower(strings.TrimSpace(os.Getenv(name)))
	return v == "1" || v == "true" || v == "yes"
}

func extensionTrustedIDs(versionRoot string) map[string]bool {
	out := map[string]bool{}
	for _, raw := range strings.Split(os.Getenv("LEDGERLOOM_TRUSTED_EXTENSIONS"), ",") {
		if id := strings.TrimSpace(raw); id != "" {
			out[id] = true
		}
	}
	if strings.TrimSpace(versionRoot) == "" {
		return out
	}
	raw, err := os.ReadFile(filepath.Join(versionRoot, "config", "trusted-extensions.json"))
	if err != nil {
		return out
	}
	var cfg struct {
		Extensions []string `json:"extensions"`
	}
	if json.Unmarshal(raw, &cfg) == nil {
		for _, id := range cfg.Extensions {
			if id = strings.TrimSpace(id); id != "" {
				out[id] = true
			}
		}
	}
	return out
}

func appendManifestIfExists(out *[]extensionManifestPath, path string, dev bool) {
	if st, err := os.Stat(path); err == nil && !st.IsDir() {
		*out = append(*out, extensionManifestPath{Path: path, DevTrust: dev})
	}
}

// DiscoverEnabledToolExtensions returns installed/trusted tool Extension IDs → versions.
// It reads extension.json only, rejects any workflow/template declaration, and does not import code.
func DiscoverEnabledToolExtensions(versionRoot string) (map[string]string, []Issue) {
	out := map[string]string{}
	if envEnabled("LEDGERLOOM_CORE_ONLY") {
		return out, nil
	}
	trusted := extensionTrustedIDs(versionRoot)
	var manifests []extensionManifestPath
	if raw := strings.TrimSpace(os.Getenv("LEDGERLOOM_EXTENSIONS_DIR")); raw != "" {
		for _, item := range filepath.SplitList(raw) {
			base := strings.TrimSpace(item)
			if base == "" {
				continue
			}
			base = filepath.Clean(base)
			if st, err := os.Stat(base); err != nil {
				continue
			} else if !st.IsDir() {
				if filepath.Base(base) == "extension.json" {
					manifests = append(manifests, extensionManifestPath{Path: base})
				}
				continue
			}
			appendManifestIfExists(&manifests, filepath.Join(base, "extension.json"), false)
			if srcs, _ := filepath.Glob(filepath.Join(base, "src", "*", "extension.json")); len(srcs) > 0 {
				sort.Strings(srcs)
				for _, p := range srcs {
					appendManifestIfExists(&manifests, p, false)
				}
			}
			children, _ := os.ReadDir(base)
			for _, child := range children {
				if !child.IsDir() {
					continue
				}
				dir := filepath.Join(base, child.Name())
				appendManifestIfExists(&manifests, filepath.Join(dir, "extension.json"), false)
				if srcs, _ := filepath.Glob(filepath.Join(dir, "src", "*", "extension.json")); len(srcs) > 0 {
					sort.Strings(srcs)
					for _, p := range srcs {
						appendManifestIfExists(&manifests, p, false)
					}
				}
			}
		}
	}
	if versionRoot != "" && extIsDir(filepath.Join(versionRoot, "py")) && extIsDir(filepath.Join(versionRoot, "packages")) {
		if paths, _ := filepath.Glob(filepath.Join(versionRoot, "packages", "*", "src", "*", "extension.json")); len(paths) > 0 {
			sort.Strings(paths)
			for _, p := range paths {
				appendManifestIfExists(&manifests, p, true)
			}
		}
	}
	if versionRoot != "" && extIsDir(filepath.Join(versionRoot, "extensions-site")) {
		if paths, _ := filepath.Glob(filepath.Join(versionRoot, "extensions-site", "*", "extension.json")); len(paths) > 0 {
			sort.Strings(paths)
			for _, p := range paths {
				appendManifestIfExists(&manifests, p, false)
			}
		}
	}
	var issues []Issue
	seenPath := map[string]bool{}
	seenID := map[string]string{}
	nodes := map[string]ExtensionDependencyNode{}
	for _, mp := range manifests {
		path := filepath.Clean(mp.Path)
		if seenPath[path] {
			continue
		}
		seenPath[path] = true
		raw, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		var m extensionManifest
		if json.Unmarshal(raw, &m) != nil || m.ID == "" {
			continue
		}
		eligible := mp.DevTrust || trusted[m.ID] || m.ID == "ledgerloom-official-tools"
		invalidReason := ""
		if m.ManifestVersion != 1 || strings.TrimSpace(m.Version) == "" {
			invalidReason = "manifest_version/version 无效"
		} else if _, err := parseSemver(m.Version); err != nil {
			invalidReason = "version 不是 SemVer"
		}
		if len(m.Families) == 0 || m.Runtime != "mcp" || m.Entrypoint.Transport != "stdio" || len(m.Entrypoint.Command) == 0 {
			invalidReason = "工具扩展必须声明非空 families、runtime=mcp 与 stdio entrypoint.command"
		}
		for _, dep := range m.Requires.Extensions {
			if err := ValidateVersionConstraint(dep.Version); err != nil {
				invalidReason = "invalid requires version"
				issues = append(issues, Issue{Code: "extension_manifest_invalid", Field: "extension:" + m.ID + ".requires." + dep.ID, Message: err.Error()})
			}
		}
		if prev, ok := seenID[m.ID]; ok {
			if eligible && !nodes[m.ID].Invalid {
				issues = append(issues, Issue{Code: "extension_duplicate", Field: "extension:" + m.ID, Message: fmt.Sprintf("重复的 Extension 来源 %s 与 %s；保留前者", prev, path)})
			}
			continue
		}
		seenID[m.ID] = path
		nodes[m.ID] = ExtensionDependencyNode{ID: m.ID, Version: m.Version, Requires: m.Requires.Extensions, Invalid: !eligible || invalidReason != ""}
	}
	depIssues := CheckExtensionDependencies(nodes)
	for _, id := range sortedNodeIDs(nodes) {
		issues = append(issues, depIssues[id]...)
		if !nodes[id].Invalid && len(depIssues[id]) == 0 {
			out[id] = nodes[id].Version
		}
	}
	return out, issues
}

func sortedNodeIDs(nodes map[string]ExtensionDependencyNode) []string {
	ids := make([]string, 0, len(nodes))
	for id := range nodes {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	return ids
}
