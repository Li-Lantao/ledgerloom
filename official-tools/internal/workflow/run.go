package workflow

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"github.com/google/uuid"

	"ledgerloom-official-tools/internal/contract"
	"ledgerloom-official-tools/internal/docreg"
)

// StartOptions 是创建工作流运行上下文的选项。
type StartOptions struct {
	ProjectID       string
	Inputs          map[string]any
	Now             func() time.Time
	AllowDraft      bool
	AllowDeprecated bool
	Confirmed       bool
}

// RunResult 是 start/finish 的结果。
type RunResult struct {
	RunID        string             `json:"run_id"`
	RunDir       string             `json:"run_dir"`
	ManifestPath string             `json:"manifest_path"`
	Manifest     *contract.Manifest `json:"manifest"`
	Render       *RenderResult      `json:"render,omitempty"`
	PromptPath   string             `json:"prompt_path,omitempty"`
	ReportPath   string             `json:"report_path,omitempty"`
	Env          map[string]string  `json:"env,omitempty"`
}

// Start 创建项目 var/runs/<run-id>/ 运行上下文；不执行 prompt 或工具。
func Start(store *Store, res *Resolved, opts StartOptions) (*RunResult, error) {
	if strings.TrimSpace(opts.ProjectID) == "" {
		return nil, &ValidationError{Issues: []Issue{{Code: "missing_project", Field: "project", Message: "start 需要 --project"}}}
	}
	if res == nil || res.Workflow == nil {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid", Field: "workflow", Message: "工作流对象为空"}}}
	}
	switch res.Workflow.Status {
	case StatusDraft:
		if !opts.AllowDraft {
			return nil, &ValidationError{Issues: []Issue{{Code: "draft_not_allowed", Field: "status", Message: "draft 工作流默认不可启动；确需运行请加 --allow-draft"}}}
		}
	case StatusDeprecated:
		if !opts.AllowDeprecated {
			return nil, &ValidationError{Issues: []Issue{{Code: "deprecated_not_allowed", Field: "status", Message: "deprecated 工作流默认不可启动；确需运行请加 --allow-deprecated"}}}
		}
	}
	if res.Workflow.RequiresConfirmation && !opts.Confirmed {
		return nil, &ValidationError{Issues: []Issue{{Code: "confirmation_required", Field: "requires_confirmation", Message: "工作流声明 requires_confirmation，启动需显式 --yes"}}}
	}
	if res.Workflow.Limits != nil && res.Workflow.Limits.MaxRuns > 0 {
		runs, err := ListRuns(store, opts.ProjectID)
		if err != nil {
			return nil, err
		}
		count := 0
		for _, m := range runs {
			if m.Workflow != nil && m.Workflow.ID == res.Workflow.ID {
				count++
			}
		}
		if count >= res.Workflow.Limits.MaxRuns {
			return nil, &ValidationError{Issues: []Issue{{Code: "max_runs_exceeded", Field: "limits.max_runs", Message: fmt.Sprintf("工作流 %s 在该项目已运行 %d 次，达到上限 %d", res.Workflow.ID, count, res.Workflow.Limits.MaxRuns)}}}
		}
	}
	rendered, err := Render(store, res, RenderOptions{ProjectID: opts.ProjectID, Inputs: opts.Inputs})
	if err != nil {
		return nil, err
	}
	// 正向流程自动门禁 + 发布基线：Agent 无需先手跑 check/release。
	if res.Scope != ScopeProject && res.Release == nil {
		rel, err := store.ReleaseWorkflow(res, []string{"active"}, opts.Now)
		if err != nil {
			return nil, err
		}
		res.Release = rel
		res.Labels = append([]string(nil), rel.Labels...)
	}
	projectDir, err := store.ProjectDir(opts.ProjectID)
	if err != nil {
		return nil, err
	}
	now := time.Now
	if opts.Now != nil {
		now = opts.Now
	}
	started := now()
	parent := filepath.Join(projectDir, "var", "runs")
	if err := os.MkdirAll(parent, 0o700); err != nil {
		return nil, err
	}
	var runID, runDir string
	for attempt := 0; attempt < 8; attempt++ {
		runID = fmt.Sprintf("%s-workflow-%s-%s", started.Format("20060102-150405"), sanitize(res.Workflow.ID), shortUUID())
		runDir = filepath.Join(parent, runID)
		err = os.Mkdir(runDir, 0o700)
		if err == nil {
			break
		}
		if !os.IsExist(err) {
			return nil, err
		}
		runDir = ""
	}
	if runDir == "" {
		return nil, fmt.Errorf("无法生成唯一 run-id")
	}
	// 保存完整执行包快照（workflow.json、prompt、helpers、references、evals 等）。
	if err := snapshotAssets(res.Dir, runDir); err != nil {
		return nil, err
	}
	if raw, err := os.ReadFile(res.MetaPath); err != nil {
		return nil, err
	} else if err := writeFileAtomic(filepath.Join(runDir, "workflow.json"), raw, 0o600); err != nil {
		return nil, err
	}
	promptPath := filepath.Join(runDir, "prompt.md")
	if err := writeFileAtomic(promptPath, []byte(rendered.Prompt), 0o600); err != nil {
		return nil, err
	}
	manifestInputs := redactSensitiveInputs(res.Workflow, rendered.Inputs)
	inputBytes, _ := json.MarshalIndent(manifestInputs, "", "  ")
	inputBytes = append(inputBytes, '\n')
	if err := writeFileAtomic(filepath.Join(runDir, "inputs.json"), inputBytes, 0o600); err != nil {
		return nil, err
	}
	reportPath := filepath.Join(runDir, "report.json")
	if err := writeRunReportSkeleton(runDir, runID, opts.ProjectID, res, manifestInputs, started); err != nil {
		return nil, err
	}
	// 工作区文档快照到 runDir/docs/<rel>，并记录摘要。
	assetDigests := map[string]string{}
	for k, v := range res.AssetDigests {
		assetDigests[k] = v
	}
	if len(res.Workflow.Execution.Docs) > 0 {
		for _, rel := range res.Workflow.Execution.Docs {
			src, err := safePath(store.Workspace, rel)
			if err != nil {
				return nil, err
			}
			sum, err := hashFile(src)
			if err != nil {
				return nil, err
			}
			assetDigests["docs/"+filepath.ToSlash(rel)] = sum
			dst := filepath.Join(runDir, "docs", rel)
			if err := os.MkdirAll(filepath.Dir(dst), 0o700); err != nil {
				return nil, err
			}
			if err := copyFile(src, dst, 0o600); err != nil {
				return nil, err
			}
		}
	}
	if len(res.Workflow.Execution.KnowledgeRefs) > 0 {
		for _, ref := range res.Workflow.Execution.KnowledgeRefs {
			src, err := safePath(store.Workspace, ref)
			if err != nil {
				return nil, err
			}
			sum, err := hashFile(src)
			if err != nil {
				return nil, err
			}
			assetDigests["knowledge/"+ref] = sum
			dst := filepath.Join(runDir, "knowledge", filepath.FromSlash(ref))
			if err := os.MkdirAll(filepath.Dir(dst), 0o700); err != nil {
				return nil, err
			}
			if err := copyFile(src, dst, 0o600); err != nil {
				return nil, err
			}
		}
	}
	if len(res.Workflow.Execution.DocRefs) > 0 {
		ds := docreg.Load(store.Workspace)
		for _, id := range res.Workflow.Execution.DocRefs {
			doc, err := ds.Resolve(id)
			if err != nil {
				return nil, err
			}
			src := doc.AbsPath(store.Workspace)
			sum, err := hashFile(src)
			if err != nil {
				return nil, err
			}
			assetDigests["docs/"+doc.ID] = sum
			dst := filepath.Join(runDir, "docs", filepath.FromSlash(doc.ID)+".md")
			if err := os.MkdirAll(filepath.Dir(dst), 0o700); err != nil {
				return nil, err
			}
			if err := copyFile(src, dst, 0o600); err != nil {
				return nil, err
			}
		}
	}
	bundleDigest := res.BundleDigest
	if bundleDigest == "" {
		bundleDigest, _, _ = ComputeBundleDigest(res.Dir)
	}
	promptSum := sha256.Sum256([]byte(rendered.Prompt))
	traceID, spanID := newTraceContext()
	wfRun := &contract.WorkflowRun{
		ID: res.Workflow.ID, Namespace: WorkflowNamespace(res.Workflow.ID), Version: res.Workflow.Version, Scope: string(res.Scope),
		Digest: res.Digest, BundleDigest: bundleDigest, AssetDigests: assetDigests,
		Labels:       append([]string(nil), res.Labels...),
		PromptSHA256: hex.EncodeToString(promptSum[:]),
		Bindings:     map[string]contract.WorkflowRunBinding{}, Inputs: manifestInputs,
		CallsRef: "calls.jsonl", TraceID: traceID, SpanID: spanID,
	}
	for role, rb := range rendered.Bindings {
		wfRun.Bindings[role] = contract.WorkflowRunBinding{
			Kind: rb.Kind, Ref: rb.Ref, Operation: rb.Operation, Version: rb.Version,
			Resolved: rb.Resolved, Risk: rb.Risk,
		}
	}
	manifest := &contract.Manifest{
		SchemaVersion: contract.SchemaVersion,
		RunID:         runID,
		ReqID:         opts.ProjectID,
		Task:          res.Workflow.ID,
		Status:        contract.RunRunning,
		StartedAt:     started.Format(time.RFC3339),
		ExitCode:      0,
		Command:       "workflow",
		Cwd:           relToWorkspace(store.Workspace, projectDir),
		Workflow:      wfRun,
	}
	manifest.Host, _ = os.Hostname()
	manifestPath := filepath.Join(runDir, "manifest.json")
	if err := writeJSONAtomic(manifestPath, manifest); err != nil {
		return nil, err
	}
	env := map[string]string{
		"LG_RUN_ID":          runID,
		"LG_RUN_DIR":         runDir,
		"LG_WORKFLOW_RUN_ID": runID,
		"LG_TRACE_ID":        traceID,
		"LG_SPAN_ID":         spanID,
		"TRACEPARENT":        fmt.Sprintf("00-%s-%s-01", traceID, spanID),
	}
	return &RunResult{
		RunID: runID, RunDir: runDir, ManifestPath: manifestPath,
		Manifest: manifest, Render: rendered, PromptPath: promptPath, ReportPath: reportPath, Env: env,
	}, nil
}

