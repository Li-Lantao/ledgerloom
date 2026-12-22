# -*- coding: utf-8 -*-
"""HTTP 调用能力语义：出网一次、返回结构化结果（不做业务解释）。"""
from __future__ import annotations

from contracts import Fidelity, Result
from core import httpclient


def run(url: str, method: str = "GET", *, data: str = "", json_body=None,
        headers: dict | None = None, timeout: float = 30, auth: bool = False,
        site: str = "", save: str = "", session: str = "") -> Result:
    cmd = "http.get" if method.upper() == "GET" else "http.post"
    site_res = httpclient.site_of(url)
    req = {"url": url, "method": method.upper(), "site": site_res, "auth": auth}
    try:
        res = httpclient.fetch(url, method, data=data, json_body=json_body,
                               headers=headers, timeout=timeout, auth=auth, site=site,
                               session=session)
    except Exception as e:  # noqa: BLE001
        return Result.failed(cmd, request=req,
                             error={"kind": type(e).__name__, "message": str(e)})
    out = {"status": res.get("status"), "headers": res.get("headers") or {},
           "body": res.get("body") or ""}
    if "json" in res:
        out["json"] = res["json"]
    if save:
        import json as _json
        import os
        os.makedirs(os.path.dirname(save), exist_ok=True)
        with open(save, "w", encoding="utf-8") as f:
            f.write(_json.dumps(out, ensure_ascii=False, indent=1))
        out["saved"] = save
    fidelity = Fidelity(row_count=None, returned_rows=None)
    return Result.completed(cmd, data=out, request=req, fidelity=fidelity,
                            correlation={"site": site_res})


def download(url: str, out: str, *, headers: dict | None = None,
             timeout: float = 120) -> Result:
    """原样下载二进制（OSS 预签名 / Excel / 图片）：不注入 SSO、不解码。"""
    site_res = httpclient.site_of(url)
    try:
        res = httpclient.download(url, out, headers=headers, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return Result.failed("http.download", request={"url": url, "site": site_res},
                             error={"kind": type(e).__name__, "message": str(e)})
    return Result.completed("http.download", data=res,
                            request={"url": url, "site": site_res},
                            correlation={"site": site_res})
