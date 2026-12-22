# -*- coding: utf-8 -*-
"""埋点：通道/降级/外部调用上下文 + SQLite 查询索引。

设计（2026-12-15）：
- **JSONL 是主**（`~/.cache/ledgerloom/calls/<day>.jsonl`，append-only，证据可回溯）；
- **SQLite 是索引**（`~/.cache/ledgerloom/telemetry.db`，可随时从 JSONL 重建）；
- 埋点失败绝不影响命令本身。

进程内上下文用 `note()` 记录，`snapshot()` 由 CLI 在退出时取走：
    telemetry.note(channel="c1", ext=2)
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from pathlib import Path

DB_PATH = Path(os.path.expanduser(
    os.getenv("LEDGERLOOM_TELEMETRY_DB", "~/.cache/ledgerloom/telemetry.db")))
ENABLED = os.getenv("LEDGERLOOM_TELEMETRY", "1") not in ("0", "off", "false")

_ctx = {"channel": "", "fallback": False, "ext_calls": 0}

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls(
  id        TEXT PRIMARY KEY,
  ts        INTEGER NOT NULL,
  run_id    TEXT,
  workflow_run_id TEXT,
  trace_id  TEXT,
  span_id   TEXT,
  script    TEXT,
  command   TEXT,
  group_name TEXT,
  channel   TEXT,
  fallback  INTEGER DEFAULT 0,
  ext_calls INTEGER DEFAULT 0,
  class     TEXT,
  quota_ms  INTEGER DEFAULT 0,
  needs_json TEXT DEFAULT '{}',
  elapsed_ms INTEGER DEFAULT 0,
  queue_ms  INTEGER DEFAULT 0,
  state     TEXT,
  exit_code INTEGER DEFAULT 0,
  error     TEXT
);
CREATE INDEX IF NOT EXISTS idx_calls_ts ON calls(ts);
CREATE INDEX IF NOT EXISTS idx_calls_cmd ON calls(command);
"""


# ------------------------------------------------------------------ 进程内上下文
def reset() -> None:
    _ctx.update({"channel": "", "fallback": False, "ext_calls": 0})


def note(channel: str = "", fallback: bool | None = None, ext: int = 0) -> None:
    """记一次通道/降级/外部调用；多次调用取“最好”的通道（c1 优于 c3）。"""
    if not ENABLED:
        return
    if channel:
        rank = {"c1": 0, "c2": 1, "c3": 2, "cdp": 1, "dry-run": 3}
        cur = _ctx.get("channel") or ""
        if not cur or rank.get(channel, 9) < rank.get(cur, 9):
            _ctx["channel"] = channel
    if fallback is not None:
        _ctx["fallback"] = _ctx["fallback"] or bool(fallback)
    if ext:
        _ctx["ext_calls"] += int(ext)


def snapshot() -> dict:
    return dict(_ctx)


# ------------------------------------------------------------------ SQLite 索引
def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB_PATH), timeout=5)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    # 老库迁移：CREATE TABLE IF NOT EXISTS 不会补列，这里显式对齐
    have = {row[1] for row in c.execute("PRAGMA table_info(calls)")}
    for col, ddl in (("class", "TEXT"), ("quota_ms", "INTEGER DEFAULT 0"),
                     ("needs_json", "TEXT DEFAULT '{}'"),
                     ("workflow_run_id", "TEXT"), ("trace_id", "TEXT"), ("span_id", "TEXT")):
        if col not in have:
            c.execute(f"ALTER TABLE calls ADD COLUMN {col} {ddl}")
    c.commit()
    return c


def index(rec: dict) -> None:
    """把一条 JSONL 记录写进索引；失败静默（埋点不能影响主流程）。"""
    if not ENABLED or not rec:
        return
    try:
        cid = f"{rec.get('ts')}-{rec.get('pid')}-{rec.get('callId')}"
        with _conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO calls(id,ts,run_id,workflow_run_id,trace_id,span_id,script,command,group_name,channel,"
                "fallback,ext_calls,class,quota_ms,needs_json,elapsed_ms,queue_ms,state,"
                "exit_code,error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, int(rec.get("ts") or 0), rec.get("runId", ""), rec.get("workflowRunId", ""),
                 rec.get("traceId", ""), rec.get("spanId", ""), rec.get("script", ""),
                 rec.get("command", ""), rec.get("group", ""), rec.get("channel", ""),
                 1 if rec.get("fallback") else 0, int(rec.get("extCalls") or 0),
                 rec.get("class", ""), int(rec.get("quotaMs") or 0),
                 json.dumps(rec.get("needs") or {}, ensure_ascii=False),
                 int(rec.get("clockMs") or 0), int(rec.get("queueMs") or 0),
                 rec.get("state", ""), int(rec.get("exitCode") or 0),
                 (rec.get("error") or "")[:300]))
    except (sqlite3.Error, OSError):
        pass


def _rows(*, run: str = "", since_ts: int = 0, command: str = "") -> list[sqlite3.Row]:
    sql = "SELECT * FROM calls WHERE ts >= ?"
    args: list = [int(since_ts)]
    if run:
        sql += " AND run_id = ?"; args.append(run)
    if command:
        sql += " AND command = ?"; args.append(command)
    with _conn() as c:
        return list(c.execute(sql, args))


def _pct(vals: list[int], p: float) -> int:
    """最近秩法：p50(4 个值) = 第 2 小，p95 = 最大。"""
    if not vals:
        return 0
    vals = sorted(vals)
    k = max(1, math.ceil(p / 100 * len(vals))) - 1
    return vals[min(k, len(vals) - 1)]


def summary(*, by: str = "command", run: str = "", since_ts: int = 0) -> dict:
    """按 command / channel / group 聚合：次数、失败、均值、p50/p95、max、降级数。"""
    key = {"command": "command", "channel": "channel", "group": "group_name"}.get(by, "command")
    rows = _rows(run=run, since_ts=since_ts)
    buckets: dict[str, dict] = {}
    for r in rows:
        k = r[key] or "(unknown)"
        b = buckets.setdefault(k, {"calls": 0, "failed": 0, "fallbacks": 0,
                                   "extCalls": 0, "ms": []})
        b["calls"] += 1
        b["ms"].append(int(r["elapsed_ms"] or 0))
        b["extCalls"] += int(r["ext_calls"] or 0)
        if int(r["exit_code"] or 0) != 0 or r["state"] in ("failed", "blocked"):
            b["failed"] += 1
        if int(r["fallback"] or 0):
            b["fallbacks"] += 1
    items = []
    for k, b in buckets.items():
        ms = b.pop("ms")
        items.append({"key": k, **b, "avgMs": int(sum(ms) / max(len(ms), 1)),
                      "p50Ms": _pct(ms, 50), "p95Ms": _pct(ms, 95),
                      "maxMs": max(ms) if ms else 0})
    items.sort(key=lambda x: -x["calls"])
    return {"by": by, "calls": len(rows), "items": items}


def rebuild(jsonl_paths: list[str]) -> int:
    """从 JSONL 重建索引，返回导入条数。"""
    n = 0
    for p in jsonl_paths:
        path = Path(p)
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            index(rec)
            n += 1
    return n


def prune(days: int = 14) -> int:
    cutoff = int((time.time() - days * 86400) * 1000)
    try:
        with _conn() as c:
            cur = c.execute("DELETE FROM calls WHERE ts < ?", (cutoff,))
            return cur.rowcount or 0
    except (sqlite3.Error, OSError):
        return 0
