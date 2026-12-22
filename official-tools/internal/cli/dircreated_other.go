//go:build !darwin

package cli

import "time"

// dirCreated 在非 macOS 平台暂不可用；导入时退化为「导入时刻」。
func dirCreated(string) (time.Time, bool) { return time.Time{}, false }
