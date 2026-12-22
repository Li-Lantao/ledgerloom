#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PageSession：系统/页面 profile 的会话级任务原子操作。

- 浏览器由 browser 提供；认证由可选 AuthProvider 提供；
- 这里只做 open/query/read_table/pager/dialog/shot 等任务级操作；
- `page` / `context` / `browser` / `playwright` 始终暴露原生 Playwright，
  agent 可绕过封装直接操作。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import time
from contextlib import ExitStack
from typing import Any

from browser import BrowserOptions, BrowserSession
from .errors import PageNotReady
from .params import build_route  # noqa: F401  兼容旧导入路径
from .params import list_params, list_presets, resolve_params  # noqa: F401
from .spec import load_system
from .table import TableData


class PageUnreachable(RuntimeError):
    """开页前探测到目标不可达（DNS/TCP）。"""


class PageAdapter:
    """系统怪癖适配器：只放菜单/iframe/特殊控件，不放业务断言。"""

    def prepare(self, ps: "PageSession") -> None:
        pass


class PageSession:
    def __init__(self, system: str, page: str, env: str = "prod", *,
                 profile_root: str | None = None, headless: bool | None = None,
                 viewport: tuple[int, int] | None = None, adapter: PageAdapter | None = None,
                 tab: int | None = None, tab_url: str = "",
                 open_page: bool = True, cdp_url: str | None = None,
                 base: str | None = None):
        self.system_spec, self.pages = load_system(system, profile_root)
        if page not in self.pages:
            raise KeyError(f"{system} 没有页面 {page!r}；可选: {list(self.pages)}")
        self.system = system
        self.page_name = page
        self.page_spec = self.pages[page]
        self.env = env
        if base:
            self.base = base.rstrip("/")
        else:
            from .spec import env_target
            self.base = (env_target(self.system_spec, env) or {}).get("base_url", "")
        self.adapter = adapter
        self._open_page = open_page
        self._cdp_url = cdp_url
        self._viewport = viewport
        self._tab = tab          # None = 取最后一个 tab（最近打开）；N = 指定索引
        self._tab_url = tab_url  # 按 URL 子串选 tab（跨进程更稳）
        self._headless = headless
        self._stack = ExitStack()
        self.browser_session = None
        self.page = None
        self.context = None
        self.browser = None
        self.playwright = None

    # ---------------------------------------------------------------- lifecycle
    def __enter__(self):
        self._stack.__enter__()
        auth = self.system_spec.get("auth", {"type": "none"})
        browser_cfg = self.system_spec.get("browser", {})
        vp = tuple(self._viewport or browser_cfg.get("viewport", (1900, 1000)))
        hl = browser_cfg.get("headless", True) if self._headless is None else self._headless
        args = self.system_spec.get("browser", {}).get("args", [])
        ignore_https = self.system_spec.get("browser", {}).get("ignore_https_errors", False)

        from core import auth as _auth
        if self._cdp_url:
            # 附着模式：浏览器由 host 持有，这里只连、注入认证，不关闭浏览器
            self.browser_session = self._stack.enter_context(BrowserSession(BrowserOptions(
                cdp_url=self._cdp_url, viewport=vp, args=args,
                ignore_https_errors=ignore_https,
            )))
            _auth.apply_context(self.browser_session.context, auth)
        else:
            options = BrowserOptions(
                headless=hl, viewport=vp, args=args,
                ignore_https_errors=ignore_https,
            )
            self.browser_session = self._stack.enter_context(
                _auth.open_browser_session(auth, options))
        pages = list(getattr(self.browser_session.context, "pages", []) or [])
        if pages and self._tab_url:
            hit = next((p for p in pages if self._tab_url in (p.url or "")), None)
            if hit is None:
                raise PageNotReady(f"没有 URL 含 {self._tab_url!r} 的 tab；"
                                   f"现有: {[p.url for p in pages]}")
            self.page = hit
        elif pages:
            idx = self._tab if self._tab is not None else len(pages) - 1
            if not (-len(pages) <= idx < len(pages)):
                raise PageNotReady(f"tab 索引 {idx} 越界（当前 {len(pages)} 个 tab）")
            self.page = pages[idx]
        else:
            self.page = self.browser_session.page()
        self.context = self.browser_session.context
        self.browser = self.browser_session.browser
        self.playwright = getattr(self.browser_session, "playwright", None)
        if self._open_page:
            self.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._stack.__exit__(exc_type, exc, tb)

    @classmethod
    def attach(cls, cdp_url: str, system: str, page: str, env: str = "prod", **kw):
        """连到 host 起的浏览器；page 对象就在手里，可随时下潜原生 Playwright。"""
        kw.setdefault("open_page", False)
        return cls(system, page, env, cdp_url=cdp_url, **kw)

    # ---------------------------------------------------------------- access
    @property
    def raw(self):
        """原生 Playwright Page；封装挡不住时直接用。"""
        return self.page

    @property
    def frame(self):
        frag = self.page_spec.get("frame_url_contains")
        if not frag:
            return self.page
        for f in self.page.frames:
            if frag in (f.url or ""):
                return f
        raise PageNotReady(f"页面 iframe 未就绪: {frag}")

    def evaluate(self, script: str, arg: Any = None):
        target = self.frame
        return target.evaluate(script, arg) if arg is not None else target.evaluate(script)

    # ---------------------------------------------------------------- open
    def open(self, params: dict | None = None, preset: str | None = None,
             new_tab: bool = False):
        route = build_route(self.page_spec, params, preset)
        if not route.startswith("http") and not self.base:
            from .errors import PageNotReady
            raise PageNotReady(
                f"{self.system}/{self.page_name} 需要显式端点：传 --endpoint-file/--endpoint 或 --base-url")
        url = route if route.startswith("http") else self.base.rstrip("/") + route
        self._preflight(url)
        if new_tab:
            self.page = self.context.new_page()
        self.page.goto(url, wait_until=self.page_spec.get("wait_until", "domcontentloaded"),
                       timeout=self.page_spec.get("timeout_ms", 90000))
        if self.adapter:
            self.adapter.prepare(self)
        # 条件等待：有 ready 就等它；没有就等网络静默（不再固定 sleep 5s）
        ready = self.page_spec.get("ready")
        if ready:
            self.frame.wait_for_selector(ready, timeout=self.page_spec.get("ready_timeout_ms", 30000))
        else:
            try:
                self.page.wait_for_load_state("networkidle",
                                              timeout=self.page_spec.get("open_wait_ms", 8000))
            except Exception:  # noqa: BLE001  长连接页面等不到 networkidle 也算打开成功
                pass
        return url

    def _preflight(self, url: str) -> None:
        """开页前探一次目标可达性：不可达 3s 内报错，而不是等 Playwright 超时。"""
        try:
            from core import reach
        except Exception:  # noqa: BLE001  缺模块不影响主流程
            return
        try:
            reach.check_url(url)
        except reach.Unreachable as e:
            raise PageUnreachable(str(e)) from None

    # ---------------------------------------------------------------- query
    def _filter_selectors(self) -> dict:
        spec = self.page_spec.get("filters", {})
        if isinstance(spec, list):
            return {k: {"selector": "#" + k} for k in spec}
        return spec or {}

    def fill(self, values: dict[str, Any], selectors: dict[str, str] | None = None) -> list:
        """只填值不点查询；selectors 可覆盖 profile 里的选择器。"""
        spec = self._filter_selectors()
        payload = {}
        for k, v in (values or {}).items():
            sel = (selectors or {}).get(k) or (spec.get(k) or {}).get("selector") or ("#" + k)
            payload[k] = {"selector": sel, "value": v}
        if not payload:
            return []
        js = """(itemsJson) => {
          const items = JSON.parse(itemsJson);
          const out = [];
          for (const [key, item] of Object.entries(items)) {
            const el = document.querySelector(item.selector);
            if (!el) { out.push([key, 'missing']); continue; }
            el.value = item.value;
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            out.push([key, el.value]);
          }
          return JSON.stringify(out);   // 嵌套数组直接返回会被 Playwright 转成自引用结构
        }"""
        raw = self.frame.evaluate(js, json.dumps(payload))
        return json.loads(raw) if isinstance(raw, str) else (raw or [])

    # ---------------------------------------------------------------- 观察
    @contextlib.contextmanager
    def watch(self, limit: int = 50):
        """在动作期间收集 console 错误、页面异常、失败请求、导航/新 tab。

        跨进程无法持久监听，所以只在“本次动作窗口”内收集——这正是调用方判断
        “刚才那一下发生了什么”所需的信息。
        """
        obs = {"consoleErrors": [], "pageErrors": [], "failedRequests": [],
               "navigated": False, "newTabs": [], "dialogs": []}
        page = self.page
        ctx = self.context

        def on_console(msg):
            if msg.type in ("error", "warning") and len(obs["consoleErrors"]) < limit:
                obs["consoleErrors"].append({"type": msg.type, "text": (msg.text or "")[:300]})

        def on_pageerror(err):
            if len(obs["pageErrors"]) < limit:
                obs["pageErrors"].append(str(err)[:300])

        def on_failed(req):
            if len(obs["failedRequests"]) < limit:
                obs["failedRequests"].append({"url": req.url[:200],
                                              "failure": str(req.failure or "")[:120]})

        def on_frame_nav(frame):
            if frame == page.main_frame:
                obs["navigated"] = True

        def on_dialog(d):
            obs["dialogs"].append({"type": d.type, "message": (d.message or "")[:200]})
            try:
                d.dismiss()
            except Exception:  # noqa: BLE001
                pass

        before = len(ctx.pages) if ctx else 0
        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("requestfailed", on_failed)
        page.on("framenavigated", on_frame_nav)
        page.on("dialog", on_dialog)
        try:
            yield obs
        finally:
            for ev, fn in (("console", on_console), ("pageerror", on_pageerror),
                           ("requestfailed", on_failed), ("framenavigated", on_frame_nav),
                           ("dialog", on_dialog)):
                try:
                    page.remove_listener(ev, fn)
                except Exception:  # noqa: BLE001
                    pass
            try:
                if ctx and len(ctx.pages) > before:
                    for pg in ctx.pages[before:]:
                        obs["newTabs"].append({"url": pg.url, "title": _safe_title(pg)})
            except Exception:  # noqa: BLE001
                pass

    def state(self) -> dict:
        """当前页面快照：地址/标题/tab/frame/可见输入/首屏文本/分页。"""
        base = {"url": self.page.url, "title": _safe_title(self.page),
                "frames": [{"name": f.name, "url": (f.url or "")[:200]} for f in self.page.frames],
                "tabs": [{"index": i, "url": p.url, "title": _safe_title(p)}
                         for i, p in enumerate(self.context.pages)]}
        js = """() => {
          const vis = el => !!(el.offsetWidth || el.offsetHeight);
          const inputs = Array.from(document.querySelectorAll('input[id],select[id],textarea[id]'))
            .filter(vis).slice(0, 60)
            .map(e => ({id: e.id, tag: e.tagName.toLowerCase(), type: e.type || '',
                        value: (e.value || '').slice(0, 60),
                        options: e.tagName === 'SELECT'
                          ? Array.from(e.options).slice(0, 30).map(o => o.text.trim()) : undefined}));
          const buttons = Array.from(document.querySelectorAll('button,a[role=button],.btn'))
            .filter(vis).slice(0, 40).map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim())
            .filter(t => t);
          const text = document.body ? document.body.innerText.replace(/\\s+/g, ' ').slice(0, 600) : '';
          return JSON.stringify({inputs, buttons, text});
        }"""
        try:
            raw = (self.frame.evaluate(js) if self.frame else self.page.evaluate(js))
            base.update(json.loads(raw) if isinstance(raw, str) else raw)
        except Exception as e:  # noqa: BLE001
            base["stateError"] = f"{type(e).__name__}: {e}"[:200]
        return base

    def select(self, selector: str, *, label: str = "", value: str = "") -> dict:
        """操作原生 select 或可搜索下拉：优先按 label/value 选原生的。"""
        loc = self.frame.locator(selector).first
        tag = loc.evaluate("(el) => el.tagName.toLowerCase()")
        if tag == "select":
            if value:
                loc.select_option(value=value)
            else:
                loc.select_option(label=label)
            return {"selector": selector, "tag": tag, "value": loc.input_value()}
        # 非原生：点开再点选项
        loc.click(timeout=8000)
        option = self.frame.get_by_text(label or value, exact=True).first
        option.click(timeout=8000)
        return {"selector": selector, "tag": tag, "picked": label or value}

    def press(self, keys: str, selector: str = "") -> dict:
        if selector:
            self.frame.locator(selector).first.press(keys)
        else:
            self.page.keyboard.press(keys)
        return {"pressed": keys, "selector": selector}

    def hover(self, selector: str = "", text: str = "") -> dict:
        loc = self.frame.locator(selector).first if selector else \
            self.frame.get_by_text(text, exact=True).first
        loc.hover(timeout=8000)
        return {"hovered": selector or text}

    def wait_element(self, selector: str, state: str = "visible", timeout_ms: int = 15000) -> dict:
        self.frame.locator(selector).first.wait_for(state=state, timeout=timeout_ms)
        return {"selector": selector, "state": state, "ok": True}

    def click(self, selector: str = "", text: str = "") -> dict:
        """点一个元素：给 selector 或 text（可见文本精确匹配）。"""
        if selector:
            loc = self.frame.locator(selector).first
        elif text:
            loc = self.frame.get_by_text(text, exact=True).first
        else:
            raise ValueError("click 需要 selector 或 text")
        loc.click(timeout=8000)
        return {"clicked": selector or text}

    def query(self, filters: dict[str, Any] | None = None, *, wait_ms: int | None = None):
        filled = self.fill(filters or {})
        btn = self.page_spec.get("query_btn")
        if btn:
            self.frame.locator(btn).first.click(timeout=8000)
        else:
            self.frame.get_by_text("查询", exact=True).first.click(timeout=8000)
        if wait_ms:
            # 显式给了才等固定时长（临时兜底）；正常应由调用方等响应或等 ready
            self.page.wait_for_timeout(int(wait_ms))
        elif self.page_spec.get("query_ready"):
            self.frame.wait_for_selector(self.page_spec["query_ready"],
                                         timeout=self.page_spec.get("query_wait_ms", 20000))
        return filled

    def reset(self):
        btn = self.page_spec.get("reset_btn")
        if btn:
            self.frame.locator(btn).first.click(timeout=8000)
            ready = self.page_spec.get("reset_ready") or self.page_spec.get("query_ready")
            if ready:
                try:
                    self.frame.wait_for_selector(ready, timeout=8000)
                except Exception:  # noqa: BLE001
                    pass

    # ---------------------------------------------------------------- table
    def read_table(self, wait_rows_ms: int = 4000, interval_ms: int = 200) -> TableData:
        """读表；若首屏暂无行但分页显示有数据，按条件轮询等渲染（不是固定 sleep）。"""
        deadline = time.monotonic() + max(wait_rows_ms, 0) / 1000.0
        while True:
            data = self._read_table_once()
            rows = data.rows or []
            total = (data.pager or {}).get("total")
            if rows or not total or time.monotonic() >= deadline:
                return data
            self.page.wait_for_timeout(interval_ms)

    def _read_table_once(self) -> TableData:
        spec = self.page_spec.get("table", {})
        find = spec.get("find_header") or []
        if find:
            js_find = """(needJson) => {
              const need = JSON.parse(needJson);
              const t = Array.from(document.querySelectorAll('table')).find(x => {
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
            raw = self.frame.evaluate(js_find, json.dumps(find))
            data = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            if data:
                data["pager"] = data.get("pager") or {}
                return TableData(**data)
        js = """(specJson) => {
          const spec = JSON.parse(specJson);
          // 固定表头与数据体常拆成两个 table：按「行数优先、表头数次之」选主表，
          // 再分别取表头（th 最多的表）与数据（行最多的表）
          let headT = null, hn = -1, bodyT = null, rn = -1, best = null, bn = -1;
          if (spec.headers && spec.rows) {
            best = document.querySelector(spec.rows.split(' ')[0]);
          }
          for (const t of document.querySelectorAll('table')) {
            const h = t.querySelectorAll('th').length;
            const r = t.querySelectorAll('tbody tr').length;
            if (h > hn) { hn = h; headT = t; }
            if (r > rn) { rn = r; bodyT = t; }
            const score = r * 1000 + h;
            if (!(spec.headers && spec.rows) && score > bn) { bn = score; best = t; }
          }
          const headers = spec.headers
            ? Array.from(document.querySelectorAll(spec.headers)).map(e => e.innerText.trim())
            : (best ? Array.from(best.querySelectorAll('th')).map(e => e.innerText.trim())
                    : (headT ? Array.from(headT.querySelectorAll('th')).map(e => e.innerText.trim()) : []));
          const rows = spec.rows
            ? Array.from(document.querySelectorAll(spec.rows)).map(tr =>
                Array.from(tr.querySelectorAll('td')).map(td => td.innerText.trim()))
            : (best || bodyT ? Array.from((best || bodyT).querySelectorAll('tbody tr')).map(tr =>
                Array.from(tr.querySelectorAll('td')).map(td => td.innerText.trim())) : []);
          const body = document.body.innerText.replace(/\\s+/g, ' ');
          const m = body.match(/共\\s*(\\d+)\\s*页[，,]\\s*(\\d+)\\s*条数据/)
                 || body.match(/共\\s*(\\d+)\\s*页[，,]\\s*(\\d+)\\s*条/)
                 || body.match(/共\\s*(\\d+)\\s*条[，,]?\\s*共\\s*(\\d+)\\s*页/);
          let pager = m ? {pages: +m[1], total: +m[2]} : null;
          if (spec.pager) {
            const pe = document.querySelector(spec.pager);
            if (pe) pager.text = (pe.innerText || '').replace(/\\s+/g, ' ').trim();
          }
          const inputs = Array.from(document.querySelectorAll('input[id], select[id]'))
            .filter(e => e.offsetWidth > 0 || e.offsetHeight > 0)
            .map(e => ({id: e.id, tag: e.tagName.toLowerCase(), value: (e.value || '').slice(0, 40)}));
          return JSON.stringify({headers, rows, pager, inputs, title: document.title, url: location.href});
        }"""
        raw = self.frame.evaluate(js, json.dumps(spec))
        data = json.loads(raw) if isinstance(raw, str) else raw
        data["pager"] = data.get("pager") or {}
        return TableData(**data)

    def pager(self):
        return self.read_table().pager

    # ---------------------------------------------------------------- pagination
    def pagination_spec(self) -> dict:
        return self.page_spec.get("pagination") or {}

    def page_state(self) -> dict:
        """读取分页状态：当前页/每页条数/总条数/总页数/是否有下一页。"""
        spec = self.pagination_spec()
        if not spec:
            return {"mode": "none", "page": 1, "pageSize": 0, "total": None,
                    "pageCount": 1, "hasNext": False}
        js = """(spec) => {
          const txt = (el) => el ? (el.innerText || '').replace(/\\s+/g, ' ').trim() : '';
          const container = spec.container ? document.querySelector(spec.container) : null;
          const totalEl = spec.total ? document.querySelector(spec.total) : null;
          const totalText = txt(totalEl || container);
          const mTotal = totalText.match(/共\\s*(\\d+)\\s*条/);
          const mPages = totalText.match(/共\\s*(\\d+)\\s*页/);
          const active = spec.active ? document.querySelector(spec.active) : null;
          const items = spec.page_item ? Array.from(document.querySelectorAll(spec.page_item)) : [];
          const texts = items.map(x => (x.innerText || '').trim()).filter(x => /^\\d+$/.test(x));
          const next = spec.next ? document.querySelector(spec.next) : null;
          const nextDisabled = next ? (!!next.disabled || /disabled/.test(next.className || '')) : true;
          const cur = active && /\\d+/.test(active.innerText || '') ? parseInt(active.innerText, 10) : 1;
          return JSON.stringify({
            total: mTotal ? parseInt(mTotal[1], 10) : null,
            pageCount: mPages ? parseInt(mPages[1], 10) : (texts.length ? Math.max(...texts.map(Number)) : 1),
            activePage: cur,
            pageNumbers: texts.map(Number),
            hasNext: !nextDisabled
          });
        }"""
        raw = self.page.evaluate(js, json.dumps(spec))
        st = json.loads(raw) if isinstance(raw, str) else raw
        st["mode"] = spec.get("mode", "page")
        st["page"] = st.pop("activePage", 1) or 1
        st["pageSize"] = int(spec.get("page_size", 0) or 0)
        st["pageSizeOptions"] = list(spec.get("page_size_options") or [])
        return st

    def set_page_size(self, size: int) -> dict:
        """设置每页条数；页面无选项时保持原值。"""
        spec = self.pagination_spec()
        sel = spec.get("page_size_selector")
        if not sel or not size:
            return {"pageSize": int(spec.get("page_size", 0) or 0), "changed": False}
        loc = self.frame.locator(sel).first
        try:
            tag = loc.evaluate("(el) => el.tagName.toLowerCase()")
            if tag == "select":
                loc.select_option(str(size))
            else:
                loc.click(timeout=5000)
                self.page.get_by_text(str(size), exact=True).first.click(timeout=5000)
            self.page.wait_for_timeout(500)
            return {"pageSize": size, "changed": True}
        except Exception as e:  # noqa: BLE001
            return {"pageSize": int(spec.get("page_size", 0) or 0), "changed": False,
                    "error": f"{type(e).__name__}: {e}"[:200]}

    def goto_page(self, page_no: int) -> dict:
        """跳页：优先点页码，其次页码输入框，最后逐页 next。"""
        spec = self.pagination_spec()
        n = max(1, int(page_no))
        if not spec:
            return {"page": 1, "changed": False, "reason": "no_pagination"}
        # 1) 点可见页码
        item_sel = spec.get("page_item")
        if item_sel:
            try:
                items = self.frame.locator(item_sel)
                for i in range(min(items.count(), 20)):
                    it = items.nth(i)
                    if (it.inner_text() or "").strip() == str(n):
                        it.click(timeout=5000)
                        self.page.wait_for_timeout(int(spec.get("wait_ms", 800)))
                        return {"page": n, "changed": True, "via": "page_item"}
            except Exception:  # noqa: BLE001
                pass
        # 2) 页码输入框
        inp = spec.get("page_input")
        if inp:
            try:
                el = self.frame.locator(inp).first
                el.fill(str(n), timeout=5000)
                el.press("Enter")
                self.page.wait_for_timeout(int(spec.get("wait_ms", 800)))
                return {"page": n, "changed": True, "via": "page_input"}
            except Exception:  # noqa: BLE001
                pass
        # 3) 逐页 next
        st = self.page_state()
        while st.get("page", 1) < n and st.get("hasNext"):
            self.next_page()
            st = self.page_state()
        return {"page": st.get("page", 1), "changed": True, "via": "next",
                "reached": st.get("page", 1)}

    def next_page(self) -> dict:
        spec = self.pagination_spec()
        sel = spec.get("next")
        if not sel:
            return {"page": self.page_state().get("page", 1), "changed": False,
                    "reason": "no_next_selector"}
        loc = self.frame.locator(sel).first
        try:
            if loc.is_disabled():
                return {"page": self.page_state().get("page", 1), "changed": False,
                        "reason": "disabled"}
            loc.click(timeout=8000)
            self.page.wait_for_timeout(int(spec.get("wait_ms", 800)))
            return {"page": self.page_state().get("page", 1), "changed": True}
        except Exception as e:  # noqa: BLE001
            return {"page": self.page_state().get("page", 1), "changed": False,
                    "error": f"{type(e).__name__}: {e}"[:200]}

    def read_page(self, page_no: int = 1, page_size: int | None = None) -> dict:
        """打开/翻到第 N 页并读当前页；返回单页数据 + 分页状态。"""
        if page_size:
            self.set_page_size(int(page_size))
        if page_no and int(page_no) > 1:
            self.goto_page(int(page_no))
        t = self.read_table()
        st = self.page_state()
        return {"page": st.get("page", page_no), "pageSize": st.get("pageSize", page_size or 0),
                "total": st.get("total"), "pageCount": st.get("pageCount"),
                "hasNext": st.get("hasNext"), "table": t.to_dict()}

    # ---------------------------------------------------------------- dialogs
    def dialog(self, name: str, click: bool = False):
        present = self.frame.evaluate("""(label) => Array.from(
          document.querySelectorAll('button, a, .btn')
        ).filter(e => (e.innerText || '').trim() === label).length""", name)
        result = {"name": name, "present": present, "clicked": False, "modal": []}
        if click and present:
            self.frame.get_by_text(name, exact=True).first.click(timeout=8000)
            try:
                self.frame.locator(".modal, [role=dialog]").first.wait_for(state="visible",
                                                                           timeout=8000)
            except Exception:  # noqa: BLE001  有的弹窗不是 .modal，靠下面的可见性过滤
                pass
            result["clicked"] = True
            raw = self.frame.evaluate("""() => JSON.stringify(Array.from(
              document.querySelectorAll('.modal, [role=dialog]')
            ).filter(e => e.offsetParent !== null).map(e => (e.innerText || '').replace(/\\s+/g, ' ').slice(0, 300)))""")
            result["modal"] = json.loads(raw)
        return result

    # ---------------------------------------------------------------- evidence
    def shot(self, path: str, full_page: bool = False):
        self.page.screenshot(path=path, full_page=full_page)
        return path


def _safe_title(pg) -> str:
    try:
        return pg.title()
    except Exception:  # noqa: BLE001
        return ""
