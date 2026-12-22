package workflow

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// PackSource is one installed/read-only Workflow Pack (workflow object collection) on the workflow layer.
// It is NOT a tool Extension: no families, entrypoint, auth or runtime is involved.
type PackSource struct {
	PackID       string `json:"id"`
	PackVersion  string `json:"version"`
	Dir          string `json:"workflow_dir"`
	ManifestPath string `json:"manifest_path"`
}

type workflowPackManifest struct {
	SchemaVersion int    `json:"schema_version"`
	ID            string `json:"id"`
	Name          string `json:"name"`
	Version       string `json:"version"`
	Description   string `json:"description"`
	Owner         string `json:"owner"`
	Workflows     string `json:"workflows"`
	Requires      struct {
		Tools []WorkflowPackDependency `json:"tools"`
	} `json:"requires"`
}

// WorkflowPackDependency declares a dependency on a tool Extension's public runtime metadata.
type WorkflowPackDependency struct {
	ID      string `json:"id"`
	Version string `json:"version,omitempty"`
	Reason  string `json:"reason,omitempty"`
}

var packIDRE = regexp.MustCompile(`^[a-z][a-z0-9-]*$`)

// DiscoverWorkflowPacks scans <versionRoot>/workflow-packs for static workflow packs.
// Supported install layouts: workflow-packs/<id>/<version>/workflow-pack.json and source workflow-packs/<id>/workflow-pack.json.
// Tool dependencies are checked against currently enabled tool Extensions only; tools never know about packs.
func DiscoverWorkflowPacks(versionRoot string) ([]PackSource, []Issue) {
	if strings.TrimSpace(versionRoot) == "" {
		return nil, nil
	}
	toolVersions, toolIssues := DiscoverEnabledToolExtensions(versionRoot)
	root := filepath.Join(versionRoot, "workflow-packs")
	entries, err := os.ReadDir(root)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, []Issue{{Code: "workflow_pack_invalid", Field: "workflow-packs", Message: err.Error()}}
	}
	var manifests []string
	for _, e := range entries {
		if !e.IsDir() || strings.HasPrefix(e.Name(), ".") {
			continue
		}
		idDir := filepath.Join(root, e.Name())
		if st, err := os.Stat(filepath.Join(idDir, "workflow-pack.json")); err == nil && !st.IsDir() {
			manifests = append(manifests, filepath.Join(idDir, "workflow-pack.json"))
			continue
		}
		vers, _ := os.ReadDir(idDir)
		for _, v := range vers {
			if v.IsDir() && !strings.HasPrefix(v.Name(), ".") {
				p := filepath.Join(idDir, v.Name(), "workflow-pack.json")
				if st, err := os.Stat(p); err == nil && !st.IsDir() {
					manifests = append(manifests, p)
				}
			}
		}
	}
	sort.Strings(manifests)
	// Keep highest installed version per pack id.
	best := map[string]*PackSource{}
	var issues []Issue
	for _, mp := range manifests {
		raw, err := os.ReadFile(mp)
		if err != nil {
			issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "workflow-pack", Message: mp + ": " + err.Error()})
			continue
		}
		var m workflowPackManifest
		if err := json.Unmarshal(raw, &m); err != nil {
			issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "workflow-pack", Message: mp + ": 不是有效 JSON: " + err.Error()})
			continue
		}
		invalid := ""
		if m.SchemaVersion != 1 || !packIDRE.MatchString(m.ID) || strings.TrimSpace(m.Name) == "" {
			invalid = "workflow-pack.json 需要 schema_version=1、合法 id、name"
		} else if _, err := parseSemver(m.Version); err != nil {
			invalid = "workflow pack version 必须为 SemVer: " + err.Error()
		}
		packRoot := filepath.Dir(mp)
		var wfDir string
		if invalid == "" {
			rel := strings.TrimSpace(m.Workflows)
			if rel == "" {
				invalid = "workflow-pack.json 缺少 workflows 目录"
			} else if d, err := safePath(packRoot, rel); err != nil {
				invalid = "workflows 路径越界: " + err.Error()
			} else if !extIsDir(d) {
				invalid = "workflows 目录不存在: " + rel
			} else {
				wfDir = d
			}
		}
		if invalid != "" {
			issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "workflow-pack:" + m.ID, Message: invalid})
			continue
		}
		depOK := true
		for _, dep := range m.Requires.Tools {
			ver, ok := toolVersions[dep.ID]
			if !ok {
				issues = append(issues, Issue{Code: "workflow_pack_dependency_unmet", Field: "workflow-pack:" + m.ID + ".requires.tools." + dep.ID, Message: fmt.Sprintf("[missing/disabled] 工作流包 %s 依赖工具扩展 %s 未安装、未启用或版本不满足", m.ID, dep.ID)})
				depOK = false
				continue
			}
			okVer, err := VersionSatisfies(ver, dep.Version)
			if err != nil || !okVer {
				issues = append(issues, Issue{Code: "workflow_pack_dependency_unmet", Field: "workflow-pack:" + m.ID + ".requires.tools." + dep.ID, Message: fmt.Sprintf("[version_mismatch] 工作流包 %s 需要工具扩展 %s %q，当前已启用 %s", m.ID, dep.ID, dep.Version, ver)})
				depOK = false
			}
		}
		if !depOK {
			continue
		}
		cand := PackSource{PackID: m.ID, PackVersion: m.Version, Dir: wfDir, ManifestPath: mp}
		if prev, ok := best[m.ID]; !ok || func() bool { c, _ := CompareSemver(m.Version, prev.PackVersion); return c > 0 }() {
			cc := cand
			best[m.ID] = &cc
		}
	}
	ids := make([]string, 0, len(best))
	for id := range best {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	var out []PackSource
	for _, id := range ids {
		out = append(out, *best[id])
	}
	// Tool missing diagnostics are only relevant if a pack needed them; tool graph issues are not workflow errors.
	_ = toolIssues
	return out, issues
}

