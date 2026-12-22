# -*- coding: utf-8 -*-
"""通用 HTTP 客户端（stdlib）：`ledgerloom_runtime http` 的底层实现。

与 core/http.py（页面三级通道，供需要登录态的扩展使用）分工：
- core/http.py：需要浏览器 cookie/同源页内 fetch 的场景；
- core/httpclient.py：不依赖浏览器的直接出网，轻量、快（~ms 级）。

不做限流：并发上限由调度池按 `site:<host>` 资源控制。
"""
from __future__ import annotations

import json
import os
import socket
import urllib.error
import uuid
import urllib.parse
import urllib.request
from pathlib import Path

from .errors import BlockedError, ServiceError, TimeoutError
from core import auth as _auth

def is_blocked(res: dict) -> bool:
    """Use enabled MCP auth hooks; core-only returns False without starting anything."""
    return _auth.is_blocked(res)


def site_of(url: str) -> str:
    """URL → 资源名 site:<host>（无 scheme 时按 https 解析）。"""
    raw = url if "://" in url else "https://" + url
    host = urllib.parse.urlsplit(raw).hostname or ""
    return f"site:{host}" if host else "site:"


def _cookie_header(site: str = "") -> str:
    """Resolve auth through registered AuthProvider(s); never imports vendors."""
    return _auth.cookie_header(site)


def _norm(status: int, headers: dict, body: str, max_body: int = 8000) -> dict:
    out = {"status": status, "headers": headers, "body": (body or "")[:max_body]}
    try:
        out["json"] = json.loads(body or "")
    except Exception:  # noqa: BLE001
        pass
    return out


def check_blocked(res: dict, service: str = "") -> dict:
    if is_blocked(res):
        txt = res.get("body") or str(res.get("error") or "")
        raise BlockedError("站点封锁 webapi（需走页面通道）", service=service,
                           status=res.get("status"), body=txt[:300])
    return res


SESSION_DIR = Path(os.path.expanduser(
    os.environ.get("LEDGERLOOM_HTTP_SESSION_DIR", "~/.cache/ledgerloom/http-sessions")))


def _jar_path(name: str) -> Path:
    return SESSION_DIR / f"{name}.json"


def load_jar(name: str) -> dict:
    """会话 cookie：{host: {cookie_name: value}}。"""
    if not name:
        return {}
    try:
        return json.loads(_jar_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_jar(name: str, jar: dict) -> None:
    if not name:
        return
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    _jar_path(name).write_text(json.dumps(jar, ensure_ascii=False, indent=1), encoding="utf-8")


def _jar_cookie(jar: dict, host: str) -> str:
    parts = []
    for h, cookies in (jar or {}).items():
        if host == h or host.endswith("." + h):
            parts += [f"{k}={v}" for k, v in (cookies or {}).items()]
    return "; ".join(parts)


def _absorb_jar(jar: dict, host: str, set_cookies: list[str]) -> dict:
    for raw in set_cookies or []:
        first = (raw or "").split(";", 1)[0]
        if "=" not in first:
            continue
        k, v = first.split("=", 1)
        k, v = k.strip(), v.strip()
        if not k or v in ("", "deleted"):
            (jar.get(host) or {}).pop(k, None)
            continue
        jar.setdefault(host, {})[k] = v
    return jar


def _preflight(url: str) -> None:
    """请求前探一次可达性（同 host 只探一次；LG_NO_PREFLIGHT=1 关闭）。"""
    try:
        from core import reach
    except Exception:  # noqa: BLE001
        return
    reach.check_url(url)


def _resolve_auth(auth, site: str):
    """None = authenticate only when an extension supplies an AuthProvider/site."""
    if auth is None:
        return bool(site) or bool(_auth.cookie_header(""))
    return bool(auth)


def fetch(url: str, method: str = "GET", *, data: str = "", json_body=None,
          headers: dict | None = None, timeout: float = 30, auth: bool | None = None,
          site: str = "", session: str = "", max_body: int = 8000) -> dict:
    """发一次请求；返回 {status, headers, body, json?}。

    session：cookie 会话名（GET /index 建会话后，后续请求自动带上 JSESSIONID 等）。
    """
    _preflight(url)
    hdrs = {"User-Agent": "ledgerloom_runtime/1.x", "Accept": "application/json, text/plain, */*"}
    if _resolve_auth(auth, site):
        cookie = _cookie_header(site)
        if cookie:
            hdrs["Cookie"] = cookie
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False)
        hdrs["Content-Type"] = "application/json; charset=UTF-8"
    elif data:
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
    hdrs.update(headers or {})
    host = urllib.parse.urlsplit(url if "://" in url else "https://" + url).hostname or ""
    jar = load_jar(session)
    jar_cookie = _jar_cookie(jar, host)
    if jar_cookie:
        hdrs["Cookie"] = "; ".join(x for x in (hdrs.get("Cookie"), jar_cookie) if x)

    req = urllib.request.Request(url, data=(data.encode() if data else None),
                                 headers=hdrs, method=method.upper())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 内网不走代理
    try:
        with opener.open(req, timeout=timeout) as r:
            if session:
                try:
                    save_jar(session, _absorb_jar(jar, host, r.headers.get_all("Set-Cookie") or []))
                except Exception:  # noqa: BLE001
                    pass
            return check_blocked(_norm(r.status, dict(r.headers),
                                       r.read().decode("utf-8", "replace"), max_body))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        return check_blocked(_norm(e.code, dict(e.headers or {}), body))
    except urllib.error.URLError as e:
        if isinstance(getattr(e, "reason", None), socket.timeout):
            raise TimeoutError(f"请求超时: {url}", url=url) from e
        raise ServiceError(f"请求失败: {e.reason}", url=url) from e


