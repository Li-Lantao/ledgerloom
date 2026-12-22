// Package version 暴露构建期注入的版本信息（唯一来源：git tag，见 scripts/build-version.sh）。
package version

import "fmt"

var (
	// Version 由 ldflags 注入，默认 dev。
	Version = "dev"
	// Commit 由 ldflags 注入，默认 none。
	Commit = "none"
	// BuildTime 由 ldflags 注入，默认 unknown。
	BuildTime = "unknown"
	// Dirty 标记构建时工作区是否有未提交改动。
	Dirty = "false"
)

// String 返回人类可读的版本串。
func String() string {
	return fmt.Sprintf("%s (commit %s, built %s, dirty %s)", Version, Commit, BuildTime, Dirty)
}
