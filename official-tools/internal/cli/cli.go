// Package cli 装配 lg 的子命令、flag 与输出格式。
//
// 约定：所有输出走 App.Stdout/Stderr（便于测试）；退出码见 docs/design/control-plane.md §3.2：
// 0 成功 / 2 未找到或用法错误 / 3 数据过期 / 4 校验失败 / 5 运行错误。
package cli

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"text/tabwriter"

	"ledgerloom-official-tools/internal/contract"
	"ledgerloom-official-tools/internal/doctor"
	"ledgerloom-official-tools/internal/registry"
	"ledgerloom-official-tools/internal/version"
	"ledgerloom-official-tools/internal/workflow"
)

// 退出码（control-plane.md §3.2）。
const (
	ExitOK       = 0
	ExitNotFound = 2
	ExitStale    = 3
	ExitInvalid  = 4
	ExitRuntime  = 5
)

// App 是一次命令行调用的装配上下文。
type App struct {
	Stdout    io.Writer
	Stderr    io.Writer
	Workspace string // 部署目录；空时取 $LEDGERLOOM_WORKSPACE，再回落 ~/LedgerLoom
	// WorkflowCatalog 可注入测试用目录查询器；为空时使用 ledgerloom_runtime catalog show。
	WorkflowCatalog workflow.CatalogChecker
}

// Run 执行一次命令并返回退出码。
func (a *App) Run(args []string) int {
	if a.Stdout == nil {
		a.Stdout = io.Discard
	}
	if a.Stderr == nil {
		a.Stderr = io.Discard
	}
	if len(args) == 0 {
		a.usage()
		return ExitNotFound
	}
	switch args[0] {
	case "version", "--version", "-v":
		return a.printProductVersion()
	case "tool":
		return a.cmdTool(args[1:])
	case "integration":
		return a.toolMCPDomain("external", "ledgerloom-runtime-tools", args[1:])
	case "catalog":
		return a.toolCatalog(args[1:])
	case "http":
		return a.toolMCPDomain("http", "ledgerloom-http", args[1:])
	case "doc":
		return a.toolMCPDomain("doc", "ledgerloom-doc", args[1:])
	case "mysql-test":
		return a.toolMCPDomain("mysql-test", "ledgerloom-mysql-test", args[1:])
	case "page":
		return a.toolMCPDomain("page", "ledgerloom-page", args[1:])
	case "endpoint", "fn", "lint", "pool", "calls", "resources":
		return a.toolMCPDomain(args[0], "ledgerloom-runtime-tools", args[1:])
	case "external":
		return a.toolMCPDomain("external", "ledgerloom-runtime-tools", args[1:])
	case "init":
		return a.cmdInit(args[1:])
	case "doctor":
		return a.cmdDoctor(args[1:])
	case "run":
		return a.cmdRun(args[1:])
	case "project":
		return a.cmdProject(args[1:])
	case "workflow":
		return a.cmdWorkflow(args[1:])
	case "help", "--help", "-h":
		a.usage()
		return ExitOK
	case "extension":
		return a.toolExtension(args[1:])
	default:
		fmt.Fprintf(a.Stderr, "未知命令: %s\n\n", args[0])
		a.usage()
		return ExitNotFound
	}
}

