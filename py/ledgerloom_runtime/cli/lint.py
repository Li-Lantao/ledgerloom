# -*- coding: utf-8 -*-
"""lint 命令 surface：需求脚本静态体检。"""
from __future__ import annotations

from cli import common
from contracts import Result
from services import script_lint


def run(a) -> int:
    if getattr(a, "target", "") == "configs":
        return common.emit(script_lint.run_configs(
            getattr(a, "root", ""),
            include_archive=bool(getattr(a, "include_archive", False))), a)
    if getattr(a, "target", "") != "scripts":
        return common.emit(Result.failed("lint", error={
            "kind": "usage", "message": "用法: ledgerloom_runtime lint scripts --root <dir> [--max-waits N]"}), a)
    res = script_lint.run(getattr(a, "root", ""),
                          max_waits=getattr(a, "max_waits", 0),
                          only=getattr(a, "only", "") or "",
                          include_archive=bool(getattr(a, "include_archive", False)))
    return common.emit(res, a)
