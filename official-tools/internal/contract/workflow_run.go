package contract

// WorkflowRun 是 var/runs/<run-id>/manifest.json 中工作流运行的关联信息。
type WorkflowRun struct {
	ID           string                        `json:"id"`
	Namespace    string                        `json:"namespace,omitempty"`
	Version      string                        `json:"version"`
	Scope        string                        `json:"scope,omitempty"`
	Digest       string                        `json:"digest,omitempty"`
	BundleDigest string                        `json:"bundle_digest,omitempty"`
	AssetDigests map[string]string             `json:"asset_digests,omitempty"`
	Labels       []string                      `json:"labels,omitempty"`
	PromptSHA256 string                        `json:"prompt_sha256,omitempty"`
	Bindings     map[string]WorkflowRunBinding `json:"bindings,omitempty"`
	Inputs       map[string]any                `json:"inputs,omitempty"`
	Takeover     []string                      `json:"takeover,omitempty"`
	Notes        []string                      `json:"notes,omitempty"`
	Deviations   []WorkflowDeviation           `json:"deviations,omitempty"`
	CallsRef     string                        `json:"calls_ref,omitempty"`
	TraceID      string                        `json:"trace_id,omitempty"`
	SpanID       string                        `json:"span_id,omitempty"`
}

// WorkflowDeviation 是结构化的接管/偏离记录：保留原绑定之外的实际执行路径。
type WorkflowDeviation struct {
	Step          string `json:"step,omitempty"`
	Reason        string `json:"reason"`
	ActualCommand string `json:"actual_command,omitempty"`
	Evidence      string `json:"evidence,omitempty"`
	Operator      string `json:"operator,omitempty"`
	Timestamp     string `json:"timestamp,omitempty"`
}

// WorkflowRunBinding 是工作流运行中解析后的工具绑定。
type WorkflowRunBinding struct {
	Kind      string `json:"kind"`
	Ref       string `json:"ref"`
	Operation string `json:"operation,omitempty"`
	Version   string `json:"version,omitempty"`
	Resolved  string `json:"resolved,omitempty"`
	Risk      string `json:"risk,omitempty"`
}
