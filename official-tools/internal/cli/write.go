package cli

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"time"

	"ledgerloom-official-tools/internal/contract"
	"ledgerloom-official-tools/internal/profile"
	"ledgerloom-official-tools/internal/registry"
)

var reBatch = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}$`)

// findMeta 按 ID 找到需求目录并加载 meta。
func (a *App) findMeta(id string) (registry.Entry, *contract.Meta, int) {
	store := registry.New(a.workspacePath())
	entry, err := store.Get(id)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return registry.Entry{}, nil, ExitInvalid
	}
	if entry.Dir == "" {
		fmt.Fprintf(a.Stderr, "未找到需求: %s\n", id)
		return registry.Entry{}, nil, ExitNotFound
	}
	m, err := entry.Load()
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return registry.Entry{}, nil, ExitInvalid
	}
	return entry, m, ExitOK
}

// usedIDs 收集现有 meta 的 ID，避免新生成 ID 冲突。
func (a *App) usedIDs() (map[string]string, error) {
	store := registry.New(a.workspacePath())
	entries, err := store.Scan()
	if err != nil {
		return nil, err
	}
	used := map[string]string{}
	for _, e := range entries {
		if !e.HasMeta() {
			continue
		}
		m, err := e.Load()
		if err != nil {
			continue
		}
		used[m.ID] = e.Dir
	}
	return used, nil
}

// saveMeta 校验并写回 meta；契约校验失败返回 4，其余 IO 错误返回 5。
func (a *App) saveMeta(entry registry.Entry, m *contract.Meta) int {
	if err := registry.Save(entry.Dir, m); err != nil {
		if _, ok := err.(contract.Problems); ok {
			fmt.Fprintf(a.Stderr, "❌ %v\n", err)
			return ExitInvalid
		}
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	return ExitOK
}

func (a *App) afterWrite(refresh bool) int {
	if !refresh {
		return ExitOK
	}
	return a.syncIndex()
}

// afterWriteJSON 保持机器输出通道只有 JSON：索引刷新提示不写入 stdout。
func (a *App) afterWriteJSON(refresh bool) int {
	if !refresh {
		return ExitOK
	}
	out := a.Stdout
	a.Stdout = io.Discard
	code := a.syncIndex()
	a.Stdout = out
	return code
}

func (a *App) emitJSON(v any) int {
	enc := json.NewEncoder(a.Stdout)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	return ExitOK
}

// cmdProjectAdd 新建需求：建目录 + meta.json + README 骨架，并刷新索引。
func (a *App) cmdProjectAdd(args []string) int {
	fs := flag.NewFlagSet("project add", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	title := fs.String("title", "", "项目中文名（必填）")
	projectType := fs.String("type", "", "项目类型/Profile ID（缺省取工作区 project-defaults.json；基线 generic）")
	batch := fs.String("batch", time.Now().Format("2006-01"), "时间批次 YYYY-MM")
	status := fs.String("status", string(contract.ReqPlanned), "初始状态")
	owner := fs.String("owner", "", "负责人")
	relPath := fs.String("path", "", "相对部署目录的路径（默认 projects/<批次>/<标题>）")
	noSync := fs.Bool("no-sync", false, "不刷新索引")
	noRegister := fs.Bool("no-register", false, "不自动补登记 分类/<批次>.md 与根 README 功能点表")
	asJSON := fs.Bool("json", false, "输出稳定 JSON 结果（仅 JSON 到 stdout）")
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	name := strings.TrimSpace(*title)
	if name == "" {
		fmt.Fprintln(a.Stderr, "缺少 --title")
		return ExitNotFound
	}
	if strings.ContainsAny(name, `/\`) || name == "." || name == ".." {
		fmt.Fprintf(a.Stderr, "title 不能包含路径分隔符: %q\n", name)
		return ExitInvalid
	}
	if !reBatch.MatchString(*batch) {
		fmt.Fprintf(a.Stderr, "batch 格式应为 YYYY-MM: %q\n", *batch)
		return ExitInvalid
	}
	if !contract.ReqStatus(*status).Valid() {
		fmt.Fprintf(a.Stderr, "status 取值非法: %q（可选 %v）\n", *status, contract.ReqStatuses)
		return ExitInvalid
	}
	ws := a.workspacePath()
	ws, _ = filepath.Abs(ws)
	typeID := strings.TrimSpace(*projectType)
	if typeID == "" {
		typeID = profile.ReadDefaults(ws).DefaultType
	}
	prof, err := profile.Get(ws, typeID)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitInvalid
	}
	rel := strings.TrimSpace(*relPath)
	if rel == "" {
		rel = filepath.ToSlash(filepath.Join("projects", *batch, name))
	}
	if filepath.IsAbs(rel) {
		fmt.Fprintln(a.Stderr, "--path 需为相对部署目录的路径")
		return ExitInvalid
	}
	dir := filepath.Join(a.workspacePath(), rel)
	if _, err := os.Stat(dir); err == nil {
		fmt.Fprintf(a.Stderr, "目录已存在：%s（存量目录请用 lg project import）\n", dir)
		return ExitInvalid
	}

	used, err := a.usedIDs()
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	created := time.Now().Truncate(time.Second).UTC()
	id := chooseID(*batch, name, created, used)
	if id == "" {
		fmt.Fprintln(a.Stderr, "无法生成唯一 ID")
		return ExitRuntime
	}
	extra, _ := json.Marshal(map[string]string{"created_at": created.In(time.Local).Format(time.RFC3339)})
	m := &contract.Meta{
		SchemaVersion: contract.SchemaVersion,
		ID:            id,
		Title:         name,
		Type:          typeID,
		WorkflowBindings: func() []contract.WorkflowBinding {
			out := make([]contract.WorkflowBinding, 0, len(prof.DefaultWorkflows))
			for _, w := range prof.DefaultWorkflows {
				out = append(out, contract.WorkflowBinding{Workflow: w, Role: "primary"})
			}
			return out
		}(),
		Batch:  *batch,
		Status: contract.ReqStatus(*status),
		Owner:  *owner,
		Path:   filepath.ToSlash(rel),
		Extra:  extra,
	}
	entry := registry.Entry{Dir: dir, MetaPath: filepath.Join(dir, registry.MetaName), Bucket: *batch}
	if code := a.saveMeta(entry, m); code != ExitOK {
		return code
	}
	// 目录骨架/README 模板来自外部 Project Type Profile，二进制不认识具体项目类型。
	for _, sub := range prof.Directories {
		if err := os.MkdirAll(filepath.Join(dir, sub), 0o755); err != nil {
			fmt.Fprintf(a.Stderr, "建目录失败 %s: %v\n", sub, err)
			return ExitRuntime
		}
	}
	readmePath := filepath.Join(dir, "README.md")
	if _, err := os.Stat(readmePath); os.IsNotExist(err) {
		body := profile.Render(prof.ReadmeTemplate, map[string]string{
			"id": m.ID, "title": m.Title, "type": typeID, "type_name": prof.Name,
			"batch": m.Batch, "status": string(m.Status), "owner": m.Owner, "date": time.Now().Format("2006-01-02"),
		})
		if err := os.WriteFile(readmePath, []byte(body), 0o644); err != nil {
			fmt.Fprintln(a.Stderr, err)
			return ExitRuntime
		}
	}
	if !*noRegister {
		a.registerRequirement(ws, m, name)
	}
	if *asJSON {
		if code := a.afterWriteJSON(!*noSync); code != ExitOK {
			return code
		}
		return a.emitJSON(map[string]any{"ok": true, "action": "project.add", "project": m, "dir": dir, "indexed": !*noSync})
	}
	fmt.Fprintf(a.Stdout, "已创建项目 %s\n  ID   %s\n  类型 %s (%s)\n  目录 %s\n", m.Title, m.ID, prof.ID, prof.Name, dir)
	return a.afterWrite(!*noSync)
}

// cmdProjectUpdate 修改状态/负责人/优先级/领域/交付备注。
func (a *App) cmdProjectUpdate(args []string) int {
	fs := flag.NewFlagSet("project update", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	status := fs.String("status", "", "状态：planned|active|paused|done|archived")
	projectType := fs.String("type", "", "项目类型/Profile ID")
	var bindWorkflows []string
	fs.Func("bind-workflow", "追加/更新默认主工作流引用（可重复）", func(v string) error { bindWorkflows = append(bindWorkflows, v); return nil })
	owner := fs.String("owner", "", "负责人")
	priority := fs.String("priority", "", "优先级")
	note := fs.String("note", "", "delivery.notes")
	var addDomains, removeDomains []string
	fs.Func("add-domain", "追加领域（可重复）", func(v string) error {
		addDomains = append(addDomains, v)
		return nil
	})
	fs.Func("remove-domain", "移除领域（可重复）", func(v string) error {
		removeDomains = append(removeDomains, v)
		return nil
	})
	noSync := fs.Bool("no-sync", false, "不刷新索引")
	asJSON := fs.Bool("json", false, "输出稳定 JSON 结果（仅 JSON 到 stdout）")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg project update <id> [--type T] [--status S] [--owner O] [--priority P] [--add-domain D] [--remove-domain D] [--note N] [--bind-workflow ID]")
		return ExitNotFound
	}
	provided := map[string]bool{}
	fs.Visit(func(f *flag.Flag) { provided[f.Name] = true })
	if !provided["status"] && !provided["owner"] && !provided["priority"] && !provided["type"] &&
		len(addDomains) == 0 && len(removeDomains) == 0 && len(bindWorkflows) == 0 && !provided["note"] {
		fmt.Fprintln(a.Stderr, "没有要修改的字段")
		return ExitNotFound
	}
	entry, m, code := a.findMeta(positionals[0])
	if code != ExitOK {
		return code
	}
	var changes []string
	if provided["type"] {
		ws := a.workspacePath()
		ws, _ = filepath.Abs(ws)
		if _, err := profile.Get(ws, *projectType); err != nil {
			fmt.Fprintln(a.Stderr, err)
			return ExitInvalid
		}
		m.Type = *projectType
		changes = append(changes, "type="+*projectType)
	}
	if len(bindWorkflows) > 0 {
		for _, wid := range bindWorkflows {
			role := "primary"
			exists := false
			for i := range m.WorkflowBindings {
				if m.WorkflowBindings[i].Workflow == wid {
					role = m.WorkflowBindings[i].Role
					exists = true
				}
			}
			if !exists {
				m.WorkflowBindings = append(m.WorkflowBindings, contract.WorkflowBinding{Workflow: wid, Role: role})
			}
		}
		changes = append(changes, "workflow_bindings="+strings.Join(bindWorkflows, "/"))
	}
	if provided["status"] {
		if !contract.ReqStatus(*status).Valid() {
			fmt.Fprintf(a.Stderr, "status 取值非法: %q（可选 %v）\n", *status, contract.ReqStatuses)
			return ExitInvalid
		}
		m.Status = contract.ReqStatus(*status)
		changes = append(changes, "status="+*status)
	}
	if provided["owner"] {
		m.Owner = *owner
		changes = append(changes, "owner="+*owner)
	}
	if provided["priority"] {
		m.Priority = *priority
		changes = append(changes, "priority="+*priority)
	}
	if len(addDomains) > 0 || len(removeDomains) > 0 {
		m.Domain = mergeDomains(m.Domain, addDomains, removeDomains)
		changes = append(changes, "domain="+strings.Join(m.Domain, "/"))
	}
	if provided["note"] {
		if m.Delivery == nil {
			m.Delivery = &contract.Delivery{}
		}
		m.Delivery.Notes = *note
		changes = append(changes, "note")
	}
	if code := a.saveMeta(entry, m); code != ExitOK {
		return code
	}
	if *asJSON {
		if code := a.afterWriteJSON(!*noSync); code != ExitOK {
			return code
		}
		return a.emitJSON(map[string]any{"ok": true, "action": "project.update", "project": m, "changed": changes, "indexed": !*noSync})
	}
	fmt.Fprintf(a.Stdout, "已更新 %s：%s\n", m.ID, strings.Join(changes, ", "))
	return a.afterWrite(!*noSync)
}

// cmdProjectLink 追加影响面关联；类型由 --<kind> 动态声明。
func (a *App) cmdProjectLink(args []string) int {
	noSync := false
	positionals, values, err := parseImpactFlags(args, map[string]*bool{"no-sync": &noSync})
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg project link <id> [--<kind> X ...] [--no-sync]（内置类型：app/page/api/table/topic；其他类型按部署扩展）")
		return ExitNotFound
	}
	total := 0
	for _, vs := range values {
		total += len(vs)
	}
	if total == 0 {
		fmt.Fprintln(a.Stderr, "至少给出一个关联值")
		return ExitNotFound
	}
	entry, m, code := a.findMeta(positionals[0])
	if code != ExitOK {
		return code
	}
	if m.Impact == nil {
		m.Impact = &contract.Impact{}
	}
	var changes []string
	for kind, vs := range values {
		added := m.Impact.Add(kind, vs)
		if added > 0 {
			changes = append(changes, fmt.Sprintf("%s+%d", kind, added))
		}
	}
	if len(changes) == 0 {
		fmt.Fprintln(a.Stdout, "关联已存在，未变更")
		return ExitOK
	}
	sort.Strings(changes)
	if code := a.saveMeta(entry, m); code != ExitOK {
		return code
	}
	fmt.Fprintf(a.Stdout, "已更新 %s 影响面：%s\n", m.ID, strings.Join(changes, ", "))
	return a.afterWrite(!noSync)
}

// cmdProjectLinkDoc 追加文档/图片条目。
func (a *App) cmdProjectLinkDoc(args []string) int {
	fs := flag.NewFlagSet("project link-doc", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	kind := fs.String("kind", "", "文档类型：prd|sheet|contract|design|diagram|screenshot|ticket|other")
	title := fs.String("title", "", "文档标题（必填）")
	url := fs.String("url", "", "外部链接")
	local := fs.String("local", "", "本地相对路径")
	caption := fs.String("caption", "", "说明")
	exportedAt := fs.String("exported-at", "", "导出日期（YYYY-MM-DD）")
	noSync := fs.Bool("no-sync", false, "不刷新索引")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg project link-doc <id> --kind K --title T [--url U] [--local L] [--caption C] [--exported-at D]")
		return ExitNotFound
	}
	if strings.TrimSpace(*title) == "" {
		fmt.Fprintln(a.Stderr, "缺少 --title")
		return ExitNotFound
	}
	if !contract.DocKind(*kind).Valid() {
		fmt.Fprintf(a.Stderr, "kind 取值非法: %q（可选 %v）\n", *kind, contract.DocKinds)
		return ExitInvalid
	}
	entry, m, code := a.findMeta(positionals[0])
	if code != ExitOK {
		return code
	}
	for _, d := range m.Docs {
		if d.Title == *title && d.Kind == contract.DocKind(*kind) && d.URL == *url {
			fmt.Fprintf(a.Stdout, "文档已存在：%s（%s）\n", d.Title, d.Kind)
			return ExitOK
		}
	}
	m.Docs = append(m.Docs, contract.Doc{
		Title:      *title,
		Kind:       contract.DocKind(*kind),
		URL:        *url,
		Local:      *local,
		Caption:    *caption,
		ExportedAt: *exportedAt,
	})
	if code := a.saveMeta(entry, m); code != ExitOK {
		return code
	}
	fmt.Fprintf(a.Stdout, "已添加文档 %s（%s）→ %s\n", *title, *kind, m.ID)
	return a.afterWrite(!*noSync)
}

// cmdProjectArchive 归档需求（状态置 archived，目录不移动）。
func (a *App) cmdProjectArchive(args []string) int {
	fs := flag.NewFlagSet("project archive", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	noSync := fs.Bool("no-sync", false, "不刷新索引")
	positionals, err := parseFlags(fs, args)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 1 {
		fmt.Fprintln(a.Stderr, "用法: lg project archive <id>")
		return ExitNotFound
	}
	entry, m, code := a.findMeta(positionals[0])
	if code != ExitOK {
		return code
	}
	if m.Status == contract.ReqArchived {
		fmt.Fprintf(a.Stdout, "%s 已是 archived\n", m.ID)
		return ExitOK
	}
	m.Status = contract.ReqArchived
	if code := a.saveMeta(entry, m); code != ExitOK {
		return code
	}
	fmt.Fprintf(a.Stdout, "已归档 %s（目录保留：%s）\n", m.ID, entry.Dir)
	return a.afterWrite(!*noSync)
}

// mergeDomains 追加/移除领域，保持顺序、去重。
func mergeDomains(current, add, remove []string) []string {
	set := map[string]bool{}
	var out []string
	for _, v := range current {
		if !set[v] {
			set[v] = true
			out = append(out, v)
		}
	}
	for _, v := range add {
		if !set[v] {
			set[v] = true
			out = append(out, v)
		}
	}
	for _, v := range remove {
		delete(set, v)
	}
	out = out[:0]
	for _, v := range current {
		if set[v] {
			out = append(out, v)
			delete(set, v)
		}
	}
	for _, v := range add {
		if set[v] {
			out = append(out, v)
			delete(set, v)
		}
	}
	return out
}

// appendUnique 把 values 中未出现过的值追加到 *target，返回新增数量。
func appendUnique(target *[]string, values []string) int {
	existing := map[string]bool{}
	for _, v := range *target {
		existing[v] = true
	}
	added := 0
	for _, v := range values {
		if v == "" || existing[v] {
			continue
		}
		*target = append(*target, v)
		existing[v] = true
		added++
	}
	return added
}

// registerRequirement 把新需求补登记到人工索引：分类/<批次>.md 与根 README.md 功能点表。
// 只追加、不重写：索引里已出现该目录名就跳过（与 lg project check 的判据一致）。
func (a *App) registerRequirement(ws string, m *contract.Meta, dirName string) {
	if err := registerCategoryIndex(ws, m, dirName); err != nil {
		fmt.Fprintf(a.Stderr, "⚠️  分类/%s.md 登记失败: %v\n", m.Batch, err)
	}
	if err := registerRootReadme(ws, m, dirName); err != nil {
		fmt.Fprintf(a.Stderr, "⚠️  根 README.md 登记失败: %v\n", err)
	}
}

func categoryHeader(batch string) string {
	return fmt.Sprintf(`# %s 项目索引

