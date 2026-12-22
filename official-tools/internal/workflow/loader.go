package workflow

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"ledgerloom-official-tools/internal/registry"
)

// Store 绑定工作区、已启用扩展只读模板和工具目录查询器。
type Store struct {
	Workspace string
	Catalog   CatalogChecker
	// Packs are installed read-only Workflow Pack collections.
	// Templates must be forked into workspaces before execution.
	Packs      []PackSource
	PackIssues []Issue
}

// NewStore 创建工作流存储。核心不持有内置工作流；上游只来自已安装的 Workflow Pack 只读模板。
func NewStore(workspace string, catalog CatalogChecker) *Store {
	return &Store{Workspace: filepath.Clean(workspace), Catalog: catalog}
}

// ProjectDir 解析项目/需求目录。
func (s *Store) ProjectDir(projectID string) (string, error) {
	if strings.TrimSpace(projectID) == "" {
		return "", &NotFoundError{Kind: "项目", ID: projectID}
	}
	entry, err := registry.New(s.Workspace).Get(projectID)
	if err != nil {
		return "", err
	}
	if entry.Dir == "" {
		return "", &NotFoundError{Kind: "项目", ID: projectID}
	}
	return entry.Dir, nil
}

// ProjectContext 读取项目/需求上下文。
func (s *Store) ProjectContext(projectID string) (*ProjectContext, error) {
	entry, err := registry.New(s.Workspace).Get(projectID)
	if err != nil {
		return nil, err
	}
	if entry.Dir == "" {
		return nil, &NotFoundError{Kind: "项目", ID: projectID}
	}
	m, err := entry.Load()
	if err != nil {
		return nil, err
	}
	return &ProjectContext{
		ID: m.ID, Title: m.Title, Batch: m.Batch, Status: string(m.Status), Path: entry.Dir,
	}, nil
}

// scopeDir 返回某作用域的工作流根目录。
func (s *Store) scopeDir(scope Scope) (string, error) {
	switch scope {
	case ScopeWorkspace:
		return filepath.Join(s.Workspace, "workflows"), nil
	default:
		return "", fmt.Errorf("未知作用域: %s", scope)
	}
}

// LoadDir 加载一个工作流目录；返回的问题不包含绑定校验（由 Validate 负责）。
func LoadDir(dir string, scope Scope) (*Resolved, []Issue) {
	metaPath := filepath.Join(dir, "workflow.json")
	data, err := os.ReadFile(metaPath)
	if err != nil {
		return nil, []Issue{{Code: "io", Field: "workflow.json", Message: "无法读取 workflow.json: " + err.Error()}}
	}
	var wf Workflow
	if err := json.Unmarshal(data, &wf); err != nil {
		return nil, []Issue{{Code: "invalid_json", Field: "workflow.json", Message: "不是有效 JSON: " + err.Error()}}
	}
	sum := sha256.Sum256(data)
	res := &Resolved{
		Workflow: &wf, Dir: dir, Scope: scope, MetaPath: metaPath,
		Digest: "sha256:" + hex.EncodeToString(sum[:]), Raw: data,
	}
	if bd, assets, err := ComputeBundleDigest(dir); err == nil {
		res.BundleDigest, res.AssetDigests = bd, assets
	}
	if wf.Execution.Prompt != "" {
		if p, err := safePath(dir, wf.Execution.Prompt); err == nil {
			res.PromptPath = p
		}
	}
	return res, nil
}

