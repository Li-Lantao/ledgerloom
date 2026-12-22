#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""browser —— Playwright 的薄封装。

只做通用浏览器能力：启动、context、page、request。
**不处理站点认证/cookie**；认证由可选 AuthProvider 组合进来。
"""
from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence


DEFAULT_ARGS = [
    # Chrome 158 默认 HTTPS-First：会把内网 http://<ip> 升级/拦截（ERR_BLOCKED_BY_CLIENT），必须关掉
    "--disable-features=HttpsUpgrades,HttpsFirstBalancedModeAutoEnable,AutoupgradeMixedContent",
]


@dataclass
class BrowserOptions:
    channel: str = "chrome"
    headless: bool = True
    viewport: tuple[int, int] = (1900, 1200)
    accept_downloads: bool = False
    user_data_dir: Optional[str] = None          # 持久 profile
    args: Sequence[str] = field(default_factory=list)
    ignore_https_errors: bool = False
    timeout_ms: int = 90000
    locale: Optional[str] = None                  # 如 "zh-CN"；影响页面语言与时区相关渲染
    timezone_id: Optional[str] = None             # 如 "Asia/Shanghai"；跨时区用例必须显式
    cdp_url: Optional[str] = None                # 附着到已存在的浏览器（不自己起、不自己关）
    leave_open: bool = False                     # 配合 cdp_url 时只 detach；自起浏览器不适用


class BrowserSession:
    """一个可复用的 Playwright 会话；暴露原生 context/page，便于复杂场景下沉。"""

    def __init__(self, options: BrowserOptions | None = None):
        self.options = options or BrowserOptions()
        self._pw = None
        self.browser = None
        self.context = None
        self._owns_browser = False
        self._attached = False

    def __enter__(self) -> "BrowserSession":
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:  # 纯净部署常见：只装了 Python，没装 Playwright
            raise RuntimeError(
                "页面能力需要 Playwright：先执行 python3 -m pip install playwright"
                "（另需本机 Chrome；详见 py/ledgerloom_runtime/docs/install.md）") from e

        self._pw = sync_playwright().start()
        o = self.options
        if o.cdp_url:
            self.attach(o.cdp_url)
            return self
        args = list(o.args) or list(DEFAULT_ARGS)
        if o.user_data_dir:
            self.context = self._pw.chromium.launch_persistent_context(
                user_data_dir=o.user_data_dir,
                channel=o.channel,
                headless=o.headless,
                args=args,
                viewport={"width": o.viewport[0], "height": o.viewport[1]},
                accept_downloads=o.accept_downloads,
                ignore_https_errors=o.ignore_https_errors,
                locale=o.locale,
                timezone_id=o.timezone_id,
            )
            self.browser = getattr(self.context, "browser", None)
            self._owns_browser = False
        else:
            self.browser = self._pw.chromium.launch(
                channel=o.channel, headless=o.headless, args=args
            )
            self.context = self.browser.new_context(
                viewport={"width": o.viewport[0], "height": o.viewport[1]},
                accept_downloads=o.accept_downloads,
                ignore_https_errors=o.ignore_https_errors,
                locale=o.locale,
                timezone_id=o.timezone_id,
            )
            self._owns_browser = True
        return self

    def attach(self, cdp_url: str) -> "BrowserSession":
        """附着到外部 Chrome：拿到自己的对象，但不拥有进程/context。"""
        self.browser = self._pw.chromium.connect_over_cdp(cdp_url)
        self._attached = True
        self._owns_browser = False
        if self.browser.contexts:
            self.context = self.browser.contexts[0]
        else:
            o = self.options
            self.context = self.browser.new_context(
                viewport={"width": o.viewport[0], "height": o.viewport[1]},
                ignore_https_errors=o.ignore_https_errors,
                locale=o.locale, timezone_id=o.timezone_id,
            )
        return self

    @property
    def attached(self) -> bool:
        return self._attached

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def page(self, url: str | None = None, wait_ms: int = 4000, timeout: int | None = None,
             wait_until: str = "load"):
        pg = self.context.new_page()
        if url:
            pg.goto(url, wait_until=wait_until, timeout=timeout or self.options.timeout_ms)
            if wait_ms:
                pg.wait_for_timeout(wait_ms)
        return pg

    def post(self, url: str, form: Any, base: str | None = None, timeout: int = 120000):
        """复用当前 context 的 cookie 直调接口，返回 (status, json, ms)。"""
        target = url if url.startswith("http") else (base or "") + url
        t0 = time.time()
        r = self.context.request.post(target, form=form, timeout=timeout)
        ms = int((time.time() - t0) * 1000)
        try:
            return r.status, r.json(), ms
        except Exception:
            return r.status, {"_raw": r.text()[:500]}, ms

    def close(self) -> None:
        if self._attached:
            # 只断连：关 context/browser 会误伤其它客户端
            try:
                if self._pw is not None:
                    self._pw.stop()
            finally:
                self.context = self.browser = self._pw = None
                self._attached = False
            return
        try:
            if self.context is not None:
                self.context.close()
        except Exception:
            pass
        try:
            if self.browser is not None and self._owns_browser:
                self.browser.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self.context = self.browser = self._pw = None

    # 兼容旧调用
    @property
    def playwright(self):
        return self._pw

    @property
    def ctx(self):
        return self.context

    @property
    def br(self):
        return self.browser


@contextlib.contextmanager
def session(**kwargs):
    with BrowserSession(BrowserOptions(**kwargs)) as br:
        yield br