def download(url: str, out: str, *, headers: dict | None = None,
             timeout: float = 120, follow: bool = True) -> dict:
    """原样下载二进制（OSS 预签名、Excel、图片）：不注入 SSO、不做封锁识别、不解码。"""
    _preflight(url)
    hdrs = {"User-Agent": "ledgerloom_runtime/1.x"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        body = r.read()
        ctype = r.headers.get("Content-Type", "")
        if out:
            Path(out).expanduser().parent.mkdir(parents=True, exist_ok=True)
            Path(out).expanduser().write_bytes(body)
        return {"status": r.status, "bytes": len(body), "path": out,
                "contentType": ctype, "headers": dict(r.headers)}

def _build_multipart(fields: dict | None, files: list[dict], boundary: str) -> bytes:
    """纯函数：拼 multipart/form-data 字节（可单测）。"""
    parts = []
    for k, v in (fields or {}).items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    for f in files or []:
        head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{f['name']}\"; "
                f"filename=\"{f['filename']}\"\r\nContent-Type: {f.get('contentType') or 'application/octet-stream'}\r\n\r\n")
        parts.append(head.encode() + f["data"] + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts)


def fetch_bytes(url: str, *, headers: dict | None = None, timeout: float = 60,
                auth: bool | None = None, site: str = "") -> dict:
    """GET 原始字节（模板/Excel/图片）；带 SSO，不做文本解码。"""
    _preflight(url)
    hdrs = {"User-Agent": "ledgerloom_runtime/1.x"}
    if _resolve_auth(auth, site):
        cookie = _cookie_header(site)
        if cookie:
            hdrs["Cookie"] = cookie
    hdrs.update(headers or {})
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return {"status": r.status, "headers": dict(r.headers), "body": r.read()}


def upload(url: str, *, fields: dict | None = None, files: list[dict] | None = None,
           headers: dict | None = None, timeout: float = 120,
           auth: bool | None = None, site: str = "") -> dict:
    """multipart/form-data 上传（文件导入类接口）；返回与 fetch 相同的信封。"""
    _preflight(url)
    boundary = "----ledgerloom_runtime" + uuid.uuid4().hex
    body = _build_multipart(fields, files, boundary)
    hdrs = {"User-Agent": "ledgerloom_runtime/1.x",
            "Content-Type": f"multipart/form-data; boundary={boundary}"}
    if _resolve_auth(auth, site):
        cookie = _cookie_header(site)
        if cookie:
            hdrs["Cookie"] = cookie
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return check_blocked(_norm(r.status, dict(r.headers),
                                       r.read().decode("utf-8", "replace"), 8000))
    except urllib.error.HTTPError as e:
        return check_blocked(_norm(e.code, dict(e.headers or {}),
                                   e.read().decode("utf-8", "replace"), 8000))
    except urllib.error.URLError as e:
        raise ServiceError(f"上传失败: {e.reason}", url=url) from e