// FinishOptions 是结束工作流运行的选项。
type FinishOptions struct {
	ProjectID  string
	RunID      string
	Status     string // completed | partial | failed | abandoned
	Artifacts  []string
	Notes      []string
	Takeover   []string
	Deviations []contract.WorkflowDeviation
	Summary    string
	Now        func() time.Time
}

// Finish 更新运行 manifest，记录终态、产物、接管/偏离与备注。
func Finish(store *Store, opts FinishOptions) (*contract.Manifest, error) {
	if strings.TrimSpace(opts.ProjectID) == "" {
		return nil, &ValidationError{Issues: []Issue{{Code: "missing_project", Field: "project", Message: "finish 需要 --project"}}}
	}
	if strings.TrimSpace(opts.RunID) == "" {
		return nil, &ValidationError{Issues: []Issue{{Code: "missing_run", Field: "run_id", Message: "finish 需要 run-id"}}}
	}
	if !validRunID(opts.RunID) {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid_run_id", Field: "run_id", Message: "run-id 只允许单段字母/数字/._-"}}}
	}
	var status contract.RunStatus
	switch strings.ToLower(strings.TrimSpace(opts.Status)) {
	case "completed":
		status = contract.RunSuccess
	case "partial":
		status = contract.RunPartial
	case "failed":
		status = contract.RunFailed
	case "abandoned":
		status = contract.RunAbandoned
	default:
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid_status", Field: "status", Message: "必须为 completed/partial/failed/abandoned"}}}
	}
	projectDir, err := store.ProjectDir(opts.ProjectID)
	if err != nil {
		return nil, err
	}
	runDir := filepath.Join(projectDir, "var", "runs", opts.RunID)
	manifestPath := filepath.Join(runDir, "manifest.json")
	data, err := os.ReadFile(manifestPath)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, &NotFoundError{Kind: "工作流运行", ID: opts.RunID}
		}
		return nil, err
	}
	var m contract.Manifest
	if err := json.Unmarshal(data, &m); err != nil {
		return nil, fmt.Errorf("解析 manifest: %w", err)
	}
	if m.Workflow == nil {
		return nil, &ValidationError{Issues: []Issue{{Code: "not_workflow_run", Field: "run_id", Message: "该运行不是工作流运行"}}}
	}
	if m.ReqID != opts.ProjectID {
		return nil, &ValidationError{Issues: []Issue{{Code: "project_mismatch", Field: "project", Message: "manifest 的 req_id 与 --project 不一致"}}}
	}
	if isTerminal(m.Status) {
		if m.Status == status {
			return &m, nil
		}
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid_transition", Field: "status", Message: fmt.Sprintf("运行已处于终态 %s，不能改为 %s", m.Status, status)}}}
	}
	if m.Status != contract.RunRunning {
		return nil, &ValidationError{Issues: []Issue{{Code: "invalid_transition", Field: "status", Message: "当前状态不允许 finish: " + string(m.Status)}}}
	}
	var snapshot Workflow
	rawSnapshot, err := os.ReadFile(filepath.Join(runDir, "workflow.json"))
	if err != nil {
		return nil, &ValidationError{Issues: []Issue{{Code: "missing_workflow_snapshot", Field: "workflow.json", Message: "运行目录缺少 workflow.json 快照"}}}
	}
	if err := json.Unmarshal(rawSnapshot, &snapshot); err != nil {
		return nil, fmt.Errorf("解析 workflow.json 快照: %w", err)
	}
	if snapshot.Permissions != nil && snapshot.Permissions.AllowTakeover != nil && !*snapshot.Permissions.AllowTakeover &&
		(len(opts.Takeover) > 0 || len(opts.Deviations) > 0) {
		return nil, &ValidationError{Issues: []Issue{{Code: "takeover_not_allowed", Field: "permissions.allow_takeover", Message: "工作流权限禁止接管/偏离记录"}}}
	}
	now := time.Now
	if opts.Now != nil {
		now = opts.Now
	}
	ended := now()
	m.Status = status
	m.EndedAt = ended.Format(time.RFC3339)
	if started, err := time.Parse(time.RFC3339, m.StartedAt); err == nil {
		m.DurationS = ended.Sub(started).Seconds()
	}
	if status == contract.RunSuccess || status == contract.RunPartial {
		m.ExitCode = 0
	} else {
		m.ExitCode = 1
	}
	if strings.TrimSpace(opts.Summary) != "" {
		m.Summary = opts.Summary
	}
	m.Workflow.Notes = append(m.Workflow.Notes, opts.Notes...)
	m.Workflow.Takeover = append(m.Workflow.Takeover, opts.Takeover...)
	for _, text := range opts.Takeover {
		if strings.TrimSpace(text) != "" {
			m.Workflow.Deviations = append(m.Workflow.Deviations, contract.WorkflowDeviation{Reason: text, Timestamp: ended.Format(time.RFC3339)})
		}
	}
	for _, d := range opts.Deviations {
		if strings.TrimSpace(d.Reason) == "" {
			return nil, &ValidationError{Issues: []Issue{{Code: "invalid_deviation", Field: "deviation", Message: "偏离记录必须包含 reason"}}}
		}
		if d.Timestamp == "" {
			d.Timestamp = ended.Format(time.RFC3339)
		}
		m.Workflow.Deviations = append(m.Workflow.Deviations, d)
	}
	artifactNames := map[string]bool{}
	for _, raw := range opts.Artifacts {
		raw = strings.TrimSpace(raw)
		if raw == "" {
			continue
		}
		path := raw
		if !filepath.IsAbs(path) {
			path = filepath.Join(projectDir, path)
		}
		path = filepath.Clean(path)
		rel, err := filepath.Rel(filepath.Clean(projectDir), path)
		if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(os.PathSeparator)) {
			return nil, &ValidationError{Issues: []Issue{{Code: "artifact_outside_project", Field: "artifact", Message: "产物必须位于项目目录内: " + raw}}}
		}
		st, err := os.Stat(path)
		if err != nil || st.IsDir() {
			return nil, &ValidationError{Issues: []Issue{{Code: "missing_artifact", Field: "artifact", Message: "产物不存在或不是文件: " + raw}}}
		}
		sum, err := hashFile(path)
		if err != nil {
			return nil, err
		}
		art := contract.Artifact{Path: raw, Bytes: st.Size(), SHA256: sum}
		artifactNames[raw] = true
		artifactNames[filepath.Base(raw)] = true
		found := false
		for i := range m.Artifacts {
			if m.Artifacts[i].Path == art.Path {
				m.Artifacts[i] = art
				found = true
				break
			}
		}
		if !found {
			m.Artifacts = append(m.Artifacts, art)
		}
	}
	for _, a := range m.Artifacts {
		artifactNames[a.Path] = true
		artifactNames[filepath.Base(a.Path)] = true
	}
	// 框架自动收口：把 runDir 下声明的证据骨架/报告登记为产物；Agent 只需填语义字段。
	if snapshot.Evidence != nil {
		for _, want := range snapshot.Evidence.Artifacts {
			base := filepath.Base(want)
			if artifactNames[want] || artifactNames[base] {
				continue
			}
			src := filepath.Join(runDir, base)
			if st, err := os.Stat(src); err == nil && !st.IsDir() {
				sum, err := hashFile(src)
				if err != nil {
					return nil, err
				}
				rel, _ := filepath.Rel(filepath.Clean(projectDir), src)
				rel = filepath.ToSlash(rel)
				m.Artifacts = append(m.Artifacts, contract.Artifact{Path: rel, Bytes: st.Size(), SHA256: sum})
				artifactNames[rel] = true
				artifactNames[base] = true
			}
		}
	}
	if st, err := os.Stat(filepath.Join(runDir, "report.json")); err == nil && !st.IsDir() {
		rel, _ := filepath.Rel(filepath.Clean(projectDir), filepath.Join(runDir, "report.json"))
		rel = filepath.ToSlash(rel)
		if !artifactNames[rel] && !artifactNames["report.json"] {
			sum, err := hashFile(filepath.Join(runDir, "report.json"))
			if err != nil {
				return nil, err
			}
			m.Artifacts = append(m.Artifacts, contract.Artifact{Path: rel, Bytes: st.Size(), SHA256: sum})
			artifactNames[rel] = true
			artifactNames["report.json"] = true
		}
	}
	if err := updateRunReport(runDir, &m, opts); err != nil {
		return nil, err
	}
	if status == contract.RunSuccess && snapshot.Evidence != nil {
		for _, want := range snapshot.Evidence.Artifacts {
			if !artifactNames[want] && !artifactNames[filepath.Base(want)] {
				return nil, &ValidationError{Issues: []Issue{{Code: "missing_evidence", Field: "evidence.artifacts", Message: "缺少工作流声明的产物: " + want}}}
			}
		}
	}
	if err := updateGraduationState(store, runDir, &m); err != nil {
		return nil, err
	}
	if err := updateGraduationFinalizeFromMigration(store, runDir, &m); err != nil {
		return nil, err
	}
	if err := writeJSONAtomic(manifestPath, &m); err != nil {
		return nil, err
	}
	return &m, nil
}

