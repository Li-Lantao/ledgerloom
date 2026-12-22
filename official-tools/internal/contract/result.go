package contract

import (
	"encoding/json"
	"fmt"
)

// ResultStatus 是脚本自报结果，枚举对齐 result.schema.json 的 status.enum。
type ResultStatus string

const (
	ResultSuccess ResultStatus = "success"
	ResultFailed  ResultStatus = "failed"
	ResultPartial ResultStatus = "partial"
)

// ResultStatuses 按 schema enum 顺序列出全部结果状态。
var ResultStatuses = []ResultStatus{ResultSuccess, ResultFailed, ResultPartial}

// Valid 报告结果状态是否在枚举内。
func (s ResultStatus) Valid() bool {
	for _, v := range ResultStatuses {
		if s == v {
			return true
		}
	}
	return false
}

// Result 对应脚本可选写的 result.json（由脚本唯一写，lg 只读并合并进 manifest）。
type Result struct {
	SchemaVersion int                        `json:"schema_version"`
	Status        ResultStatus               `json:"status"`
	Summary       string                     `json:"summary,omitempty"`
	Metrics       map[string]json.RawMessage `json:"metrics,omitempty"`
	Artifacts     []string                   `json:"artifacts,omitempty"`
	Notes         string                     `json:"notes,omitempty"`

	unknown map[string]json.RawMessage
}

var resultJSONKeys = keySet("schema_version", "status", "summary", "metrics", "artifacts", "notes")

// UnmarshalJSON 解析 result.json，并保留未声明字段以便写回。
func (r *Result) UnmarshalJSON(data []byte) error {
	type plain Result
	v, extra, err := decodeWithExtra[plain](data, resultJSONKeys)
	if err != nil {
		return err
	}
	*r = Result(v)
	r.unknown = extra
	return nil
}

// MarshalJSON 序列化 result.json，并原样写回未声明字段。
func (r Result) MarshalJSON() ([]byte, error) {
	type plain Result
	return marshalWithExtra(plain(r), r.unknown)
}

// Validate 做 result.json 的语义校验（必填、枚举），对齐 result.schema.json。
func (r *Result) Validate() error {
	if r == nil {
		return Problems{{Field: "result", Detail: "为 nil"}}
	}
	var ps Problems
	checkSchemaVersion(r.SchemaVersion, &ps)
	if !r.Status.Valid() {
		ps = append(ps, Problem{Field: "status", Detail: fmt.Sprintf("%q 不在 %v 内", r.Status, ResultStatuses)})
	}
	return ps.Err()
}
