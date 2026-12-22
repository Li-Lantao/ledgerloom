// Package contract 定义 LedgerLoom 三个文件契约（meta / manifest / result）的 Go 结构体、
// 版本常量与语义校验。
//
// 契约的单一真源是 schemas/*.schema.json；本包只做同构映射，不手写第二份事实。
// 结构体 JSON 标签与 schema 属性、枚举常量与 schema enum 的一致性由 contract 包的
// schema 对照测试拦截（详见 meta_test.go / manifest_test.go / result_test.go）。
//
// 兼容策略（docs/development.md §3）：读侧容忍旧版本与未声明字段——未声明的顶层
// （以及 docs/entrypoints/delivery/artifacts 条目内的）字段在反序列化时原样保留，
// 再序列化时原样写回，避免 `lg project update` 之类改写丢字段。
package contract

import (
	"encoding/json"
	"fmt"
	"strings"
)

// SchemaVersion 是当前支持的契约版本，对齐 schemas/*.schema.json 的
// schema_version.const。
const SchemaVersion = 1

// Problem 描述一条契约校验失败。
type Problem struct {
	Field  string `json:"field"`
	Detail string `json:"detail"`
}

// Error 实现 error。
func (p Problem) Error() string { return p.Field + ": " + p.Detail }

// Problems 是一组契约校验问题；非空时实现 error。
type Problems []Problem

// Error 实现 error；空集合返回空串（空集合不应作为 error 使用）。
func (ps Problems) Error() string {
	switch len(ps) {
	case 0:
		return ""
	case 1:
		return ps[0].Error()
	}
	var b strings.Builder
	fmt.Fprintf(&b, "%d 个契约问题: ", len(ps))
	for i, p := range ps {
		if i > 0 {
			b.WriteString("; ")
		}
		b.WriteString(p.Error())
	}
	return b.String()
}

// Err 把问题集合转成 error：空集合返回 nil。
func (ps Problems) Err() error {
	if len(ps) == 0 {
		return nil
	}
	return ps
}

func checkSchemaVersion(got int, problems *Problems) {
	if got != SchemaVersion {
		*problems = append(*problems, Problem{
			Field:  "schema_version",
			Detail: fmt.Sprintf("%d 不受支持，当前版本为 %d", got, SchemaVersion),
		})
	}
}

func requireNonEmpty(problems *Problems, field, value string) {
	if strings.TrimSpace(value) == "" {
		*problems = append(*problems, Problem{Field: field, Detail: "不能为空"})
	}
}

// keySet 把 JSON 键名列表转成集合，供未声明字段保留逻辑使用。
func keySet(keys ...string) map[string]struct{} {
	m := make(map[string]struct{}, len(keys))
	for _, k := range keys {
		m[k] = struct{}{}
	}
	return m
}

// decodeWithExtra 把 data 解析进裸类型 T，并返回 T 未声明的顶层键（原样保留）。
// T 必须是没有 UnmarshalJSON 方法的"裸"类型（调用方用 `type plain X` 声明）。
func decodeWithExtra[T any](data []byte, known map[string]struct{}) (T, map[string]json.RawMessage, error) {
	var v T
	if err := json.Unmarshal(data, &v); err != nil {
		var zero T
		return zero, nil, err
	}
	var all map[string]json.RawMessage
	if err := json.Unmarshal(data, &all); err != nil {
		var zero T
		return zero, nil, err
	}
	for k := range known {
		delete(all, k)
	}
	if len(all) == 0 {
		all = nil
	}
	return v, all, nil
}

// marshalWithExtra 序列化裸类型 T，并把未声明字段合并回输出（同名键以 T 为准）。
func marshalWithExtra[T any](v T, extra map[string]json.RawMessage) ([]byte, error) {
	base, err := json.Marshal(v)
	if err != nil || len(extra) == 0 {
		return base, err
	}
	var out map[string]json.RawMessage
	if err := json.Unmarshal(base, &out); err != nil {
		return nil, err
	}
	for k, raw := range extra {
		if _, exists := out[k]; !exists {
			out[k] = raw
		}
	}
	return json.Marshal(out)
}