func (a *App) usage() {
	fmt.Fprintf(a.Stderr, `ledgerloom — LedgerLoom 统一执行器（Loom Kernel + Tool Runtime）（%s）

用法:
  lg version                    打印版本
  lg init [--path DIR] [--git] [--json] [--no-seed]  初始化工作区骨架 + 复制脱敏规范种子（幂等）
  lg doctor [--json]            本机环境自检
  lg project list [选项]        需求清单
  lg project show <id> [选项]   需求详情（--context 给开工上下文包）
  lg project import [选项]      登记没有 meta.json 的需求目录
  lg project sync               重建索引库并导出 requirements.json/INDEX.md
  lg project check [选项]       校验 meta、路径、索引新鲜度与人工索引覆盖
  lg project export [选项]      按格式导出 json/md/sqlite
  lg project types [--json]     列出外部 Project Type Profiles 与默认类型
  lg project add [选项] [--json] 新建项目（类型/目录/README/默认工作流由 Profile 决定；--json 机器结果）
  lg project update <id> [选项] [--json] 修改类型/状态/负责人/优先级/领域/备注/绑定工作流
  lg project link <id> [选项]    追加影响面关联
  lg project link-doc <id> [选项] 追加文档条目
  lg project archive <id>       归档需求
  lg project runs <id> [选项]   执行记录（--limit N / --json）
  lg project docs <id> [选项]   文档清单/读取（--kind K / --read 选择器 / --paths）
  lg project impact [选项]      影响面反查（--<kind> X；内置 app/page/api/table/topic）
  lg project stats [选项]       维度统计（--by status|batch|domain）
  lg project find <路径> [--json]  由路径反查所属需求（文件取父目录）
  lg run <id> <task> [--yes] [--cmd CMD] [-- args...]  受管执行（留 manifest/日志）
  lg workflow.list|show|validate|check|render|fork|release|rollback|diff|upgrade|eval|lint  工作流对象管理（prompt 为最佳形式）
  lg --help                     帮助

project list 选项:
  --status planned|active|paused|done|archived
  --batch YYYY-MM              按批次过滤
  --domain 领域                按影响领域过滤（精确匹配）
  --limit N                    最多显示 N 条
  --all                        包含尚未登记（无 meta.json）的目录
  --json                       输出 JSON
  --paths                      只输出需求目录绝对路径

project show 选项:
  --json                       输出 JSON（含 meta 原文）
  --paths                      只输出绝对路径（目录/meta/文档本地路径）

project import 选项:
  --dry-run                    只打印计划，不写文件
  --owner 负责人               统一设置 owner
  --status 状态                统一设置 status（缺省：最新批次 active，其余 done）

project check 选项:
  --schema                     严格校验（impact 未知键；未知顶层键告警）
  --json                       输出 JSON

project export 选项:
  --format json|md|sqlite      导出格式（默认 json）
  --out 路径                   json/md 默认 stdout（- 亦可）；sqlite 默认 dist/ledgerloom.db

project add 选项:
  --title 中文名（必填） --batch YYYY-MM --status S --owner O --path REL
  --no-register                不自动补登记 分类/<批次>.md 与根 README 功能点表
  --no-sync                    不刷新索引库

project update 选项:
  --status S --owner O --priority P --add-domain D --remove-domain D --note N

project link 选项:
  --app X --page X --api X --table X --topic X --ducc X（均可重复）

project link-doc 选项:
  --kind K（必填） --title T（必填） --url U --local L --caption C --exported-at D

写入类命令默认自动刷新索引；加 --no-sync 可跳过。

退出码: 0 成功 / 2 未找到或用法错误 / 3 需 sync / 4 校验失败 / 5 运行错误
`, version.String())
}

func (a *App) workspacePath() string {
	if a.Workspace != "" {
		return a.Workspace
	}
	if env := os.Getenv("LEDGERLOOM_WORKSPACE"); env != "" {
		return env
	}
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		return "" // 不回落相对路径：HOME 不可用时由调用方给出明确错误，避免往 cwd 写数据
	}
	return filepath.Join(home, "LedgerLoom")
}

// requireWorkspace 返回可写的工作区；HOME 不可用且未显式指定时打印可操作错误。
func (a *App) requireWorkspace() (string, bool) {
	ws := a.workspacePath()
	if ws == "" {
		fmt.Fprintln(a.Stderr, "无法确定工作区：HOME 未设置且未指定 LEDGERLOOM_WORKSPACE。")
		fmt.Fprintln(a.Stderr, "  → export LEDGERLOOM_WORKSPACE=<部署目录> 后重试（或先 lg init --path <目录>）。")
		return "", false
	}
	return ws, true
}

