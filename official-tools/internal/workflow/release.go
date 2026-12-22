package workflow

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// Release 是工作流的一个不可变发布快照；版本内容由 BundleDigest 锁定。
type Release struct {
	ID           string            `json:"id"`
	Version      string            `json:"version"`
	BundleDigest string            `json:"bundle_digest"`
	AssetDigests map[string]string `json:"asset_digests"`
	Labels       []string          `json:"labels,omitempty"`
	CreatedAt    string            `json:"created_at"`
	SourceScope  string            `json:"source_scope,omitempty"`
	Dependencies []Dependency      `json:"dependencies,omitempty"`
}

// ReleaseDiff 是两个发布版本之间的资产差异。
type ReleaseDiff struct {
	ID         string   `json:"id"`
	From       string   `json:"from"`
	To         string   `json:"to"`
	FromDigest string   `json:"from_digest"`
	ToDigest   string   `json:"to_digest"`
	Added      []string `json:"added,omitempty"`
	Removed    []string `json:"removed,omitempty"`
	Changed    []string `json:"changed,omitempty"`
}

func (s *Store) releasesRoot() string {
	return filepath.Join(s.Workspace, "workflows", ".releases")
}

func (s *Store) releaseDir(id, version string) string {
	return filepath.Join(s.releasesRoot(), id, version)
}

func (s *Store) labelsPath(id string) string {
	return filepath.Join(s.releasesRoot(), id, "labels.json")
}

func (s *Store) readLabels(id string) (map[string]string, error) {
	out := map[string]string{}
	b, err := os.ReadFile(s.labelsPath(id))
	if err != nil {
		if os.IsNotExist(err) {
			return out, nil
		}
		return nil, err
	}
	if err := json.Unmarshal(b, &out); err != nil {
		return nil, fmt.Errorf("解析工作流标签: %w", err)
	}
	return out, nil
}

func (s *Store) writeLabels(id string, labels map[string]string) error {
	return writeJSONAtomic(s.labelsPath(id), labels)
}

func (s *Store) loadRelease(id, version string) (*Resolved, error) {
	dir := s.releaseDir(id, version)
	data, err := os.ReadFile(filepath.Join(dir, "release.json"))
	if err != nil {
		if os.IsNotExist(err) {
			return nil, &NotFoundError{Kind: "工作流发布", ID: id + "@" + version}
		}
		return nil, err
	}
	var rel Release
	if err := json.Unmarshal(data, &rel); err != nil {
		return nil, fmt.Errorf("解析 release.json: %w", err)
	}
	res, issues := LoadDir(dir, ScopeWorkspace)
	if len(issues) > 0 {
		return nil, &ValidationError{Issues: issues}
	}
	res.Release = &rel
	res.BundleDigest = rel.BundleDigest
	res.AssetDigests = rel.AssetDigests
	res.Labels = rel.Labels
	return res, nil
}

// ReleaseWorkflow 把当前工作流目录发布为不可变版本，并设置发布标签（默认 active）。
func (s *Store) ReleaseWorkflow(res *Resolved, labels []string, now func() time.Time) (*Release, error) {
	if res == nil || res.Workflow == nil {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid", Field: "workflow", Message: "工作流对象为空"}}}
	}
	if res.Scope == ScopePack {
		return nil, &ValidationError{Issues: []Issue{{Code: "workflow_pack_template_read_only", Field: "scope", Message: "Workflow Pack 只读模板不能直接 release；请先 fork 到工作区"}}}
	}
	check, err := Check(s, res)
	if err != nil {
		return nil, err
	}
	if !check.OK {
		return nil, &ValidationError{Issues: check.Issues()}
	}
	id, version := res.Workflow.ID, res.Workflow.Version
	if !reWorkflowID.MatchString(id) || !reSemver.MatchString(version) {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid_release", Field: "version", Message: "发布需要合法 ID 与 semver 版本"}}}
	}
	if err := s.fillBundle(res); err != nil {
		return nil, err
	}
	digest, assets := res.BundleDigest, res.AssetDigests
	if res.Release != nil && res.Release.BundleDigest != "" && res.Release.BundleDigest != digest {
		return nil, &ValidationError{Issues: []Issue{{Code: "release_immutable", Field: "version", Message: "发布版本内容不可变；修改后请提升 version"}}}
	}
	finalDir := s.releaseDir(id, version)
	if existing, err := s.loadRelease(id, version); err == nil {
		if existing.Release.BundleDigest != digest {
			return nil, &ValidationError{Issues: []Issue{{Code: "release_immutable", Field: "version", Message: "该版本已发布且内容不同；请提升 version"}}}
		}
		// 同内容重复发布：只更新标签。
		return s.applyReleaseLabels(id, existing.Release, labels)
	}
	if now == nil {
		now = time.Now
	}
	rel := &Release{
		ID: id, Version: version, BundleDigest: digest, AssetDigests: assets,
		CreatedAt: now().Format(time.RFC3339), SourceScope: string(res.Scope),
		Dependencies: res.Workflow.Dependencies,
	}
	if err := os.MkdirAll(filepath.Dir(finalDir), 0o755); err != nil {
		return nil, err
	}
	tmp, err := os.MkdirTemp(filepath.Dir(finalDir), ".tmp-release-*")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(tmp)
	if err := copyTree(res.Dir, tmp); err != nil {
		return nil, err
	}
	if err := writeJSONAtomic(filepath.Join(tmp, "release.json"), rel); err != nil {
		return nil, err
	}
	if err := os.Rename(tmp, finalDir); err != nil {
		return nil, err
	}
	return s.applyReleaseLabels(id, rel, labels)
}

