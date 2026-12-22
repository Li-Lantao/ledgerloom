// Package db 是 LedgerLoom 的派生索引库（SQLite，纯 Go 驱动）。
//
// 定位见 docs/design/storage.md：meta.json / manifest.json 是唯一真源，本包只存
// 「固定字段 + 派生数据」，任何内容都能由 `lg project sync` 全量重建，因此
// `.ledgerloom/ledgerloom.db` 不入库、可随时删除。
package db

import (
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"time"

	_ "modernc.org/sqlite" // 注册 "sqlite" 驱动（免 CGO）
)

// SchemaVersion 是索引库结构版本；结构变更时 +1 并让 sync 全量重建。
const SchemaVersion = 1

// DB 包装一个 SQLite 连接池（单连接，避免 CLI 进程内写竞争）。
type DB struct {
	sql *sql.DB
}

// Open 打开（必要时创建）索引库文件，并设置适合单进程 CLI 的 PRAGMA。
func Open(path string) (*DB, error) {
	if path == "" {
		return nil, fmt.Errorf("db: 路径为空")
	}
	if dir := filepath.Dir(path); dir != "" && dir != "." {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return nil, err
		}
	}
	sqlDB, err := sql.Open("sqlite", path)
	if err != nil {
		return nil, err
	}
	sqlDB.SetMaxOpenConns(1)
	for _, pragma := range []string{
		"PRAGMA journal_mode=WAL",
		"PRAGMA busy_timeout=5000",
		"PRAGMA synchronous=NORMAL",
	} {
		if _, err := sqlDB.Exec(pragma); err != nil {
			_ = sqlDB.Close()
			return nil, fmt.Errorf("%s: %w", pragma, err)
		}
	}
	return &DB{sql: sqlDB}, nil
}

// Close 关闭连接。
func (d *DB) Close() error { return d.sql.Close() }

// Checkpoint 把 WAL 内容合并回主库文件（导出 .db 前调用，避免只拷主文件丢数据）。
func (d *DB) Checkpoint() error {
	_, err := d.sql.Exec("PRAGMA wal_checkpoint(TRUNCATE)")
	return err
}

// SQL 暴露底层连接，供统计/排查类查询使用。
func (d *DB) SQL() *sql.DB { return d.sql }

// Migrate 幂等建表并写入结构版本。
func (d *DB) Migrate() error {
	if _, err := d.sql.Exec(ddl); err != nil {
		return fmt.Errorf("建表: %w", err)
	}
	var n int
	if err := d.sql.QueryRow(`SELECT COUNT(*) FROM schema_info`).Scan(&n); err != nil {
		return err
	}
	if n == 0 {
		_, err := d.sql.Exec(
			`INSERT INTO schema_info(version, applied_at) VALUES(?, ?)`,
			SchemaVersion, time.Now().Format(time.RFC3339),
		)
		return err
	}
	return nil
}

// MigratedVersion 返回库内记录的结构版本。
func (d *DB) MigratedVersion() (int, error) {
	var v int
	err := d.sql.QueryRow(`SELECT version FROM schema_info ORDER BY applied_at DESC LIMIT 1`).Scan(&v)
	return v, err
}

// ddl 与 docs/design/storage.md §三 一致；只存固定字段与投影，灵活字段留在 JSON。
const ddl = `
CREATE TABLE IF NOT EXISTS schema_info(
  version    INTEGER NOT NULL,
  applied_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS requirements(
  id         TEXT PRIMARY KEY,
  title      TEXT NOT NULL,
  batch      TEXT NOT NULL,
  status     TEXT NOT NULL,
  owner      TEXT,
  priority   TEXT,
  domain     TEXT,              -- JSON 数组文本
  path       TEXT NOT NULL,     -- 相对部署目录
  meta_path  TEXT,
  meta_hash  TEXT,              -- sha256 前 16 位，用于新鲜度检测
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS assoc(
  req_id TEXT NOT NULL,
  kind   TEXT NOT NULL,         -- app|page|api|table|topic|channel
  value  TEXT NOT NULL,
  PRIMARY KEY(req_id, kind, value)
);

CREATE TABLE IF NOT EXISTS docs(
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  req_id      TEXT NOT NULL,
  title       TEXT NOT NULL,
  kind        TEXT NOT NULL,
  url         TEXT,
  local       TEXT,
  caption     TEXT,
  exported_at TEXT
);

CREATE TABLE IF NOT EXISTS runs(
  run_id   TEXT PRIMARY KEY,
  req_id   TEXT NOT NULL,
  at       TEXT,
  task     TEXT,
  summary  TEXT,
  manifest TEXT                 -- manifest.json 原文或相对路径
);

CREATE TABLE IF NOT EXISTS cases(
  req_id  TEXT PRIMARY KEY,
  file    TEXT,
  total   INTEGER NOT NULL DEFAULT 0,
  pass    INTEGER NOT NULL DEFAULT 0,
  observe INTEGER NOT NULL DEFAULT 0,
  blocked INTEGER NOT NULL DEFAULT 0,
  todo    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reports(
  req_id TEXT NOT NULL,
  path   TEXT NOT NULL,
  PRIMARY KEY(req_id, path)
);

CREATE TABLE IF NOT EXISTS events(
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  at     TEXT NOT NULL,
  req_id TEXT,
  action TEXT NOT NULL,
  detail TEXT
);

CREATE INDEX IF NOT EXISTS idx_req_batch ON requirements(batch, status);
CREATE INDEX IF NOT EXISTS idx_assoc ON assoc(kind, value);
CREATE INDEX IF NOT EXISTS idx_runs_req ON runs(req_id, at);
CREATE INDEX IF NOT EXISTS idx_docs_req ON docs(req_id);
`