const (
	governanceGraduationTemplate = "ledgerloom-governance.capability-graduation"
	governanceMigrationTemplate  = "ledgerloom-governance.workflow-migration"
)

// isGovernanceDerivedWorkflow reports whether a managed run uses the official governance template
// ID or a workspace fork derived from it (including --as renamed copies).
func isGovernanceDerivedWorkflow(store *Store, runID, templateID string) bool {
	if runID == templateID {
		return true
	}
	if store == nil || runID == "" {
		return false
	}
	res, err := store.ResolveWorking(runID)
	if err != nil || res == nil || res.Workflow == nil || res.Workflow.Provenance == nil {
		return false
	}
	p := res.Workflow.Provenance
	return p.Origin == "workflow-pack-template" && p.ForkedFrom == templateID
}

// updateGraduationState 在毕业工作流成功收口后自动推进 skill source 的 graduation.status：
// engineering -> in_progress；finalize -> graduated（并补 spec_id）。
func updateGraduationState(store *Store, runDir string, m *contract.Manifest) error {
	if store == nil || m == nil || m.Workflow == nil || !isGovernanceDerivedWorkflow(store, m.Workflow.ID, governanceGraduationTemplate) || m.Status != contract.RunSuccess {
		return nil
	}
	inputs := m.Workflow.Inputs
	skillID := strings.TrimSpace(fmt.Sprint(inputs["skill_id"]))
	parts := strings.Split(skillID, "/")
	if len(parts) < 3 || parts[0] != "skill-only" {
		return nil
	}
	sourceID, skill := parts[1], parts[2]
	path := filepath.Join(store.Workspace, "config", "skill-sources", sourceID, "source.json")
	raw, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return nil
		}
		return err
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		return fmt.Errorf("解析 source.json: %w", err)
	}
	phase := "engineering"
	if v, ok := inputs["phase"].(string); ok && strings.TrimSpace(v) != "" {
		phase = strings.TrimSpace(v)
	}
	specID := ""
	if rawReport, err := os.ReadFile(filepath.Join(runDir, "graduation-report.json")); err == nil {
		var report map[string]any
		if json.Unmarshal(rawReport, &report) == nil {
			if target, ok := report["target"].(map[string]any); ok {
				if ids, ok := target["spec_ids"].([]any); ok && len(ids) > 0 {
					specID = fmt.Sprint(ids[0])
				}
				if s, ok := target["spec_id"].(string); ok && s != "" {
					specID = s
				}
			}
		}
	}
	if specID == "" {
		group := strings.TrimSpace(fmt.Sprint(inputs["target_group"]))
		family := strings.TrimSpace(fmt.Sprint(inputs["target_family"]))
		if group != "" && family != "" && group != "<nil>" && family != "<nil>" {
			specID = "spec/" + group + "/" + family
		}
	}
	grad, _ := doc["graduation"].([]any)
	changed := false
	for _, item := range grad {
		entry, ok := item.(map[string]any)
		if !ok {
			continue
		}
		if s, ok := entry["skill"].(string); ok && s != "" && s != skill {
			continue
		}
		if phase == "finalize" {
			entry["status"] = "graduated"
			if specID != "" {
				entry["spec_id"] = specID
			}
		} else {
			entry["status"] = "in_progress"
		}
		for _, k := range []string{"owner", "target_group", "target_family", "risk"} {
			if v, ok := inputs[k]; ok && fmt.Sprint(v) != "" {
				entry[k] = v
			}
		}
		entry["decided_at"] = time.Now().Format("2006-01-02")
		changed = true
	}
	if !changed {
		return nil
	}
	doc["graduation"] = grad
	return writeJSONAtomic(path, &doc)
}

