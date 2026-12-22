package workflow

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"ledgerloom-official-tools/internal/contract"
)

// RunEnv 返回把 ledgerloom_runtime 调用关联到指定工作流运行所需的环境变量。
func RunEnv(store *Store, projectID, runID string) (map[string]string, error) {
	m, runDir, err := loadRun(store, projectID, runID)
	if err != nil {
		return nil, err
	}
	env := map[string]string{
		"LG_RUN_ID":          m.RunID,
		"LG_RUN_DIR":         runDir,
		"LG_WORKFLOW_RUN_ID": m.RunID,
	}
	if m.Workflow != nil {
		if m.Workflow.TraceID != "" {
			env["LG_TRACE_ID"] = m.Workflow.TraceID
		}
		if m.Workflow.SpanID != "" {
			env["LG_SPAN_ID"] = m.Workflow.SpanID
		}
		if m.Workflow.TraceID != "" && m.Workflow.SpanID != "" {
			env["TRACEPARENT"] = fmt.Sprintf("00-%s-%s-01", m.Workflow.TraceID, m.Workflow.SpanID)
		}
	}
	return env, nil
}

// ReadCalls 读取运行目录下的 calls.jsonl（由 ledgerloom_runtime 调用索引写入）。
func ReadCalls(store *Store, projectID, runID string) ([]json.RawMessage, error) {
	_, runDir, err := loadRun(store, projectID, runID)
	if err != nil {
		return nil, err
	}
	f, err := os.Open(filepath.Join(runDir, "calls.jsonl"))
	if err != nil {
		if os.IsNotExist(err) {
			return []json.RawMessage{}, nil
		}
		return nil, err
	}
	defer f.Close()
	out := []json.RawMessage{}
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" {
			continue
		}
		if !json.Valid([]byte(line)) {
			continue
		}
		out = append(out, json.RawMessage(line))
	}
	return out, sc.Err()
}

func loadRun(store *Store, projectID, runID string) (*contract.Manifest, string, error) {
	if strings.TrimSpace(projectID) == "" || !validRunID(runID) {
		return nil, "", &ValidationError{Issues: []Issue{{Code: "invalid_run_id", Field: "run_id", Message: "需要合法 project 与 run-id"}}}
	}
	projectDir, err := store.ProjectDir(projectID)
	if err != nil {
		return nil, "", err
	}
	runDir := filepath.Join(projectDir, "var", "runs", runID)
	data, err := os.ReadFile(filepath.Join(runDir, "manifest.json"))
	if err != nil {
		if os.IsNotExist(err) {
			return nil, "", &NotFoundError{Kind: "工作流运行", ID: runID}
		}
		return nil, "", err
	}
	var m contract.Manifest
	if err := json.Unmarshal(data, &m); err != nil {
		return nil, "", fmt.Errorf("解析 manifest: %w", err)
	}
	if m.Workflow == nil {
		return nil, "", &ValidationError{Issues: []Issue{{Code: "not_workflow_run", Field: "run_id", Message: "该运行不是工作流运行"}}}
	}
	return &m, runDir, nil
}

// RunInspect 聚合一次运行的 manifest、环境变量与调用记录，供 lg workflow inspect 使用。
type RunInspect struct {
	Manifest *contract.Manifest `json:"manifest"`
	Env      map[string]string  `json:"env"`
	Calls    []json.RawMessage  `json:"calls"`
}

// InspectRun 读取一次工作流运行的完整审计视图。
func InspectRun(store *Store, projectID, runID string) (*RunInspect, error) {
	m, _, err := loadRun(store, projectID, runID)
	if err != nil {
		return nil, err
	}
	env, err := RunEnv(store, projectID, runID)
	if err != nil {
		return nil, err
	}
	calls, err := ReadCalls(store, projectID, runID)
	if err != nil {
		return nil, err
	}
	return &RunInspect{Manifest: m, Env: env, Calls: calls}, nil
}
