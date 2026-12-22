# -*- coding: utf-8 -*-
"""通用三级调用通道：C1 直连 API → C2 同源页内 fetch → C3 页面交互（由调用方提供）。

站点封锁识别由可选 AuthProvider/集成包注册；核心不含任何厂商规则。
"""
import json

from .errors import ApiError, BlockedError, ServiceError, TimeoutError

# 通道常量
C1_DIRECT = "c1-direct"
C2_INPAGE = "c2-inpage"
C3_PAGE = "c3-page"

_JS_FETCH = """
async (args) => {
  try {
    const opt = {method: args.method, credentials: 'include', headers: {}};
    if (args.method !== 'GET' && args.payload !== undefined) {
      if (args.form) {
        opt.headers['Content-Type'] = 'application/x-www-form-urlencoded';
        opt.body = args.payload;
      } else {
        opt.headers['Content-Type'] = 'application/json';
        opt.body = JSON.stringify(args.payload);
      }
    }
    const r = await fetch(args.url, opt);
    const t = await r.text();
    return {ok: true, status: r.status, body: t};
  } catch (e) {
    return {ok: false, error: String(e).slice(0, 200)};
  }
}
"""


def _norm(status, body):
    out = {"status": status, "body": (body or "")[:4000]}
    try:
        out["json"] = json.loads(body or "")
    except Exception:  # noqa: BLE001
        pass
    return out


def _check_blocked(res, service=""):
    from .httpclient import is_blocked
    if is_blocked(res):
        txt = (res.get("body") or "")
        raise BlockedError("站点封锁 webapi（需走页面）", service=service,
                           status=res.get("status"), body=txt)
    return res


def request_direct(pg, method, url, payload=None, form=False, timeout=20000):
    """C1：Playwright APIRequestContext（带 Cookie，无页面上下文）。"""
    try:
        if method.upper() == "GET":
            r = pg.request.get(url, timeout=timeout)
        elif form:
            r = pg.request.post(url, data=payload, headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=timeout)
        else:
            r = pg.request.post(url, data=json.dumps(payload) if payload is not None else None,
                                headers={"Content-Type": "application/json"}, timeout=timeout)
        res = _norm(r.status, r.text())
        return _check_blocked(res)
    except (BlockedError, ServiceError):
        raise
    except Exception as e:  # noqa: BLE001
        raise TimeoutError(f"C1 直连失败: {str(e)[:120]}", url=url, channel=C1_DIRECT) from e


def request_inpage(pg, method, url, payload=None, form=False, wait_ms=0):
    """C2：在同源页面内 fetch（复用浏览器会话与同源策略）。"""
    args = {"url": url, "method": method.upper(), "payload": payload, "form": form}
    res = pg.evaluate(_JS_FETCH, args)
    if wait_ms:
        pg.wait_for_timeout(wait_ms)
    if not res.get("ok"):
        raise ServiceError(f"C2 页内 fetch 失败: {res.get('error')}", url=url, channel=C2_INPAGE)
    return _check_blocked(_norm(res.get("status"), res.get("body")))


def call(pg, service, method, url, payload=None, form=False, mode="api",
         page_fn=None, evidence=None):
    """按 MODE 选择通道，失败自动降级；返回 {channel, status, json, body}。

    mode: "api"（C1→C2）、"api+page"（C1→C2→C3）、"page-only"（C3）
    page_fn: C3 兜底函数（由 service 提供，通常用 page_adapter）
    evidence: 传入 (label, dir) 时落档
    """
    attempts = []
    order = {"api": [C1_DIRECT, C2_INPAGE],
             "api+page": [C1_DIRECT, C2_INPAGE, C3_PAGE],
             "page-only": [C3_PAGE]}.get(mode, [C1_DIRECT])

    last_err = None
    for ch in order:
        try:
            if ch == C1_DIRECT:
                res = request_direct(pg, method, url, payload, form)
                res = _check_blocked(res, service)
            elif ch == C2_INPAGE:
                res = request_inpage(pg, method, url, payload, form)
                res = _check_blocked(res, service)
            else:
                if not page_fn:
                    continue
                res = {"channel": C3_PAGE, "json": page_fn()}
            res["channel"] = ch
            res["service"] = service
            _evidence(evidence, service, url, payload, res)
            return res
        except (BlockedError, ServiceError) as e:
            attempts.append(e.to_dict())
            last_err = e
            continue
    from .httpclient import is_blocked
    blocked_only = bool(attempts) and all(is_blocked(a) for a in attempts)
    err_cls = BlockedError if blocked_only else ServiceError
    err = err_cls(f"所有通道失败（{mode}）", service=service, url=url)
    err.attempts = attempts
    raise err


def _evidence(evidence, service, url, payload, res):
    if not evidence:
        return
    try:
        label, out_dir = evidence if isinstance(evidence, (tuple, list)) else (evidence, "")
        from .evidence import save_call
        save_call(f"{service}", {"url": url, "payload": payload}, res, out_dir=out_dir)
    except Exception:  # noqa: BLE001
        pass


def normalize_api_error(res, service=""):
    """把业务错误（code != 0/1）转成 ApiError，便于上层统一处理。"""
    code = (res.get("json") or {}).get("code")
    if code in (0, 1, "0", "1", None):
        return res
    raise ApiError(f"API 业务错误 code={code}", service=service,
                   status=res.get("status"), body=(res.get("body") or "")[:300])
