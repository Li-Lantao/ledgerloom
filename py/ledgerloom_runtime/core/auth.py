# -*- coding: utf-8 -*-
"""MCP auth capability facade for the core.

Core owns no vendor auth and imports no extension code.  Extensions that
provide host authentication expose standard MCP tools and map them under
``extension.json.auth_hooks``.  Every hook call goes through the same MCP
stdio runtime as tool execution, using a fresh server process with host-hook
capability enabled only by the core client.
"""
from __future__ import annotations

import contextlib
from typing import Any

from core import extensions
from core.mcp_runtime import MCPRuntimeError, call_tool

HOST_ENV = {"LEDGERLOOM_MCP_HOST_HOOKS": "auth"}
HOOK_NAMES = ("default_site", "sites", "cookie_header", "prepare_session", "login", "is_blocked")


def _providers() -> list[tuple[Any, dict]]:
    out = []
    for rec in extensions.enabled_records():
        if rec.discovery == "core" or "auth" not in rec.provides():
            continue
        hooks = rec.manifest.get("auth_hooks")
        if isinstance(hooks, dict) and any(isinstance(hooks.get(k), str) and hooks.get(k) for k in HOOK_NAMES):
            out.append((rec, hooks))
    return out


def clear() -> None:
    """Compatibility no-op; MCP auth hooks are stateless metadata, no process registry."""


def registered() -> list[dict]:
    """Metadata-only view of enabled MCP auth hook providers (never starts a process)."""
    return [{"extension": rec.id, "hooks": dict(hooks)} for rec, hooks in _providers()]


def _call(hook: str, arguments: dict[str, Any], *, required: bool = False) -> tuple[bool, dict]:
    """Call an auth hook over MCP. Returns (handled, structuredContent)."""
    handled = False
    errors: list[str] = []
    for rec, hooks in _providers():
        tool = hooks.get(hook)
        if not isinstance(tool, str) or not tool:
            continue
        handled = True
        try:
            result = call_tool(rec, tool, arguments, extra_env=HOST_ENV)
            if result.is_error:
                detail = result.stderr or result.stdout or f"MCP auth hook {hook} failed"
                if required:
                    raise RuntimeError(detail.strip())
                errors.append(detail.strip())
                continue
            if isinstance(result.structured, dict):
                return True, result.structured
            # Text-only MCP result is not a structured hook response; ignore for optional hooks.
            errors.append(f"MCP auth hook {hook} 缺少 structuredContent")
        except MCPRuntimeError as e:
            if required:
                raise RuntimeError(f"MCP auth hook {hook} 调用失败: {e}") from e
            errors.append(str(e))
    if required and handled and errors:
        raise RuntimeError(errors[-1])
    return handled, {}


def default_site() -> str:
    _handled, data = _call("default_site", {})
    site = data.get("site")
    return site if isinstance(site, str) else ""


def sites() -> set[str]:
    _handled, data = _call("sites", {})
    vals = data.get("sites")
    return {x for x in vals if isinstance(x, str)} if isinstance(vals, list) else set()


def cookie_header(site: str = "") -> str:
    _handled, data = _call("cookie_header", {"site": site})
    value = data.get("cookie")
    return value if isinstance(value, str) else ""


def _prepare_session(auth_spec: dict | None) -> tuple[bool, list[dict]]:
    handled, data = _call("prepare_session", {"auth_spec": auth_spec or {}}, required=True)
    if not handled:
        return False, []
    if data.get("handled") is False:
        return False, []
    cookies = data.get("cookies") or []
    return True, [c for c in cookies if isinstance(c, dict) and c.get("name")]


def open_browser_session(auth_spec: dict | None, options):
    """Return a context manager yielding a core BrowserSession with MCP-prepared cookies."""
    from browser import BrowserSession
    spec = auth_spec or {}
    if not spec or spec.get("type") in ("", "none"):
        return BrowserSession(options)
    handled, cookies = _prepare_session(spec)
    if not handled:
        return BrowserSession(options)

    @contextlib.contextmanager
    def _session():
        with BrowserSession(options) as br:
            if cookies:
                br.context.add_cookies(cookies)
            yield br
    return _session()


def apply_context(context, auth_spec: dict | None) -> None:
    spec = auth_spec or {}
    if not spec or spec.get("type") in ("", "none"):
        return
    handled, cookies = _prepare_session(spec)
    if handled and cookies:
        context.add_cookies(cookies)


def ensure_page(ps) -> dict:
    """Ensure a page has JD-compatible auth through an MCP auth hook.

    The extension logs in inside its own process/browser and returns cookies;
    the core runtime applies them to the caller's existing browser context.
    """
    auth = ps.system_spec.get("auth") or {}
    typ = auth.get("type", "")
    if typ not in ("", "none"):
        return {"authenticated": True}
    base = getattr(ps, "base", "") or ""
    if not base.rstrip("/"):
        return {"authenticated": True}
    base = base.rstrip("/") + "/"
    try:
        cks = {c.get("name", "") for c in ps.context.cookies(base)}
    except Exception:  # noqa: BLE001
        cks = set()
    if any(k.startswith("ssa.") for k in cks):
        return {"authenticated": True}
    handled, data = _call("login", {"base_url": base}, required=True)
    if not handled:
        return {"authenticated": True}
    cookies = [c for c in (data.get("cookies") or []) if isinstance(c, dict) and c.get("name")]
    if cookies:
        ps.context.add_cookies(cookies)
    return {"authenticated": bool(data.get("authenticated", bool(cookies))), "login": "sso_code_login"}


def is_blocked(res: dict) -> bool:
    """Ask MCP auth hooks whether an HTTP result is a vendor webapi block."""
    payload = {k: res.get(k) for k in ("status", "body", "error", "json") if k in res}
    handled, data = _call("is_blocked", {"response": payload})
    return bool(handled and data.get("blocked"))


def open_default_session(options):
    from browser import BrowserOptions, BrowserSession
    site = default_site()
    if not site:
        return BrowserSession(options)
    return open_browser_session({"type": "default"}, options)
