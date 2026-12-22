# -*- coding: utf-8 -*-
"""Generic browser session factory (no vendor authentication)."""
import contextlib

from browser import BrowserOptions, BrowserSession


@contextlib.contextmanager
def open_session(viewport=(1600, 1000), **browser_opts):
    """Open a plain Playwright session; authenticate via an installed AuthProvider."""
    opts = BrowserOptions(viewport=viewport, **browser_opts)
    with BrowserSession(opts) as s:
        yield s