// updateGraduationFinalizeFromMigration 在迁移工作流成功收口后，带护栏地自动 finalize：
// 仅当目标 spec 匹配 in_progress 毕业记录、migration-report 存在、且工作区无旧 skill-only 绑定时才置 graduated。
func updateGraduationFinalizeFromMigration(store *Store, runDir string, m *contract.Manifest) error {
	if store == nil || m == nil || m.Workflow == nil || !isGovernanceDerivedWorkflow(store, m.Workflow.ID, governanceMigrationTemplate) || m.Status != contract.RunSuccess {
		return nil
	}
	inputs := m.Workflow.Inputs
	target := strings.TrimSpace(fmt.Sprint(inputs["target_spec_id"]))
	if target == "" || target == "<nil>" {
		return nil
	}
	var blocked []string
	if _, err := os.Stat(filepath.Join(runDir, "migration-report.json")); err != nil {
		blocked = append(blocked, "缺少 migration-report.json")
	}
	oldRefs := findSkillOnlyBindings(store.Workspace)
	if len(oldRefs) > 0 {
		blocked = append(blocked, "仍存在旧 skill-only 绑定: "+strings.Join(oldRefs, ", "))
	}
	sourcesDir := filepath.Join(store.Workspace, "config", "skill-sources")
	dirs, _ := os.ReadDir(sourcesDir)
	matched := false
	changed := false
	for _, de := range dirs {
		if !de.IsDir() {
			continue
		}
		path := filepath.Join(sourcesDir, de.Name(), "source.json")
		raw, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		var doc map[string]any
		if json.Unmarshal(raw, &doc) != nil {
			continue
		}
		grad, _ := doc["graduation"].([]any)
		docChanged := false
		for _, item := range grad {
			entry, ok := item.(map[string]any)
			if !ok {
				continue
			}
			if fmt.Sprint(entry["status"]) != "in_progress" || !graduationSpecMatches(entry, target) {
				continue
			}
			matched = true
			if len(blocked) > 0 {
				continue
			}
			entry["status"] = "graduated"
			entry["spec_id"] = target
			entry["decided_at"] = time.Now().Format("2006-01-02")
			docChanged = true
			changed = true
		}
		if docChanged {
			doc["graduation"] = grad
			if err := writeJSONAtomic(path, &doc); err != nil {
				return err
			}
		}
	}
	fields := map[string]any{}
	if len(blocked) > 0 {
		fields["auto_finalized"] = false
		fields["finalize_blocked"] = blocked
	} else if !matched {
		fields["auto_finalized"] = false
		fields["finalize_blocked"] = []string{"未找到匹配的 in_progress 毕业记录"}
	} else if changed {
		fields["auto_finalized"] = true
		fields["finalized_spec_id"] = target
		fields["finalize_blocked"] = []string{}
	}
	if len(fields) == 0 {
		return nil
	}
	for _, name := range []string{"report.json", "migration-report.json"} {
		path := filepath.Join(runDir, name)
		raw, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		doc := map[string]any{}
		if json.Unmarshal(raw, &doc) != nil {
			continue
		}
		for k, v := range fields {
			doc[k] = v
		}
		if err := writeJSONAtomic(path, &doc); err != nil {
			return err
		}
	}
	return nil
}