func (s *Store) applyReleaseLabels(id string, rel *Release, labels []string) (*Release, error) {
	if len(labels) == 0 {
		labels = []string{"active"}
	}
	cur, err := s.readLabels(id)
	if err != nil {
		return nil, err
	}
	seen := map[string]bool{}
	for _, l := range rel.Labels {
		seen[l] = true
	}
	for _, l := range labels {
		l = strings.TrimSpace(l)
		if l == "" {
			continue
		}
		cur[l] = rel.Version
		if !seen[l] {
			rel.Labels = append(rel.Labels, l)
			seen[l] = true
		}
	}
	sort.Strings(rel.Labels)
	if err := writeJSONAtomic(filepath.Join(s.releaseDir(id, rel.Version), "release.json"), rel); err != nil {
		return nil, err
	}
	if err := s.writeLabels(id, cur); err != nil {
		return nil, err
	}
	return rel, nil
}

// Rollback 把 active 标签切到指定已发布版本（不修改工作目录内容）。
func (s *Store) Rollback(id, version string) (*Release, error) {
	res, err := s.loadRelease(id, version)
	if err != nil {
		return nil, err
	}
	return s.applyReleaseLabels(id, res.Release, []string{"active"})
}

// DiffReleases 比较两个已发布版本的资产摘要。
func (s *Store) DiffReleases(id, from, to string) (*ReleaseDiff, error) {
	a, err := s.loadRelease(id, from)
	if err != nil {
		return nil, err
	}
	b, err := s.loadRelease(id, to)
	if err != nil {
		return nil, err
	}
	d := &ReleaseDiff{ID: id, From: from, To: to, FromDigest: a.Release.BundleDigest, ToDigest: b.Release.BundleDigest}
	for path, ha := range a.AssetDigests {
		if hb, ok := b.AssetDigests[path]; !ok {
			d.Removed = append(d.Removed, path)
		} else if ha != hb {
			d.Changed = append(d.Changed, path)
		}
	}
	for path := range b.AssetDigests {
		if _, ok := a.AssetDigests[path]; !ok {
			d.Added = append(d.Added, path)
		}
	}
	sort.Strings(d.Added)
	sort.Strings(d.Removed)
	sort.Strings(d.Changed)
	return d, nil
}

// ScanReleases 返回全部已发布版本（按 ID、版本排序）。
func (s *Store) ScanReleases() ([]*Resolved, error) {
	root := s.releasesRoot()
	ids, err := os.ReadDir(root)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}
	var out []*Resolved
	for _, idEnt := range ids {
		if !idEnt.IsDir() || strings.HasPrefix(idEnt.Name(), ".") {
			continue
		}
		vers, err := os.ReadDir(filepath.Join(root, idEnt.Name()))
		if err != nil {
			continue
		}
		for _, v := range vers {
			if !v.IsDir() || strings.HasPrefix(v.Name(), ".") {
				continue
			}
			res, err := s.loadRelease(idEnt.Name(), v.Name())
			if err != nil {
				continue
			}
			out = append(out, res)
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].Workflow.ID != out[j].Workflow.ID {
			return out[i].Workflow.ID < out[j].Workflow.ID
		}
		return out[i].Workflow.Version < out[j].Workflow.Version
	})
	return out, nil
}
