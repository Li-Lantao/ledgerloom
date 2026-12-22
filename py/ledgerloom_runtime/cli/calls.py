# -*- coding: utf-8 -*-
"""calls surface：查询调用索引（谁在何时打了什么、哪里慢、哪条失败）。"""
from __future__ import annotations

from cli import common
from contracts import Result
from core import calls, telemetry


def run(a) -> int:
    if getattr(a, "rate", False):
        data = calls.rate(run=getattr(a, "run", "") or "", day=getattr(a, "day", "") or "")
        return common.emit(Result.completed("calls.rate", data=data), a)
    if getattr(a, "rebuild", False):
        import glob
        paths = sorted(glob.glob(str(calls.CACHE / "*.jsonl")))
        n = telemetry.rebuild(paths)
        return common.emit(Result.completed("calls.rebuild",
                                            data={"imported": n, "db": str(telemetry.DB_PATH)}), a)
    if getattr(a, "prune", 0):
        n = telemetry.prune(int(a.prune))
        return common.emit(Result.completed("calls.prune",
                                            data={"deleted": n, "days": int(a.prune),
                                                  "db": str(telemetry.DB_PATH)}), a)
    if getattr(a, "summary", False):
        by = getattr(a, "by", "command") or "command"
        try:
            data = telemetry.summary(by=by, run=getattr(a, "run", "") or "")
            data["source"] = "sqlite"
        except Exception:  # noqa: BLE001  DB 不可用时回落到 JSONL
            data = calls.summary(run=getattr(a, "run", "") or "", day=getattr(a, "day", "") or "")
            data["source"] = "jsonl"
            data["by"] = "class"
        return common.emit(Result.completed("calls.summary", data=data), a)
    recs = calls.read(run=getattr(a, "run", "") or "", day=getattr(a, "day", "") or "",
                      cls=getattr(a, "cls", "") or "", slow=int(getattr(a, "slow", 0) or 0),
                      state=getattr(a, "state", "") or "", limit=int(getattr(a, "limit", 200)))
    data = {"count": len(recs), "calls": recs}
    return common.emit(Result.completed("calls.list", data=data), a)
