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
	"time"
)

// ForkResult 是 lg workflow fork 的结果。
type ForkResult struct {
	SourceID           string `json:"source_id"`
	TargetID           string `json:"target_id"`
	SourceVersion      string `json:"source_version"`
	BaseDigest         string `json:"base_digest"`
	TargetDir          string `json:"target_dir"`
	Created            bool   `json:"created"`
	ActiveLabelCleared bool   `json:"active_label_cleared,omitempty"`
	PackID             string `json:"pack_id,omitempty"`
	PackVersion        string `json:"pack_version,omitempty"`
	SourceDigest       string `json:"source_digest,omitempty"`
}

// UpgradeResult 是 lg workflow upgrade 的结果。
type UpgradeResult struct {
	ID                 string   `json:"id"`
	ForkedFrom         string   `json:"forked_from"`
	ForkVersion        string   `json:"fork_version"`
	BaseVersion        string   `json:"base_version"`
	BaseDigest         string   `json:"base_digest"`
	ForkDigest         string   `json:"fork_digest"`
	UpstreamVersion    string   `json:"upstream_version"`
	UpstreamDigest     string   `json:"upstream_digest"`
	Status             string   `json:"status"` // up_to_date | fast_forward | conflict | not_fork
	DryRun             bool     `json:"dry_run"`
	ChangedFiles       []string `json:"changed_files,omitempty"`
	TargetDir          string   `json:"target_dir,omitempty"`
	ActiveLabelCleared bool     `json:"active_label_cleared,omitempty"`
	UpstreamKind       string   `json:"upstream_kind,omitempty"`
	PackID             string   `json:"pack_id,omitempty"`
}

// resolvePackTemplate 只在已启用 Workflow Pack 的只读工作流资产中查找，不受工作区同 ID fork 影响。
func (s *Store) resolvePackTemplate(id string) (*Resolved, error) {
	if s == nil || len(s.Packs) == 0 {
		return nil, &NotFoundError{Kind: "扩展工作流模板", ID: id}
	}
	all, _, err := s.Scan()
	if err != nil {
		return nil, err
	}
	for _, r := range all {
		if r.Scope == ScopePack && r.Workflow.ID == id {
			return r, nil
		}
	}
	return nil, &NotFoundError{Kind: "扩展工作流模板", ID: id}
}

// ForkWorkflow 把已启用 Workflow Pack 的只读工作流模板复制为工作区 fork，并写入 provenance 基线。
func ForkWorkflow(store *Store, sourceID, targetID string, force bool, now func() time.Time) (*ForkResult, error) {
	if now == nil {
		now = time.Now
	}
	sourceID = strings.TrimSpace(sourceID)
	targetID = strings.TrimSpace(targetID)
	if targetID == "" {
		targetID = sourceID
	}
	if !reWorkflowID.MatchString(sourceID) || !reWorkflowID.MatchString(targetID) {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid_workflow_id", Field: "workflow_id", Message: "fork 需要合法的工作流 ID"}}}
	}
	src, err := store.resolvePackTemplate(sourceID)
	if err != nil {
		return nil, err
	}
	targetDir := filepath.Join(store.Workspace, "workflows", targetID)
	if _, err := os.Stat(targetDir); err == nil {
		if !force {
			return nil, &ValidationError{Issues: []Issue{{Code: "fork_exists", Field: "workflow_id", Message: "工作区已存在 " + targetID + "；使用 --as 派生新 ID 或 --force 覆盖"}}}
		}
		if err := os.RemoveAll(targetDir); err != nil {
			return nil, err
		}
	}
	if err := copyWorkflowDir(src.Dir, targetDir); err != nil {
		return nil, err
	}
	metaPath := filepath.Join(targetDir, "workflow.json")
	raw, err := os.ReadFile(metaPath)
	if err != nil {
		return nil, err
	}
	var wf Workflow
	if err := json.Unmarshal(raw, &wf); err != nil {
		return nil, fmt.Errorf("解析 fork workflow.json: %w", err)
	}
	wf.ID = targetID
	baseWorkflowDigest, _ := normalizedWorkflowHash(src.Workflow)
	baseAssets := map[string]string{}
	for k, v := range src.AssetDigests {
		baseAssets[k] = v
	}
	prov := Provenance{Origin: "workflow-pack-template", ForkedFrom: sourceID, BaseVersion: src.Workflow.Version, BaseDigest: src.BundleDigest, BaseAssets: baseAssets, BaseWorkflowDigest: baseWorkflowDigest, ForkedAt: now().Format("2006-01-02"), PackID: src.PackID, PackVersion: src.PackVersion, SourceDigest: src.BundleDigest}
	if src.Workflow.Provenance != nil {
		prov.SourceType = src.Workflow.Provenance.SourceType
		prov.SourceRef = src.Workflow.Provenance.SourceRef
		prov.SourceVersion = src.Workflow.Provenance.SourceVersion
		prov.Checksum = src.Workflow.Provenance.Checksum
		prov.License = src.Workflow.Provenance.License
		prov.Trust = src.Workflow.Provenance.Trust
		prov.ReviewedBy = src.Workflow.Provenance.ReviewedBy
		prov.ReviewedAt = src.Workflow.Provenance.ReviewedAt
	}
	wf.Provenance = &prov
	if targetID != sourceID {
		if err := rewriteForkEvalIDs(targetDir, sourceID, targetID); err != nil {
			return nil, err
		}
		refreshBaselineEvalDigests(targetDir, &prov)
	}
	out, err := json.MarshalIndent(&wf, "", "  ")
	if err != nil {
		return nil, err
	}
	if err := os.WriteFile(metaPath, append(out, '\n'), 0o644); err != nil {
		return nil, err
	}
	cleared, err := clearActiveLabel(store, targetID)
	if err != nil {
		return nil, err
	}
	return &ForkResult{SourceID: sourceID, TargetID: targetID, SourceVersion: src.Workflow.Version, BaseDigest: src.BundleDigest, TargetDir: targetDir, Created: true, ActiveLabelCleared: cleared, PackID: src.PackID, PackVersion: src.PackVersion, SourceDigest: prov.SourceDigest}, nil
}

