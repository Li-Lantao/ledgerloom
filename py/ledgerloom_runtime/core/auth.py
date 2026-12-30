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
from dataclasses import dataclass
from typing import Any

from core import extensions
from core.mcp_runtime import MCPRuntimeError, call_tool

HOST_ENV = {"LEDGERLOOM_MCP_HOST_HOOKS": "auth"}
HOOK_NAMES = ("default_site", "sites", "cookie_header", "http_cookies", "prepare_session", "login", "is_blocked", "resolve")


@dataclass
class AuthResult:
    """Structured result of core.auth.resolve() / sdk.auth.resolve().

    This is the stable public result type for extension packages that need SSO/Cookie material. ``ticket``/``cookie`` contain secrets: never log them;
    ``to_dict(include_secret=False)`` omits them for diagnostics.
    """

    site: str = ""
    resolved: bool = False
    handled: bool = False
    ticket: str = ""
    cookie: str = ""
    cookie_name: str = "sso.example.com"
    source: str = ""
    expires_at: str | None = None
    forced: bool = False
    need_relogin: bool = False
    error_code: str = ""
    error: str = ""

    def to_dict(self, include_secret: bool = False) -> dict:
        out = {
            "site": self.site,
            "resolved": self.resolved,
            "handled": self.handled,
            "cookie_name": self.cookie_name,
            "source": self.source,
            "expires_at": self.expires_at,
            "forced": self.forced,
            "need_relogin": self.need_relogin,
            "error_code": self.error_code,
            "error": self.error,
        }
        if include_secret:
            out["ticket"] = self.ticket
            out["cookie"] = self.cookie
        return out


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


def _invoke_provider(rec: Any, tool: str, arguments: dict[str, Any]) -> tuple[bool, dict, str]:
    """Invoke one provider hook over MCP; returns (ok, structured, error_text)."""
    try:
        result = call_tool(rec, tool, arguments, extra_env=HOST_ENV)
    except MCPRuntimeError as e:
        return False, {}, f"MCP auth hook {tool} 调用失败: {e}"
    if result.is_error:
        return False, {}, (result.stderr or result.stdout or f"MCP auth hook {tool} failed").strip()
    if isinstance(result.structured, dict):
        return True, result.structured, ""
    return False, {}, "MCP auth hook 缺少 structuredContent"


def resolve(site: str = "", force: bool = False) -> AuthResult:
    """Resolve credential material with structured metadata (public via sdk.auth).

    Prefers a provider's optional ``resolve`` hook (supports ``force`` and returns
    ``cookie/ticket/source/expires_at/need_relogin/error_code/error``).  Older
    providers that only expose ``cookie_header`` stay supported: their result is
    wrapped with source ``provider:cookie_header`` and no force/expiry metadata.
    """
    target = site or default_site()
    providers = _providers()
    if not providers:
        return AuthResult(site=target, handled=False, resolved=False, forced=bool(force),
                          need_relogin=True, error_code="AUTH_PROVIDER_UNAVAILABLE",
                          error="未启用任何 auth provider")
    last = AuthResult(site=target, handled=True, resolved=False, forced=bool(force),
                      need_relogin=True, error_code="NEED_RELOGIN", error="auth provider 未返回凭据")
    for rec, hooks in providers:
        tool = hooks.get("resolve")
        if isinstance(tool, str) and tool:
            ok, data, err = _invoke_provider(rec, tool, {"site": target, "force": bool(force)})
            if not ok:
                last = AuthResult(site=target, handled=True, resolved=False, forced=bool(force),
                                  need_relogin=True, error_code="AUTH_PROVIDER_UNAVAILABLE",
                                  error=err, source=rec.id)
                continue
            ticket = str(data.get("ticket") or "")
            cookie = str(data.get("cookie") or "")
            cookie_name = str(data.get("cookie_name") or "sso.example.com")
            if data.get("resolved") or cookie or ticket:
                if not cookie and ticket:
                    cookie = f"{cookie_name}={ticket}"
                expires = data.get("expires_at")
                return AuthResult(
                    site=str(data.get("site") or target), handled=True, resolved=True,
                    ticket=ticket, cookie=cookie, cookie_name=cookie_name,
                    source=str(data.get("source") or rec.id),
                    expires_at=expires if isinstance(expires, str) and expires else None,
                    forced=bool(force), need_relogin=False,
                )
            expires = data.get("expires_at")
            last = AuthResult(
                site=target, handled=True, resolved=False, forced=bool(force),
                need_relogin=bool(data.get("need_relogin", True)),
                error_code=str(data.get("error_code") or "NEED_RELOGIN"),
                error=str(data.get("error") or ""), source=str(data.get("source") or rec.id),
                expires_at=expires if isinstance(expires, str) and expires else None,
            )
            continue
        legacy = hooks.get("cookie_header")
        if isinstance(legacy, str) and legacy:
            ok, data, err = _invoke_provider(rec, legacy, {"site": target})
            if ok and isinstance(data.get("cookie"), str) and data["cookie"]:
                return AuthResult(site=target, handled=True, resolved=True, cookie=data["cookie"],
                                  source="provider:cookie_header", forced=False, need_relogin=False)
            last = AuthResult(site=target, handled=True, resolved=False, forced=False,
                              need_relogin=True, error_code="NEED_RELOGIN",
                              error=err or "auth provider 未返回 cookie", source=rec.id)
    return last


def cookie_header(site: str = "", force: bool = False) -> str:
    result = resolve(site, force=force)
    return result.cookie if result.resolved else ""


def http_cookies(site: str = "") -> list[dict]:
    """Return domain-aware cookies for direct HTTP clients (not just a flat header)."""
    target = site or default_site()
    _handled, data = _call("http_cookies", {"site": target})
    raw = data.get("cookies") if isinstance(data, dict) else None
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name, value, domain = item.get("name"), item.get("value"), item.get("domain")
        if not all(isinstance(x, str) and x for x in (name, value, domain)):
            continue
        out.append({"name": name, "value": value, "domain": domain,
                    "path": str(item.get("path") or "/"), "secure": bool(item.get("secure"))})
    return out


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
