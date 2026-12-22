package db

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"time"
)

// Requirement 是 requirements 表的投影（固定字段；灵活字段留在 meta.json）。
type Requirement struct {
	ID        string
	Title     string
	Batch     string
	Status    string
	Owner     string
	Priority  string
	Domain    []string
	Path      string // 相对部署目录
	MetaPath  string // 相对需求目录
	MetaHash  string // sha256 前 16 位
	UpdatedAt string
}

// Assoc 是影响面关联（req ↔ 系统元素）。
type Assoc struct {
	ReqID string
	Kind  string // app|page|api|table|topic|channel
	Value string
}

// Doc 是文档/素材投影。
type Doc struct {
	ReqID      string
	Title      string
	Kind       string
	URL        string
	Local      string
	Caption    string
	ExportedAt string
}

// Run 是一次执行记录。
type Run struct {
	RunID    string
	ReqID    string
	At       string
	Task     string
	Summary  string
	Manifest string
}

// CaseStats 是用例统计。
type CaseStats struct {
	ReqID   string
	File    string
	Total   int
	Pass    int
	Observe int
	Blocked int
	Todo    int
}

// Report 是一份报告路径。
type Report struct {
	ReqID string
	Path  string
}

// Event 是审计事件（只存本地，可丢）。
type Event struct {
	At     string
	ReqID  string
	Action string
	Detail string
}

// Snapshot 是一次全量索引的内容；sync 用它整体替换库内数据。
type Snapshot struct {
	Requirements []Requirement
	Assoc        []Assoc
	Docs         []Doc
	Runs         []Run
	Cases        []CaseStats
	Reports      []Report
}