// UpgradeFork 按 fork 的 base_digest 与当前已启用 Workflow Pack 模板比较：未修改可快进，已修改则报冲突不覆盖。
func UpgradeFork(store *Store, id string, dryRun bool, now func() time.Time) (*UpgradeResult, error) {
	if now == nil {
		now = time.Now
	}
	res, err := store.ResolveWorking(id)
	if err != nil {
		return nil, err
	}
	if res.Scope != ScopeWorkspace {
		return nil, &ValidationError{Issues: []Issue{{Code: "not_fork", Field: "workflow_id", Message: "不是工作区 fork: " + id}}}
	}
	prov := res.Workflow.Provenance
	if prov == nil || prov.Origin != "workflow-pack-template" || strings.TrimSpace(prov.ForkedFrom) == "" {
		return nil, &ValidationError{Issues: []Issue{{Code: "not_fork", Field: "provenance", Message: "不是从 Workflow Pack 模板派生的工作区 fork（需要 origin=workflow-pack-template 与 forked_from/base_version/base_digest）"}}}
	}
	upstream, err := store.resolvePackTemplate(prov.ForkedFrom)
	if err != nil {
		return nil, err
	}
	result := &UpgradeResult{
		ID: id, ForkedFrom: prov.ForkedFrom, ForkVersion: res.Workflow.Version,
		BaseVersion: prov.BaseVersion, BaseDigest: prov.BaseDigest, ForkDigest: res.BundleDigest,
		UpstreamVersion: upstream.Workflow.Version, UpstreamDigest: upstream.BundleDigest,
		DryRun: dryRun, TargetDir: res.Dir, UpstreamKind: "pack", PackID: upstream.PackID,
	}
	if upstream.BundleDigest == prov.BaseDigest {
		result.Status = "up_to_date"
		return result, nil
	}
	if forkModified(res) {
		result.Status = "conflict"
		result.ChangedFiles = diffAssetKeys(res.AssetDigests, upstream.AssetDigests)
		return result, nil
	}
	result.Status = "fast_forward"
	if dryRun {
		return result, nil
	}
	if err := os.RemoveAll(res.Dir); err != nil {
		return nil, err
	}
	if err := copyWorkflowDir(upstream.Dir, res.Dir); err != nil {
		return nil, err
	}
	if id != prov.ForkedFrom {
		if err := rewriteForkEvalIDs(res.Dir, prov.ForkedFrom, id); err != nil {
			return nil, err
		}
	}
	metaPath := filepath.Join(res.Dir, "workflow.json")
	raw, err := os.ReadFile(metaPath)
	if err != nil {
		return nil, err
	}
	var wf Workflow
	if err := json.Unmarshal(raw, &wf); err != nil {
		return nil, err
	}
	wf.ID = id
	baseWorkflowDigest, _ := normalizedWorkflowHash(upstream.Workflow)
	baseAssets := map[string]string{}
	for k, v := range upstream.AssetDigests {
		baseAssets[k] = v
	}
	wf.Provenance = &Provenance{Origin: "workflow-pack-template", ForkedFrom: prov.ForkedFrom, BaseVersion: upstream.Workflow.Version, BaseDigest: upstream.BundleDigest, BaseAssets: baseAssets, BaseWorkflowDigest: baseWorkflowDigest, ForkedAt: now().Format("2006-01-02"), PackID: upstream.PackID, PackVersion: upstream.PackVersion, SourceDigest: upstream.BundleDigest}
	if id != prov.ForkedFrom {
		refreshBaselineEvalDigests(res.Dir, wf.Provenance)
	}
	if upstream.Workflow.Provenance != nil {
		wf.Provenance.SourceType = upstream.Workflow.Provenance.SourceType
		wf.Provenance.SourceRef = upstream.Workflow.Provenance.SourceRef
		wf.Provenance.SourceVersion = upstream.Workflow.Provenance.SourceVersion
		wf.Provenance.Checksum = upstream.Workflow.Provenance.Checksum
		wf.Provenance.License = upstream.Workflow.Provenance.License
		wf.Provenance.Trust = upstream.Workflow.Provenance.Trust
		wf.Provenance.ReviewedBy = upstream.Workflow.Provenance.ReviewedBy
		wf.Provenance.ReviewedAt = upstream.Workflow.Provenance.ReviewedAt
	}
	out, err := json.MarshalIndent(&wf, "", "  ")
	if err != nil {
		return nil, err
	}
	if err := os.WriteFile(metaPath, append(out, '\n'), 0o644); err != nil {
		return nil, err
	}
	cleared, err := clearActiveLabel(store, id)
	if err != nil {
		return nil, err
	}
	result.ActiveLabelCleared = cleared
	return result, nil
}