func graduationSpecMatches(entry map[string]any, target string) bool {
	if fmt.Sprint(entry["spec_id"]) == target {
		return true
	}
	if ids, ok := entry["spec_ids"].([]any); ok {
		for _, id := range ids {
			if fmt.Sprint(id) == target {
				return true
			}
		}
	}
	return false
}

func findSkillOnlyBindings(workspace string) []string {
	var out []string
	dirs, _ := os.ReadDir(filepath.Join(workspace, "workflows"))
	for _, de := range dirs {
		if !de.IsDir() || strings.HasPrefix(de.Name(), ".") {
			continue
		}
		raw, err := os.ReadFile(filepath.Join(workspace, "workflows", de.Name(), "workflow.json"))
		if err != nil {
			continue
		}
		var wf Workflow
		if json.Unmarshal(raw, &wf) != nil {
			continue
		}
		for role, b := range wf.Bindings {
			if b.Kind == "skill" || strings.HasPrefix(b.Ref, "skill-only/") {
				out = append(out, wf.ID+":"+role+"="+b.Ref)
			}
		}
	}
	return out
}

func isTerminal(s contract.RunStatus) bool {
	switch s {
	case contract.RunSuccess, contract.RunPartial, contract.RunFailed, contract.RunAbandoned:
		return true
	}
	return false
}

