# -*- coding: utf-8 -*-
"""页面参数解析：schema / 候选 / 预置组合 → route 模板。

分工：
- profile 只声明“形状”（必填、枚举、默认值、候选值）和常用组合（presets）；
- 具体取值由调用方给（脚本 params、CLI --param/--preset）；
- 优先级：显式 params > preset > params.default > 报错。

候选（candidates）只做提示与报错文案，不限制取值——真正的限制用 enum。
"""
from __future__ import annotations

from .errors import PageNotReady


class ParamError(PageNotReady):
    """参数缺失/越界/预置不存在。继承 PageNotReady，CLI 可统一按页面错误处理。"""


def params_spec(page_spec: dict) -> dict:
    return (page_spec or {}).get("params") or {}


def presets_spec(page_spec: dict) -> dict:
    return (page_spec or {}).get("presets") or {}


def list_params(page_spec: dict) -> list[dict]:
    """给 CLI/agent 看的参数清单。"""
    out = []
    for name, meta in params_spec(page_spec).items():
        meta = meta if isinstance(meta, dict) else {}
        out.append({"name": name,
                    "required": bool(meta.get("required")),
                    "default": meta.get("default"),
                    "enum": list(meta.get("enum") or []),
                    "candidates": list(meta.get("candidates") or []),
                    "note": meta.get("note", "")})
    return out


def list_presets(page_spec: dict) -> list[dict]:
    """预置组合清单（给 CLI/agent 看）。"""
    return [{"name": k, "params": dict(v or {})} for k, v in presets_spec(page_spec).items()]


def _missing_message(name: str, meta: dict) -> str:
    bits = [f"缺少参数 {name!r}"]
    if meta.get("candidates"):
        bits.append("候选：" + ", ".join(str(x) for x in meta["candidates"]))
    if meta.get("enum"):
        bits.append("可选：" + ", ".join(str(x) for x in meta["enum"]))
    if meta.get("note"):
        bits.append(meta["note"])
    return "；".join(bits)


def resolve_params(page_spec: dict, params: dict | None = None, preset: str | None = None) -> dict:
    spec = params_spec(page_spec)
    presets = presets_spec(page_spec)
    if preset and preset not in presets:
        raise ParamError(f"未知 preset {preset!r}；可用: {sorted(presets)}")

    merged: dict = {}
    for name, meta in spec.items():
        if isinstance(meta, dict) and meta.get("default") is not None:
            merged[name] = meta["default"]
    if preset:
        merged.update({k: v for k, v in (presets[preset] or {}).items() if v is not None})
    for k, v in (params or {}).items():
        if v is None or v == "":
            continue
        merged[k] = v

    for name, meta in spec.items():
        if not isinstance(meta, dict):
            continue
        val = merged.get(name)
        if meta.get("required") and (val is None or val == ""):
            raise ParamError(_missing_message(name, meta))
        if meta.get("enum") and val not in (None, "") and val not in meta["enum"]:
            raise ParamError(f"参数 {name!r} 取值 {val!r} 不在 {list(meta['enum'])} 内")
    return merged


def build_route(page_spec: dict, params: dict | None = None, preset: str | None = None) -> str:
    """route 支持模板（/x?topic={topic}）；参数由调用方给，缺省值放 profile 的 params.default。"""
    route = (page_spec or {}).get("route", "") or ""
    if "{" not in route:
        return route
    resolved = resolve_params(page_spec, params, preset)
    try:
        return route.format(**resolved)
    except KeyError as e:
        raise ParamError(
            f"route 模板缺参数 {e.args[0]!r}：{route}；调用方传 params/--param，"
            f"或在 profile 的 params.{e.args[0]}.default 给默认值"
        ) from e
