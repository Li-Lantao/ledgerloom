# -*- coding: utf-8 -*-
"""page 命令 surface：外部浏览器 attach + 原子动作 + 接管用的出口。

薄封装的边界：
- 每条命令 = 一次 pageops 调用；这里不写任何选择器/URL/业务字段（都在 page profile JSON 里）；
- 不拥有浏览器：进程/context 归 browser.host，命令结束只 detach；
- 逃生口只有两个：`page eval --js`（页面内）与 `page attach`（拿 endpoint 自己连）。
"""
from __future__ import annotations

import json
import os

from browser import host
from cli import common
from contracts import Fidelity, Lossy, Result
from core.security import redact
from pageops import PageSession
from pageops.annotate import AnnotationError, annotate as annotate_image
from pageops.capture import CaptureError, capture_page
from pageops.session import PageUnreachable
from pageops.params import list_params, list_presets
from pageops.spec import load_system


def _meta_or_fail(session: str, a, *, auto: bool = True) -> tuple[dict | None, int | None]:
    """会话不存在/已死时：默认**自动起一个**（与 webcli 的隐式会话一致）。"""
    meta = host.load(session)
    alive = bool(meta) and host.alive(meta)
    if not alive:
        if not meta and getattr(a, "no_auto", False):
            return None, common.emit(Result.blocked("page", error={
                "kind": "no_session", "message": f"session {session} 不存在，先 page up"}), a)
        meta = host.up(session)
    host.touch(session)
    return meta, None