func validRunID(id string) bool {
	if id == "" || id == "." || id == ".." {
		return false
	}
	for _, r := range id {
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || r == '.' || r == '_' || r == '-' {
			continue
		}
		return false
	}
	return true
}

func redactSensitiveInputs(wf *Workflow, inputs map[string]any) map[string]any {
	out := map[string]any{}
	for k, v := range inputs {
		if spec, ok := wf.Inputs[k]; ok && spec.Sensitive {
			out[k] = "***"
			continue
		}
		out[k] = v
	}
	return out
}

// ListRuns 返回项目下的工作流运行 manifest（按开始时间倒序）。
func ListRuns(store *Store, projectID string) ([]*contract.Manifest, error) {
	projectDir, err := store.ProjectDir(projectID)
	if err != nil {
		return nil, err
	}
	runsDir := filepath.Join(projectDir, "var", "runs")
	entries, err := os.ReadDir(runsDir)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}
	var out []*contract.Manifest
	for _, e := range entries {
		if !e.IsDir() {
			continue
		}
		data, err := os.ReadFile(filepath.Join(runsDir, e.Name(), "manifest.json"))
		if err != nil {
			continue
		}
		var m contract.Manifest
		if err := json.Unmarshal(data, &m); err != nil {
			continue
		}
		if m.Workflow == nil || m.Validate() != nil {
			continue
		}
		out = append(out, &m)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].StartedAt > out[j].StartedAt })
	return out, nil
}

