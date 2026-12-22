# -*- coding: utf-8 -*-
"""浏览器 CDP 命令 surface。"""
from __future__ import annotations

import json

from cli import common
from contracts import Result


def run(a) -> int:
    from adapters import cdp_ops
    cap = cdp_ops.run(a.url, a.js, a.js_file, a.shot, a.wait, a.settle)
    data = cap.get("data") or {"stdout": cap.get("stdout", "")}
    cmd = f"{getattr(a, 'group', 'page')}.cdp"
    if cap.get("returncode") not in (0, None):
        res = Result.failed(cmd, data=data,
                            error={"kind": "cdp", "message": cap.get("stdout", "")[-300:]})
    else:
        res = Result.completed(cmd, data=data,
                               response={"stdout": cap.get("stdout", "")[-1000:]})
    return common.emit(res, a)
