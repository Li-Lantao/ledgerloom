# -*- coding: utf-8 -*-
"""配置根解析：基线随包分发，工作区可覆盖，末尾可显式指定。

顺序（前者优先）：
1. `$LG_CONFIG`                         单机/实验
2. `$LEDGERLOOM_WORKSPACE/config`            工作区覆盖（默认 `~/LedgerLoom/config`）
3. `<安装目录>/config`                    随包基线（制品内）
4. `py/ledgerloom_runtime/config`                   源码仓基线（开发态）

安装目录按本文件位置反推：`<root>/py/ledgerloom_runtime/core/ledgerloomconfig.py` → `<root>`。
"""
from __future__ import annotations

import os
from pathlib import Path

PKG_CONFIG = Path(__file__).resolve().parent.parent / "config"      # py/ledgerloom_runtime/config
_ROOT = Path(__file__).resolve().parents[3]                          # <安装目录> 或 源码仓根


def workspace() -> Path:
    env = os.environ.get("LEDGERLOOM_WORKSPACE", "").strip()
    return Path(env).expanduser() if env else Path(os.path.expanduser("~/LedgerLoom"))


def candidates() -> list[Path]:
    out: list[Path] = []
    explicit = os.environ.get("LG_CONFIG", "").strip()
    if explicit:
        out.append(Path(explicit).expanduser())
    out.append(workspace() / "config")
    out.append(_ROOT / "config")
    out.append(PKG_CONFIG)
    return out


def resolve(rel: str) -> Path | None:
    """按顺序找 `rel`（如 page-profiles），返回第一个存在的目录；都没有则 None。"""
    for base in candidates():
        p = base / rel
        if p.exists():
            return p
    return None


def chain(rel: str = "") -> list[str]:
    """展示解析链（调试/`ledgerloom_runtime resources` 用）。"""
    return [str(b / rel) if rel else str(b) for b in candidates()]
