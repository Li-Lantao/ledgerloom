# -*- coding: utf-8 -*-
"""CDP 页面边界（迁移期：包装 cdp.run）。"""
from __future__ import annotations

from adapters.capture import capture


def run(url, js, js_file, shot, wait, settle) -> dict:
    from adapters import cdp
    return capture(cdp.run, url, js, js_file, shot, wait, settle)
