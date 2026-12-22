package cli

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"text/tabwriter"

	"ledgerloom-official-tools/internal/contract"
	"ledgerloom-official-tools/internal/index"
)

// cmdProjectRuns 列出某需求的执行记录（读 var/runs/*/manifest.json）。
func (a *App) cmdProjectRuns(args []string) int {
	fs := flag.NewFlagSet("project runs", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	limit := fs.Int("limit", 0, "最多显示条数（0=不限）")
	asJSON := fs.Bool("json", false, "输出 JSON")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg project runs <id> [--limit N] [--json]")
		return ExitNotFound
	}
	entry, m, code := a.findMeta(positionals[0])
	if code != ExitOK {
		return code
	}
	runsDir := filepath.Join(entry.Dir, "var", "runs")
	items, err := loadRuns(runsDir, m.ID)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	sort.Slice(items, func(i, j int) bool { return items[i].StartedAt > items[j].StartedAt })
	if *limit > 0 && len(items) > *limit {
		items = items[:*limit]
	}
	if *asJSON {
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(items); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}
	if len(items) == 0 {
		fmt.Fprintf(a.Stdout, "%s 暂无执行记录（%s）\n", m.Title, runsDir)
		return ExitOK
	}
	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "RUN_ID\tTASK\tSTATUS\tSTARTED\tDURATION\tEXIT\tSUMMARY")
	for _, r := range items {
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%.1fs\t%d\t%s\n",
			r.RunID, r.Task, r.Status, r.StartedAt, r.DurationS, r.ExitCode, dash(r.Summary))
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

// loadRuns 读取 var/runs/*/manifest.json：
//   - 当前契约：schema_version=1（lg run 与新版 ledgerloom_runtime run 都产出）
//   - 旧格式兼容：历史版执行面的 `run.script` manifest，读侧适配为同一结构
//
// 其他证据型 manifest（CLI --evidence-dir 的命令结果）不是一次 run，继续忽略。
func loadRuns(dir, reqID string) ([]*contract.Manifest, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}
	var out []*contract.Manifest
	for _, e := range entries {
		if !e.IsDir() {
			continue
		}
		path := filepath.Join(dir, e.Name(), "manifest.json")
		data, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		var m contract.Manifest
		if err := json.Unmarshal(data, &m); err == nil && m.Validate() == nil {
			out = append(out, &m)
			continue
		}
		if legacy, ok := contract.ManifestFromLegacyRunScript(data, e.Name(), reqID); ok {
			out = append(out, legacy)
		}
	}
	return out, nil
}