func (a *App) cmdDoctor(args []string) int {
	fs := flag.NewFlagSet("doctor", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	checks := doctor.RunWorkspace(a.workspacePath())
	if *asJSON {
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", " ")
		if err := enc.Encode(checks); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}
	allOK := true
	for _, c := range checks {
		mark := "✅"
		if !c.OK {
			mark = "❌"
			allOK = false
		}
		fmt.Fprintf(a.Stdout, "%s %-12s %s\n", mark, c.Name, c.Detail)
	}
	if !allOK {
		return ExitStale
	}
	return ExitOK
}

func (a *App) cmdProject(args []string) int {
	if len(args) == 0 {
		a.projectUsage()
		return ExitNotFound
	}
	if _, ok := a.requireWorkspace(); !ok {
		return ExitRuntime
	}
	switch args[0] {
	case "list":
		return a.cmdProjectList(args[1:])
	case "show":
		return a.cmdProjectShow(args[1:])
	case "find":
		return a.cmdProjectFind(args[1:])
	case "import":
		return a.cmdProjectImport(args[1:])
	case "sync":
		return a.cmdProjectSync(args[1:])
	case "check":
		return a.cmdProjectCheck(args[1:])
	case "export":
		return a.cmdProjectExport(args[1:])
	case "types":
		return a.cmdProjectTypes(args[1:])
	case "add":
		return a.cmdProjectAdd(args[1:])
	case "update":
		return a.cmdProjectUpdate(args[1:])
	case "link":
		return a.cmdProjectLink(args[1:])
	case "link-doc":
		return a.cmdProjectLinkDoc(args[1:])
	case "archive":
		return a.cmdProjectArchive(args[1:])
	case "runs":
		return a.cmdProjectRuns(args[1:])
	case "docs":
		return a.cmdProjectDocs(args[1:])
	case "impact":
		return a.cmdProjectImpact(args[1:])
	case "stats":
		return a.cmdProjectStats(args[1:])
	case "help", "--help", "-h":
		a.projectUsage()
		return ExitOK
	default:
		fmt.Fprintf(a.Stderr, "未知 project 子命令: %s\n\n", args[0])
		a.projectUsage()
		return ExitNotFound
	}
}

func (a *App) projectUsage() {
	fmt.Fprintln(a.Stderr, `用法:
  lg project list [--status S] [--batch YYYY-MM] [--domain D] [--limit N] [--json] [--paths]
  lg project show <id> [--json] [--paths] [--context]
  lg project import [--dry-run] [--owner O] [--status S]
  lg project sync
  lg project check [--schema] [--strict-index] [--json]
  lg project export [--format json|md|sqlite] [--out PATH]
  lg project add --title T [--batch MM] [--status S] [--owner O] [--path REL]
  lg project update <id> [--status S] [--owner O] [--priority P] [--add-domain D] [--remove-domain D] [--note N]
  lg project link <id> [--app X] [--page X] [--api X] [--table X] [--topic X] [--ducc X]
  lg project link-doc <id> --kind K --title T [--url U] [--local L] [--caption C] [--exported-at D]
  lg project archive <id>
  lg project runs <id> [--limit N] [--json]
  lg project docs <id> [--kind K] [--json] [--paths]
  lg project impact [--<kind> X ...] [--json]（按影响面元素反查需求）
  lg project stats [--by status|batch|domain] [--json]
  lg project docs <id> [--kind K] [--json] [--paths] [--read 选择器]   列出/读取需求文档
  lg project find <路径> [--json]  由路径反查所属需求（文件取父目录）
  lg run <id> <task> [--yes] [--cmd CMD] [-- args...]`)
}

// requirementView 是一条可用的需求记录（目录 + 已校验的 meta）。
type requirementView struct {
	Dir      string
	MetaPath string
	Meta     *contract.Meta
}

// collect 扫描部署目录并加载全部有效 meta；无效 meta 以问题列表返回。
func (a *App) collect() (items []requirementView, unregistered []registry.Entry, skipped []error, err error) {
	store := registry.New(a.workspacePath())
	entries, err := store.Scan()
	if err != nil {
		return nil, nil, nil, err
	}
	for _, e := range entries {
		if !e.HasMeta() {
			unregistered = append(unregistered, e)
			continue
		}
		m, err := e.Load()
		if err != nil {
			skipped = append(skipped, fmt.Errorf("%s: %w", e.Dir, err))
			continue
		}
		items = append(items, requirementView{Dir: e.Dir, MetaPath: e.MetaPath, Meta: m})
	}
	sort.Slice(items, func(i, j int) bool {
		if items[i].Meta.Batch != items[j].Meta.Batch {
			return items[i].Meta.Batch < items[j].Meta.Batch
		}
		if items[i].Meta.Title != items[j].Meta.Title {
			return items[i].Meta.Title < items[j].Meta.Title
		}
		return items[i].Meta.ID < items[j].Meta.ID
	})
	return items, unregistered, skipped, nil
}

// listItem 是 project list --json 的单条输出；registered=false 表示目录还没有 meta.json。
type listItem struct {
	Dir        string         `json:"dir"`
	MetaPath   string         `json:"meta_path"`
	Registered bool           `json:"registered"`
	Meta       *contract.Meta `json:"meta,omitempty"`
}

func (a *App) cmdProjectList(args []string) int {
	fs := flag.NewFlagSet("project list", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	status := fs.String("status", "", "按状态过滤")
	batch := fs.String("batch", "", "按批次过滤")
	domain := fs.String("domain", "", "按领域过滤")
	limit := fs.Int("limit", 0, "最多显示条数")
	asJSON := fs.Bool("json", false, "输出 JSON")
	pathsOnly := fs.Bool("paths", false, "只输出目录绝对路径")
	all := fs.Bool("all", false, "包含尚未登记（无 meta.json）的目录")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) > 0 {
		fmt.Fprintf(a.Stderr, "project list 不接受位置参数: %v\n", positionals)
		return ExitNotFound
	}
	if *status != "" && !contract.ReqStatus(*status).Valid() {
		fmt.Fprintf(a.Stderr, "status 取值非法: %q（可选 %v）\n", *status, contract.ReqStatuses)
		return ExitInvalid
	}
	if *limit < 0 {
		fmt.Fprintln(a.Stderr, "limit 不能为负数")
		return ExitInvalid
	}

	items, unregistered, skipped, err := a.collect()
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	if len(unregistered) > 0 && !*all {
		fmt.Fprintf(a.Stderr, "ℹ️  %d 个目录无 meta.json（尚未登记；加 --all 可一并列出）\n", len(unregistered))
	}
	for _, p := range skipped {
		fmt.Fprintf(a.Stderr, "⚠️  跳过无效 meta: %v\n", p)
	}

	filtered := make([]requirementView, 0, len(items))
	for _, it := range items {
		if *status != "" && string(it.Meta.Status) != *status {
			continue
		}
		if *batch != "" && it.Meta.Batch != *batch {
			continue
		}
		if *domain != "" && !hasString(it.Meta.Domain, *domain) {
			continue
		}
		filtered = append(filtered, it)
	}
	if *limit > 0 && len(filtered) > *limit {
		filtered = filtered[:*limit]
	}

	if *pathsOnly {
		for _, it := range filtered {
			fmt.Fprintln(a.Stdout, it.Dir)
		}
		if *all {
			for _, e := range unregistered {
				fmt.Fprintln(a.Stdout, e.Dir)
			}
		}
		return ExitOK
	}
	if *asJSON {
		out := make([]listItem, 0, len(filtered)+len(unregistered))
		for _, it := range filtered {
			out = append(out, listItem{Dir: it.Dir, MetaPath: it.MetaPath, Registered: true, Meta: it.Meta})
		}
		if *all {
			for _, e := range unregistered {
				out = append(out, listItem{Dir: e.Dir, MetaPath: e.MetaPath})
			}
		}
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(out); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}

	if len(filtered) == 0 && !*all {
		fmt.Fprintln(a.Stdout, "（无匹配需求）")
		return ExitOK
	}
	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "TITLE\tBATCH\tSTATUS\tID\tOWNER")
	for _, it := range filtered {
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\n",
			it.Meta.Title, it.Meta.Batch, it.Meta.Status, it.Meta.ID, dash(it.Meta.Owner))
	}
	if *all {
		for _, e := range unregistered {
			fmt.Fprintf(tw, "-\t%s\tunregistered\t-\t%s\n", e.Bucket, filepath.Base(e.Dir))
		}
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

// showItem 是 project show --json 的输出。
type showItem struct {
	Dir      string         `json:"dir"`
	MetaPath string         `json:"meta_path"`
	Meta     *contract.Meta `json:"meta"`
}

func (a *App) cmdProjectShow(args []string) int {
	fs := flag.NewFlagSet("project show", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	asJSON := fs.Bool("json", false, "输出 JSON")
	pathsOnly := fs.Bool("paths", false, "只输出绝对路径")
	withContext := fs.Bool("context", false, "开工上下文包：目录/文档绝对路径/规范/最近执行/入口")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg project show <id> [--json] [--paths] [--context]")
		return ExitNotFound
	}
	id := positionals[0]

	store := registry.New(a.workspacePath())
	entry, err := store.Get(id)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitInvalid
	}
	if entry.Dir == "" {
		fmt.Fprintf(a.Stderr, "未找到需求: %s\n", id)
		return ExitNotFound
	}
	meta, err := entry.Load()
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitInvalid
	}

	if *withContext {
		return a.showContext(entry, meta)
	}
	if *pathsOnly {
		fmt.Fprintln(a.Stdout, entry.Dir)
		fmt.Fprintln(a.Stdout, entry.MetaPath)
		for _, d := range meta.Docs {
			if d.Local != "" {
				fmt.Fprintln(a.Stdout, filepath.Join(entry.Dir, d.Local))
			}
		}
		return ExitOK
	}
	if *asJSON {
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(showItem{Dir: entry.Dir, MetaPath: entry.MetaPath, Meta: meta}); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}

	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	row := func(k, v string) { fmt.Fprintf(tw, "%s\t%s\n", k, dash(v)) }
	row("ID", meta.ID)
	row("标题", meta.Title)
	row("批次", meta.Batch)
	row("状态", string(meta.Status))
	row("负责人", meta.Owner)
	row("优先级", meta.Priority)
	row("领域", strings.Join(meta.Domain, ", "))
	row("目录", entry.Dir)
	row("关联", impactSummary(meta.Impact))
	row("文档", docsSummary(meta.Docs))
	row("入口", entrypointsSummary(meta.Entrypoints))
	row("DoD", deliveryDoD(meta.Delivery))
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

