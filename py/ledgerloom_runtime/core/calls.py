# -*- coding: utf-8 -*-
"""调用索引：每次底层能力调用记一条，落在 run 证据目录或全局缓存。

定位（架构 v2）：ledgerloom_runtime 的第三个职责——**调用索引管理**。
脚本可以自由 import、自由编排，但每一次碰外部系统的调用都从这里过一手，
于是“谁在何时打了哪个站点多少次、哪里慢、哪条失败”始终可查。

落盘位置：
1. `$LG_RUN_DIR/calls.jsonl`（受管执行 `ledgerloom_runtime run` 时）
2. `~/.cache/ledgerloom/calls/<YYYY-MM-DD>.jsonl`（直接跑脚本时）
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import uuid
from pathlib import Path

CACHE = Path(os.path.expanduser(os.getenv("LEDGERLOOM_CALLS_DIR", "~/.cache/ledgerloom/calls")))
RUN_DIR_ENV = "LG_RUN_DIR"
RUN_ID_ENV = "LG_RUN_ID"
WORKFLOW_RUN_ENV = "LG_WORKFLOW_RUN_ID"
SCRIPT_ENV = "LG_SCRIPT"


def run_id() -> str:
    return os.getenv(RUN_ID_ENV, "")


def workflow_run_id() -> str:
    return os.getenv(WORKFLOW_RUN_ENV, "")


def trace_context() -> tuple[str, str]:
    """读取 W3C traceparent（00-<trace>-<span>-flags）或显式 LG_TRACE_ID/LG_SPAN_ID。"""
    tp = os.getenv("TRACEPARENT", "").strip()
    if tp:
        parts = tp.split("-")
        if len(parts) >= 4 and len(parts[1]) == 32 and len(parts[2]) == 16:
            return parts[1], parts[2]
    return os.getenv("LG_TRACE_ID", ""), os.getenv("LG_SPAN_ID", "")


def script_name() -> str:
    return os.getenv(SCRIPT_ENV, "")


def index_path(ts: float | None = None) -> Path:
    run_dir = os.getenv(RUN_DIR_ENV, "")
    if run_dir:
        return Path(run_dir) / "calls.jsonl"
    day = _dt.date.fromtimestamp(ts or __import__("time").time()).strftime("%Y-%m-%d")
    return CACHE / f"{day}.jsonl"


SECRET_FLAGS = {"--payload", "--payload-file", "--sql", "--data", "--json", "--body",
                "--param", "--password", "--token", "--cookie", "--header"}


def redact_argv(argv: list[str]) -> list[str]:
    """敏感参数只留长度+短哈希，避免明文（payload/sql/token）落盘。"""
    out, skip = [], False
    for i, a in enumerate(argv):
        if skip:
            skip = False
            continue
        if a in SECRET_FLAGS and i + 1 < len(argv):
            import hashlib
            v = argv[i + 1]
            h = hashlib.sha1(v.encode("utf-8", "replace")).hexdigest()[:8]
            out.append(f"{a}=<redacted:{len(v)}B:{h}>")
            skip = True
            continue
        if any(a.startswith(f + "=") for f in SECRET_FLAGS):
            k, v = a.split("=", 1)
            import hashlib
            h = hashlib.sha1(v.encode("utf-8", "replace")).hexdigest()[:8]
            out.append(f"{k}=<redacted:{len(v)}B:{h}>")
            continue
        out.append(a)
    return out


def record(*, argv: list[str], cls: str = "", needs: dict | None = None,
           elapsed_ms: int = 0, state: str = "", exit_code: int = 0,
           error: str = "", queue_ms: int = 0, quota_ms: int = 0,
           quota: dict | None = None, command: str = "", group: str = "",
           channel: str = "", fallback: bool = False, ext_calls: int = 0) -> dict:
    """记录一次调用；失败不抛（索引不能影响主流程）。"""
    import time
    rec = {
        "ts": int(time.time() * 1000),
        "runId": run_id(),
        "workflowRunId": workflow_run_id(),
        "traceId": trace_context()[0],
        "spanId": trace_context()[1],
        "script": script_name(),
        "callId": uuid.uuid4().hex[:8],
        "argv": redact_argv(list(argv))[:8],
        "command": command,
        "group": group,
        "channel": channel,
        "fallback": bool(fallback),
        "extCalls": int(ext_calls),
        "class": cls,
        "needs": needs or {},
        "clockMs": int(elapsed_ms),
        "queueMs": int(queue_ms),
        "quotaMs": int(quota_ms),
        "quota": quota or {},
        "state": state,
        "exitCode": int(exit_code),
        "error": (error or "")[:300],
        "pid": os.getpid(),
    }
    try:
        p = index_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return rec


def _files(run: str = "", day: str = "") -> list[Path]:
    if not run and not day:
        # 默认“当前 run”：受管执行时只看本次索引，不混入全局缓存
        cur = os.getenv(RUN_DIR_ENV, "")
        if cur and (Path(cur) / "calls.jsonl").is_file():
            return [Path(cur) / "calls.jsonl"]
    if run:
        # run 目录可能在任意需求的 var/runs 下：先查 $LG_RUN_DIR，再扫工作区
        d = os.getenv(RUN_DIR_ENV, "")
        if d and Path(d).name == run:
            return [Path(d) / "calls.jsonl"]
        root = Path(os.path.expanduser("~/LedgerLoom/projects"))
        if root.is_dir():
            return sorted(root.glob(f"*/**/var/runs/{run}/calls.jsonl"))
        return []
    if day:
        return [CACHE / f"{day}.jsonl"]
    return sorted(CACHE.glob("*.jsonl"))


def read(*, run: str = "", day: str = "", cls: str = "", slow: int = 0,
         state: str = "", limit: int = 200) -> list[dict]:
    """读取调用索引；按时间倒序返回。"""
    out: list[dict] = []
    seq = 0
    for p in _files(run, day):
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if cls and rec.get("class") != cls:
                        continue
                    if state and rec.get("state") != state:
                        continue
                    if slow and int(rec.get("clockMs") or 0) < slow:
                        continue
                    rec["_file"] = str(p)
                    rec["_seq"] = seq
                    seq += 1
                    out.append(rec)
        except OSError:
            continue
    # 同一毫秒内按写入顺序（后写在前）；跨文件按 ts
    out.sort(key=lambda r: (r.get("ts", 0), r.get("_seq", 0)), reverse=True)
    for r in out:
        r.pop("_seq", None)
    return out[:limit]


def summary(*, run: str = "", day: str = "") -> dict:
    recs = read(run=run, day=day, limit=10**6)
    by_class: dict[str, dict] = {}
    for r in recs:
        c = r.get("class") or "unknown"
        s = by_class.setdefault(c, {"calls": 0, "failed": 0, "totalMs": 0, "maxMs": 0,
                                    "queueMs": 0})
        s["calls"] += 1
        s["totalMs"] += int(r.get("clockMs") or 0)
        s["queueMs"] += int(r.get("queueMs") or 0)
        s["maxMs"] = max(s["maxMs"], int(r.get("clockMs") or 0))
        if int(r.get("exitCode") or 0) != 0 or r.get("state") in ("failed", "blocked"):
            s["failed"] += 1
    # 失败原因聚合：没有它，事后只能看到"失败"两个字
    errs: dict[str, int] = {}
    for r in recs:
        if int(r.get("exitCode") or 0) == 0:
            continue
        msg = (r.get("error") or "").strip() or "(未记录原因)"
        errs[msg[:120]] = errs.get(msg[:120], 0) + 1
    top_errors = sorted(errs.items(), key=lambda kv: -kv[1])[:8]
    return {"calls": len(recs), "byClass": by_class,
            "topErrors": [{"error": k, "count": v} for k, v in top_errors]}


def rate(*, run: str = "", day: str = "") -> dict:
    """按 class 统计每分钟调用数与峰值（判断循环轰炸/配额是否该收紧）。"""
    recs = read(run=run, day=day, limit=10**6)
    buckets: dict[str, dict[int, int]] = {}
    for r in recs:
        c = r.get("class") or "unknown"
        minute = int(r.get("ts") or 0) // 60000
        buckets.setdefault(c, {})
        buckets[c][minute] = buckets[c].get(minute, 0) + 1
    out = {}
    for c, m in buckets.items():
        counts = list(m.values())
        peak_min = max(m, key=lambda k: m[k])
        out[c] = {
            "minutes": len(counts),
            "avgPerMin": round(sum(counts) / max(len(counts), 1), 1),
            "peakPerMin": max(counts),
            "peakAt": _dt.datetime.fromtimestamp(peak_min * 60).strftime("%Y-%m-%d %H:%M"),
            "quotaMs": sum(int(r.get("quotaMs") or 0) for r in recs if r.get("class") == c),
        }
    return {"classes": out}
