package cli

import (
	"encoding/json"
	"flag"
	"fmt"
	"path/filepath"

	"ledgerloom-official-tools/internal/profile"
)

func (a *App) cmdProjectTypes(args []string) int {
	fs := flag.NewFlagSet("project types", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	ws := a.workspacePath()
	if ws != "" {
		ws, _ = filepath.Abs(ws)
	}
	items, err := profile.List(ws)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	defaults := profile.ReadDefaults(ws)
	if *asJSON {
		payload := map[string]any{"profiles": items, "default_type": defaults.DefaultType, "legacy_default": defaults.LegacyType, "roots": profile.Roots(ws)}
		raw, _ := json.MarshalIndent(payload, "", "  ")
		fmt.Fprintln(a.Stdout, string(raw))
		return ExitOK
	}
	fmt.Fprintf(a.Stdout, "可用项目类型（默认新建：%s；无 type 的旧项目：%s）\n", defaults.DefaultType, defaults.LegacyType)
	for _, p := range items {
		fmt.Fprintf(a.Stdout, "  %-22s %s — %s\n", p.ID, p.Name, p.Description)
	}
	return ExitOK
}
