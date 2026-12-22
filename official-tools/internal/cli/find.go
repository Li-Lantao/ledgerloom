package cli

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"ledgerloom-official-tools/internal/registry"
)

// cmdProjectFind 由路径反查所属需求（文件取父目录）；不依赖 cwd。
func (a *App) cmdProjectFind(args []string) int {
	fs := flag.NewFlagSet("project find", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg project find <路径> [--json]")
		return ExitNotFound
	}
	dir := positionals[0]
	if st, err := os.Stat(dir); err == nil && !st.IsDir() {
		dir = filepath.Dir(dir) // 文件 → 取父目录
	}
	abs, err := filepath.Abs(dir)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}

	ws := a.workspacePath()
	store := registry.New(ws)
	entries, err := store.Scan()
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}

	out := map[string]any{"path": abs, "workspace": ws}
	// 最近的祖先需求目录（路径最长者胜出）
	var hitEntry registry.Entry
	best := -1
	for _, e := range entries {
		if e.Dir == "" {
			continue
		}
		ed, err := filepath.Abs(e.Dir)
		if err != nil {
			continue
		}
		if abs == ed || strings.HasPrefix(abs, ed+string(os.PathSeparator)) {
			if len(ed) > best {
				best = len(ed)
				hitEntry = e
			}
		}
	}
	if best < 0 {
		out["requirement"] = nil
		out["hint"] = "该路径不属于任何已登记需求（可在工作区 projects/ 下核对）"
	} else {
		m, err := hitEntry.Load()
		if err != nil {
			out["requirement"] = map[string]any{"id": filepath.Base(hitEntry.Dir), "dir": hitEntry.Dir}
			out["warning"] = "meta.json 读取失败: " + err.Error()
		} else {
			docs := make([]string, 0, len(m.Docs))
			for _, d := range m.Docs {
				if d.Local != "" {
					docs = append(docs, d.Local)
				}
			}
			out["requirement"] = map[string]any{
				"id": m.ID, "title": m.Title, "status": m.Status,
				"batch": m.Batch, "dir": hitEntry.Dir, "docs": docs,
			}
			out["entry"] = fmt.Sprintf("lg project show %s / lg project docs %s --read README", m.ID, m.ID)
			out["run"] = fmt.Sprintf("lg run %s <task>", m.ID)
		}
	}

	// 工作区级指引：规范与能力入口（固定，不猜）
	out["specs"] = []string{
		"规范/三层调用约定.md",
		"规范/脚本分层规范.md",
		"规范/测试工作流-总纲.md",
	}
	out["capability"] = "ledgerloom_runtime help <主题>（page/db/http/run/limits…）"

	if *asJSON {
		return a.writeJSON(out)
	}
	req, _ := out["requirement"].(map[string]any)
	if req == nil {
		fmt.Fprintf(a.Stdout, "路径: %s\n不属于任何已登记需求\n", abs)
		return ExitOK
	}
	fmt.Fprintf(a.Stdout, "需求:   %s  %v  (%v)\n", req["id"], req["title"], req["status"])
	fmt.Fprintf(a.Stdout, "目录:   %v\n", req["dir"])
	if docs, ok := req["docs"].([]string); ok && len(docs) > 0 {
		fmt.Fprintln(a.Stdout, "说明:")
		for _, d := range docs {
			fmt.Fprintf(a.Stdout, "  - %s\n", d)
		}
	}
	fmt.Fprintln(a.Stdout, "规范:")
	for _, s := range out["specs"].([]string) {
		fmt.Fprintf(a.Stdout, "  - %s\n", s)
	}
	fmt.Fprintf(a.Stdout, "能力:   %v\n", out["capability"])
	if e, ok := out["entry"].(string); ok {
		fmt.Fprintf(a.Stdout, "入口:   %s\n", e)
	}
	return ExitOK
}

func (a *App) writeJSON(v any) int {
	enc := json.NewEncoder(a.Stdout)
	enc.SetIndent("", "  ")
	if err := enc.Encode(v); err != nil {
		return ExitRuntime
	}
	return ExitOK
}
