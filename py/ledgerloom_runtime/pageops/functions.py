# -*- coding: utf-8 -*-
"""页面功能层：系统 → 页面 → 功能 → 原子步骤。

本层只做三件事：
1. 功能契约加载（params / steps / output schema / limits）；
2. 用可复用原子能力执行页面步骤（open / click / fill / select / read_table / direct_http / page_fetch）；
3. 把页面原始结果映射为类型化 items，不负责最终格式/投影（那是 CLI）。

页面选择器、URL、业务字段只允许出现在 profile / function JSON；本文件不出现具体页面。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from pathlib import Path

from core import ledgerloomconfig
from core.errors import ServiceError
from core.security import redact

DEFAULT_MAX_RESPONSE_BYTES = 5 * 1024 * 1024
from . import capabilities
from .spec import load_system

DEFAULT_MAX = 500


class FunctionError(ServiceError):
    def __init__(self, message, *, function="", service="ledgerloom_runtime"):
        super().__init__(message, service=service)
        self.function = function


def _shared() -> dict:
    for root in _roots():
        p = root / "_shared.json"
        if p.is_file():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
    return {}


def _shared_api_headers() -> dict:
    return dict((_shared().get("api_headers") or {}))


def _roots() -> list[Path]:
    from core import extensions
    return extensions.asset_dirs("functions")


def _root():
    roots = _roots()
    return roots[0] if roots else (ledgerloomconfig.PKG_CONFIG / "functions")


def _iter_specs(root=None):
    bases = [Path(root)] if root else _roots()
    seen = set()
    for base in bases:
        if not base.is_dir():
            continue
        for f in sorted(base.glob("*/*/*.json")):
            try:
                spec = json.loads(f.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if spec.get("id") and spec["id"] not in seen:
                seen.add(spec["id"])
                yield spec


def index(root=None) -> list[dict]:
    out = []
    for spec in _iter_specs(root):
        out.append({"id": spec.get("id"), "mode": spec.get("mode", ""),
                    "deprecated": bool(spec.get("alias_of")),
                    "alias_of": spec.get("alias_of") or "",
                    "system": spec.get("system", ""), "page": spec.get("page", ""),
                    "label": spec.get("label", ""),
                    "params": sorted((spec.get("params") or {}).keys()),
                    "limits": spec.get("limits") or {}, "risk": spec.get("risk") or [],
                    "write": is_write(spec)})
    return sorted(out, key=lambda x: x["id"])


def load(function_id: str, root=None, _seen=None) -> dict:
    """按 id 取契约；`alias_of` 的旧契约解析到新契约（保留 _alias_of 标记）。"""
    _seen = _seen or set()
    for spec in _iter_specs(root):
        if spec.get("id") != function_id:
            continue
        alias = spec.get("alias_of")
        if not alias:
            return spec
        if alias in _seen:
            raise FunctionError(f"契约别名成环: {function_id} -> {alias}", function=function_id)
        target = load(alias, root, _seen | {function_id})
        out = dict(target)
        out["_alias_of"] = alias
        out["_requested"] = function_id
        return out
    raise FunctionError(f"没有功能 {function_id!r}；先 fn list 查看", function=function_id)


def _nested(obj, path: str, default=None):
    if not path:
        return obj
    cur = obj
    for part in (path or "").split("."):
        if not part:
            continue
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _render(value, params, *, now_ms=None):
    """递归替换 {param}；支持 {start_ms}/{end_ms}/{envs_list}。"""
    if isinstance(value, dict):
        return {k: _render(v, params, now_ms=now_ms) for k, v in value.items()}
    if isinstance(value, list):
        return [_render(v, params, now_ms=now_ms) for v in value]
    if not isinstance(value, str):
        return value
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    minutes = int(params.get("minutes", 15) or 15)
    kw = str(params.get("keyword", "") or "")
    special = {"now_ms": now, "end_ms": now, "start_ms": now - minutes * 60 * 1000,
               "envs_list": [x.strip() for x in str(params.get("envs", "pro,gray")).split(",") if x.strip()],
               "keyword_list": [kw] if kw else []}
    exact = re.fullmatch(r"\{([A-Za-z0-9_]+)\}", value)
    if exact and exact.group(1) in special:
        return special[exact.group(1)]
    def repl(m):
        key = m.group(1)
        if key in special:
            return str(special[key])
        return str(params.get(key, ""))
    return re.sub(r"\{([A-Za-z0-9_]+)\}", repl, value)


def resolve_params(spec: dict, params: dict | None = None) -> dict:
    out = {}
    given = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    for name, meta in (spec.get("params") or {}).items():
        meta = meta or {}
        val = given.get(name, meta.get("default"))
        if meta.get("required") and (val is None or val == ""):
            raise FunctionError(f"缺少参数 {name!r}；{meta.get('note', '')}",
                                function=spec.get("id", ""))
        if val is None:
            val = ""
        typ = meta.get("type")
        if typ == "integer":
            try:
                val = int(val)
            except Exception as e:  # noqa: BLE001
                raise FunctionError(f"参数 {name!r} 必须是整数: {val!r}",
                                    function=spec.get("id", "")) from e
            if meta.get("max") is not None:
                val = min(val, int(meta["max"]))
            if meta.get("min") is not None:
                val = max(val, int(meta["min"]))
        if typ == "boolean":
            if isinstance(val, bool):
                pass
            elif isinstance(val, str):
                low = val.strip().lower()
                if low in ("true", "1", "yes", "on"):
                    val = True
                elif low in ("false", "0", "no", "off"):
                    val = False
                else:
                    raise FunctionError(f"参数 {name!r} 必须是布尔值: {val!r}",
                                        function=spec.get("id", ""))
            else:
                val = bool(val)
        if meta.get("cardinality") == "single" and "," in str(val):
            raise FunctionError(f"参数 {name!r} 只允许单值；多值请串行多次调用",
                                function=spec.get("id", ""))
        out[name] = val
    return out


def is_write(spec: dict) -> bool:
    return bool((spec.get("limits") or {}).get("write"))


def _open_url(ps, step: dict, params: dict):
    base = ps.base.rstrip("/")
    env = getattr(ps, "env", "") or ""
    route = ((ps.page_spec.get("env_routes") or {}).get(env)
             or ps.page_spec.get("route", ""))
    if not step.get("query"):
        return ps.open(params)
    q = {}
    for k, v in (step.get("query") or {}).items():
        v = _render(v, params)
        q[k] = json.dumps(v, ensure_ascii=False, separators=(",", ":")) if isinstance(v, (dict, list)) else str(v)
    url = base + route
    sep = "&" if "?" in url else "?"
    url = url + sep + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)
    ps.page.goto(url, wait_until=ps.page_spec.get("wait_until", "domcontentloaded"),
                 timeout=ps.page_spec.get("timeout_ms", 90000))
    ready = ps.page_spec.get("ready")
    if ready:
        ps.frame.wait_for_selector(ready, timeout=ps.page_spec.get("ready_timeout_ms", 30000))
    else:
        try:
            ps.page.wait_for_load_state("networkidle", timeout=ps.page_spec.get("open_wait_ms", 8000))
        except Exception:  # noqa: BLE001
            pass
    return url


def _fetch(ps, step: dict, params: dict):
    from core import telemetry
    telemetry.note(channel="c2", ext=1)
    req = _render(step.get("request") or {}, params)
    method = (req.get("method") or "POST").upper()
    url = req.get("url", "")
    body = req.get("body")
    content_type = req.get("content_type", "application/json")
    form = bool(req.get("form")) or "x-www-form-urlencoded" in content_type
    if form:
        body = urllib.parse.urlencode(body or {}, doseq=True)
        content_type = "application/x-www-form-urlencoded; charset=utf-8"
    js = """async (aJson) => {
      const a = JSON.parse(aJson);
      const r = await fetch(a.url, {method: a.method,
        headers: {'Content-Type': a.content_type || 'application/json'},
        body: a.body === null || a.body === undefined ? undefined :
              (a.form ? a.body : JSON.stringify(a.body)), credentials: 'include'});
      const t = await r.text();
      return {status: r.status, body: t.slice(0, 500000)};
    }"""
    res = ps.page.evaluate(js, json.dumps({"url": url, "method": method,
                                           "content_type": content_type,
                                           "body": body, "form": form}))
    status = int((res or {}).get("status") or 0)
    try:
        data = json.loads((res or {}).get("body") or "{}")
    except Exception as e:  # noqa: BLE001
        raise FunctionError(f"页面接口返回非 JSON（HTTP {status}）", function=step.get("function", "")) from e
    if status != 200:
        raise FunctionError(f"页面接口 HTTP {status}: {str(data)[:300]}")
    return data



def _client_hints(ps) -> str:
    """生成与当前 Chromium 主版本一致的 sec-ch-ua；不读目标页 DOM。"""
    version = getattr(getattr(ps, "browser", None), "version", "") or ""
    major = str(version).split(".")[0]
    if not major:
        return ""
    return (f'"Chromium";v="{major}", "Not.A/Brand";v="24", '
            f'"Google Chrome";v="{major}"')


CHANNEL_OF = {"http_request": "c1", "page_fetch": "c2", "direct_http": "c2"}


def _jar_for(url: str) -> str:
    host = (url or "").split("//", 1)[-1].split("/")[0]
    return f"fn:{host}"


def _extract_embedded_json(body: str, extract: dict):
    """从服务端渲染 HTML 里抠 `id=<id>` 元素内的 JSON。"""
    import html as _html
    import re as _re
    el_id = extract.get("id", "")
    pat = r'id="%s"[^>]*>(.*?)</' % _re.escape(el_id)
    m = _re.search(pat, body, _re.S)
    if not m:
        raise FunctionError(f"页面里没有 id={el_id!r} 的数据块（可能未登录或页面改版）")
    raw = _html.unescape(m.group(1)).strip()
    try:
        return json.loads(raw)
    except ValueError as e:
        raise FunctionError(f"id={el_id!r} 不是合法 JSON: {e}") from e


def _http_request(ps, step: dict, params: dict):
    """C1：纯 stdlib HTTP（不启浏览器）。支持 jar、warmup、form/json、内嵌 JSON 抽取。"""
    from core import httpclient, telemetry
    telemetry.note(channel="c1", ext=1)
    params = dict(params or {})
    base = str(params.get("base_url") or (getattr(ps, "base", "") if ps else "") or "").rstrip("/")
    params.setdefault("base_url", base)
    params.setdefault("origin", base)
    params.setdefault("referer", base + "/")
    req = _render(step.get("request") or {}, params)
    base = str(req.get("base_url") or params.get("base_url") or "").rstrip("/")
    url = str(req.get("url") or "")
    if url.startswith("/"):
        url = base + url
    jar = _render(step.get("session", ""), params) or _jar_for(url)
    warmup = _render(step.get("warmup", ""), params)
    if warmup:
        httpclient.fetch(warmup if warmup.startswith("http") else base + warmup,
                         timeout=int(step.get("warmup_timeout", 30)), max_body=4000, session=jar)
    method = (req.get("method") or "GET").upper()
    body = req.get("body")
    form = req.get("form")
    form_file = _render(step.get("form_file") or req.get("form_file") or "", params)
    if form_file:
        try:
            with open(os.path.expanduser(form_file), encoding="utf-8") as f:
                form = json.load(f)
        except (OSError, ValueError) as e:
            raise FunctionError(f"表单文件不可读取或不是合法 JSON: {form_file} ({e})",
                                function=str(step.get("atom", ""))) from e
        if not isinstance(form, dict) or not form:
            raise FunctionError(f"表单文件顶层必须是非空 JSON 对象: {form_file}",
                                function=str(step.get("atom", "")))
    headers = {k: str(_render(v, params)) for k, v in (step.get("headers") or {}).items()}
    kwargs = {"headers": headers, "timeout": int(step.get("timeout", 30)),
              "max_body": int(step.get("max_body", 4_000_000)), "session": jar}
    if form is not None:
        kwargs["data"] = urllib.parse.urlencode({k: str(_render(v, params)) for k, v in form.items()})
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
    elif body is not None:
        kwargs["json_body"] = _render(body, params)
    res = httpclient.fetch(url, method, **kwargs)
    status = res.get("status") or 0
    if status not in (200, 201, 204):
        raise FunctionError(f"HTTP {status}: {url}", function=str(step.get("atom", "")))
    text = res.get("body") or ""
    extract = step.get("extract") or {}
    if extract.get("kind") == "embedded_json":
        value = _extract_embedded_json(text, extract)
    elif res.get("json") is not None:
        value = res["json"]
    else:
        value = text
    return {"status": status, "value": value}


def _fetch_direct(ps, step: dict, params: dict):
    """C2：走 Playwright request context（带 cookie，不渲染页面；仍是浏览器通道）。"""
    from core import telemetry
    telemetry.note(channel="c2", ext=1)
    import urllib.parse
    base = ps.base.rstrip("/")
    route = ps.page_spec.get("route") or ""
    params = dict(params or {})
    params.setdefault("base_url", base)
    params.setdefault("page_route", route)
    params.setdefault("origin", base)
    params.setdefault("referer", base + route if route.startswith("/") else base + "/" + route)
    params.setdefault("sec_ch_ua", _client_hints(ps))
    req = _render(step.get("request") or {}, params)
    headers = {k: v for k, v in _shared_api_headers().items() if v not in (None, "")}
    headers.update({k: v for k, v in dict(req.get("headers") or {}).items()
                    if v not in (None, "")})
    headers = _render(headers, params)
    url = req.get("url", "")
    if not url.startswith("http"):
        url = ps.base.rstrip("/") + "/" + url.lstrip("/")
    method = (req.get("method") or "POST").upper()
    ctype = (req.get("content_type") or "").lower()
    form = bool(req.get("form")) or "x-www-form-urlencoded" in ctype
    as_json = bool(req.get("json")) or "application/json" in ctype
    body = req.get("body")
    timeout = int(req.get("timeout") or 60000)
    if as_json:
        import json as _json
        headers.setdefault("Content-Type", "application/json")
        payload = _json.dumps(body or {}, ensure_ascii=False)
    else:
        payload = body or {}
    if method == "GET":
        r = ps.page.request.get(url, headers=headers or None, timeout=timeout)
    elif form:
        r = ps.page.request.post(url, form=payload, headers=headers or None, timeout=timeout)
    else:
        r = ps.page.request.post(url, data=payload, headers=headers or None, timeout=timeout)
    status = r.status
    max_bytes = int(req.get("max_bytes") or
                    os.environ.get("LEDGERLOOM_RUNTIME_MAX_RESPONSE_BYTES") or
                    DEFAULT_MAX_RESPONSE_BYTES)
    raw = r.body()
    if len(raw) > max_bytes:
        raise FunctionError(redact(
            f"接口响应体超限：{len(raw)} bytes > {max_bytes} bytes（{url}）；"
            f"可调整 request.max_bytes 或 LEDGERLOOM_RUNTIME_MAX_RESPONSE_BYTES"))
    txt = raw.decode("utf-8", "replace")
    try:
        data = json.loads(txt or "{}")
    except Exception as e:  # noqa: BLE001
        raise FunctionError(redact(f"接口返回非 JSON（HTTP {status}）: {txt[:200]}")) from e
    if status != 200:
        raise FunctionError(redact(f"接口 HTTP {status}: {str(data)[:300]}"))
    expect = req.get("success_code")
    if expect is not None:
        if not isinstance(data, dict):
            raise FunctionError(f"接口业务错误：期望对象，实际 {type(data).__name__}")
        if str(data.get("code")) != str(expect):
            raise FunctionError(redact(f"接口业务错误 code={data.get('code')}: {str(data.get('message') or '')[:200]}"))
    return data


def _read_table(ps, step: dict):
    """读表：支持按表头选择目标表，避免把指标趋势表当成实例表。"""
    table_spec = step.get("table") or (ps.page_spec.get("table") or {})
    find = table_spec.get("find_header") or []
    if not find:
        wait_ms = int(step.get("wait_ms", 8000))
        deadline = time.monotonic() + max(wait_ms, 0) / 1000.0
        while True:
            t = ps.read_table(wait_rows_ms=0).to_dict()
            if (t.get("rows") or []) or time.monotonic() >= deadline:
                return t
            ps.page.wait_for_timeout(500)
    js = """(needJson) => {
      const need = JSON.parse(needJson);
      const tables = Array.from(document.querySelectorAll('table'));
      const t = tables.find(x => {
        const h = (x.querySelector('thead') || x).innerText || '';
        return need.every(k => h.includes(k));
      });
      if (!t) return "{}";
      return JSON.stringify({
        headers: Array.from(t.querySelectorAll('thead th')).map(x => (x.innerText || '').trim()),
        rows: Array.from(t.querySelectorAll('tbody tr')).map(tr =>
          Array.from(tr.querySelectorAll('td')).map(td => (td.innerText || '').trim())),
        pager: null, inputs: [], title: document.title, url: location.href
      });
    }"""
    wait_ms = int(step.get("wait_ms", 10000))
    deadline = time.monotonic() + max(wait_ms, 0) / 1000.0
    while True:
        raw = ps.page.evaluate(js, json.dumps(find))
        raw = json.loads(raw) if isinstance(raw, str) else raw
        if raw:
            raw["pager"] = raw.get("pager") or {}
            if (raw.get("rows") or []) or time.monotonic() >= deadline:
                return raw
        if time.monotonic() >= deadline:
            return {"headers": [], "rows": [], "pager": {}, "inputs": [],
                    "title": ps.page.title(), "url": ps.page.url}
        ps.page.wait_for_timeout(500)


def _atom(ps, step: dict, params: dict, ctx: dict):
    name = step.get("atom", "")
    if name == "sso.ensure":
        from core import auth as _auth
        return _auth.ensure_page(ps)
    if name == "page.open":
        from core import telemetry
        telemetry.note(channel="c3", ext=1)
        return {"url": _open_url(ps, step, params)}
    if name == "click":
        st = _render(step, params)
        return ps.click(selector=st.get("selector", ""), text=st.get("text", ""))
    if name == "fill":
        return {"filled": ps.fill(_render(step.get("values") or {}, params),
                                  _render(step.get("selectors") or {}, params))}
    if name == "open_select":
        st = _render(step, params)
        return ps.click(selector=st.get("selector", ""))
    if name == "select_option":
        st = _render(step, params)
        return ps.select(st.get("selector", ""), label=st.get("label", ""),
                         value=st.get("value", ""))
    if name == "read_table":
        t = _read_table(ps, step)
        ctx["table"] = t
        return {"rows": len(t.get("rows") or []), "headers": t.get("headers") or []}
    if name == "read_page":
        page_no = int(params.get("page", 1) or 1)
        page_size = int(params.get("pageSize", 0) or 0) or None
        if page_size:
            ps.set_page_size(page_size)
        if page_no > 1:
            ps.goto_page(page_no)
        t = _read_table(ps, step)
        st = ps.page_state()
        ctx["table"] = t
        ctx["pagination"] = {"mode": st.get("mode"), "page": st.get("page", page_no),
                             "pageSize": st.get("pageSize", page_size or 0),
                             "total": st.get("total"), "pageCount": st.get("pageCount"),
                             "hasNext": st.get("hasNext")}
        return {"page": st.get("page"), "rows": len(t.get("rows") or []),
                "hasNext": st.get("hasNext")}
    if name == "page_fetch":
        data = _fetch(ps, step, params)
        ctx["response"] = data
        return {"code": data.get("code"), "keys": sorted(data.keys())}
    if name == "http_request":
        got = _http_request(ps, step, params)
        ctx["response"] = got.get("value")
        return {"status": got.get("status"), "keys": sorted(got["value"])[:12] if isinstance(got.get("value"), dict) else None}
    if name == "direct_http":
        data = _fetch_direct(ps, step, params)
        ctx["response"] = data
        if isinstance(data, dict):
            return {"code": data.get("code"), "keys": sorted(data.keys())}
        return {"code": 200, "count": len(data) if isinstance(data, list) else 1}
    if name == "inspect_page":
        raw = ps.page.evaluate("""() => JSON.stringify({
          url: location.href, title: document.title,
          tables: Array.from(document.querySelectorAll('table')).map(t => ({
            headers: Array.from(t.querySelectorAll('thead th')).map(x => (x.innerText||'').trim()),
            rowCount: t.querySelectorAll('tbody tr').length
          })),
          buttons: Array.from(document.querySelectorAll('button,a,[role=button]'))
            .filter(e => e.offsetWidth || e.offsetHeight)
            .map(x => (x.innerText||'').replace(/\\s+/g,' ').trim()).filter(Boolean)
            .filter((x,i,arr) => arr.indexOf(x) === i).slice(0,80),
          inputs: Array.from(document.querySelectorAll('input')).map(x => ({id:x.id||'',placeholder:x.placeholder||''})).filter(x=>x.id||x.placeholder).slice(0,50),
          text: (document.body ? document.body.innerText : '').replace(/\\s+/g,' ').slice(0,500)
        })""")
        st = json.loads(raw) if isinstance(raw, str) else (raw or {})
        st["button_count"] = len(st.get("buttons") or [])
        st["input_count"] = len(st.get("inputs") or [])
        st["table_count"] = len(st.get("tables") or [])
        st["has_query"] = any("查询" in str(x) for x in (st.get("buttons") or []))
        st["has_loading_more"] = "加载更多" in str(st.get("text") or "")
        ctx["structure"] = st
        return {"url": st.get("url"), "title": st.get("title")}
    raise FunctionError(f"未知原子能力 {name!r}")


def _map_items(spec: dict, ctx: dict):
    output = spec.get("output") or {}
    schema = output.get("schema") or {}
    if output.get("from") == "table":
        rows = ((ctx.get("table") or {}).get("rows") or [])
        headers = (ctx.get("table") or {}).get("headers") or []
        return capabilities.map_table(rows, {"schema": schema}, headers=headers), schema, ctx.get("table")
    if output.get("from") == "structure":
        item = ctx.get("structure") or {}
        return (capabilities.map_records([item], {"schema": schema}) if item else [],
                schema, item)
    records = _nested(ctx.get("response") or {}, output.get("records", ""), default=[])
    if isinstance(records, dict):
        records = [records]
    return (capabilities.map_records(records if isinstance(records, list) else [], {"schema": schema}),
            schema, ctx.get("response"))


BROWSER_ATOMS = {"page.open", "click", "fill", "open_select", "select_option",
                 "read_table", "read_page", "page_fetch", "direct_http", "inspect_page"}


def _needs_browser(spec: dict) -> bool:
    for st in spec.get("steps") or []:
        for s2 in [st] + list(st.get("fallback") or []):
            if s2.get("atom") in BROWSER_ATOMS:
                return True
    return False


def _run_impl(spec: dict, params: dict, base_url: str, include_raw: bool = False) -> dict:
    """`impl` 直调：契约只做参数校验与输出投影，执行交给已优化实现。"""
    target = spec.get("impl") or ""
    if ":" not in target:
        raise FunctionError(f"impl 写法应为 module:function，实际 {target!r}",
                            function=str(spec.get("id", "")))
    mod_name, fn_name = target.split(":", 1)
    import importlib
    try:
        func = getattr(importlib.import_module(mod_name), fn_name)
    except (ImportError, AttributeError) as e:
        raise FunctionError(f"impl 不可用 {target!r}: {e}", function=str(spec.get("id", ""))) from e
    res = func(params, base_url=base_url) or {}
    items = res.get("items") or []
    schema = (spec.get("output") or {}).get("schema") or {}
    keep = {k: v for k, v in res.items() if k not in ("items",)}
    out = {"id": spec.get("id"), "data": {"items": items},
           "schema": {k: (v or {}).get("type", "") for k, v in schema.items()},
           "pagination": {"mode": "single", "page": 1, "pageSize": 0, "hasNext": False},
           "fidelity": {"rowCount": len(items), "truncated": False},
           "channel": res.get("channel") or spec.get("channel") or "",
           "fallbackReason": res.get("fallbackReason") or "",
           "impl": target, "meta": keep}
    if include_raw:
        out["raw"] = res
    return out


def _execute_on(ps, spec: dict, params: dict, page: int, page_size: int,
                offset=None, include_raw=False, skip_open=False):
    """在给定 PageSession 上执行单页；页面会话由调用方持有。"""
    paging = spec.get("pagination") or {}
    params = dict(params)
    params["page"] = int(page)
    params["pageSize"] = int(page_size)
    if offset is not None:
        params["offset"] = offset
    ctx = {}
    for step in spec.get("steps") or []:
        if skip_open and step.get("atom") == "page.open":
            continue
        chain = [step] + list(step.get("fallback") or [])
        last = None
        for i, st in enumerate(chain):
            try:
                _atom(ps, st, params, ctx)
                ctx["channel"] = CHANNEL_OF.get(st.get("atom", ""), "c3")
                from core import telemetry as _tel
                _tel.note(channel=ctx["channel"], fallback=bool(i))
                if i:
                    ctx["fallbackReason"] = (f"{chain[0].get('atom')} 失败: {last}"[:200]
                                             if last else "")
                break
            except Exception as e:  # noqa: BLE001
                last = e
        else:
            raise FunctionError(f"步骤 {step.get('atom')} 及其 fallback 全部失败: {last}")
    items, schema, raw = _map_items(spec, ctx)
    mode = paging.get("mode", "single")
    meta = ctx.get("pagination") or {}
    if mode == "page":
        has_next = bool(meta.get("hasNext"))
        page_meta = {"mode": mode, "page": int(meta.get("page") or page),
                     "pageSize": int(meta.get("pageSize") or page_size),
                     "total": meta.get("total"), "pageCount": meta.get("pageCount"),
                     "hasNext": has_next}
    elif mode == "offset":
        has_next = len(items) >= page_size
        page_meta = {"mode": mode, "page": int(page), "pageSize": page_size,
                     "hasNext": has_next,
                     "offset": items[-1].get(paging.get("offset_param", "offset")) if items else None}
    elif mode == "api_page":
        has_next = len(items) >= page_size
        page_meta = {"mode": mode, "page": int(page), "pageSize": page_size,
                     "hasNext": has_next}
    else:
        has_next = False
        page_meta = {"mode": "single", "page": 1, "pageSize": 0, "hasNext": False}
    out = {"id": spec.get("id"), "data": {"items": items},
           "channel": ctx.get("channel") or spec.get("channel") or "",
           "fallbackReason": ctx.get("fallbackReason") or "",
           "schema": {k: (v or {}).get("type", "") for k, v in schema.items()},
           "pagination": page_meta,
           "fidelity": {"page": page_meta.get("page"), "pageSize": page_meta.get("pageSize"),
                        "rowCount": len(items), "hasNext": has_next,
                        "truncated": False, "rawRows": len((ctx.get("table") or {}).get("rows") or [])}}
    if include_raw:
        out["raw"] = {"table": ctx.get("table"), "response": ctx.get("response")}
    return out


def _attach_ps(system: str, page_name: str, session: str, base_url: str = ""):
    from browser import host
    from .session import PageSession
    meta = host.load(session)
    if not meta or not host.alive(meta):
        raise FunctionError(f"page 会话 {session!r} 不存在或已死；先 page up", function=session)
    from .spec import load_system
    envs = (load_system(system)[0].get("envs") or {})
    env = next(iter(envs), "prod")
    return PageSession.attach(meta["http"], system, page_name, env, open_page=False,
                              base=base_url or None)


def _snapshot(ps, out_dir: str, page: int):
    import os
    out_dir = os.path.abspath(os.path.expanduser(out_dir))
    os.makedirs(out_dir, exist_ok=True)
    png = os.path.join(out_dir, f"page-{page}.png")
    html = os.path.join(out_dir, f"page-{page}.html")
    ps.shot(png, full_page=True)
    with open(html, "w", encoding="utf-8") as f:
        f.write(ps.page.content())
    return {"page": page, "screenshot": png, "dom": html, "url": ps.page.url}


def _planned_write(spec: dict, params: dict, base_url: str = "") -> dict:
    """写功能的统一 dry-run 结果：只渲染/展示计划，不执行任何原子步骤。"""
    clean = {k: v for k, v in params.items() if k not in ("confirm", "base_url")}
    requests = []
    for step in spec.get("steps") or []:
        req = _render(step.get("request") or {}, params)
        if req:
            requests.append({"atom": step.get("atom", ""),
                             "method": str(req.get("method") or "GET").upper(),
                             "url": str(req.get("url") or ""),
                             "formFile": _render(step.get("form_file") or req.get("form_file") or "", params),
                             "formKeys": sorted((req.get("form") or {}).keys()) if isinstance(req.get("form"), dict) else []})
    output = spec.get("output") or {}
    return {"id": spec.get("id"), "mode": spec.get("mode", ""), "system": spec.get("system", ""),
            "page": spec.get("page"), "params": params,
            "schema": {k: (v or {}).get("type", "") for k, v in (output.get("schema") or {}).items()},
            "risk": spec.get("risk") or [], "limits": spec.get("limits") or {},
            "data": {"items": []}, "channel": "planned", "planned": True,
            "pagination": {"mode": "single", "page": 1, "pageSize": 0, "hasNext": False},
            "fidelity": {"rowCount": 0, "truncated": False},
            "preview": {"dryRun": True, "function": spec.get("id"),
                        "baseUrl": base_url or params.get("base_url") or "",
                        "requests": requests, "params": clean,
                        "risk": spec.get("risk") or [], "limits": spec.get("limits") or {},
                        "note": "未提交：确认目标与影响后加 --yes（或 --param confirm=true）才执行写操作"}}


def run_page(function_id: str, params: dict | None = None, *, page: int = 1,
             page_size: int = 0, offset=None, include_raw=False, root=None,
             page_session: str = "", snapshot_dir: str = "", base_url: str = "",
             env: str = "", confirmed: bool = False) -> dict:
    """执行一个功能的**单页**；可直接附着到已有 page 会话。"""
    spec = load(function_id, root)
    params = resolve_params(spec, params)
    system, page_name = spec.get("system", ""), spec.get("page", "")
    from .spec import load_system as _load_system
    _sys = _load_system(system)[0]
    if _sys.get("endpoint_required") and not base_url and not page_session:
        raise FunctionError(f"{function_id} 需要显式端点：--endpoint-file/--endpoint 或 --base-url",
                            function=function_id)
    if not system or not page_name:
        raise FunctionError(f"功能 {function_id} 缺少 system/page", function=function_id)
    if base_url:
        params["base_url"] = base_url.rstrip("/")
    if is_write(spec) and not (confirmed or params.get("confirm") is True):
        return _planned_write(spec, params, base_url)
    paging = spec.get("pagination") or {}
    page_size = int(page_size or paging.get("page_size") or 10)
    if spec.get("impl"):
        return _run_impl(spec, params, base_url, include_raw)
    if not _needs_browser(spec):
        out = _execute_on(None, spec, params, page, page_size, offset, include_raw)
        out["pageRef"] = {"session": "", "url": ""}
        return out
    if page_session:
        ps = _attach_ps(system, page_name, page_session, base_url)
        try:
            ps.__enter__()
            out = _execute_on(ps, spec, params, page, page_size, offset, include_raw,
                              skip_open=page > 1)
            if snapshot_dir:
                out["snapshots"] = [_snapshot(ps, snapshot_dir, page)]
            out["pageRef"] = {"session": page_session, "url": ps.page.url}
            return out
        except FunctionError:
            raise
        except Exception as e:  # noqa: BLE001
            raise FunctionError(redact(f"{function_id} 执行失败: {type(e).__name__}: {e}"),
                                function=function_id) from e
        finally:
            try:
                ps.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass
    from .session import PageSession
    from .spec import load_system
    sys_spec = load_system(system)[0]
    envs = (sys_spec.get("envs") or {})
    env = env or spec.get("env") or "prod"
    if env not in envs:
        env = next(iter(envs), "prod")
    try:
        with PageSession(system, page_name, env, open_page=False,
                         base=base_url or None) as ps:
            out = _execute_on(ps, spec, params, page, page_size, offset, include_raw)
            if snapshot_dir:
                out["snapshots"] = [_snapshot(ps, snapshot_dir, page)]
            out["pageRef"] = {"session": "", "url": ps.page.url}
            return out
    except FunctionError:
        raise
    except Exception as e:  # noqa: BLE001
        raise FunctionError(redact(f"{function_id} 执行失败: {type(e).__name__}: {e}"),
                            function=function_id) from e

def _agg_key(item: dict, fields):
    return tuple(item.get(f) for f in (fields or []))


def run_pages(function_id: str, params: dict | None = None, *, page_size: int = 0,
              pages: int = 1, all_pages: bool = False, max_pages: int = 5,
              include_raw=False, root=None, page_session: str = "",
              snapshot_dir: str = "", base_url: str = "", env: str = "",
              confirmed: bool = False) -> dict:
    """CLI 聚合层：串行翻页，拼接/去重/排序，返回一份 items 和聚合 fidelity。"""
    spec = load(function_id, root)
    if is_write(spec) and (all_pages or int(pages or 1) > 1):
        raise FunctionError(f"{function_id} 是写功能，limits.max_calls_per_run=1；一次只允许 --pages 1",
                            function=function_id)
    paging = spec.get("pagination") or {}
    ps = int(page_size or paging.get("page_size") or 10)
    target = max(1, int(pages or 1))
    cap = max(1, min(int(max_pages or 5), 50))
    if all_pages:
        target = cap
    all_items, per_page, raws, snaps = [], [], [], []
    extra = {}
    stop_reason = "pages"
    page = 1
    offset = None
    while page <= target and page <= cap:
        single = run_page(function_id, params, page=page, page_size=ps,
                          offset=offset, include_raw=include_raw, root=root,
                          page_session=page_session,
                          snapshot_dir=snapshot_dir, base_url=base_url, env=env,
                          confirmed=confirmed)
        if single.get("planned"):
            return single
        if not extra:
            extra = {k: single.get(k) for k in ("channel", "fallbackReason", "impl") if single.get(k)}
        items = single["data"]["items"]
        all_items.extend(items)
        per_page.append(len(items))
        if include_raw:
            raws.append(single.get("raw"))
        if single.get("snapshots"):
            snaps.extend(single["snapshots"])
        has_next = bool((single.get("pagination") or {}).get("hasNext"))
        if not has_next:
            stop_reason = "no_next_page"
            break
        if not all_pages and page >= target:
            stop_reason = "pages"
            break
        if page >= cap:
            stop_reason = "max_pages"
            break
        if paging.get("mode") == "offset":
            offset = (single.get("pagination") or {}).get("offset")
            if offset is None:
                stop_reason = "no_offset"
                break
        page += 1
    items = all_items
    agg = spec.get("aggregation") or {}
    if agg.get("dedupe"):
        seen, uniq = set(), []
        for it in items:
            key = _agg_key(it, agg.get("key") or [])
            if key in seen:
                continue
            seen.add(key)
            uniq.append(it)
        items = uniq
    if agg.get("sortBy"):
        rev = (agg.get("sortOrder") or "asc").lower() == "desc"
        items = sorted(items, key=lambda x: (x.get(agg["sortBy"]) is None,
                                             x.get(agg["sortBy"])), reverse=rev)
    out = {"id": function_id, "mode": spec.get("mode", ""), "system": spec.get("system"),
           "page": spec.get("page"),
           "params": resolve_params(spec, params), "schema": None,
           "data": {"items": items},
           "fidelity": {"pageSize": ps, "pagesRequested": target,
                        "pagesFetched": len(per_page), "perPage": per_page,
                        "acquired": len(all_items), "deduped": len(all_items) - len(items),
                        "returned": len(items), "truncated": False,
                        "stopReason": stop_reason}}
    # schema 取自单页结果
    if per_page:
        # 单页已经映射过，schema 从 function spec 生成
        output = spec.get("output") or {}
        out["schema"] = {k: (v or {}).get("type", "") for k, v in (output.get("schema") or {}).items()}
    out.update(extra)
    if include_raw:
        out["raw"] = {"pages": raws}
    if page_session:
        out["pageRef"] = {"session": page_session}
    if snapshot_dir:
        out["snapshots"] = snaps
    return out


def run(function_id: str, params: dict | None = None, *, include_raw=False, root=None) -> dict:
    """兼容旧入口：默认只执行第 1 页，不做跨页聚合。"""
    return run_page(function_id, params, page=1, include_raw=include_raw, root=root)

def matrix(root=None) -> dict:
    """页面/功能覆盖矩阵：system -> page -> ui/api/blocked/missing。

    只读本地契约，不触网；用于发现“有页面没功能、有功能没 API/UI”的缺口。
    """
    if root:
        bases = [Path(root)]
        page_roots = [Path(root).parent / "page-profiles"]
    else:
        from core import extensions
        bases = _roots()
        page_roots = extensions.asset_dirs("page-profiles")
    # 兼容别名（alias_of）不参与覆盖矩阵，避免“有功能没页面”
    funcs = {x["id"]: x for x in index(root) if not x.get("deprecated")}
    by_page = {}
    for f in funcs.values():
        by_page.setdefault((f.get("system", ""), f.get("page", "")), []).append(f)
    systems = []
    seen_dirs = set()
    sysdirs = []
    for page_root in page_roots:
        for sd in sorted(page_root.glob("*/pages")):
            key = str(sd.resolve())
            if key not in seen_dirs:
                seen_dirs.add(key)
                sysdirs.append(sd)
    for sysdir in sysdirs:
        system = sysdir.parent.name
        pages = []
        for f in sorted(sysdir.glob("*.json")):
            import json as _json
            try:
                spec = _json.loads(f.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            page = spec.get("name") or f.stem
            fs = by_page.pop((system, page), [])
            ui = [x["id"] for x in fs if x.get("mode") == "ui"]
            api = [x["id"] for x in fs if x.get("mode") == "api"]
            blocked = [x["id"] for x in fs
                       if any(str(r).startswith("blocked") for r in (x.get("risk") or []))]
            if ui and api:
                status = "both"
            elif ui:
                status = "ui-only"
            elif api:
                status = "api-only"
            else:
                status = "missing"
            pages.append({"page": page, "route": spec.get("route", ""),
                          "status": status, "ui": ui, "api": api,
                          "blocked": blocked})
        if pages:
            systems.append({"system": system, "pages": pages})
    # 有功能但没有对应 page profile 的（契约错误/孤儿）
    orphans = [{"id": fid, "system": k[0], "page": k[1]}
               for k, vals in by_page.items() for fid in [x["id"] for x in vals]]
    return {"systems": systems,
            "totals": {"systems": len(systems),
                       "pages": sum(len(x["pages"]) for x in systems),
                       "ui": sum(1 for x in funcs.values() if x.get("mode") == "ui"),
                       "api": sum(1 for x in funcs.values() if x.get("mode") == "api"),
                       "blocked": sum(1 for x in funcs.values()
                                      if any(str(r).startswith("blocked") for r in (x.get("risk") or [])))},
            "orphans": orphans}