func writeJSONAtomic(path string, v any) error {
	b, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	b = append(b, '\n')
	return writeFileAtomic(path, b, 0o600)
}

func writeFileAtomic(path string, data []byte, perm os.FileMode) error {
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(dir, ".tmp-*")
	if err != nil {
		return err
	}
	name := tmp.Name()
	defer func() { _ = os.Remove(name) }()
	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Chmod(name, perm); err != nil {
		return err
	}
	return os.Rename(name, path)
}

func copyFile(src, dst string, perm os.FileMode) error {
	b, err := os.ReadFile(src)
	if err != nil {
		return err
	}
	return writeFileAtomic(dst, b, perm)
}

func relToWorkspace(workspace, dir string) string {
	if rel, err := filepath.Rel(workspace, dir); err == nil && !strings.HasPrefix(rel, "..") {
		return filepath.ToSlash(rel)
	}
	return dir
}

func sanitize(s string) string {
	var b strings.Builder
	for _, r := range s {
		switch {
		case r >= 'a' && r <= 'z', r >= 'A' && r <= 'Z', r >= '0' && r <= '9', r == '-', r == '_':
			b.WriteRune(r)
		default:
			b.WriteByte('-')
		}
	}
	out := strings.Trim(b.String(), "-")
	if out == "" {
		return "workflow"
	}
	if len(out) > 40 {
		out = out[:40]
	}
	return out
}

