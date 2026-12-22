package cli

import (
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"ledgerloom-official-tools/internal/db"
	"ledgerloom-official-tools/internal/index"
)

// cmdProjectExport 按格式导出索引：json（requirements.json 结构）、md（INDEX.md）、sqlite（索引库副本）。
func (a *App) cmdProjectExport(args []string) int {
	fs := flag.NewFlagSet("project export", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	format := fs.String("format", "json", "导出格式：json|md|sqlite")
	out := fs.String("out", "", "输出路径（json/md 默认 stdout；sqlite 默认 dist/ledgerloom.db）")
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	switch *format {
	case "json", "md", "sqlite":
	default:
		fmt.Fprintf(a.Stderr, "format 取值非法: %q（可选 json|md|sqlite）\n", *format)
		return ExitInvalid
	}
	ws := a.workspacePath()
	snap, skipped, err := index.Build(ws)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	if len(skipped) > 0 {
		for _, p := range skipped {
			fmt.Fprintf(a.Stderr, "❌ %v\n", p)
		}
		return ExitInvalid
	}
	if *format == "sqlite" {
		return a.exportSQLite(*out)
	}

	now := time.Now()
	var data []byte
	if *format == "json" {
		data, err = index.RequirementsJSON(snap, now)
		if err != nil {
			fmt.Fprintln(a.Stderr, err)
			return ExitRuntime
		}
	} else {
		data = index.RenderMarkdown(snap, now)
	}
	if *out == "" || *out == "-" {
		if _, err := a.Stdout.Write(data); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}
	if err := index.WriteFile(*out, data); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	fmt.Fprintf(a.Stdout, "已导出 %s → %s\n", *format, *out)
	return ExitOK
}

func (a *App) exportSQLite(out string) int {
	src := a.ledgerloomDBPath()
	if _, err := os.Stat(src); err != nil {
		fmt.Fprintln(a.Stderr, "索引库不存在，先运行 `lg project sync`")
		return ExitRuntime
	}
	if out == "-" {
		fmt.Fprintln(a.Stderr, "sqlite 格式不支持输出到 stdout，请用 --out")
		return ExitInvalid
	}
	if out == "" {
		out = filepath.Join(a.workspacePath(), "dist", "ledgerloom.db")
	}
	if err := os.MkdirAll(filepath.Dir(out), 0o755); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	d, err := db.Open(src)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	if err := d.Checkpoint(); err != nil {
		_ = d.Close()
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	if err := d.Close(); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	data, err := os.ReadFile(src)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	if err := index.WriteFile(out, data); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	fmt.Fprintf(a.Stdout, "已导出 sqlite → %s（%d bytes）\n", out, len(data))
	return ExitOK
}