// ReplaceAll 在单个事务内清空并重灌全部派生表（全量重建，7ms 级）。
func (d *DB) ReplaceAll(ctx context.Context, s Snapshot) error {
	tx, err := d.sql.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback() }()

	for _, table := range []string{"requirements", "assoc", "docs", "runs", "cases", "reports"} {
		if _, err := tx.ExecContext(ctx, "DELETE FROM "+table); err != nil {
			return fmt.Errorf("清空 %s: %w", table, err)
		}
	}

	if err := insertRows(ctx, tx, `INSERT INTO requirements
		(id, title, batch, status, owner, priority, domain, path, meta_path, meta_hash, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		s.Requirements, func(stmt *sql.Stmt, r Requirement) error {
			domain, err := json.Marshal(r.Domain)
			if err != nil {
				return err
			}
			_, err = stmt.ExecContext(ctx, r.ID, r.Title, r.Batch, r.Status, r.Owner,
				r.Priority, string(domain), r.Path, r.MetaPath, r.MetaHash, r.UpdatedAt)
			return err
		}); err != nil {
		return err
	}

	if err := insertRows(ctx, tx, `INSERT INTO assoc(req_id, kind, value) VALUES (?, ?, ?)`,
		s.Assoc, func(stmt *sql.Stmt, a Assoc) error {
			_, err := stmt.ExecContext(ctx, a.ReqID, a.Kind, a.Value)
			return err
		}); err != nil {
		return err
	}

	if err := insertRows(ctx, tx, `INSERT INTO docs
		(req_id, title, kind, url, local, caption, exported_at) VALUES (?, ?, ?, ?, ?, ?, ?)`,
		s.Docs, func(stmt *sql.Stmt, doc Doc) error {
			_, err := stmt.ExecContext(ctx, doc.ReqID, doc.Title, doc.Kind, doc.URL,
				doc.Local, doc.Caption, doc.ExportedAt)
			return err
		}); err != nil {
		return err
	}

	if err := insertRows(ctx, tx, `INSERT INTO runs(run_id, req_id, at, task, summary, manifest)
		VALUES (?, ?, ?, ?, ?, ?)`,
		s.Runs, func(stmt *sql.Stmt, r Run) error {
			_, err := stmt.ExecContext(ctx, r.RunID, r.ReqID, r.At, r.Task, r.Summary, r.Manifest)
			return err
		}); err != nil {
		return err
	}

	if err := insertRows(ctx, tx, `INSERT INTO cases
		(req_id, file, total, pass, observe, blocked, todo) VALUES (?, ?, ?, ?, ?, ?, ?)`,
		s.Cases, func(stmt *sql.Stmt, c CaseStats) error {
			_, err := stmt.ExecContext(ctx, c.ReqID, c.File, c.Total, c.Pass, c.Observe, c.Blocked, c.Todo)
			return err
		}); err != nil {
		return err
	}

	if err := insertRows(ctx, tx, `INSERT INTO reports(req_id, path) VALUES (?, ?)`,
		s.Reports, func(stmt *sql.Stmt, r Report) error {
			_, err := stmt.ExecContext(ctx, r.ReqID, r.Path)
			return err
		}); err != nil {
		return err
	}

	return tx.Commit()
}

func insertRows[T any](ctx context.Context, tx *sql.Tx, query string, rows []T, bind func(*sql.Stmt, T) error) error {
	if len(rows) == 0 {
		return nil
	}
	stmt, err := tx.PrepareContext(ctx, query)
	if err != nil {
		return err
	}
	defer func() { _ = stmt.Close() }()
	for _, row := range rows {
		if err := bind(stmt, row); err != nil {
			return err
		}
	}
	return nil
}

// Requirements 返回全部需求，按批次 + ID 排序。
func (d *DB) Requirements(ctx context.Context) ([]Requirement, error) {
	rows, err := d.sql.QueryContext(ctx, `SELECT id, title, batch, status,
		COALESCE(owner, ''), COALESCE(priority, ''), COALESCE(domain, ''), path,
		COALESCE(meta_path, ''), COALESCE(meta_hash, ''), COALESCE(updated_at, '')
		FROM requirements ORDER BY batch, id`)
	if err != nil {
		return nil, err
	}
	defer func() { _ = rows.Close() }()
	var out []Requirement
	for rows.Next() {
		var r Requirement
		var domain string
		if err := rows.Scan(&r.ID, &r.Title, &r.Batch, &r.Status, &r.Owner, &r.Priority,
			&domain, &r.Path, &r.MetaPath, &r.MetaHash, &r.UpdatedAt); err != nil {
			return nil, err
		}
		if domain != "" {
			if err := json.Unmarshal([]byte(domain), &r.Domain); err != nil {
				return nil, fmt.Errorf("需求 %s 的 domain 不是 JSON 数组: %w", r.ID, err)
			}
		}
		out = append(out, r)
	}
	return out, rows.Err()
}

// Requirement 按 ID 查单条；不存在时返回 (zero, false, nil)。
func (d *DB) Requirement(ctx context.Context, id string) (Requirement, bool, error) {
	rows, err := d.sql.QueryContext(ctx, `SELECT id, title, batch, status,
		COALESCE(owner, ''), COALESCE(priority, ''), COALESCE(domain, ''), path,
		COALESCE(meta_path, ''), COALESCE(meta_hash, ''), COALESCE(updated_at, '')
		FROM requirements WHERE id = ?`, id)
	if err != nil {
		return Requirement{}, false, err
	}
	defer func() { _ = rows.Close() }()
	if !rows.Next() {
		return Requirement{}, false, rows.Err()
	}
	var r Requirement
	var domain string
	if err := rows.Scan(&r.ID, &r.Title, &r.Batch, &r.Status, &r.Owner, &r.Priority,
		&domain, &r.Path, &r.MetaPath, &r.MetaHash, &r.UpdatedAt); err != nil {
		return Requirement{}, false, err
	}
	if domain != "" {
		if err := json.Unmarshal([]byte(domain), &r.Domain); err != nil {
			return Requirement{}, false, err
		}
	}
	return r, true, nil
}

// Docs 返回某需求的文档投影。
func (d *DB) Docs(ctx context.Context, reqID string) ([]Doc, error) {
	rows, err := d.sql.QueryContext(ctx, `SELECT req_id, title, kind,
		COALESCE(url, ''), COALESCE(local, ''), COALESCE(caption, ''), COALESCE(exported_at, '')
		FROM docs WHERE req_id = ? ORDER BY id`, reqID)
	if err != nil {
		return nil, err
	}
	defer func() { _ = rows.Close() }()
	var out []Doc
	for rows.Next() {
		var doc Doc
		if err := rows.Scan(&doc.ReqID, &doc.Title, &doc.Kind, &doc.URL,
			&doc.Local, &doc.Caption, &doc.ExportedAt); err != nil {
			return nil, err
		}
		out = append(out, doc)
	}
	return out, rows.Err()
}

// Impact 返回命中某关联元素的需求 ID（影响面分析）。
func (d *DB) Impact(ctx context.Context, kind, value string) ([]string, error) {
	rows, err := d.sql.QueryContext(ctx, `SELECT req_id FROM assoc
		WHERE kind = ? AND value = ? ORDER BY req_id`, kind, value)
	if err != nil {
		return nil, err
	}
	defer func() { _ = rows.Close() }()
	var out []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return nil, err
		}
		out = append(out, id)
	}
	return out, rows.Err()
}

// Runs 返回某需求的执行记录，按时间倒序；limit<=0 表示不限。
func (d *DB) Runs(ctx context.Context, reqID string, limit int) ([]Run, error) {
	query := `SELECT run_id, req_id, COALESCE(at, ''), COALESCE(task, ''),
		COALESCE(summary, ''), COALESCE(manifest, '') FROM runs WHERE req_id = ? ORDER BY at DESC, run_id DESC`
	args := []any{reqID}
	if limit > 0 {
		query += ` LIMIT ?`
		args = append(args, limit)
	}
	rows, err := d.sql.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer func() { _ = rows.Close() }()
	var out []Run
	for rows.Next() {
		var r Run
		if err := rows.Scan(&r.RunID, &r.ReqID, &r.At, &r.Task, &r.Summary, &r.Manifest); err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	return out, rows.Err()
}

// Case 返回某需求的用例统计；不存在时 ok=false。
func (d *DB) Case(ctx context.Context, reqID string) (CaseStats, bool, error) {
	var c CaseStats
	err := d.sql.QueryRowContext(ctx, `SELECT req_id, COALESCE(file, ''), total, pass,
		observe, blocked, todo FROM cases WHERE req_id = ?`, reqID).
		Scan(&c.ReqID, &c.File, &c.Total, &c.Pass, &c.Observe, &c.Blocked, &c.Todo)
	if err == sql.ErrNoRows {
		return CaseStats{}, false, nil
	}
	if err != nil {
		return CaseStats{}, false, err
	}
	return c, true, nil
}

// Reports 返回某需求的报告路径。
func (d *DB) Reports(ctx context.Context, reqID string) ([]string, error) {
	rows, err := d.sql.QueryContext(ctx, `SELECT path FROM reports WHERE req_id = ? ORDER BY path`, reqID)
	if err != nil {
		return nil, err
	}
	defer func() { _ = rows.Close() }()
	var out []string
	for rows.Next() {
		var p string
		if err := rows.Scan(&p); err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

// AppendEvent 追加一条审计事件；At 为空时取当前时间。
func (d *DB) AppendEvent(ctx context.Context, e Event) error {
	if e.At == "" {
		e.At = time.Now().Format(time.RFC3339)
	}
	_, err := d.sql.ExecContext(ctx,
		`INSERT INTO events(at, req_id, action, detail) VALUES (?, ?, ?, ?)`,
		e.At, e.ReqID, e.Action, e.Detail)
	return err
}

// Events 返回最近的事件（倒序）；limit<=0 时默认 20 条。
func (d *DB) Events(ctx context.Context, limit int) ([]Event, error) {
	if limit <= 0 {
		limit = 20
	}
	rows, err := d.sql.QueryContext(ctx, `SELECT COALESCE(at, ''), COALESCE(req_id, ''),
		action, COALESCE(detail, '') FROM events ORDER BY id DESC LIMIT ?`, limit)
	if err != nil {
		return nil, err
	}
	defer func() { _ = rows.Close() }()
	var out []Event
	for rows.Next() {
		var e Event
		if err := rows.Scan(&e.At, &e.ReqID, &e.Action, &e.Detail); err != nil {
			return nil, err
		}
		out = append(out, e)
	}
	return out, rows.Err()
}

// StatusCounts 返回按状态聚合的需求数。
func (d *DB) StatusCounts(ctx context.Context) (map[string]int, error) {
	rows, err := d.sql.QueryContext(ctx, `SELECT status, COUNT(*) FROM requirements GROUP BY status`)
	if err != nil {
		return nil, err
	}
	defer func() { _ = rows.Close() }()
	out := map[string]int{}
	for rows.Next() {
		var status string
		var n int
		if err := rows.Scan(&status, &n); err != nil {
			return nil, err
		}
		out[status] = n
	}
	return out, rows.Err()
}