func shortUUID() string {
	if u, err := uuid.NewV7(); err == nil {
		return strings.ReplaceAll(u.String(), "-", "")[:12]
	}
	return randomHex(6)
}

func randomHex(n int) string {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		return fmt.Sprintf("%x", time.Now().UnixNano())
	}
	return hex.EncodeToString(b)
}

func newTraceContext() (string, string) {
	return randomHex(16), randomHex(8)
}

func writeRunReportSkeleton(runDir, runID, projectID string, res *Resolved, inputs map[string]any, started time.Time) error {
	if res == nil || res.Workflow == nil {
		return nil
	}
	report := map[string]any{
		"run_id": runID, "workflow": res.Workflow.ID, "workflow_version": res.Workflow.Version,
		"project": projectID, "status": "running", "started_at": started.Format(time.RFC3339),
		"ended_at": "", "summary": "", "inputs": inputs,
		"findings": []any{}, "blockers": []any{}, "next_steps": []any{}, "artifacts": []any{},
	}
	data, err := json.MarshalIndent(report, "", "  ")
	if err != nil {
		return err
	}
	data = append(data, '\n')
	if err := writeFileAtomic(filepath.Join(runDir, "report.json"), data, 0o600); err != nil {
		return err
	}
	if res.Workflow.Evidence != nil {
		for _, a := range res.Workflow.Evidence.Artifacts {
			base := filepath.Base(a)
			if base == "report.json" || base == "." || base == "" {
				continue
			}
			if err := writeFileAtomic(filepath.Join(runDir, base), data, 0o600); err != nil {
				return err
			}
		}
	}
	return nil
}

func updateRunReport(runDir string, m *contract.Manifest, opts FinishOptions) error {
	path := filepath.Join(runDir, "report.json")
	report := map[string]any{}
	if raw, err := os.ReadFile(path); err == nil {
		if err := json.Unmarshal(raw, &report); err != nil {
			return fmt.Errorf("解析运行 report.json: %w", err)
		}
	}
	if report == nil {
		report = map[string]any{}
	}
	if m != nil {
		report["run_id"] = m.RunID
		report["project"] = m.ReqID
		report["status"] = string(m.Status)
		report["started_at"] = m.StartedAt
		report["ended_at"] = m.EndedAt
		report["summary"] = m.Summary
		if m.Workflow != nil {
			report["workflow"] = m.Workflow.ID
			report["workflow_version"] = m.Workflow.Version
			report["inputs"] = m.Workflow.Inputs
		}
		arts := make([]string, 0, len(m.Artifacts))
		for _, a := range m.Artifacts {
			arts = append(arts, a.Path)
		}
		report["artifacts"] = arts
	}
	if strings.TrimSpace(opts.Summary) != "" || len(opts.Notes) > 0 {
		report["notes"] = opts.Notes
	}
	data, err := json.MarshalIndent(report, "", "  ")
	if err != nil {
		return err
	}
	data = append(data, '\n')
	return writeFileAtomic(path, data, 0o600)
}