// Scan 返回工作流库中所有作用域的对象（包含被覆盖项），按作用域优先级、ID 排序。
// 工作流是 LedgerLoom 工作流库资产，不属于某个项目；项目只在运行时引用/使用工作流。
func (s *Store) Scan() ([]*Resolved, []Issue, error) {
	var out []*Resolved
	issues := append([]Issue(nil), s.PackIssues...)
	type scanRoot struct {
		scope  Scope
		root   string
		source *PackSource
	}
	roots := make([]scanRoot, 0, 1+len(s.Packs))
	root, err := s.scopeDir(ScopeWorkspace)
	if err != nil {
		return nil, nil, err
	}
	roots = append(roots, scanRoot{scope: ScopeWorkspace, root: root})
	for i := range s.Packs {
		src := &s.Packs[i]
		roots = append(roots, scanRoot{scope: ScopePack, root: src.Dir, source: src})
	}
	for _, sr := range roots {
		scope, root := sr.scope, sr.root
		if root == "" {
			continue
		}
		entries, err := os.ReadDir(root)
		if err != nil {
			if os.IsNotExist(err) {
				continue
			}
			return nil, nil, err
		}
		for _, e := range entries {
			if !e.IsDir() || strings.HasPrefix(e.Name(), ".") || strings.HasPrefix(e.Name(), "_") {
				continue
			}
			dir := filepath.Join(root, e.Name())
			if _, err := os.Stat(filepath.Join(dir, "workflow.json")); err != nil {
				continue
			}
			res, loadIssues := LoadDir(dir, scope)
			if len(loadIssues) > 0 {
				for i := range loadIssues {
					prefix := e.Name()
					if sr.source != nil {
						prefix = sr.source.PackID + "/" + prefix
					}
					loadIssues[i].Message = prefix + ": " + loadIssues[i].Message
				}
				issues = append(issues, loadIssues...)
				continue
			}
			if sr.source != nil {
				res.PackID = sr.source.PackID
				res.PackVersion = sr.source.PackVersion
				res.PackRoot = sr.source.Dir
				ns := WorkflowNamespace(res.Workflow.ID)
				if ns != sr.source.PackID {
					issues = append(issues, Issue{
						Code: "pack_workflow_namespace", Field: "id",
						Message: fmt.Sprintf("%s: Workflow Pack %s 的工作流 ID 必须使用扩展 ID 命名空间（期望前缀 %s.）: %s", sr.source.PackID+"/"+e.Name(), sr.source.PackID, sr.source.PackID, res.Workflow.ID),
					})
					continue
				}
			}
			out = append(out, res)
		}
	}
	sort.SliceStable(out, func(i, j int) bool {
		ri, rj := scopeRank(out[i].Scope), scopeRank(out[j].Scope)
		if ri != rj {
			return ri > rj
		}
		return out[i].Workflow.ID < out[j].Workflow.ID
	})
	return out, issues, nil
}

// splitWorkflowRef 解析 id@version 引用；工作流 ID 不含 @。
func splitWorkflowRef(ref string) (id, version string, ok bool) {
	if i := strings.LastIndex(ref, "@"); i > 0 && i < len(ref)-1 {
		return ref[:i], ref[i+1:], true
	}
	return ref, "", false
}

// Resolve 按 ID 解析工作流：显式 id@version 优先读不可变发布；否则 active 标签
// 指向的发布；都没有时回退到工作目录（工作区 > Workflow Pack 只读模板）。
func (s *Store) Resolve(id string) (*Resolved, error) {
	if base, ver, ok := splitWorkflowRef(id); ok {
		if res, err := s.loadRelease(base, ver); err == nil {
			return res, nil
		} else if _, isNF := err.(*NotFoundError); !isNF {
			return nil, err
		}
		res, err := s.resolveWorking(base)
		if err != nil {
			return nil, err
		}
		if res.Workflow.Version != ver {
			return nil, &NotFoundError{Kind: "工作流发布", ID: id}
		}
		return res, nil
	}
	labels, err := s.readLabels(id)
	if err != nil {
		return nil, err
	}
	if v := labels["active"]; v != "" {
		return s.loadRelease(id, v)
	}
	return s.resolveWorking(id)
}

func (s *Store) resolveWorking(id string) (*Resolved, error) {
	all, _, err := s.Scan()
	if err != nil {
		return nil, err
	}
	var matches []*Resolved
	for _, r := range all {
		if r.Workflow.ID == id {
			matches = append(matches, r)
		}
	}
	if len(matches) == 0 {
		return nil, &NotFoundError{Kind: "工作流", ID: id}
	}
	// 同一作用域重复 ID 是错误；不同作用域按优先级覆盖。
	byScope := map[Scope][]*Resolved{}
	for _, r := range matches {
		byScope[r.Scope] = append(byScope[r.Scope], r)
	}
	for _, scope := range []Scope{ScopeWorkspace, ScopePack} {
		if len(byScope[scope]) > 1 {
			dirs := make([]string, 0, len(byScope[scope]))
			for _, r := range byScope[scope] {
				dirs = append(dirs, r.Dir)
			}
			return nil, &DuplicateError{ID: id, Dirs: dirs}
		}
	}
	winner := matches[0]
	for _, r := range matches[1:] {
		if scopeRank(r.Scope) > scopeRank(winner.Scope) {
			winner = r
		}
	}
	for _, r := range matches {
		if r != winner && scopeRank(r.Scope) < scopeRank(winner.Scope) {
			winner.Shadowed = append(winner.Shadowed, Shadow{Scope: r.Scope, Dir: r.Dir})
		}
	}
	sort.Slice(winner.Shadowed, func(i, j int) bool {
		return scopeRank(winner.Shadowed[i].Scope) > scopeRank(winner.Shadowed[j].Scope)
	})
	if err := s.fillBundle(winner); err != nil {
		return nil, err
	}
	return winner, nil
}

