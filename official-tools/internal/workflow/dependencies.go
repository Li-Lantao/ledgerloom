package workflow

import (
	"fmt"
	"sort"
	"strings"
)

// ExtensionDependency is an extension package requirement declared in manifest.requires.extensions.
type ExtensionDependency struct {
	ID      string `json:"id"`
	Version string `json:"version,omitempty"`
	Reason  string `json:"reason,omitempty"`
}

// ExtensionDependencyNode is a metadata-only view used by workflow discovery and lg doctor.
// Invalid marks an extension that is not base-eligible (untrusted, incompatible SPI, bad manifest).
type ExtensionDependencyNode struct {
	ID       string
	Version  string
	Requires []ExtensionDependency
	Invalid  bool
}

// CheckExtensionDependencies validates version constraints, missing/disabled dependencies and cycles.
// It is fail-closed: an extension with any returned issue must not be exposed or enabled.
func CheckExtensionDependencies(nodes map[string]ExtensionDependencyNode) map[string][]Issue {
	out := map[string][]Issue{}
	ids := make([]string, 0, len(nodes))
	for id := range nodes {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	add := func(id, dep, kind, message string) {
		field := "extension:" + id + ".requires"
		if dep != "" {
			field += "." + dep
		}
		out[id] = append(out[id], Issue{Code: "extension_dependency_unmet", Field: field, Message: fmt.Sprintf("[%s] %s", kind, message)})
	}
	edges := map[string][]string{}
	for _, id := range ids {
		node := nodes[id]
		if node.Invalid {
			continue
		}
		for _, dep := range node.Requires {
			did := strings.TrimSpace(dep.ID)
			if did == "" {
				add(id, "", "invalid", "requires.extensions 缺依赖 id")
				continue
			}
			if did == id {
				add(id, did, "cycle", "扩展不能依赖自身: "+id)
				continue
			}
			target, ok := nodes[did]
			if !ok {
				add(id, did, "missing", "缺少依赖扩展 "+did+"（需要安装、显式信任并启用）")
				continue
			}
			if target.Invalid {
				add(id, did, "disabled", "依赖扩展 "+did+" 未启用或元数据无效（需要显式信任且 manifest 合法）")
				continue
			}
			okVersion, err := VersionSatisfies(target.Version, dep.Version)
			if err != nil {
				add(id, did, "version_invalid", "依赖 "+did+" 版本约束无效: "+err.Error())
				continue
			}
			if !okVersion {
				add(id, did, "version_mismatch", fmt.Sprintf("依赖扩展 %s 版本 %s 不满足约束 %q", did, target.Version, dep.Version))
				continue
			}
			edges[id] = append(edges[id], did)
		}
	}

	// Detect dependency cycles among otherwise valid edges.
	state := map[string]int{}
	var stack []string
	var dfs func(string)
	dfs = func(node string) {
		state[node] = 1
		stack = append(stack, node)
		for _, next := range edges[node] {
			if state[next] == 0 {
				dfs(next)
			} else if state[next] == 1 {
				idx := 0
				for i, x := range stack {
					if x == next {
						idx = i
						break
					}
				}
				cycle := append(append([]string{}, stack[idx:]...), next)
				for _, member := range stack[idx:] {
					already := false
					for _, issue := range out[member] {
						if strings.Contains(issue.Message, "[cycle]") {
							already = true
							break
						}
					}
					if !already {
						add(member, next, "cycle", "扩展依赖环: "+strings.Join(cycle, " -> "))
					}
				}
			}
		}
		stack = stack[:len(stack)-1]
		state[node] = 2
	}
	// Only DFS from clean nodes; nodes with direct errors remain disabled but their valid edges
	// are irrelevant for cycle detection.
	var cleanIDs []string
	for _, id := range ids {
		if !nodes[id].Invalid && len(out[id]) == 0 {
			cleanIDs = append(cleanIDs, id)
		}
	}
	sort.Strings(cleanIDs)
	for _, id := range cleanIDs {
		if state[id] == 0 {
			dfs(id)
		}
	}

	// Transitive fail-closed: if a required extension is disabled, dependents are disabled too.
	for changed := true; changed; {
		changed = false
		for _, id := range ids {
			node := nodes[id]
			if node.Invalid || len(out[id]) > 0 {
				continue
			}
			for _, dep := range node.Requires {
				if len(out[dep.ID]) > 0 {
					add(id, dep.ID, "disabled", "依赖扩展 "+dep.ID+" 未启用（其依赖未满足或命令族冲突）")
					changed = true
					break
				}
			}
		}
	}
	return out
}
