package contract

import (
	"encoding/json"
	"fmt"
)

// RunStatus 是一次运行的终态，枚举对齐 manifest.schema.json 的 status.enum。
type RunStatus string

const (
	RunSuccess   RunStatus = "success"
	RunFailed    RunStatus = "failed"
	RunPartial   RunStatus = "partial"
	RunRunning   RunStatus = "running"
	RunAbandoned RunStatus = "abandoned"
)

// RunStatuses 按 schema enum 顺序列出全部运行状态。
var RunStatuses = []RunStatus{RunSuccess, RunFailed, RunPartial, RunRunning, RunAbandoned}

// Valid 报告运行状态是否在枚举内。
func (s RunStatus) Valid() bool {
	for _, v := range RunStatuses {
		if s == v {
			return true
		}
	}
	return false
}

// Manifest 对应 var/runs/<run-id>/manifest.json（lg 唯一写）。
type Manifest struct {
	SchemaVersion int             `json:"schema_version"`
	RunID         string          `json:"run_id"`
	ReqID         string          `json:"req_id"`
	Task          string          `json:"task"`
	Status        RunStatus       `json:"status"`
	StartedAt     string          `json:"started_at"`
	EndedAt       string          `json:"ended_at,omitempty"`
	DurationS     float64         `json:"duration_s,omitempty"`
	ExitCode      int             `json:"exit_code"`
	Command       string          `json:"command,omitempty"`
	Cwd           string          `json:"cwd,omitempty"`
	GitCommit     string          `json:"git_commit,omitempty"`
	Host          string          `json:"host,omitempty"`
	Stdout        string          `json:"stdout,omitempty"`
	Stderr        string          `json:"stderr,omitempty"`
	Artifacts     []Artifact      `json:"artifacts,omitempty"`
	Summary       string          `json:"summary,omitempty"`
	Result        json.RawMessage `json:"result,omitempty"`
	Workflow      *WorkflowRun    `json:"workflow,omitempty"`

	unknown map[string]json.RawMessage
}

// Artifact 是一次运行产出的文件。
type Artifact struct {
	Path   string `json:"path"`
	Bytes  int64  `json:"bytes,omitempty"`
	SHA256 string `json:"sha256,omitempty"`

	unknown map[string]json.RawMessage
}

var (
	manifestJSONKeys = keySet(
		"schema_version", "run_id", "req_id", "task", "status", "started_at",
		"ended_at", "duration_s", "exit_code", "command", "cwd", "git_commit",
		"host", "stdout", "stderr", "artifacts", "summary", "result",
		"workflow",
	)
	artifactJSONKeys = keySet("path", "bytes", "sha256")
)

// UnmarshalJSON 解析 manifest.json，并保留未声明字段以便写回。
func (m *Manifest) UnmarshalJSON(data []byte) error {
	type plain Manifest
	v, extra, err := decodeWithExtra[plain](data, manifestJSONKeys)
	if err != nil {
		return err
	}
	*m = Manifest(v)
	m.unknown = extra
	return nil
}

// MarshalJSON 序列化 manifest.json，并原样写回未声明字段。
func (m Manifest) MarshalJSON() ([]byte, error) {
	type plain Manifest
	return marshalWithExtra(plain(m), m.unknown)
}

// UnmarshalJSON 解析产出条目，并保留未声明字段。
func (a *Artifact) UnmarshalJSON(data []byte) error {
	type plain Artifact
	v, extra, err := decodeWithExtra[plain](data, artifactJSONKeys)
	if err != nil {
		return err
	}
	*a = Artifact(v)
	a.unknown = extra
	return nil
}

// MarshalJSON 序列化产出条目，并原样写回未声明字段。
func (a Artifact) MarshalJSON() ([]byte, error) {
	type plain Artifact
	return marshalWithExtra(plain(a), a.unknown)
}

// Validate 做 manifest.json 的语义校验（必填、枚举），对齐 manifest.schema.json。
// exit_code 等 required 字段的存在性由 JSON Schema 校验兜底（`lg project check --schema`）。
func (m *Manifest) Validate() error {
	if m == nil {
		return Problems{{Field: "manifest", Detail: "为 nil"}}
	}
	var ps Problems
	checkSchemaVersion(m.SchemaVersion, &ps)
	requireNonEmpty(&ps, "run_id", m.RunID)
	requireNonEmpty(&ps, "req_id", m.ReqID)
	requireNonEmpty(&ps, "task", m.Task)
	if !m.Status.Valid() {
		ps = append(ps, Problem{Field: "status", Detail: fmt.Sprintf("%q 不在 %v 内", m.Status, RunStatuses)})
	}
	requireNonEmpty(&ps, "started_at", m.StartedAt)
	for i, a := range m.Artifacts {
		requireNonEmpty(&ps, fmt.Sprintf("artifacts[%d].path", i), a.Path)
	}
	if m.Workflow != nil {
		requireNonEmpty(&ps, "workflow.id", m.Workflow.ID)
		requireNonEmpty(&ps, "workflow.version", m.Workflow.Version)
		for i, d := range m.Workflow.Deviations {
			requireNonEmpty(&ps, fmt.Sprintf("workflow.deviations[%d].reason", i), d.Reason)
		}
	}
	return ps.Err()
}