// ResolveWorking 解析工作目录（忽略 active 发布标签），用于发布新版本。
func (s *Store) ResolveWorking(id string) (*Resolved, error) {
	return s.resolveWorking(id)
}

func catalogEntryFromResolved(r *Resolved) CatalogEntry {
	entry := CatalogEntry{
		ID: r.Workflow.ID, Namespace: WorkflowNamespace(r.Workflow.ID), Name: r.Workflow.Name, Version: r.Workflow.Version,
		Status: r.Workflow.Status, Scope: r.Scope, Owner: r.Workflow.Owner,
		Summary: r.Workflow.Summary, WhenToUse: r.Workflow.WhenToUse,
		NotFor: r.Workflow.NotFor, Tags: r.Workflow.Tags,
		Inputs: r.Workflow.Inputs, Outputs: r.Workflow.Outputs,
		BundleDigest: r.BundleDigest, Labels: r.Labels, Released: r.Release != nil,
		PackID: r.PackID, PackVersion: r.PackVersion,
	}
	for _, sh := range r.Shadowed {
		entry.Shadowed = append(entry.Shadowed, sh)
	}
	return entry
}

// ListCatalog 返回工作区可执行目录，并独立列出 Workflow Pack 只读模板。
// Workflow Pack 模板即使被同 ID 工作区 fork 遮蔽也保持可见，便于查看/更新上游；
// 实际 resolve 时 workspace > pack。
func (s *Store) ListCatalog() ([]CatalogEntry, []Issue, error) {
	all, issues, err := s.Scan()
	if err != nil {
		return nil, nil, err
	}
	byID := map[string][]*Resolved{}
	var packEntries []*Resolved
	for _, r := range all {
		if r.Scope == ScopePack {
			packEntries = append(packEntries, r)
			continue
		}
		byID[r.Workflow.ID] = append(byID[r.Workflow.ID], r)
	}
	releases, err := s.ScanReleases()
	if err != nil {
		return nil, nil, err
	}
	for _, r := range releases {
		if _, ok := byID[r.Workflow.ID]; !ok {
			byID[r.Workflow.ID] = nil
		}
	}
	ids := make([]string, 0, len(byID))
	for id := range byID {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	out := make([]CatalogEntry, 0, len(ids)+len(packEntries))
	for _, id := range ids {
		if labels, err := s.readLabels(id); err == nil {
			if v := labels["active"]; v != "" {
				if rel, err := s.loadRelease(id, v); err == nil {
					out = append(out, catalogEntryFromResolved(rel))
					continue
				}
			}
		}
		group := byID[id]
		if len(group) == 0 {
			continue
		}
		// 同一作用域重复时保留第一个用于目录展示，validate 会报告重复/错误。
		winner := group[0]
		for _, r := range group[1:] {
			if scopeRank(r.Scope) > scopeRank(winner.Scope) {
				winner = r
			}
		}
		entry := catalogEntryFromResolved(winner)
		for _, r := range group {
			if r != winner && scopeRank(r.Scope) < scopeRank(winner.Scope) {
				entry.Shadowed = append(entry.Shadowed, Shadow{Scope: r.Scope, Dir: r.Dir})
			}
		}
		out = append(out, entry)
	}
	sort.SliceStable(packEntries, func(i, j int) bool { return packEntries[i].Workflow.ID < packEntries[j].Workflow.ID })
	for _, r := range packEntries {
		out = append(out, catalogEntryFromResolved(r))
	}
	return out, issues, nil
}

// safePath 保证相对路径不逃出工作流目录；对已存在路径解析软链后再检查。
func safePath(base, rel string) (string, error) {
	if strings.TrimSpace(rel) == "" {
		return "", fmt.Errorf("路径为空")
	}
	if filepath.IsAbs(rel) {
		return "", fmt.Errorf("不允许绝对路径: %s", rel)
	}
	clean := filepath.Clean(rel)
	if clean == "." || clean == ".." || strings.HasPrefix(clean, ".."+string(os.PathSeparator)) {
		return "", fmt.Errorf("路径逃出工作流目录: %s", rel)
	}
	full := filepath.Join(base, clean)
	realBase, err := filepath.EvalSymlinks(base)
	if err != nil {
		return "", err
	}
	if realFull, err := filepath.EvalSymlinks(full); err == nil {
		relToBase, err := filepath.Rel(realBase, realFull)
		if err != nil || relToBase == ".." || strings.HasPrefix(relToBase, ".."+string(os.PathSeparator)) {
			return "", fmt.Errorf("路径逃出工作流目录: %s", rel)
		}
	}
	return full, nil
}

// SafePath 供 CLI/测试复用路径安全检查。
func SafePath(base, rel string) (string, error) { return safePath(base, rel) }
