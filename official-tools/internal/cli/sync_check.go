package cli

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"ledgerloom-official-tools/internal/db"
	"ledgerloom-official-tools/internal/index"
	"ledgerloom-official-tools/internal/registry"
)

// metaTopKeys 是 meta.schema.json 允许的顶层键（additionalProperties=true，未知键只告警）。
var metaTopKeys = map[string]struct{}{
	"schema_version": {}, "id": {}, "title": {}, "type": {}, "batch": {}, "status": {},
	"owner": {}, "domain": {}, "priority": {}, "path": {}, "impact": {},
	"docs": {}, "entrypoints": {}, "delivery": {}, "extra": {}, "workflow_bindings": {},
}

func (a *App) ledgerloomDBPath() string {
	return filepath.Join(a.workspacePath(), ".ledgerloom", "ledgerloom.db")
}

// cmdProjectSync 从 meta.json 全量重建索引库，并导出 requirements.json + INDEX.md。
func (a *App) cmdProjectSync(args []string) int {
	fs := flag.NewFlagSet("project sync", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	return a.syncIndex()
}

// syncIndex 重建索引库并刷新导出快照（sync 与写入命令共用）。
func (a *App) syncIndex() int {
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
		fmt.Fprintf(a.Stderr, "有 %d 个 meta 无效，已中止（请先修正 meta.json 后重试）\n", len(skipped))
		return ExitInvalid
	}

	d, err := db.Open(a.ledgerloomDBPath())
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	defer func() { _ = d.Close() }()
	if err := d.Migrate(); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	if err := d.ReplaceAll(context.Background(), snap); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	if err := d.Checkpoint(); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	jsonPath, mdPath, err := index.WriteExports(ws, snap, time.Now())
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	fmt.Fprintf(a.Stdout, "已同步 %d 条需求\n  索引库  %s\n  快照    %s\n  索引    %s\n",
		len(snap.Requirements), a.ledgerloomDBPath(), jsonPath, mdPath)
	return ExitOK
}

// checkReport 是 `lg project check` 的输出（--json 时原样输出）。
type checkReport struct {
	OK           bool     `json:"ok"`
	Stale        bool     `json:"stale"`
	Requirements int      `json:"requirements"`
	Errors       []string `json:"errors,omitempty"`
	Warnings     []string `json:"warnings,omitempty"`
	// IndexCoverage 记录"已登记但未在人工索引里出现"的需求：
	// 分类/<批次>.md 与根 README.md 功能点表各一条。
	IndexCoverage []string `json:"indexCoverage,omitempty"`
}

