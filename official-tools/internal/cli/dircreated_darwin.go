//go:build darwin

package cli

import (
	"os"
	"syscall"
	"time"
)

// dirCreated 返回目录的创建时间（macOS APFS birthtime）。
// 重命名/移动目录不会改变 birthtime，因此可作为稳定的 ID 哈希输入。
func dirCreated(path string) (time.Time, bool) {
	fi, err := os.Lstat(path)
	if err != nil {
		return time.Time{}, false
	}
	st, ok := fi.Sys().(*syscall.Stat_t)
	if !ok {
		return time.Time{}, false
	}
	sec, nsec := st.Birthtimespec.Unix()
	if sec <= 0 {
		return time.Time{}, false
	}
	return time.Unix(sec, nsec).UTC(), true
}
