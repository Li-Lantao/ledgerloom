#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统/页面 profile 加载。

目录约定：
    <profile_root>/<system>/system.json
    <profile_root>/<system>/pages/*.json
"""
from __future__ import annotations

import json
import os
from pathlib import Path


class ProfileNotFound(FileNotFoundError):
    pass


def roots() -> list[Path]:
    """profile 根：显式 env → 工作区/核心配置 → 已启用扩展包贡献的资产。"""
    env = os.getenv("PAGEOPS_PROFILE_ROOT", "").strip()
    if env:
        return [Path(env).expanduser()]
    from core import extensions
    out = extensions.asset_dirs("page-profiles")
    return out or [os.path.join(os.path.dirname(__file__), "..", "config", "page-profiles")]


def default_root() -> Path:
    return roots()[0]


_RAW = {
    "schema": 1,
    "name": "raw",
    "envs": {"prod": ""},
    "auth": {"type": "none"},
    "browser": {"channel": "chrome", "headless": True, "viewport": [1900, 1000],
                "ignore_https_errors": True},
    "pages": {"raw": {"route": "", "title": "原始页面（无 profile）"}},
}



def load_system(system: str, root: str | Path | None = None):
    if system == "raw":
        return _RAW, _RAW["pages"]
    bases = [Path(root).expanduser()] if root else roots()
    sysfile = None
    sysdir = None
    for base in bases:
        cand_dir = base / system
        cand = cand_dir / "system.json"
        if cand.is_file():
            sysdir, sysfile = cand_dir, cand
            break
    if sysfile is None:
        raise ProfileNotFound(f"缺少 system profile: {system}（已查 {[str(b) for b in bases]}）")
    system_spec = json.loads(sysfile.read_text(encoding="utf-8"))
    pages = {}
    pagedir = sysdir / "pages"
    for f in sorted(pagedir.glob("*.json")) if pagedir.is_dir() else []:
        spec = json.loads(f.read_text(encoding="utf-8"))
        name = spec.get("name") or f.stem
        pages[name] = spec
    if not pages:
        raise ProfileNotFound(f"没有页面 profile: {pagedir}")
    return system_spec, pages


def load_system_raw() -> tuple[dict, dict]:
    """raw 系统：只做导航与页内操作，不依赖任何 profile。"""
    return _RAW, _RAW["pages"]

def env_target(system_spec: dict, env: str = "") -> dict:
    """取某环境的基址配置：支持 `"prod": "http://x"` 与 `"prod": {"base_url": ..., "path_prefix": ...}` 两种写法。"""
    envs = system_spec.get("envs") or {}
    if not env:
        env = next(iter(envs), "prod")
    val = envs.get(env)
    if val is None:
        return {}
    if isinstance(val, str):
        return {"base_url": val.rstrip("/"), "path_prefix": "", "env": env}
    out = dict(val)
    out["base_url"] = (out.get("base_url") or "").rstrip("/")
    out.setdefault("path_prefix", "")
    out["env"] = env
    return out