// forkModified 比较 fork 当前内容与 fork 时记录的基线（忽略 fork 的 ID 与 provenance 元数据差异）。
func forkModified(fork *Resolved) bool {
	if fork == nil || fork.Workflow == nil || fork.Workflow.Provenance == nil {
		return true
	}
	prov := fork.Workflow.Provenance
	if len(prov.BaseAssets) == 0 || prov.BaseWorkflowDigest == "" {
		return true
	}
	for k, v := range fork.AssetDigests {
		if k == "workflow.json" {
			continue
		}
		if prov.BaseAssets[k] != v {
			return true
		}
	}
	for k := range prov.BaseAssets {
		if k == "workflow.json" {
			continue
		}
		if _, ok := fork.AssetDigests[k]; !ok {
			return true
		}
	}
	h, err := normalizedWorkflowHash(fork.Workflow)
	if err != nil {
		return true
	}
	return h != prov.BaseWorkflowDigest
}

func normalizedWorkflowHash(wf *Workflow) (string, error) {
	s, err := normalizedWorkflowJSON(wf)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:]), nil
}

func normalizedWorkflowJSON(wf *Workflow) (string, error) {
	if wf == nil {
		return "", fmt.Errorf("nil workflow")
	}
	cp := *wf
	cp.ID = ""
	cp.Provenance = nil
	b, err := json.Marshal(cp)
	return string(b), err
}

// clearActiveLabel 移除工作区 active 标签（保留发布历史），使工作区 fork/升级后的工作目录生效。
func clearActiveLabel(store *Store, id string) (bool, error) {
	labels, err := store.readLabels(id)
	if err != nil {
		return false, err
	}
	if labels["active"] == "" {
		return false, nil
	}
	delete(labels, "active")
	if err := store.writeLabels(id, labels); err != nil {
		return false, err
	}
	return true, nil
}

// refreshBaselineEvalDigests 在 --as 重命名 fork 改写 eval ID 后，同步 fork 基线摘要，
// 使未再修改的 fork 可在上游升级时正常 fast-forward。
func refreshBaselineEvalDigests(dir string, prov *Provenance) {
	if prov == nil || prov.BaseAssets == nil {
		return
	}
	evalsDir := filepath.Join(dir, "evals")
	entries, err := os.ReadDir(evalsDir)
	if err != nil {
		return
	}
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".json") {
			continue
		}
		if sum, err := hashFile(filepath.Join(evalsDir, e.Name())); err == nil {
			prov.BaseAssets["evals/"+e.Name()] = sum
		}
	}
}

// rewriteForkEvalIDs 在派生 fork 时把 eval 中断言的原 ID 替换为目标 ID。
func rewriteForkEvalIDs(targetDir, sourceID, targetID string) error {
	evalsDir := filepath.Join(targetDir, "evals")
	entries, err := os.ReadDir(evalsDir)
	if err != nil {
		if os.IsNotExist(err) {
			return nil
		}
		return err
	}
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".json") {
			continue
		}
		p := filepath.Join(evalsDir, e.Name())
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		s := strings.ReplaceAll(string(b), sourceID, targetID)
		if s != string(b) {
			if err := os.WriteFile(p, []byte(s), 0o644); err != nil {
				return err
			}
		}
	}
	return nil
}

func diffAssetKeys(fork, builtin map[string]string) []string {
	seen := map[string]bool{}
	for k := range fork {
		seen[k] = true
	}
	for k := range builtin {
		seen[k] = true
	}
	var out []string
	for k := range seen {
		if fork[k] != builtin[k] {
			out = append(out, k)
		}
	}
	sort.Strings(out)
	return out
}

func copyWorkflowDir(src, dst string) error {
	if err := os.MkdirAll(dst, 0o755); err != nil {
		return err
	}
	entries, err := os.ReadDir(src)
	if err != nil {
		return err
	}
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), ".") {
			continue
		}
		s := filepath.Join(src, e.Name())
		d := filepath.Join(dst, e.Name())
		if e.IsDir() {
			if err := copyWorkflowDir(s, d); err != nil {
				return err
			}
			continue
		}
		b, err := os.ReadFile(s)
		if err != nil {
			return err
		}
		if err := os.WriteFile(d, b, 0o644); err != nil {
			return err
		}
	}
	return nil
}
