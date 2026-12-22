# -*- coding: utf-8 -*-
"""需求绑定的端点注册表：URL/IP 不写死在工具里。

一个需求可能对应多个部署环境/版本，前端 URL 或 IP 会变；这里把
`requirement -> endpoints[]` 独立成 JSON，由 CLI 解析后把 base_url
传给 PageSession/函数执行器。

文件形状（建议放需求 `测试物料/config/endpoints.json`）：

    {
      "schema_version": 1,
      "requirement": "4000-货量预报",
      "endpoints": [
        {"id": "vrspergray-307d01ea", "system": "vrs-gray", "env": "prod",
         "base_url": "https://app.example.test", "ip": "203.0.113.10",
         "deploy_version": "58537244", "commit": "307d01ea",
         "status": "active", "note": "页面当前 /query 405"}
      ]
    }
"""
from __future__ import annotations

import json
from pathlib import Path


class EndpointError(ValueError):
    pass


def load(path: str | Path) -> dict:
    p = Path(path).expanduser()
    if not p.is_file():
        raise EndpointError(f"端点文件不存在: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise EndpointError(f"端点文件不是合法 JSON: {p}: {e}") from e
    items = data.get("endpoints") or []
    if not isinstance(items, list):
        raise EndpointError("endpoints 必须是数组")
    seen = set()
    for i, ep in enumerate(items):
        if not isinstance(ep, dict):
            raise EndpointError(f"endpoints[{i}] 必须是对象")
        eid = ep.get("id")
        if not eid:
            raise EndpointError(f"endpoints[{i}] 缺少 id")
        if eid in seen:
            raise EndpointError(f"端点 id 重复: {eid}")
        seen.add(eid)
        if not ep.get("base_url"):
            raise EndpointError(f"端点 {eid} 缺少 base_url")
    data["_file"] = str(p.resolve())
    return data


def list_items(data: dict, *, system: str = "", env: str = "", status: str = "") -> list[dict]:
    out = []
    for ep in data.get("endpoints") or []:
        if system and ep.get("system") != system:
            continue
        if env and ep.get("env") != env:
            continue
        if status and ep.get("status") != status:
            continue
        out.append(dict(ep))
    return out


def resolve(data: dict, *, endpoint_id: str = "", system: str = "",
            env: str = "", status: str = "active") -> dict:
    if endpoint_id:
        for ep in data.get("endpoints") or []:
            if ep.get("id") == endpoint_id:
                return dict(ep)
        raise EndpointError(f"没有端点 {endpoint_id!r}")
    items = list_items(data, system=system, env=env, status=status)
    if not items:
        raise EndpointError(f"没有匹配端点 system={system!r} env={env!r} status={status!r}")
    if len(items) > 1:
        raise EndpointError(f"匹配到多个端点: {[x.get('id') for x in items]}；请显式 --endpoint")
    return dict(items[0])


def base_url_for(*, endpoint_file: str = "", endpoint_id: str = "",
                 base_url: str = "", system: str = "", env: str = "") -> str:
    """CLI 共用：显式 base_url 优先，否则解析需求端点文件；都没给返回空。"""
    if base_url:
        return base_url.rstrip("/")
    if not endpoint_file:
        return ""
    data = load(endpoint_file)
    ep = resolve(data, endpoint_id=endpoint_id, system=system, env=env)
    return (ep.get("base_url") or "").rstrip("/")
