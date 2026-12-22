# -*- coding: utf-8 -*-
"""资源与限流配置（JSON 驱动）：池与 lint 的唯一真源。

配置来源（后者覆盖前者，深合并）：
1. 内置基线 `py/ledgerloom_runtime/config/resources.json`（随包分发）
2. 工作区覆盖 `$LEDGERLOOM_RESOURCES`（默认 `$LEDGERLOOM_WORKSPACE/config/ledgerloom_runtime/resources.json`，可选）
3. 本机覆盖 `~/.cache/ledgerloom/ledgerloom_runtime/resources.json`（可选）

模型（2026-12-10）：
- 原子层 = 出网调用（http/page/扩展命令）+ 本地计算；
- **不设全局 http 并发上限**：限制的是**对具体站点的并发**（资源名 `site:<host>`）；
- 一条命令声明 (class, 需求向量)，写在 JSON 的 `commands` 里。
"""
from __future__ import annotations

import json
import os
import urllib.parse
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent
BASELINE = PKG_ROOT / "config" / "resources.json"
WORKSPACE = Path(os.path.expanduser(
    os.getenv("LEDGERLOOM_RESOURCES", "~/LedgerLoom/config/ledgerloom_runtime/resources.json")))
LOCAL = Path(os.path.expanduser("~/.cache/ledgerloom/ledgerloom_runtime/resources.json"))

WILDCARD = "<url-host>"  # JSON 里代表“从 --url 解析出的 host”


def _read(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(paths: list[Path] | None = None) -> tuple[dict, list[str]]:
    """返回 (生效配置, 实际读取的文件列表)。基线缺失时用最小兜底，绝不抛。"""
    chain = [BASELINE, WORKSPACE, LOCAL] if paths is None else list(paths)
    cfg: dict = {}
    used: list[str] = []
    for p in chain:
        d = _read(p)
        if d:
            cfg = _merge(cfg, d)
            used.append(str(p))
    if paths is None:
        try:
            from core import extensions
            for shard in extensions.resource_shards():
                patch = {"resources": shard.get("resources") or {},
                         "commands": shard.get("commands") or {}}
                if shard.get("quota"):
                    patch["quota"] = shard["quota"]
                cfg = _merge(cfg, patch)
                free = cfg.get("free") or []
                for item in shard.get("free") or []:
                    if item not in free:
                        free.append(item)
                cfg["free"] = free
                used.append("extension")
        except Exception:  # noqa: BLE001
            pass
    cfg.setdefault("resources", {"worker": 2})
    cfg.setdefault("site_default", 4)
    cfg.setdefault("free", ["lint", "run", "pool", "resources"])
    cfg.setdefault("commands", {})
    cfg.setdefault("unknown", {"class": "http.call", "needs": {"site:unknown": 1}})
    return cfg, used


CONFIG, SOURCES = load()


def reload(paths: list[Path] | None = None) -> dict:
    """重新加载（测试/长驻进程用）。"""
    global CONFIG, SOURCES
    CONFIG, SOURCES = load(paths)
    return CONFIG


def site_of(url: str) -> str:
    raw = url if "://" in url else "https://" + url
    host = urllib.parse.urlsplit(raw).hostname or ""
    return f"site:{host}" if host else "site:"


def _arg(argv: list[str], flag: str) -> str:
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return ""


def _resolve(needs: dict, argv: list[str]) -> dict:
    """把 site:<url-host> 换成真实站点名。"""
    out = {}
    for key, val in (needs or {}).items():
        if key.startswith("site:" + WILDCARD):
            url = _arg(argv, "--url")
            out[site_of(url) if url else "site:unknown"] = val
        else:
            out[key] = val
    return out


def lookup(argv: list[str]) -> tuple[str, dict]:
    """argv -> (class, 需求向量)。"""
    if not argv:
        return "local", {}
    group = argv[0]
    if group in (CONFIG.get("free") or []):
        return "local", {}
    cmd = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else None
    cmds = (CONFIG.get("commands") or {}).get(group) or {}
    entry = cmds.get(cmd or "") or cmds.get("*")
    if not entry:
        try:
            from core import extensions
            entry = extensions.family_resource(group, cmd or "") or None
        except Exception:  # noqa: BLE001
            entry = None
    if not entry:
        entry = CONFIG.get("unknown") or {"class": "http.call", "needs": {"site:unknown": 1}}
    return entry.get("class", "http.call"), _resolve(entry.get("needs"), argv)


def vector_for(argv: list[str]) -> dict:
    """命令向量；扩展的专有动态规则由其 ExecutionPlan 返回。"""
    if not argv:
        return {}
    group = argv[0]
    cmd = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else ""
    try:
        from core import extensions
        override = extensions.resource_override(group, cmd)
        if override:
            return override
    except Exception:  # noqa: BLE001
        pass
    needs = lookup(argv)[1]
    if group == "fn" and cmd == "run":
        fid = argv[2] if len(argv) > 2 else ""
        try:
            from pageops import functions as fns
            spec = fns.load(fid)
            primary = {st.get("atom") for st in (spec.get("steps") or [])}
            return {"page": 1} if (primary & fns.BROWSER_ATOMS) else {}
        except Exception:  # noqa: BLE001
            return {"page": 1}
    return needs


def effective_needs(argv: list[str]) -> dict:
    """真正申请的资源向量：命令向量 + 全局 worker 槽位（总并发上限）。"""
    needs = vector_for(argv)
    if not needs:
        return {}
    return {**needs, "worker": 1}


def class_for(argv: list[str]) -> str:
    return lookup(argv)[0]


def cost_for(argv: list[str]) -> int:
    group = argv[0] if argv else ""
    cmd = argv[1] if len(argv) > 1 else ""
    entry = ((CONFIG.get("commands") or {}).get(group) or {}).get(cmd) or {}
    return int(entry.get("cost", 1))


def capacity(name: str) -> int:
    if name in (CONFIG.get("resources") or {}):
        return int(CONFIG["resources"][name])
    if name.startswith("site:"):
        return int(CONFIG.get("site_default", 4))
    return 1


def quota_for(cls: str) -> dict:
    """该 class 的配额：{calls, windowSec}；未配置时用 default。"""
    q = CONFIG.get("quota") or {}
    spec = dict(q.get("default") or {"calls": 60, "windowSec": 60})
    spec.update((q.get("byClass") or {}).get(cls) or {})
    spec["calls"] = max(int(spec.get("calls", 60)), 1)
    spec["windowSec"] = max(float(spec.get("windowSec", 60)), 1.0)
    return spec


def capacities() -> dict:
    """全部已知资源的容量（含 site 默认说明）。"""
    out = {k: int(v) for k, v in (CONFIG.get("resources") or {}).items()}
    out["site:*"] = int(CONFIG.get("site_default", 4))
    return out
