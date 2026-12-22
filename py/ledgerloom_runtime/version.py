# -*- coding: utf-8 -*-
"""ledgerloom_runtime 版本单一来源（CLI 与信封共用）。

安装/分发包根目录会带 VERSION 文件（由 scripts/dist.sh 写入）；
源码开发态没有该文件时退回开发基线版本。环境变量 LEDGERLOOM_VERSION 可临时覆盖。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

_BASE_VERSION = "1.0.0"


def _resolve() -> str:
    override = os.environ.get("LEDGERLOOM_VERSION", "").strip()
    if override:
        return override
    # 安装态: versions/<ver>/py/ledgerloom_runtime/version.py -> versions/<ver>/VERSION
    # 分发包: ledgerloom-<ver>/py/ledgerloom_runtime/version.py -> ledgerloom-<ver>/VERSION
    for parent in Path(__file__).resolve().parents:
        f = parent / "VERSION"
        if f.is_file():
            try:
                value = f.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if value:
                return value
    # 源码开发态：没有 VERSION 时用 git describe，保证证据版本可追溯
    root = Path(__file__).resolve().parents[2]
    if (root / ".git").exists():
        try:
            out = subprocess.run(
                ["git", "describe", "--tags", "--always", "--dirty"],
                cwd=str(root), capture_output=True, text=True, timeout=2)
            value = (out.stdout or "").strip()
            if out.returncode == 0 and value:
                return value
        except (OSError, subprocess.SubprocessError):
            pass
    return _BASE_VERSION


VERSION = _resolve()
