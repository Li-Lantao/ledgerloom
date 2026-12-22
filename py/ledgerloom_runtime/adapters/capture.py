# -*- coding: utf-8 -*-
"""迁移期：捕获旧脚本 stdout 并解析 JSON。"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout


def capture(fn, *args, **kwargs):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = fn(*args, **kwargs)
    text = buf.getvalue()
    data = None
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start:end + 1])
        except Exception:  # noqa: BLE001
            data = None
    return {"returncode": rc, "stdout": text, "data": data}
