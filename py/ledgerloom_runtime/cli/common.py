# -*- coding: utf-8 -*-
"""surface 公共件：结果输出、证据、旧命令输出捕获（迁移期）。"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path

from contracts import Result
from version import VERSION


# 最近一次 emit 的错误摘要（供 core.calls 记录失败原因；仅进程内使用）
LAST_ERROR = ""
LAST_COMMAND = ""
LAST_GROUP = ""


def emit(res: Result, a=None, legacy: dict | None = None) -> int:
    global LAST_ERROR, LAST_COMMAND, LAST_GROUP
    LAST_COMMAND = res.command or ""
    LAST_GROUP = getattr(a, "group", "") if a is not None else ""
    err = (res.error or {}) if isinstance(res.error, dict) else {}
    msg = str(err.get("message") or "").strip()
    code = str(err.get("code") or err.get("kind") or "").strip()
    LAST_ERROR = (f"{code}: {msg}" if code and msg else (msg or code))[:300]
    res.tool_version = res.tool_version or VERSION
    d = res.to_dict()
    if legacy:
        d.update(legacy)
    target = getattr(a, "out", "") or "" if a is not None else ""
    if target:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    edir = getattr(a, "evidence_dir", "") or "" if a is not None else ""
    if edir:
        p = Path(edir)
        p.mkdir(parents=True, exist_ok=True)
        result_path = p / "result.json"
        result_path.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        import hashlib
        sha = hashlib.sha256(result_path.read_bytes()).hexdigest()
        manifest = {"command": res.command, "state": res.state.value, "ok": res.ok,
                    "exitCode": res.exit_code, "schemaVersion": "1.0",
                    "fidelity": res.fidelity.to_dict() if res.fidelity else None,
                    "lossy": [x.to_dict() for x in res.lossy],
                    "resultFile": "result.json", "resultSha256": sha,
                    "request": res.request}
        (p / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n",
                                         encoding="utf-8")
        res.evidence = {"dir": str(p), "manifest": str(p / "manifest.json"), "sha256": sha}
    print(json.dumps(res.to_dict() | (legacy or {}), ensure_ascii=False, indent=1))
    return res.exit_code


def capture(fn, *args, **kwargs):
    from adapters.legacy_capture import capture as _capture
    return _capture(fn, *args, **kwargs)