def _kv(items, what: str) -> dict:
    out = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--{what} 需要 k=v，收到 {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


def _resp_payload(resp) -> dict:
    body = (resp.text() or "")[:4000]
    out = {"url": resp.url, "status": resp.status, "body": body}
    try:
        out["json"] = json.loads(body)
    except Exception:  # noqa: BLE001
        pass
    return out


def _env_of(a) -> str:
    """--env 未给时用 profile 的第一个环境（vrs-uat 只有 uat，cabin 只有 uat）。"""
    env = (getattr(a, "env", "") or "").strip()
    if env:
        return env
    try:
        from pageops.spec import load_system
        spec, _ = load_system(a.system)
        envs = spec.get("envs") or {}
        return "uat" if "uat" in envs else (next(iter(envs), "prod"))
    except Exception:  # noqa: BLE001
        return "prod"


def _enter(a, meta: dict):
    return PageSession.attach(meta["http"], a.system, a.page, _env_of(a),
                              tab=getattr(a, "tab", None),
                              tab_url=getattr(a, "tab_url", "") or "")


def _arg_warnings(a, meta: dict) -> list[str]:
    """会话是按别的系统起的、缺本系统所需 Chrome 参数时给出提示（不阻断）。"""
    try:
        spec, _ = load_system(a.system)
    except Exception:  # noqa: BLE001
        return []
    need = list((spec.get("browser") or {}).get("args") or [])
    if not need:
        return []
    have = list(meta.get("args") or [])
    missing = [x for x in need if x not in have]
    if not missing:
        return []
    return [f"会话 {meta.get('session')} 启动时缺这些 Chrome 参数（可能影响 {a.system}）："
            f"{missing}；可 page down 后用 --system {a.system} 重起，或 page up 时加 --arg"]


def _ensure_login(a, ps) -> None:
    """Delegate optional login flow to installed AuthProvider; core stays vendor-neutral."""
    try:
        from pageops.spec import load_system
        spec, _ = load_system(a.system)
    except Exception:  # noqa: BLE001
        return
    if (spec.get("auth") or {}).get("type") not in (None, "none"):
        return
    base = getattr(ps, "base", "") or ""
    if not base and isinstance((spec.get("envs") or {}).get(_env_of(a)), str):
        base = (spec.get("envs") or {}).get(_env_of(a), "")
    if not base:
        return
    ps.base = base
    from core import auth
    auth.ensure_page(ps)


def _apply_endpoint(a, ps) -> str:
    """在任何登录/导航前，把需求端点解析到 session base。"""
    if not (getattr(a, "endpoint", "") or getattr(a, "base_url", "")):
        return ""
    from core import endpoints
    base = endpoints.base_url_for(
        endpoint_file=getattr(a, "endpoint_file", ""),
        endpoint_id=getattr(a, "endpoint", ""),
        base_url=getattr(a, "base_url", ""),
        system=getattr(a, "system", ""), env=getattr(a, "env", "") or "prod")
    if base:
        ps.base = base
    return base


def _with_session(a, meta: dict, action):
    """attach → 执行 → detach；任何异常都转成信封，不把 traceback 丢给 agent。"""
    ps = _enter(a, meta)
    try:
        ps.__enter__()
    except Exception as e:  # 连接/登录失败
        return common.emit(Result.failed(f"page.{a.cmd}",
                                         error={"kind": "attach",
                                                "message": redact(f"{type(e).__name__}: {e}")}), a)
    try:
        _apply_endpoint(a, ps)
        _ensure_login(a, ps)
        return action(ps)
    except PageUnreachable as e:
        return common.emit(Result.failed(f"page.{a.cmd}",
                                        error={"kind": "unreachable", "message": str(e)}), a)
    except Exception as e:
        snap = {}
        try:
            snap = {"url": ps.page.url, "title": ps.page.title()}
            if getattr(a, "cmd", "") == "open":
                shot = host.session_dir(meta["session"]) / f"fail-{int(__import__('time').time())}.png"
                ps.page.screenshot(path=str(shot))
                snap["shot"] = str(shot)
        except Exception:
            pass
        return common.emit(Result.failed(f"page.{a.cmd}", data=snap,
                                         error={"kind": "page",
                                                "message": redact(f"{type(e).__name__}: {e}")}), a)
    finally:
        ps.__exit__(None, None, None)


def _tab_index(ps) -> int:
    try:
        pages = list(ps.context.pages)
        return pages.index(ps.page)
    except Exception:  # noqa: BLE001
        return -1


def _fingerprint(ps, session: str) -> dict:
    fp = {"url": ps.page.url, "title": ps.page.title()}
    host.write_fingerprint(session, fp)
    return fp


def _endpoint_payload(meta: dict) -> dict:
    return {"session": meta.get("session"), "endpoint": meta.get("ws"), "http": meta.get("http"),
            "pid": meta.get("pid"), "profile": meta.get("profile"),
            "createdAt": meta.get("createdAt"), "ttl": meta.get("ttl"),
            "pinned": meta.get("pinned", False)}


def _table_result(ps, a) -> int:
    t = ps.read_table()
    pages = int((t.pager or {}).get("pages") or 1)
    multi = pages > 1
    lossy = []
    if multi:
        lossy.append(Lossy(kind="pagination",
                           detail=f"只读了当前页 {len(t.rows)} 行；分页显示共 {pages} 页"
                                  f"（total={(t.pager or {}).get('total')}），其余页未读",
                           recoverable=True, how="翻页重读，或改用 db 侧口径核对"))
    res = Result.completed(
        "page.read-table", data=t.to_dict(),
        fidelity=Fidelity(row_count=len(t.rows), returned_rows=len(t.rows),
                          truncated=multi, next_page=2 if multi else None,
                          timezone="Asia/Shanghai"),
        lossy=lossy,
        correlation={"url": t.url, "title": t.title},
    )
    res.allow_partial = bool(getattr(a, "allow_partial", False))
    return common.emit(res, a)


def _params_of(a) -> dict:
    params = {}
    for item in getattr(a, "param", None) or []:
        if "=" not in item:
            raise ValueError(f"--param 需要 k=v 形式，收到 {item!r}")
        k, v = item.split("=", 1)
        params[k.strip()] = v
    return params


def _presets(a) -> int:
    try:
        spec, pages = load_system(a.system)
    except Exception as e:  # noqa: BLE001
        return common.emit(Result.failed("page.presets",
                                         error={"kind": "profile", "message": str(e)}), a)
    page_spec = pages.get(a.page)
    if not page_spec:
        return common.emit(Result.failed("page.presets", error={
            "kind": "page", "message": f"{a.system} 没有页面 {a.page!r}；可选: {sorted(pages)}"}), a)
    data = {"system": a.system, "page": a.page, "route": page_spec.get("route", ""),
            "params": list_params(page_spec), "presets": list_presets(page_spec)}
    return common.emit(Result.completed("page.presets", data=data), a)



def _inspect_data(ps) -> dict:
    raw = ps.page.evaluate("""() => JSON.stringify({
      tables: Array.from(document.querySelectorAll('table')).map(t => ({
        headers: Array.from(t.querySelectorAll('thead th')).map(x => (x.innerText || '').trim()),
        rowCount: t.querySelectorAll('tbody tr').length
      })).filter(t => t.headers.length || t.rowCount),
      buttons: Array.from(document.querySelectorAll('button,a,[role=button]'))
        .filter(e => e.offsetWidth || e.offsetHeight)
        .map(e => ({
          id: e.id || '', text: (e.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 80),
          disabled: !!e.disabled
        })).filter(x => x.id || x.text)
        .filter((x, i, arr) => arr.findIndex(y => y.id === x.id && y.text === x.text) === i)
        .slice(0, 80),
      inputs: Array.from(document.querySelectorAll('input,select,textarea')).filter(e => e.offsetWidth || e.offsetHeight).map(e => ({
        id: e.id || '', tag: e.tagName.toLowerCase(), type: e.type || '', placeholder: e.placeholder || ''
      })).filter(x => x.id || x.placeholder)
    })""")
    facts = json.loads(raw) if isinstance(raw, str) else (raw or {})
    return {"url": ps.page.url, "title": ps.page.title(),
            "pagination": ps.page_state(),
            "tables": facts.get("tables") or [],
            "buttons": facts.get("buttons") or [],
            "inputs": facts.get("inputs") or []}


def _snapshot_capture(ps, out_dir: str, *, full: bool = False, no_dom: bool = False):
    os.makedirs(out_dir, exist_ok=True)
    png = os.path.join(out_dir, "page.png")
    errors = []
    try:
        ps.shot(png, full_page=full)
    except Exception as e:  # noqa: BLE001
        errors.append(redact(f"截图失败：{type(e).__name__}: {e}"))
    data = {"url": ps.page.url, "title": ps.page.title(),
            "screenshot": png if os.path.exists(png) else None,
            "pagination": None}
    try:
        data["pagination"] = ps.page_state()
    except Exception as e:  # noqa: BLE001
        errors.append(redact(f"分页状态读取失败：{type(e).__name__}: {e}"))
    if not no_dom:
        html = os.path.join(out_dir, "page.html")
        try:
            with open(html, "w", encoding="utf-8") as f:
                f.write(ps.page.content())
            data["dom"] = html
        except Exception as e:  # noqa: BLE001
            data.update({"dom": None, "degraded": True,
                         "domError": redact(f"{type(e).__name__}: {e}")})
            errors.append(redact(f"DOM 读取失败：{type(e).__name__}: {e}"))
    return data, errors


def run(a) -> int:
    cmd = a.cmd

    if cmd == "annotate":
        try:
            data = annotate_image(a.capture, a.annotations, a.out_path)
        except AnnotationError as e:
            return common.emit(Result.failed("page.annotate", error={
                "kind": e.kind, "message": redact(e.message)}), a)
        return common.emit(Result.completed("page.annotate", data=data,
                                            warnings=["标注图可能含敏感信息，按需留存"]), a)

    if cmd == "up":
        host.reap()
        args = list(getattr(a, "arg", None) or [])
        if getattr(a, "system", ""):
            spec, _pages = load_system(a.system)
            args += list((spec.get("browser") or {}).get("args") or [])
        meta = host.up(a.session, headed=a.headed, ttl=a.ttl, chrome=a.chrome,
                       profile=a.profile, args=args or None,
                       locale=getattr(a, "locale", "") or "",
                       timezone=getattr(a, "timezone", "") or "")
        return common.emit(Result.completed("page.up", data=_endpoint_payload(meta) | {"reused": meta.get("reused")}), a)

    if cmd == "down":
        return common.emit(Result.completed("page.down", data=host.down(a.session)), a)

    if cmd == "status":
        st = host.status(a.session)
        res = Result.completed("page.status", data=st) if st.get("alive") else \
            Result.blocked("page.status", data=st, error={"kind": "not_alive", "message": "会话不在"})
        return common.emit(res, a)

    if cmd == "list":
        items = host.list_sessions()
        return common.emit(Result.completed("page.list", data={"sessions": items, "count": len(items)}), a)

    if cmd == "reap":
        return common.emit(Result.completed("page.reap", data={"reaped": host.reap()}), a)

    if cmd == "pin":
        return common.emit(Result.completed("page.pin", data=host.pin(a.session, a.ttl)), a)

    if cmd == "unpin":
        return common.emit(Result.completed("page.unpin", data=host.unpin(a.session)), a)

    if cmd == "presets":
        return _presets(a)

    meta, rc = _meta_or_fail(a.session, a)
    if rc is not None:
        return rc

    if cmd == "attach":
        data = _endpoint_payload(meta)
        if a.python:
            data["snippet"] = (
                "from playwright.sync_api import sync_playwright\n"
                f'with sync_playwright() as p:\n'
                f'    b = p.chromium.connect_over_cdp("{meta["http"]}")\n'
                f'    pg = b.contexts[0].pages[-1]\n'
                f'    # 随便接管；只 b.close()，别关 context\n'
            )
        return common.emit(Result.completed("page.attach", data=data), a)

    if cmd == "tabs":
        def _tabs(ps):
            pages = list(ps.context.pages)
            items = []
            for i, pg in enumerate(pages):
                try:
                    items.append({"index": i, "url": pg.url, "title": pg.title()})
                except Exception:  # noqa: BLE001
                    items.append({"index": i, "url": "", "title": ""})
            return common.emit(Result.completed("page.tabs", data={
                "count": len(items), "tabs": items, "current": _tab_index(ps)}), a)
        return _with_session(a, meta, _tabs)

    if cmd == "close-tab":
        def _close_tab(ps):
            idx = getattr(a, "tab", None)
            pages = list(ps.context.pages)
            if len(pages) <= 1 and (idx is None or idx in (-1, 0, len(pages) - 1)):
                return common.emit(Result.blocked("page.close-tab", error={
                    "kind": "last_tab", "message": "只剩一个 tab，不能关；用 page down 结束会话"}), a)
            target = pages[idx if idx is not None else len(pages) - 1]
            url = target.url
            target.close()
            return common.emit(Result.completed("page.close-tab", data={"closed": idx, "url": url}), a)
        return _with_session(a, meta, _close_tab)

    if cmd == "open":
        notes = _arg_warnings(a, meta)

        def _open(ps):
            base = _apply_endpoint(a, ps)
            with ps.watch() as obs:
                raw_url = getattr(a, "url", "") or ""
                if raw_url:
                    ps._preflight(raw_url)      # 裸 URL 也要先探可达，避免等 90s 超时
                    if getattr(a, "new_tab", False):
                        ps.page = ps.context.new_page()
                    ps.page.goto(raw_url, wait_until="domcontentloaded",
                                 timeout=getattr(a, "timeout", 0) or 90000)
                    url = raw_url
                else:
                    url = ps.open(_params_of(a) or None, getattr(a, "preset", "") or None,
                                  new_tab=bool(getattr(a, "new_tab", False)))
            fp = _fingerprint(ps, a.session)
            tab_index = _tab_index(ps)
            return common.emit(Result.completed("page.open",
                                                data={"url": url, "tab": tab_index, **fp,
                                                      "observed": obs},
                                                correlation={"session": meta.get("session")},
                                                warnings=notes), a)
        return _with_session(a, meta, _open)

    if cmd == "query":
        def _query(ps):
            filters = {}
            for item in getattr(a, "filter", None) or []:
                if "=" not in item:
                    raise ValueError(f"--filter 需要 k=v，收到 {item!r}")
                k, v = item.split("=", 1)
                filters[k.strip()] = v
            pattern = getattr(a, "wait_response", "") or (ps.page_spec.get("api") or "")
            timeout = int(getattr(a, "timeout", 20000) or 20000)
            data = {"filters": filters}
            if pattern:
                warned = ""
                try:
                    with ps.page.expect_response(lambda r: pattern in r.url,
                                                 timeout=timeout) as info:
                        data["filled"] = ps.query(filters, wait_ms=0)
                    resp = info.value
                    body = (resp.text() or "")[:4000]
                    data["response"] = {"url": resp.url, "status": resp.status, "body": body}
                    try:
                        data["response"]["json"] = json.loads(body)
                    except Exception:  # noqa: BLE001
                        pass
                except Exception as e:  # noqa: BLE001  接口没等到：不判失败，退回条件等待并告警
                    warned = f"未等到 {pattern} 响应（{type(e).__name__}），已退回页面就绪判定"
                    if not data.get("filled"):
                        data["filled"] = ps.query(filters, wait_ms=0)
                data["warn"] = warned
            else:
                data["filled"] = ps.query(filters, wait_ms=int(getattr(a, "wait_ms", 0) or 0))
            return common.emit(Result.completed("page.query", data=data,
                                                correlation={"session": meta.get("session")}), a)
        return _with_session(a, meta, _query)

    if cmd == "fill":
        def _fill(ps):
            filled = ps.fill(_kv(getattr(a, "field", None), "field"),
                             _kv(getattr(a, "selector", None), "selector"))
            missing = [k for k, v in (filled or []) if v == "missing"]
            data = {"filled": [{"field": k, "value": v} for k, v in (filled or [])],
                    "missing": missing, "ok": not missing}
            pattern = getattr(a, "wait_response", "")
            if pattern:
                # 填值通常不触发请求；给了就等（多数场景与 click 搭配）
                data["note"] = "fill 本身不触发请求，--wait-response 仅在触发时有效"
            return common.emit(Result.completed("page.fill", data=data), a)
        return _with_session(a, meta, _fill)

    if cmd == "click":
        def _click(ps):
            data = {"target": getattr(a, "selector", "") or getattr(a, "text", "")}
            pattern = getattr(a, "wait_response", "")
            timeout = int(getattr(a, "timeout", 20000) or 20000)
            with ps.watch() as obs:
                if pattern:
                    with ps.page.expect_response(lambda r: pattern in r.url, timeout=timeout) as info:
                        ps.click(selector=getattr(a, "selector", ""), text=getattr(a, "text", ""))
                    data["response"] = _resp_payload(info.value)
                else:
                    ps.click(selector=getattr(a, "selector", ""), text=getattr(a, "text", ""))
            data["observed"] = obs
            return common.emit(Result.completed("page.click", data=data,
                                                correlation={"session": meta.get("session")}), a)
        return _with_session(a, meta, _click)

    if cmd == "upload":
        def _upload(ps):
            sel = getattr(a, "selector", "")
            ps.frame.locator(sel).first.set_input_files(getattr(a, "file", ""), timeout=30000)
            return common.emit(Result.completed("page.upload",
                                                data={"selector": sel, "file": a.file,
                                                      "uploaded": True}), a)
        return _with_session(a, meta, _upload)

    if cmd == "state":
        def _state(ps):
            return common.emit(Result.completed("page.state", data=ps.state()), a)
        return _with_session(a, meta, _state)

    if cmd == "select":
        def _select(ps):
            data = ps.select(getattr(a, "selector", ""), label=getattr(a, "label", ""),
                             value=getattr(a, "value", ""))
            return common.emit(Result.completed("page.select", data=data), a)
        return _with_session(a, meta, _select)

    if cmd == "press":
        def _press(ps):
            data = ps.press(getattr(a, "keys", ""), getattr(a, "selector", ""))
            return common.emit(Result.completed("page.press", data=data), a)
        return _with_session(a, meta, _press)

    if cmd == "hover":
        def _hover(ps):
            data = ps.hover(selector=getattr(a, "selector", ""), text=getattr(a, "text", ""))
            return common.emit(Result.completed("page.hover", data=data), a)
        return _with_session(a, meta, _hover)

    if cmd == "wait-element":
        def _wait(ps):
            try:
                data = ps.wait_element(getattr(a, "selector", ""),
                                       getattr(a, "state_name", "visible"),
                                       int(getattr(a, "timeout", 15000)))
            except Exception as e:  # noqa: BLE001
                return common.emit(Result.failed("page.wait-element", data={"selector": a.selector},
                                                 error={"kind": "timeout", "message": str(e)[:200]}), a)
            return common.emit(Result.completed("page.wait-element", data=data), a)
        return _with_session(a, meta, _wait)

    if cmd == "read-table":
        return _with_session(a, meta, lambda ps: _table_result(ps, a))

    if cmd == "read-page":
        def _read_page(ps):
            data = ps.read_page(int(getattr(a, "page_no", 1) or 1),
                                int(getattr(a, "page_size", 0) or 0) or None)
            pagination = ps.page_state()
            table = data.pop("table", {}) or {}
            data.update({"headers": table.get("headers") or [],
                         "rows": table.get("rows") or [],
                         "pager": table.get("pager") or {},
                         "pagination": pagination,
                         "rowCount": len(table.get("rows") or [])})
            return common.emit(Result.completed("page.read-page", data=data,
                                                correlation={"session": meta.get("session"),
                                                             "url": ps.page.url}), a)
        return _with_session(a, meta, _read_page)

    if cmd == "next-page":
        def _next_page(ps):
            return common.emit(Result.completed("page.next-page", data=ps.next_page(),
                                                correlation={"session": meta.get("session"),
                                                             "url": ps.page.url}), a)
        return _with_session(a, meta, _next_page)

    if cmd == "inspect":
        def _inspect(ps):
            return common.emit(Result.completed("page.inspect", data=_inspect_data(ps),
                                                correlation={"session": meta.get("session")}), a)
        return _with_session(a, meta, _inspect)

    if cmd == "snapshot":
        def _snapshot(ps):
            out_dir = os.path.abspath(os.path.expanduser(a.out_dir))
            data, errors = _snapshot_capture(
                ps, out_dir, full=bool(getattr(a, "full", False)),
                no_dom=bool(getattr(a, "no_dom", False)))
            if errors:
                data["degraded"] = True
                res = Result.partial(
                    "page.snapshot", data=data,
                    error={"kind": "partial", "message": "；".join(errors)},
                    warnings=errors + ["快照降级：已生成可得的截图/结构，缺失项见 data.degraded",
                                       "DOM/截图可能含敏感信息，按需留存"],
                    correlation={"session": meta.get("session")})
                res.allow_partial = bool(getattr(a, "allow_partial", False))
                return common.emit(res, a)
            return common.emit(Result.completed("page.snapshot", data=data,
                                                warnings=["DOM/截图可能含敏感信息，按需留存"],
                                                correlation={"session": meta.get("session")}), a)
        return _with_session(a, meta, _snapshot)

    if cmd == "eval":
        def _eval(ps):
            target = ps.frame if a.frame else ps.page
            value = target.evaluate(a.js)
            return common.emit(Result.completed("page.eval", data={"result": value},
                                                warnings=["原始 JS 执行结果，未做任何保真声明"]), a)
        return _with_session(a, meta, _eval)

    if cmd == "shot":
        def _shot(ps):
            path = ps.shot(a.out_path, full_page=a.full)
            return common.emit(Result.completed("page.shot", data={"path": path}), a)
        return _with_session(a, meta, _shot)

    if cmd == "capture":
        def _capture(ps):
            try:
                data = capture_page(ps, a)
            except CaptureError as e:
                return common.emit(Result.failed("page.capture", error={
                    "kind": e.kind, "message": redact(e.message)}), a)
            return common.emit(Result.completed("page.capture", data=data,
                                                warnings=["原始截图/元数据可能含敏感信息，按需留存"],
                                                correlation={"session": meta.get("session"),
                                                             "url": data.get("url")}), a)
        return _with_session(a, meta, _capture)

    return common.emit(Result.failed("page", error={"kind": "usage", "message": f"未知命令 {cmd}"}), a)
