package cli

import (
	"fmt"

	"ledgerloom-official-tools/internal/workflow"
)

// cmdWorkflowPack is retained only as the read-only discovery backend for
// workflow.pack-list. Installation/removal is exclusively package.install/remove.
func (a *App) cmdWorkflowPack(args []string) int {
	if len(args) == 0 || args[0] != "list" {
		fmt.Fprintln(a.Stderr, "用法: lg workflow pack list [--json]（只读；安装/卸载请使用 LedgerLoom Package 工具）")
		return ExitNotFound
	}
	root := a.extensionVersionRoot()
	packs, issues := workflow.DiscoverWorkflowPacks(root)
	if len(args) > 1 && (args[1] == "--json" || args[1] == "-json") {
		return a.writeJSON(map[string]any{"packs": packs, "issues": issues})
	}
	for _, it := range issues {
		fmt.Fprintf(a.Stderr, "⚠️  %s: %s\n", it.Field, it.Message)
	}
	if len(packs) == 0 {
		fmt.Fprintln(a.Stdout, "（未安装可用的 Workflow Pack）")
		return ExitOK
	}
	for _, p := range packs {
		fmt.Fprintf(a.Stdout, "%s@%s  %s\n", p.PackID, p.PackVersion, p.Dir)
	}
	return ExitOK
}