// cmdProjectCheck 校验 meta 语义、路径一致性与索引新鲜度。
// 退出码：0 通过；3 索引过期（需 sync）；4 校验失败。
func (a *App) cmdProjectCheck(args []string) int {
	fs := flag.NewFlagSet("project check", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	strict := fs.Bool("schema", false, "严格校验（impact 未知键；未知顶层键告警）")
	strictIndex := fs.Bool("strict-index", false, "索引覆盖不全时按失败处理（默认只告警）")
	asJSON := fs.Bool("json", false, "输出 JSON")
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	ws := a.workspacePath()
	rep := checkReport{OK: true}

	store := registry.New(ws)
	entries, err := store.Scan()
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	seen := map[string]string{}
	hashes := map[string]string{}
	unregistered := 0
	for _, e := range entries {
		if !e.HasMeta() {
			unregistered++
			continue
		}
		rep.Requirements++
		data, readErr := os.ReadFile(e.MetaPath)
		if readErr != nil {
			rep.Errors = append(rep.Errors, readErr.Error())
			continue
		}
		m, loadErr := e.Load()
		if loadErr != nil {
			rep.Errors = append(rep.Errors, loadErr.Error())
			continue
		}
		if prev, ok := seen[m.ID]; ok {
			rep.Errors = append(rep.Errors, fmt.Sprintf("ID 重复: %s（%s 与 %s）", m.ID, prev, e.Dir))
		}
		seen[m.ID] = e.Dir
		hashes[m.ID] = index.MetaHash(data)

		rel, relErr := filepath.Rel(ws, e.Dir)
		if relErr != nil {
			rel = e.Dir
		}
		rel = filepath.ToSlash(rel)
		switch {
		case m.Path == "":
			rep.Warnings = append(rep.Warnings, fmt.Sprintf("%s: path 未设置", m.ID))
		case m.Path != rel:
			rep.Errors = append(rep.Errors, fmt.Sprintf("%s: path=%q 与实际目录 %q 不一致", m.ID, m.Path, rel))
		}
		if st, statErr := os.Stat(filepath.Join(ws, m.Path)); statErr != nil || !st.IsDir() {
			rep.Errors = append(rep.Errors, fmt.Sprintf("%s: path 指向的目录不存在: %s", m.ID, m.Path))
		}
		if m.Title != filepath.Base(e.Dir) {
			rep.Warnings = append(rep.Warnings, fmt.Sprintf("%s: title %q 与目录名 %q 不一致", m.ID, m.Title, filepath.Base(e.Dir)))
		}
		if !strings.HasPrefix(m.ID, m.Batch+"-") {
			rep.Warnings = append(rep.Warnings, fmt.Sprintf("%s: ID 前缀与批次 %q 不一致", m.ID, m.Batch))
		}
		if *strict {
			checkSchemaExtras(e.MetaPath, data, &rep)
		}
	}
	if unregistered > 0 {
		rep.Warnings = append(rep.Warnings, fmt.Sprintf("%d 个目录无 meta.json（未登记）", unregistered))
	}

	// 人工索引覆盖：每个需求都该在 分类/<批次>.md 与 根 README.md 功能点表里出现
	rep.IndexCoverage = a.checkIndexCoverage(ws, entries)
	if len(rep.IndexCoverage) > 0 {
		if *strictIndex {
			rep.Errors = append(rep.Errors, rep.IndexCoverage...)
		} else {
			rep.Warnings = append(rep.Warnings, rep.IndexCoverage...)
		}
	}

	stale, staleErr := a.checkFreshness(hashes)
	if staleErr != nil {
		rep.Warnings = append(rep.Warnings, staleErr.Error())
	}
	rep.Stale = stale
	rep.OK = len(rep.Errors) == 0 && !stale

	if *asJSON {
		enc := json.NewEncoder(a.Stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(rep); err != nil {
			return ExitRuntime
		}
	} else {
		if len(rep.Errors) == 0 {
			fmt.Fprintf(a.Stdout, "✅ %d 条 meta 校验通过\n", rep.Requirements)
		}
		for _, e := range rep.Errors {
			fmt.Fprintf(a.Stdout, "❌ %s\n", e)
		}
		for _, w := range rep.Warnings {
			fmt.Fprintf(a.Stdout, "⚠️  %s\n", w)
		}
		if len(rep.IndexCoverage) > 0 && !*strictIndex {
			fmt.Fprintln(a.Stdout, "ℹ️  索引覆盖不全只告警；用 --strict-index 视作失败")
		}
		if stale {
			fmt.Fprintln(a.Stdout, "🔄 索引过期：请用受支持的工具重新生成索引/快照")
		} else {
			fmt.Fprintln(a.Stdout, "✅ 索引与 meta 一致")
		}
	}

	if len(rep.Errors) > 0 {
		return ExitInvalid
	}
	if stale {
		return ExitStale
	}
	return ExitOK
}

// checkSchemaExtras 做 schema 允许范围外的检查：impact 未知键（错）+ 顶层未知键（告警）。
func checkSchemaExtras(path string, data []byte, rep *checkReport) {
	var raw map[string]json.RawMessage
	if err := json.Unmarshal(data, &raw); err != nil {
		return
	}
	for key := range raw {
		if _, ok := metaTopKeys[key]; !ok {
			rep.Warnings = append(rep.Warnings, fmt.Sprintf("%s: 未知顶层字段 %q（schema 允许，但请确认是否该进 extra）", path, key))
		}
	}
	if impact, ok := raw["impact"]; ok {
		var fields map[string]json.RawMessage
		if err := json.Unmarshal(impact, &fields); err == nil {
			for key, val := range fields {
				if !impactKindRE.MatchString(key) {
					rep.Errors = append(rep.Errors, fmt.Sprintf("%s: impact.%s 类型名非法（需匹配 %s）", path, key, impactKindRE.String()))
					continue
				}
				var vals []string
				var scalar string
				if json.Unmarshal(val, &vals) != nil && json.Unmarshal(val, &scalar) != nil {
					rep.Errors = append(rep.Errors, fmt.Sprintf("%s: impact.%s 必须是字符串或字符串数组", path, key))
				}
			}
		}
	}
}

// checkFreshness 比对索引库与当前 meta 哈希；库不存在/不可读/不一致都算过期。
func (a *App) checkFreshness(hashes map[string]string) (bool, error) {
	if _, err := os.Stat(a.ledgerloomDBPath()); err != nil {
		return true, fmt.Errorf("索引库不存在（尚未 sync）")
	}
	d, err := db.Open(a.ledgerloomDBPath())
	if err != nil {
		return true, fmt.Errorf("索引库打不开: %v", err)
	}
	defer func() { _ = d.Close() }()
	rows, err := d.Requirements(context.Background())
	if err != nil {
		return true, fmt.Errorf("索引库不可读（结构可能过期）: %v", err)
	}
	if len(rows) != len(hashes) {
		return true, nil
	}
	for _, r := range rows {
		h, ok := hashes[r.ID]
		if !ok || h != r.MetaHash {
			return true, nil
		}
	}
	return false, nil
}

// checkIndexCoverage 检查人工索引是否覆盖每个已登记需求。
// 判据：分类/<批次>.md 与根 README.md 里都要出现该需求的目录名（链接或纯文本均可）。
func (a *App) checkIndexCoverage(ws string, entries []registry.Entry) []string {
	readme, _ := os.ReadFile(filepath.Join(ws, "README.md"))
	readmeText := string(readme)
	cats := map[string]string{} // 批次 → 内容（读一次，避免每个需求重读）
	var out []string
	for _, e := range entries {
		if !e.HasMeta() {
			continue
		}
		m, err := e.Load()
		if err != nil {
			continue
		}
		name := filepath.Base(e.Dir)
		batch := m.Batch
		if batch == "" {
			batch = filepath.Base(filepath.Dir(e.Dir))
		}
		cat, ok := cats[batch]
		if !ok {
			b, _ := os.ReadFile(filepath.Join(ws, "分类", batch+".md"))
			cat = string(b)
			cats[batch] = cat
		}
		if strings.TrimSpace(cat) == "" {
			out = append(out, fmt.Sprintf("%s: 分类/%s.md 不存在或为空，需求 %q 未登记", m.ID, batch, name))
		} else if !strings.Contains(cat, name) {
			out = append(out, fmt.Sprintf("%s: 分类/%s.md 未登记需求 %q", m.ID, batch, name))
		}
		if readmeText != "" && !strings.Contains(readmeText, name) {
			out = append(out, fmt.Sprintf("%s: 根 README.md 功能点表未登记需求 %q", m.ID, name))
		}
	}
	return out
}
