# -*- coding: utf-8 -*-
"""page handoff：打印接管片段（agent 一步接手同一个浏览器）。"""
from __future__ import annotations

from browser import host
from cli import common
from contracts import Result


def run(a) -> int:
    meta = host.load(a.session)
    if not meta or not host.alive(meta):
        return common.emit(Result.blocked("page.handoff", error={
            "kind": "no_session",
            "message": f"session {a.session} 不在；先 ledgerloom_runtime page up --session {a.session} --system <SYSTEM>"}), a)
    host.touch(a.session)
    http_ep = meta["http"]
    snippet = (
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        f"    b = p.chromium.connect_over_cdp({http_ep!r})\n"
        "    pg = b.contexts[0].pages[-1]\n"
        f"    print(pg.url, pg.title())\n"
        "    # 随便接管；结束时只 b.close()（断连），不要 context.close()\n"
    )
    data = {"session": meta.get("session"), "http": http_ep, "ws": meta.get("ws"),
            "pid": meta.get("pid"), "profile": meta.get("profile"),
            "createdAt": meta.get("createdAt"), "lastUsedAt": meta.get("lastUsedAt"),
            "ttl": meta.get("ttl"), "snippet": snippet}
    return common.emit(Result.completed("page.handoff", data=data), a)
