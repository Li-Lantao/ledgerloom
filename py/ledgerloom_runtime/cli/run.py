# -*- coding: utf-8 -*-
"""run 命令 surface：受管执行需求脚本（一次运行 = 一份可复跑证据）。"""
from __future__ import annotations

from cli import common
from contracts import Result
from services import script_run


def run(a) -> int:
    res = script_run.run(
        a.script, getattr(a, "extra", []) or [],
        evidence_dir=getattr(a, "evidence_dir", "") or "",
        timeout=getattr(a, "timeout", script_run.DEFAULT_TIMEOUT),
        cwd=getattr(a, "cwd", "") or "",
        out=getattr(a, "out", "") or "",
    )
    return common.emit(res, a)
