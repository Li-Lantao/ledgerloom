package workflow

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
)

// CatalogInfo 是 ledgerloom_runtime catalog show 返回的工具事实。
type CatalogInfo struct {
	ID          string `json:"id"`
	Kind        string `json:"kind"`
	Category    string `json:"category"`
	Risk        string `json:"risk"`
	Family      string `json:"family"`
	Subcommand  string `json:"subcommand"`
	SpecVersion string `json:"spec_version"`
}

// CatalogChecker 查询 ledgerloom_runtime 工具目录；工作流绑定校验只依赖这个公开契约。
type CatalogChecker interface {
	Show(id string) (*CatalogInfo, error)
}

// CatalogLister 可选批量目录能力：一次拉取全部条目，避免每个绑定启动一个子进程。
type CatalogLister interface {
	List() (map[string]*CatalogInfo, error)
}

// ErrCatalogNotFound 表示目录中不存在该规范 ID。
var ErrCatalogNotFound = errors.New("catalog entry not found")

// CatalogUnavailableError 表示 ledgerloom_runtime/目录不可用（不是“不存在”）。
type CatalogUnavailableError struct {
	Err error
}

func (e *CatalogUnavailableError) Error() string {
	if e == nil || e.Err == nil {
		return "ledgerloom_runtime catalog 不可用"
	}
	return "ledgerloom_runtime catalog 不可用: " + e.Err.Error()
}

func (e *CatalogUnavailableError) Unwrap() error {
	if e == nil {
		return nil
	}
	return e.Err
}

// LedgerloomRuntimeCatalog 通过公开 CLI `ledgerloom_runtime catalog show <id>` 查询工具目录。
type LedgerloomRuntimeCatalog struct {
	Bin string

	once  sync.Once
	items map[string]*CatalogInfo
	err   error
}

// NewLedgerloomRuntimeCatalog 根据 ledgerloom_runtime 安装目录构造目录查询器。
func NewLedgerloomRuntimeCatalog(dir string) *LedgerloomRuntimeCatalog {
	if dir == "" {
		return &LedgerloomRuntimeCatalog{}
	}
	bin := filepath.Join(dir, "ledgerloom_runtime")
	if st, err := os.Stat(bin); err != nil || st.IsDir() {
		bin = ""
	}
	return &LedgerloomRuntimeCatalog{Bin: bin}
}

// List 一次拉取目录快照并缓存；失败时返回 CatalogUnavailableError。
func (c *LedgerloomRuntimeCatalog) List() (map[string]*CatalogInfo, error) {
	if c == nil || c.Bin == "" {
		return nil, &CatalogUnavailableError{Err: errors.New("未找到可执行的 ledgerloom_runtime")}
	}
	c.once.Do(func() {
		cmd := exec.Command(c.Bin, "catalog", "list")
		out, err := cmd.Output()
		if err != nil {
			var exitErr *exec.ExitError
			if errors.As(err, &exitErr) {
				c.err = &CatalogUnavailableError{Err: fmt.Errorf("catalog list 退出码 %d", exitErr.ExitCode())}
			} else {
				c.err = &CatalogUnavailableError{Err: err}
			}
			return
		}
		var env struct {
			OK   bool `json:"ok"`
			Data struct {
				Items []struct {
					ID          string `json:"id"`
					Kind        string `json:"kind"`
					Category    string `json:"category"`
					Risk        string `json:"risk"`
					Family      string `json:"family"`
					Subcommand  string `json:"subcommand"`
					SpecVersion string `json:"spec_version"`
				} `json:"items"`
			} `json:"data"`
		}
		if err := json.Unmarshal(out, &env); err != nil {
			c.err = &CatalogUnavailableError{Err: fmt.Errorf("解析 catalog list 输出: %w", err)}
			return
		}
		if !env.OK {
			c.err = &CatalogUnavailableError{Err: errors.New("catalog list 返回失败")}
			return
		}
		c.items = map[string]*CatalogInfo{}
		for _, it := range env.Data.Items {
			if it.ID == "" {
				continue
			}
			c.items[it.ID] = &CatalogInfo{
				ID: it.ID, Kind: it.Kind, Category: it.Category, Risk: it.Risk,
				Family: it.Family, Subcommand: it.Subcommand, SpecVersion: it.SpecVersion,
			}
		}
	})
	if c.err != nil {
		return nil, c.err
	}
	return c.items, nil
}

// Show 查询一个规范 ID。
func (c *LedgerloomRuntimeCatalog) Show(id string) (*CatalogInfo, error) {
	if c == nil || c.Bin == "" {
		return nil, &CatalogUnavailableError{Err: errors.New("未找到可执行的 ledgerloom_runtime")}
	}
	cmd := exec.Command(c.Bin, "catalog", "show", id)
	out, err := cmd.Output()
	if err != nil {
		var exitErr *exec.ExitError
		if errors.As(err, &exitErr) && exitErr.ExitCode() == 2 {
			return nil, ErrCatalogNotFound
		}
		return nil, &CatalogUnavailableError{Err: err}
	}
	var env struct {
		OK   bool `json:"ok"`
		Data struct {
			ID          string `json:"id"`
			Kind        string `json:"kind"`
			Category    string `json:"category"`
			Risk        string `json:"risk"`
			Family      string `json:"family"`
			Subcommand  string `json:"subcommand"`
			SpecVersion string `json:"spec_version"`
		} `json:"data"`
		Error *struct {
			Kind string `json:"kind"`
		} `json:"error"`
	}
	if err := json.Unmarshal(out, &env); err != nil {
		return nil, &CatalogUnavailableError{Err: fmt.Errorf("解析 catalog show 输出: %w", err)}
	}
	if !env.OK || env.Data.ID == "" {
		if env.Error != nil && env.Error.Kind == "not_found" {
			return nil, ErrCatalogNotFound
		}
		return nil, &CatalogUnavailableError{Err: errors.New("catalog show 返回失败")}
	}
	return &CatalogInfo{
		ID: env.Data.ID, Kind: env.Data.Kind, Category: env.Data.Category,
		Risk: env.Data.Risk, Family: env.Data.Family, Subcommand: env.Data.Subcommand, SpecVersion: env.Data.SpecVersion,
	}, nil
}
