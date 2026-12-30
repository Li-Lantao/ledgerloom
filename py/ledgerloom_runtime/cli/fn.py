# -*- coding: utf-8 -*-
"""fn：页面功能契约的统一 CLI。

- list/show：发现系统/页面/功能/字段/限额（不触网）
- run：执行功能；内部自动翻页，返回聚合 items；CLI 统一做
  select/limit/format，并按最终结果重算 fidelity。
"""
from __future__ import annotations

import json

from cli import common
from contracts import Result


def _params(items) -> dict:
    out = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--param 需要 k=v，收到 {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


def _project(items: list[dict], select: str, known_fields=None) -> list[dict]:
    fields = [x.strip() for x in (select or "").split(",") if x.strip()]
    if not fields:
        return items
    known = set(known_fields or (items[0] if items else {}))
    unknown = [f for f in fields if f not in known]
    if unknown:
        raise ValueError(f"未知字段 {unknown}；可用: {sorted(known)}")
    return [{f: item.get(f) for f in fields} for item in items]


def _fidelity(out: dict, items: list[dict], limit: int, selected: list[str]) -> dict:
    base = dict(out.get("fidelity") or {})
    acquired = int(base.get("acquired", base.get("rowCount", len(items))) or len(items))
    returned = len(items)
    truncated = bool(limit and acquired > returned)
    base.update({"acquired": acquired, "returned": returned,
                 "truncated": truncated,
                 "reason": "limit" if truncated else base.get("stopReason"),
                 "limit": limit or None, "selected": selected})
    return base


def _emit_run(a, out: dict, warnings=None) -> int:
    items = out["data"]["items"]
    schema = out.get("schema") or {}
    fields = [x.strip() for x in (a.select or "").split(",") if x.strip()]
    items = _project(items, a.select, known_fields=schema.keys())
    if a.limit and a.limit > 0:
        items = items[:a.limit]
    fidelity = _fidelity(out, items, a.limit, fields)
    if out.get("planned"):
        data = {"items": items, "schema": schema, "fidelity": fidelity,
                "dryRun": True, "function": out["id"],
                "risk": out.get("risk") or [], "limits": out.get("limits") or [],
                "preview": out.get("preview") or {}}
        res = Result.planned(f"fn.{out['id']}", boundary="pageops.functions", data=data,
                             request={"id": out["id"], "params": out.get("params") or {},
                                      "confirmed": False},
                             warnings=["dry-run：写功能未提交；确认目标与影响后加 --yes（或 --param confirm=true）"])
        return common.emit(res, a)
    fmt = (a.format or "json").lower()
    if fmt == "jsonl":
        for item in items:
            print(json.dumps(item, ensure_ascii=False))
        return 0
    if fmt == "text":
        for item in items:
            if len(fields) == 1:
                print(item.get(fields[0], ""))
            elif fields:
                print("\t".join(str(item.get(f, "")) for f in fields))
            else:
                print(item.get("message") or json.dumps(item, ensure_ascii=False))
        return 0
    data = {"items": items, "schema": schema, "fidelity": fidelity}
    if out.get("channel"):
        data["channel"] = out["channel"]
    if out.get("fallbackReason"):
        data["fallbackReason"] = out["fallbackReason"]
    if out.get("impl"):
        data["impl"] = out["impl"]
    if out.get("mode"):
        data["mode"] = out["mode"]
    if out.get("pageRef"):
        data["pageRef"] = out["pageRef"]
    if out.get("snapshots"):
        data["snapshots"] = out["snapshots"]
    if a.with_meta:
        data["meta"] = out.get("meta") or {}
    if a.raw:
        data["raw"] = out.get("raw") or {}
    res = Result.completed(f"fn.{out['id']}", boundary="pageops.functions", data=data,
                           request={"id": out["id"], "params": out.get("params") or {},
                                    "pageSize": a.page_size, "pages": a.pages,
                                    "allPages": a.all_pages, "maxPages": a.max_pages},
                           warnings=warnings or [])
    return common.emit(res, a)


def run(a) -> int:
    from pageops import functions
    cmd = a.cmd
    try:
        if cmd == "list":
            items = functions.index()
            if getattr(a, "system", ""):
                items = [x for x in items if x["system"] == a.system]
            if getattr(a, "page", ""):
                items = [x for x in items if x["page"] == a.page]
            if getattr(a, "mode", ""):
                items = [x for x in items if x.get("mode") == a.mode]
            return common.emit(Result.completed("fn.list", data={"items": items,
                                                                 "count": len(items)}), a)
        if cmd == "matrix":
            return common.emit(Result.completed("fn.matrix", data=functions.matrix(), boundary="pageops.functions"), a)
        if cmd == "show":
            spec = functions.load(a.id)
            tree = {"id": spec.get("id"), "mode": spec.get("mode", ""),
                    "system": spec.get("system"), "page": spec.get("page"),
                    "label": spec.get("label", ""),
                    "params": spec.get("params") or {},
                    "steps": [s.get("atom") for s in (spec.get("steps") or [])],
                    "output": spec.get("output") or {},
                    "source": spec.get("source") or {},
                    "apiHeaders": (functions._shared_api_headers()
                                   if spec.get("mode") == "api" else {}),
                    "pagination": spec.get("pagination") or {},
                    "aggregation": spec.get("aggregation") or {},
                    "limits": spec.get("limits") or {},
                    "risk": spec.get("risk") or [],
                    "write": functions.is_write(spec)}
            return common.emit(Result.completed("fn.show", data=tree), a)
        if cmd == "run":
            base = ""
            if getattr(a, "endpoint", "") or getattr(a, "base_url", ""):
                from core import endpoints
                spec = functions.load(a.id)
                base = endpoints.base_url_for(
                    endpoint_file=getattr(a, "endpoint_file", ""),
                    endpoint_id=getattr(a, "endpoint", ""),
                    base_url=getattr(a, "base_url", ""),
                    system=spec.get("system", ""), env="prod")
            requested = functions.load(a.id)
            warns = []
            if requested.get("_alias_of"):
                warns.append(f"{a.id} 已迁移到 {requested['_alias_of']}（本 id 为兼容别名）")
            out = functions.run_pages(
                a.id, _params(a.param), page_size=a.page_size,
                pages=a.pages, all_pages=a.all_pages, max_pages=a.max_pages,
                include_raw=a.raw, page_session=getattr(a, "attach", "") or "",
                snapshot_dir=getattr(a, "snapshot_dir", "") or "",
                base_url=base, env=getattr(a, "env", "") or "",
                confirmed=bool(getattr(a, "yes", False)))
            return _emit_run(a, out, warnings=warns)
        raise ValueError(f"未知 fn 命令: {cmd}")
    except ValueError as e:
        res = Result.failed(f"fn.{cmd}", error={"kind": "usage", "message": str(e)})
        res.exit_override = 2
        return common.emit(res, a)
    except Exception as e:  # noqa: BLE001
        return common.emit(Result.failed(f"fn.{cmd}",
                                         error={"kind": type(e).__name__, "message": str(e)}), a)