> 由 `+"`lg project add`"+` 自动创建；列口径为通用项目字段，类型由外部 Project Profile 定义。

| 项目 | 类型 | 状态 | 负责人 | 主要产物 |
|---|---|---|---|---|
`, batch)
}

func categoryRow(m *contract.Meta, dirName string) string {
	owner := m.Owner
	if owner == "" {
		owner = "—"
	}
	return fmt.Sprintf("| [%s](../projects/%s/%s/README.md) | %s | %s | %s | — |\n",
		m.Title, m.Batch, dirName, m.Type, m.Status, owner)
}

// registerCategoryIndex 确保 分类/<批次>.md 存在且包含该需求；表格行插在首个表格末尾。
func registerCategoryIndex(ws string, m *contract.Meta, dirName string) error {
	dir := filepath.Join(ws, "分类")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	path := filepath.Join(dir, m.Batch+".md")
	b, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return os.WriteFile(path, []byte(categoryHeader(m.Batch)+categoryRow(m, dirName)), 0o644)
	}
	if err != nil {
		return err
	}
	content := string(b)
	if strings.Contains(content, dirName) {
		return nil
	}
	lines := strings.Split(strings.TrimRight(content, "\n"), "\n")
	lastTable := -1
	for i, ln := range lines {
		if strings.HasPrefix(strings.TrimSpace(ln), "|") {
			lastTable = i
		}
	}
	row := strings.TrimRight(categoryRow(m, dirName), "\n")
	if lastTable < 0 {
		lines = append(lines, "", "| 项目 | 类型 | 状态 | 负责人 | 主要产物 |",
			"|---|---|---|---|---|", row)
	} else {
		lines = append(lines[:lastTable+1], append([]string{row}, lines[lastTable+1:]...)...)
	}
	return os.WriteFile(path, []byte(strings.Join(lines, "\n")+"\n"), 0o644)
}

// registerRootReadme 确保根 README 里出现该需求；优先插到「功能点表」表格末尾。
func registerRootReadme(ws string, m *contract.Meta, dirName string) error {
	path := filepath.Join(ws, "README.md")
	row := fmt.Sprintf("| [%s](projects/%s/%s/README.md) | %s | 由 `lg project add` 自动登记 |",
		m.Title, m.Batch, dirName, m.Status)
	b, err := os.ReadFile(path)
	content := string(b)
	if os.IsNotExist(err) || strings.TrimSpace(content) == "" {
		content = "# LedgerLoom 工作区\n\n## 功能点表\n\n| 需求 | 状态 | 说明 |\n|---|---|---|\n" + row + "\n"
		return os.WriteFile(path, []byte(content), 0o644)
	}
	if err != nil {
		return err
	}
	if strings.Contains(content, dirName) {
		return nil
	}
	lines := strings.Split(strings.TrimRight(content, "\n"), "\n")
	heading := -1
	for i, ln := range lines {
		if strings.HasPrefix(strings.TrimSpace(ln), "#") && strings.Contains(ln, "功能点表") {
			heading = i
			break
		}
	}
	if heading < 0 {
		lines = append(lines, "", "## 功能点表", "", "| 需求 | 状态 | 说明 |", "|---|---|---|", row)
		return os.WriteFile(path, []byte(strings.Join(lines, "\n")+"\n"), 0o644)
	}
	lastTable := heading
	for i := heading + 1; i < len(lines); i++ {
		if strings.HasPrefix(strings.TrimSpace(lines[i]), "|") {
			lastTable = i
		}
	}
	if lastTable == heading {
		lines = append(lines[:heading+1], append([]string{"", "| 需求 | 状态 | 说明 |", "|---|---|---|", row}, lines[heading+1:]...)...)
	} else {
		lines = append(lines[:lastTable+1], append([]string{row}, lines[lastTable+1:]...)...)
	}
	return os.WriteFile(path, []byte(strings.Join(lines, "\n")+"\n"), 0o644)
}