// cmdProjectDocs 列出某需求的文档/素材。
func (a *App) cmdProjectDocs(args []string) int {
	fs := flag.NewFlagSet("project docs", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	kindFilter := fs.String("kind", "", "按类型过滤")
	asJSON := fs.Bool("json", false, "输出 JSON")
	pathsOnly := fs.Bool("paths", false, "只输出本地绝对路径")
	read := fs.String("read", "", "读正文：传 kind（如 prd/design）或本地路径或标题片段")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg project docs <id> [--kind K] [--json] [--paths] [--read 选择器]")
		return ExitNotFound
	}
	if *kindFilter != "" && !contract.DocKind(*kindFilter).Valid() {
		fmt.Fprintf(a.Stderr, "kind 取值非法: %q（可选 %v）\n", *kindFilter, contract.DocKinds)
		return ExitInvalid
	}
	entry, m, code := a.findMeta(positionals[0])
	if code != ExitOK {
		return code
	}
	var docs []contract.Doc
	for _, d := range m.Docs {
		if *kindFilter != "" && string(d.Kind) != *kindFilter {
			continue
		}
		docs = append(docs, d)
	}
	if *read != "" {
		return a.readDoc(entry.Dir, docs, *read)
	}
	if *pathsOnly {
		for _, d := range docs {
			if d.Local != "" {
				fmt.Fprintln(a.Stdout, filepath.Join(entry.Dir, d.Local))
			}
		}
		return ExitOK
	}
	if *asJSON {
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(docs); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}
	if len(docs) == 0 {
		fmt.Fprintf(a.Stdout, "%s 暂无文档\n", m.Title)
		return ExitOK
	}
	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "TITLE\tKIND\tURL\tLOCAL")
	for _, d := range docs {
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\n", d.Title, d.Kind, dash(d.URL), dash(d.Local))
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

// cmdProjectImpact 按影响面元素反查需求（OR 语义）。
func (a *App) cmdProjectImpact(args []string) int {
	asJSON := false
	positionals, filters, err := parseImpactFlags(args, map[string]*bool{"json": &asJSON})
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitNotFound
	}
	if len(positionals) > 0 {
		fmt.Fprintf(a.Stderr, "多余参数: %v\n", positionals)
		return ExitNotFound
	}
	want := map[string]string{}
	for k, vs := range filters {
		if len(vs) > 0 {
			want[k] = vs[len(vs)-1]
		}
	}
	if len(want) == 0 {
		fmt.Fprintln(a.Stderr, "至少给出一个查询条件：--<kind> <value>（如 --app X --table Y；扩展类型由部署定义）")
		return ExitNotFound
	}
	snap, skipped, err := index.Build(a.workspacePath())
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	for _, p := range skipped {
		fmt.Fprintf(a.Stderr, "⚠️  %v\n", p)
	}
	matched := map[string][]string{}
	for _, as := range snap.Assoc {
		if v, ok := want[as.Kind]; ok && v == as.Value {
			matched[as.ReqID] = append(matched[as.ReqID], as.Kind+"="+as.Value)
		}
	}
	type hit struct {
		ID      string   `json:"id"`
		Batch   string   `json:"batch"`
		Title   string   `json:"title"`
		Status  string   `json:"status"`
		Matched []string `json:"matched"`
	}
	var hits []hit
	for _, r := range snap.Requirements {
		if m, ok := matched[r.ID]; ok {
			sort.Strings(m)
			hits = append(hits, hit{ID: r.ID, Batch: r.Batch, Title: r.Title, Status: r.Status, Matched: m})
		}
	}
	if asJSON {
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(hits); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}
	if len(hits) == 0 {
		fmt.Fprintln(a.Stdout, "（无命中）")
		return ExitOK
	}
	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "TITLE\tBATCH\tSTATUS\tMATCHED")
	for _, h := range hits {
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\n", h.Title, h.Batch, h.Status, strings.Join(h.Matched, ", "))
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

// cmdProjectStats 按维度统计需求数。
func (a *App) cmdProjectStats(args []string) int {
	fs := flag.NewFlagSet("project stats", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	by := fs.String("by", "status", "统计维度：status|batch|domain")
	asJSON := fs.Bool("json", false, "输出 JSON")
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	if *by != "status" && *by != "batch" && *by != "domain" {
		fmt.Fprintf(a.Stderr, "by 取值非法: %q（可选 status|batch|domain）\n", *by)
		return ExitInvalid
	}
	snap, skipped, err := index.Build(a.workspacePath())
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	for _, p := range skipped {
		fmt.Fprintf(a.Stderr, "⚠️  %v\n", p)
	}
	counts := map[string]int{}
	for _, r := range snap.Requirements {
		switch *by {
		case "status":
			counts[r.Status]++
		case "batch":
			counts[r.Batch]++
		case "domain":
			if len(r.Domain) == 0 {
				counts["（未标注）"]++
			}
			for _, d := range r.Domain {
				counts[d]++
			}
		}
	}
	if *asJSON {
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(counts); err != nil {
			return ExitRuntime
		}
		return ExitOK
	}
	type kv struct {
		Key   string
		Count int
	}
	var rows []kv
	for k, v := range counts {
		rows = append(rows, kv{k, v})
	}
	sort.Slice(rows, func(i, j int) bool {
		if rows[i].Count != rows[j].Count {
			return rows[i].Count > rows[j].Count
		}
		return rows[i].Key < rows[j].Key
	})
	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintf(tw, "%s\tCOUNT\n", strings.ToUpper(*by))
	for _, r := range rows {
		fmt.Fprintf(tw, "%s\t%d\n", r.Key, r.Count)
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

// readDoc 打印文档正文：选择器按「精确 → 唯一包含」两轮匹配。
func (a *App) readDoc(reqDir string, docs []contract.Doc, sel string) int {
	pick := func(exact bool) []contract.Doc {
		var hit []contract.Doc
		for _, d := range docs {
			if d.Local == "" {
				continue
			}
			base := filepath.Base(d.Local)
			stem := strings.TrimSuffix(base, filepath.Ext(base))
			if exact {
				if d.Local == sel || base == sel || stem == sel ||
					d.Title == sel || string(d.Kind) == sel {
					hit = append(hit, d)
				}
				continue
			}
			if strings.Contains(d.Local, sel) || strings.Contains(d.Title, sel) ||
				string(d.Kind) == sel {
				hit = append(hit, d)
			}
		}
		return hit
	}
	hit := pick(true)
	if len(hit) == 0 {
		hit = pick(false)
	}
	if len(hit) == 0 {
		fmt.Fprintf(a.Stderr, "没有匹配 %q 的本地文档；用 --json 看清单\n", sel)
		return ExitNotFound
	}
	if len(hit) > 1 {
		// 多份同名（如根 README 与 测试用例/README）：取路径最短的，并在 stderr 说明
		sort.SliceStable(hit, func(i, j int) bool { return len(hit[i].Local) < len(hit[j].Local) })
		fmt.Fprintf(a.Stderr, "（%q 命中 %d 份，取路径最短：%s）\n", sel, len(hit), hit[0].Local)
		hit = hit[:1]
	}
	path := filepath.Join(reqDir, hit[0].Local)
	b, err := os.ReadFile(path)
	if err != nil {
		fmt.Fprintf(a.Stderr, "读取失败: %v\n", err)
		return ExitRuntime
	}
	_, _ = a.Stdout.Write(b)
	if len(b) > 0 && b[len(b)-1] != '\n' {
		fmt.Fprintln(a.Stdout)
	}
	return ExitOK
}
