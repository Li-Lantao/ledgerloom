# -*- coding: utf-8 -*-
"""http 命令 surface：一次出网调用（GET/POST），认证由可选 AuthProvider 提供。"""
from __future__ import annotations

import json

from cli import common
from contracts import Result
from services import http_call


def _headers(a) -> dict:
    out = {}
    for item in getattr(a, "header", None) or []:
        if ":" in item:
            k, v = item.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _body(a):
    json_file = getattr(a, "json_file", "")
    if json_file:
        with open(json_file, encoding="utf-8") as f:
            return None, json.load(f)
    if getattr(a, "json_body", ""):
        return None, json.loads(a.json_body)
    return getattr(a, "data", "") or "", None


def run(a) -> int:
    if a.cmd == "download":
        res = http_call.download(a.url, getattr(a, "out_path", "") or "",
                                 headers=_headers(a), timeout=a.timeout)
        return common.emit(res, a)
    if a.cmd not in ("get", "post"):
        return common.emit(Result.failed("http", error={
            "kind": "usage", "message": f"未知命令 {a.cmd}"}), a)
    try:
        data, json_body = _body(a)
    except json.JSONDecodeError as e:
        return common.emit(Result.failed("http", error={
            "kind": "usage", "message": f"--json 不是合法 JSON: {e}"}), a)
    if a.cmd == "post" and not bool(getattr(a, "yes", False)):
        from core import httpclient
        site_res = httpclient.site_of(a.url)
        headers = _headers(a)
        body_bytes = (len(json.dumps(json_body, ensure_ascii=False).encode("utf-8"))
                      if json_body is not None else len(str(data).encode("utf-8")))
        auth_site = getattr(a, "site", "") or ""
        req = {"url": a.url, "method": "POST", "site": site_res,
               "auth": bool(auth_site) and not getattr(a, "no_auth", False)}
        preview = {"dryRun": True, "method": "POST", "url": a.url, "site": site_res,
                   "auth": req["auth"], "headerNames": sorted(headers), "bodyBytes": body_bytes,
                   "note": "未发送：确认目标、请求体及影响范围后加 --yes 才提交 POST"}
        res = Result.planned("http.post", boundary="cli.http", data=preview, request=req,
                             warnings=["dry-run：未发送 POST 请求；加 --yes 才执行"])
        return common.emit(res, a)
    auth_site = getattr(a, "site", "") or ""
    res = http_call.run(a.url, a.cmd.upper(), data=data, json_body=json_body,
                        headers=_headers(a), timeout=a.timeout,
                        auth=bool(auth_site) and not getattr(a, "no_auth", False),
                        site=auth_site,
                        save=getattr(a, "save", "") or "",
                        session=getattr(a, "session", "") or "")
    res.allow_partial = bool(getattr(a, "allow_partial", False))
    return common.emit(res, a)
