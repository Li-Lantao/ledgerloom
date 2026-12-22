package cli

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"path/filepath"
	"sort"
	"text/tabwriter"
	"time"

	"ledgerloom-official-tools/internal/contract"
	"ledgerloom-official-tools/internal/registry"
)

// importIDSize 是哈希 ID 的默认长度（hex 字符数）。
const importIDSize = 8

// importItem 是一条待导入需求。
type importItem struct {
	Entry   registry.Entry
	RelPath string // 相对部署目录
	Title   string
	Status  contract.ReqStatus
	Created time.Time
	ID      string
}

// cmdProjectImport 把还没有 meta.json 的需求目录登记为需求（写 meta.json）。
//
// ID 规则：`<批次>-<sha256(批次 + 目录名 + 创建时间) 前 8 位>`。ID 只当主键、
// 不承载语义；中文名保留在 title 与目录名。冲突时自动加长到 10/12 位。
func (a *App) cmdProjectImport(args []string) int {
	fs := flag.NewFlagSet("project import", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	dryRun := fs.Bool("dry-run", false, "只打印计划，不写文件")
	owner := fs.String("owner", "", "统一设置负责人（可选）")
	statusFlag := fs.String("status", "", "统一设置状态；缺省按批次：最新批次 active，其余 done")
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	if *statusFlag != "" && !contract.ReqStatus(*statusFlag).Valid() {
		fmt.Fprintf(a.Stderr, "status 取值非法: %q（可选 %v）\n", *statusFlag, contract.ReqStatuses)
		return ExitInvalid
	}

	items, skipped, existing, err := a.collectImport(*owner, *statusFlag)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	for _, p := range skipped {
		fmt.Fprintf(a.Stderr, "⚠️  跳过无效 meta: %v\n", p)
	}
	if len(items) == 0 {
		fmt.Fprintf(a.Stdout, "没有待登记的需求目录（已有 %d 个 meta.json）\n", existing)
		return ExitOK
	}

	if *dryRun {
		fmt.Fprintf(a.Stdout, "待登记 %d 个（dry-run，未写入）：\n", len(items))
	} else {
		for i := range items {
			if err := registry.Save(items[i].Entry.Dir, metaFor(items[i], *owner)); err != nil {
				fmt.Fprintf(a.Stderr, "写入 %s 失败: %v\n", items[i].Entry.Dir, err)
				return ExitRuntime
			}
		}
		fmt.Fprintf(a.Stdout, "已登记 %d 个需求（meta.json）\n", len(items))
	}

	tw := tabwriter.NewWriter(a.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "TITLE\tBATCH\tSTATUS\tCREATED\tID")
	for _, it := range items {
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\n",
			it.Title, it.Entry.Bucket, it.Status, it.Created.In(time.Local).Format("2006-01-02 15:04"), it.ID)
	}
	if err := tw.Flush(); err != nil {
		return ExitRuntime
	}
	return ExitOK
}

// collectImport 扫描待登记目录并生成导入计划（含 ID 冲突处理）。
func (a *App) collectImport(owner, statusFlag string) (items []importItem, skipped []error, existing int, err error) {
	store := registry.New(a.workspacePath())
	entries, err := store.Scan()
	if err != nil {
		return nil, nil, 0, err
	}

	used := map[string]string{} // id -> dir
	var pending []registry.Entry
	maxBatch := ""
	for _, e := range entries {
		if e.Bucket > maxBatch {
			maxBatch = e.Bucket
		}
		if !e.HasMeta() {
			pending = append(pending, e)
			continue
		}
		existing++
		m, loadErr := e.Load()
		if loadErr != nil {
			skipped = append(skipped, fmt.Errorf("%s: %w", e.Dir, loadErr))
			continue
		}
		used[m.ID] = e.Dir
	}

	root, err := filepath.Abs(a.workspacePath())
	if err != nil {
		return nil, nil, 0, err
	}
	now := time.Now()
	for _, e := range pending {
		title := filepath.Base(e.Dir)
		created, ok := dirCreated(e.Dir)
		if !ok {
			created = now
		}
		created = created.Truncate(time.Second).UTC()

		status := contract.ReqActive
		if statusFlag != "" {
			status = contract.ReqStatus(statusFlag)
		} else if e.Bucket != maxBatch {
			status = contract.ReqDone
		}

		id := chooseID(e.Bucket, title, created, used)
		if id == "" {
			return nil, skipped, existing, fmt.Errorf("无法为 %s 生成唯一 ID", e.Dir)
		}
		used[id] = e.Dir

		rel, relErr := filepath.Rel(root, e.Dir)
		if relErr != nil {
			rel = e.Dir
		}
		items = append(items, importItem{
			Entry:   e,
			RelPath: filepath.ToSlash(rel),
			Title:   title,
			Status:  status,
			Created: created,
			ID:      id,
		})
	}
	sort.Slice(items, func(i, j int) bool {
		if items[i].Entry.Bucket != items[j].Entry.Bucket {
			return items[i].Entry.Bucket < items[j].Entry.Bucket
		}
		return items[i].Entry.Dir < items[j].Entry.Dir
	})
	return items, skipped, existing, nil
}

// chooseID 按 8/10/12 位依次尝试，返回未被占用的 ID；全部冲突返回空串。
func chooseID(batch, title string, created time.Time, used map[string]string) string {
	for _, size := range []int{importIDSize, 10, 12} {
		id := hashID(batch, title, created, size)
		if dir, ok := used[id]; !ok || dir == "" {
			return id
		}
	}
	return ""
}

// hashID 生成 `<批次>-<hex>`；哈希输入含创建时间，避免同名条目重复。
func hashID(batch, title string, created time.Time, size int) string {
	sum := sha256.Sum256([]byte(batch + "\x00" + title + "\x00" + created.UTC().Format(time.RFC3339Nano)))
	hexStr := hex.EncodeToString(sum[:])
	if size > len(hexStr) {
		size = len(hexStr)
	}
	return batch + "-" + hexStr[:size]
}

// metaFor 把导入计划转成 meta.json 内容。
func metaFor(it importItem, owner string) *contract.Meta {
	created := it.Created.In(time.Local).Format(time.RFC3339)
	extra, _ := json.Marshal(map[string]string{"created_at": created})
	return &contract.Meta{
		SchemaVersion: contract.SchemaVersion,
		ID:            it.ID,
		Title:         it.Title,
		Batch:         it.Entry.Bucket,
		Status:        it.Status,
		Owner:         owner,
		Path:          it.RelPath,
		Extra:         extra,
	}
}
