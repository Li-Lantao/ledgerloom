# -*- coding: utf-8 -*-
"""页面能力树：把页面数据从“临时脚本/临时 DOM”提升为可查询的数据契约。

层次（与 docs/design/ledgerloom_runtime-architecture.md 一致）：
    系统 -> 页面 -> 能力（capability） -> 字段 schema / 限额 / 风险

profile 只声明“数据长什么样”，不写业务断言；运行时只做通用映射：
    - dom_table: 页面表格 rows -> schema 映射
    - page_fetch: 页面内 fetch 返回 records -> schema 映射（legacy）
    - direct_http: 浏览器 request context 直连 API -> records 映射

禁止在这里写选择器/URL/业务字段；这些只允许出现在 page profile JSON。
"""
from __future__ import annotations

from .spec import load_system

SUPPORTED_KINDS = {"dom_table", "page_fetch", "direct_http"}


class CapabilityError(ValueError):
    """profile 能力声明缺失/非法。"""


def load_tree(system: str, page: str, root=None) -> dict:
    """返回单个页面的能力树；不触网，可用于 CLI/agent 发现与校验。"""
    system_spec, pages = load_system(system, root)
    if page not in pages:
        raise CapabilityError(f"{system} 没有页面 {page!r}；可选: {sorted(pages)}")
    spec = pages[page]
    caps = spec.get("capabilities") or {}
    if not isinstance(caps, dict) or not caps:
        raise CapabilityError(f"{system}/{page} 没有 capabilities 声明")
    tree = {
        "schema": spec.get("schema", 1),
        "system": system,
        "page": page,
        "name": spec.get("name") or page,
        "title": spec.get("title", ""),
        "route": spec.get("route", ""),
        "params": spec.get("params") or {},
        "capabilities": [],
        "dataModel": {},
        "limits": {},
        "risk": [],
    }
    for name, cap in caps.items():
        if not isinstance(cap, dict):
            raise CapabilityError(f"{system}/{page}.{name} 能力声明必须是对象")
        kind = cap.get("kind", "")
        if kind not in SUPPORTED_KINDS:
            raise CapabilityError(f"{system}/{page}.{name} 不支持的 kind={kind!r}")
        schema = cap.get("schema") or {}
        tree["capabilities"].append({
            "id": f"{system}.{page}.{name}",
            "name": name,
            "kind": kind,
            "label": cap.get("label", ""),
            "fields": [{"name": k, "type": (v or {}).get("type", ""),
                        "label": (v or {}).get("label", ""),
                        "key": bool((v or {}).get("key"))}
                       for k, v in schema.items()],
            "limits": cap.get("limits") or {},
            "risk": cap.get("risk", "read-only"),
        })
        tree["dataModel"][name] = schema
        tree["limits"][name] = cap.get("limits") or {}
        tree["risk"].append({"capability": name, "risk": cap.get("risk", "read-only")})
    return tree


def get_capability(system: str, page: str, capability: str, root=None) -> dict:
    tree = load_tree(system, page, root)
    for cap in tree["capabilities"]:
        if cap["name"] == capability:
            return {"tree": tree, "capability": cap,
                    "spec": (load_system(system, root)[1][page]["capabilities"][capability])}
    raise CapabilityError(f"{system}/{page} 没有能力 {capability!r}；"
                          f"可选: {[c['name'] for c in tree['capabilities']]}")


def _get_path(cell: str, source: str):
    """支持 cell[N] / cell[N].line[M]。只做极小的声明式取值。"""
    import re
    m = re.fullmatch(r"cell\[(\d+)\](?:\.line\[(\d+)\])?", source or "")
    if not m:
        raise CapabilityError(f"不支持的 source: {source!r}")
    parts = (cell or "").splitlines()
    i = int(m.group(1))
    if i >= len(parts):
        return ""
    val = parts[i]
    if m.group(2) is not None:
        line = val.splitlines()
        j = int(m.group(2))
        return line[j] if j < len(line) else ""
    return val


def map_table(rows, capability_spec: dict, headers=None) -> list[dict]:
    """页面表格二维 row -> schema 字段字典（支持 cell[N] 或 header:列名）。"""
    schema = capability_spec.get("schema") or {}
    out = []
    for cells in rows or []:
        if any(str(c).strip() in {"暂无数据", "无数据"} for c in (cells or [])):
            continue
        item = {}
        for name, meta in schema.items():
            meta = meta or {}
            source = meta.get("source", "")
            if isinstance(source, dict):
                source = "header:" + str(source.get("header", ""))
            if isinstance(source, str) and source.startswith("header:"):
                col = source.split(":", 1)[1]
                try:
                    idx = (headers or []).index(col)
                except ValueError:
                    idx = -1
                out_val = cells[idx] if 0 <= idx < len(cells or []) else None
            else:
                out_val = _lookup_cell(cells, source)
            rule = meta.get("rule", "")
            if rule.startswith("not_contains:") and isinstance(out_val, str):
                out_val = rule.split(":", 1)[1] not in out_val
            if meta.get("split") == "newline" and isinstance(out_val, str):
                vals = [x.strip() for x in out_val.splitlines() if x.strip()]
                excl = set(meta.get("exclude") or [])
                out_val = [x for x in vals if x not in excl]
            item[name] = out_val
        keys = [k for k, v in schema.items() if isinstance(v, dict) and v.get("key")]
        if keys and all(not item.get(k) for k in keys):
            continue
        out.append(item)
    return out


def _lookup_cell(cells, source: str):
    import re
    m = re.fullmatch(r"cell\[(\d+)\](?:\.line\[(\d+)\])?", source or "")
    if not m:
        raise CapabilityError(f"不支持的 source: {source!r}")
    cells = cells or []
    i = int(m.group(1))
    val = cells[i] if i < len(cells) else ""
    if m.group(2) is not None:
        lines = str(val).splitlines()
        j = int(m.group(2))
        return lines[j] if j < len(lines) else ""
    return val


def map_records(records, capability_spec: dict) -> list[dict]:
    """API records -> schema 字段字典（只做字段改名/取值，不执行业务断言）。"""
    schema = capability_spec.get("schema") or {}
    out = []
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        item = {}
        for name, meta in schema.items():
            meta = meta or {}
            src = meta.get("source", name)
            cur = rec
            for part in str(src).split("."):
                cur = cur.get(part) if isinstance(cur, dict) else None
            item[name] = cur
        out.append(item)
    return out
