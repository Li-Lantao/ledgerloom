package workflow

import "strings"

// WorkflowNamespace 从规范 ID 派生命名空间：第一个 "." 之前的部分；无 "." 时为 default。
// 不把 namespace 写入 workflow.json，避免与 ID 双源。
func WorkflowNamespace(id string) string {
	id = strings.TrimSpace(id)
	if i := strings.Index(id, "."); i > 0 {
		return id[:i]
	}
	return "default"
}

// reservedNamespaces 只允许官方治理扩展包使用。
var reservedNamespaces = map[string]bool{"ledgerloom-governance": true}

func validateReservedNamespace(res *Resolved) []Issue {
	if res == nil || res.Workflow == nil {
		return nil
	}
	ns := WorkflowNamespace(res.Workflow.ID)
	if !reservedNamespaces[ns] {
		return nil
	}
	if res.Scope == ScopePack {
		return nil
	}
	if p := res.Workflow.Provenance; p != nil && p.Origin == "workflow-pack-template" && reservedNamespaces[WorkflowNamespace(p.ForkedFrom)] {
		return nil
	}
	return []Issue{{Code: "reserved_namespace", Field: "id", Message: "命名空间 " + ns + " 为官方治理Workflow Pack 模板保留；工作区自定义请使用自有前缀，或 lg workflow fork 官方模板"}}
}