// ValidateWorkflowPackDir validates a static Workflow Pack source/archive directory without executing helpers.
func ValidateWorkflowPackDir(dir string) (workflowPackManifest, []Issue) {
	var m workflowPackManifest
	var issues []Issue
	raw, err := os.ReadFile(filepath.Join(dir, "workflow-pack.json"))
	if err != nil {
		return m, []Issue{{Code: "workflow_pack_invalid", Field: "workflow-pack.json", Message: "无法读取: " + err.Error()}}
	}
	if err := json.Unmarshal(raw, &m); err != nil {
		return m, []Issue{{Code: "workflow_pack_invalid", Field: "workflow-pack.json", Message: "不是有效 JSON: " + err.Error()}}
	}
	if m.SchemaVersion != 1 || !packIDRE.MatchString(m.ID) || strings.TrimSpace(m.Name) == "" {
		issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "workflow-pack.json", Message: "需要 schema_version=1、合法 id、name"})
	}
	if _, err := parseSemver(m.Version); err != nil {
		issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "version", Message: "version 必须为 SemVer"})
	}
	for _, dep := range m.Requires.Tools {
		if !packIDRE.MatchString(dep.ID) {
			issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "requires.tools", Message: "非法工具依赖 id: " + dep.ID})
		}
		if err := ValidateVersionConstraint(dep.Version); err != nil {
			issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "requires.tools." + dep.ID, Message: err.Error()})
		}
	}
	wfDir, err := safePath(dir, strings.TrimSpace(m.Workflows))
	if err != nil {
		issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "workflows", Message: "workflows 路径越界"})
		return m, issues
	}
	entries, err := os.ReadDir(wfDir)
	if err != nil || len(entries) == 0 {
		issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "workflows", Message: "workflows 目录不存在或为空"})
		return m, issues
	}
	count := 0
	seen := map[string]bool{}
	for _, e := range entries {
		if !e.IsDir() || strings.HasPrefix(e.Name(), ".") || strings.HasPrefix(e.Name(), "_") {
			continue
		}
		d := filepath.Join(wfDir, e.Name())
		if st, err := os.Stat(filepath.Join(d, "workflow.json")); err != nil || st.IsDir() {
			continue
		}
		res, loadIssues := LoadDir(d, ScopePack)
		if len(loadIssues) > 0 {
			issues = append(issues, loadIssues...)
			continue
		}
		res.PackID, res.PackVersion, res.PackRoot = m.ID, m.Version, wfDir
		if WorkflowNamespace(res.Workflow.ID) != m.ID {
			issues = append(issues, Issue{Code: "pack_workflow_namespace", Field: "id", Message: fmt.Sprintf("%s: 模板 ID 必须使用 Pack 命名空间 %s.", e.Name(), m.ID)})
		}
		if seen[res.Workflow.ID] {
			issues = append(issues, Issue{Code: "duplicate_id", Field: "id", Message: "重复模板 ID: " + res.Workflow.ID})
		}
		seen[res.Workflow.ID] = true
		issues = append(issues, validatePackProvenance(res)...)
		if res.Workflow.Provenance == nil || res.Workflow.Provenance.Origin != "workflow-pack" {
			// validatePackProvenance already reports; keep explicit for clarity.
		}
		count++
	}
	if count == 0 {
		issues = append(issues, Issue{Code: "workflow_pack_invalid", Field: "workflows", Message: "Workflow Pack 至少需要一个规范 workflow 对象"})
	}
	return m, issues
}

// PackDependencySummary exposes manifest requirements to CLI installer without exporting manifest internals.
func PackDependencySummary(m workflowPackManifest) []WorkflowPackDependency { return m.Requires.Tools }
