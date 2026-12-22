#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CDP 直连页面执行 JS —— 绕过被页面污染的 Playwright 注入脚本。

背景：部分老页面（如 vrs 系列）覆盖了全局 Map/Set，导致 Playwright 的
selector 注入脚本报 `this._engines.set is not a function`，evaluate/定位全失效。
本模块直接用 Chrome DevTools Protocol 的 Runtime.evaluate，在页面主世界执行，
不依赖注入脚本。

用法：
    ledgerloom_runtime page cdp --url <URL> --js 'document.title' [--shot out.png]
    ledgerloom_runtime page cdp --url <URL> --js-file setup.js --shot out.png --wait 15000

约定：--js 里 return 的值会被 JSON 序列化返回（returnByValue）。
"""
import json
import sys

from core.auth import open_default_session as session


def run(url, js="", js_file="", shot="", wait_ms=15000, settle_ms=1000,
        viewport=(1600, 1000), out_dir=""):
    if js_file:
        js = open(js_file, encoding="utf-8").read()
    result = {"ok": True, "url": url, "value": None, "shot": ""}
    with session(viewport=viewport) as s:
        pg = s.page(url, wait_ms=wait_ms)
        if settle_ms:
            pg.wait_for_timeout(settle_ms)
        cdp = pg.context.new_cdp_session(pg)

        def ev(expr):
            r = cdp.send("Runtime.evaluate",
                         {"expression": expr, "returnByValue": True, "awaitPromise": True})
            res = r.get("result", {})
            if res.get("subtype") == "error" or r.get("exceptionDetails"):
                return {"__error__": str(r.get("exceptionDetails"))[:500]}
            return res.get("value")

        if js:
            result["value"] = ev(js)
        if shot:
            pg.screenshot(path=shot)
            result["shot"] = shot
    print(json.dumps(result, ensure_ascii=False, indent=1)[:12000])
    return 0