// parseFlags 允许 flag 与位置参数交错出现（Go flag 默认遇位置参数即停）。
func parseFlags(fs *flag.FlagSet, args []string) ([]string, error) {
	var positionals []string
	for {
		if err := fs.Parse(args); err != nil {
			return nil, err
		}
		rest := fs.Args()
		if len(rest) == 0 {
			return positionals, nil
		}
		positionals = append(positionals, rest[0])
		args = rest[1:]
	}
}

func dash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}

func hasString(list []string, want string) bool {
	for _, v := range list {
		if v == want {
			return true
		}
	}
	return false
}

func impactSummary(im *contract.Impact) string {
	if im == nil {
		return ""
	}
	values := im.Values()
	keys := make([]string, 0, len(values))
	for k := range values {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var parts []string
	for _, k := range keys {
		parts = append(parts, fmt.Sprintf("%s×%d", k, len(values[k])))
	}
	return strings.Join(parts, " ")
}

func docsSummary(docs []contract.Doc) string {
	if len(docs) == 0 {
		return ""
	}
	counts := map[contract.DocKind]int{}
	for _, d := range docs {
		counts[d.Kind]++
	}
	var parts []string
	for _, k := range contract.DocKinds {
		if n := counts[k]; n > 0 {
			parts = append(parts, fmt.Sprintf("%s×%d", k, n))
		}
	}
	return fmt.Sprintf("%d 篇（%s）", len(docs), strings.Join(parts, ", "))
}

func entrypointsSummary(eps map[string]contract.Entrypoint) string {
	if len(eps) == 0 {
		return ""
	}
	names := make([]string, 0, len(eps))
	for name := range eps {
		names = append(names, name)
	}
	sort.Strings(names)
	return strings.Join(names, ", ")
}

func deliveryDoD(d *contract.Delivery) string {
	if d == nil {
		return ""
	}
	return d.DoD
}

// showContext 打印“开工所需的一切”：绝对路径为主，避免调用方 cd 或拼路径。
func (a *App) showContext(entry registry.Entry, m *contract.Meta) int {
	fmt.Fprintf(a.Stdout, "需求:   %s  %s  (%s, %s)\n", m.ID, m.Title, m.Status, m.Batch)
	if m.Owner != "" {
		fmt.Fprintf(a.Stdout, "负责人: %s\n", m.Owner)
	}
	fmt.Fprintf(a.Stdout, "目录:   %s\n", entry.Dir)

	if len(m.Docs) > 0 {
		fmt.Fprintln(a.Stdout, "\n文档（绝对路径）:")
		for _, d := range m.Docs {
			if d.Local == "" {
				continue
			}
			fmt.Fprintf(a.Stdout, "  %-7s %s\n", d.Kind, filepath.Join(entry.Dir, d.Local))
		}
	}

	if pws, err := workflow.ListProjectWorkflows(a.workflowStore(), m.ID); err == nil && len(pws) > 0 {
		fmt.Fprintln(a.Stdout, "\n项目本地工作流（不受公共资产管理）:")
		for _, pw := range pws {
			fmt.Fprintf(a.Stdout, "  %-24s %s\n", pw.ID, pw.PromptPath)
		}
	}

	if len(m.WorkflowBindings) > 0 {
		fmt.Fprintln(a.Stdout, "\n工作流绑定:")
		for _, wb := range m.WorkflowBindings {
			role := wb.Role
			if role == "" {
				role = "primary"
			}
			fmt.Fprintf(a.Stdout, "  %-10s %s\n", role, wb.Workflow)
		}
	}

	fmt.Fprintln(a.Stdout, "\n规范:")
	for _, rel := range contextSpecs(a.workspacePath()) {
		fmt.Fprintf(a.Stdout, "  %s\n", filepath.Join(a.workspacePath(), rel))
	}

	if run := latestRun(entry.Dir); run != "" {
		fmt.Fprintf(a.Stdout, "\n最近执行: %s\n", run)
	}

	fmt.Fprintf(a.Stdout, "\n入口:\n")
	fmt.Fprintf(a.Stdout, "  lg run %s <task> -- …\n", m.ID)
	fmt.Fprintf(a.Stdout, "  lg project docs %s --read README\n", m.ID)
	fmt.Fprintf(a.Stdout, "  lg help / lg catalog.list --json\n")
	return ExitOK
}

// contextSpecs 返回工作区里实际存在的通用规范（相对路径）。
func contextSpecs(ws string) []string {
	cands := []string{
		"规范/三层调用约定.md",
		"规范/脚本分层规范.md",
		"规范/测试工作流-总纲.md",
	}
	var out []string
	for _, rel := range cands {
		if _, err := os.Stat(filepath.Join(ws, rel)); err == nil {
			out = append(out, rel)
		}
	}
	return out
}

// latestRun 返回该需求最近一次受管执行的目录名（无则空）。
func latestRun(reqDir string) string {
	dir := filepath.Join(reqDir, "var", "runs")
	ents, err := os.ReadDir(dir)
	if err != nil {
		return ""
	}
	latest := ""
	for _, e := range ents {
		if e.IsDir() && e.Name() > latest {
			latest = e.Name()
		}
	}
	if latest == "" {
		return ""
	}
	return filepath.Join(dir, latest)
}
