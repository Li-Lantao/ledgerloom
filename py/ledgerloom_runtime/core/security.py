# -*- coding: utf-8 -*-
"""错误/日志脱敏：避免把 SSO cookie、Authorization 等凭据带进结果。"""
from __future__ import annotations

import re

_HEADER_LINE = re.compile(
    r"(?im)^(\s*(?:[-*]\s*)?(?:cookie|set-cookie|authorization|proxy-authorization|x-api-key|x-auth-token|x-access-token)\s*:\s*).*$")
_SECRET_KV = re.compile(
    r"(?i)\b((?:sso|ssa|me_token|jsessionid|token|access_token|refresh_token|id_token|auth_token|api[_-]?key|apikey|secret|password|passwd|pwd|ticket|signature)[A-Za-z0-9_.-]*)\s*[:=]\s*([^;\s,]+)")
_BEARER = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+")
_BASIC = re.compile(r"(?i)(Basic\s+)[A-Za-z0-9+/=]+")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_URL_AUTH = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s?#]*@")
_QUERY_SECRET = re.compile(
    r"(?i)([?&][^=&\s]*(?:token|sign|secret|ticket|auth|api_key|password|cookie)[^=&\s]*=)[^&\s]*")
_SECRET_KEY = re.compile(
    r"cookie|authorization|password|passwd|pwd|secret|token|signature|ticket|api[-_]?key|credential|private[-_]?key|^sign$", re.I)


def redact(text: str) -> str:
    if not text:
        return text
    out = _HEADER_LINE.sub(lambda m: m.group(1) + "***", text)
    out = _SECRET_KV.sub(lambda m: m.group(1) + "=***", out)
    out = _BEARER.sub(lambda m: m.group(1) + "***", out)
    out = _BASIC.sub(lambda m: m.group(1) + "***", out)
    out = _JWT.sub("***", out)
    out = _URL_AUTH.sub(r"\1***@", out)
    out = _QUERY_SECRET.sub(r"\1***", out)
    return out


def scrub(value, secrets=()):
    """Recursively redact credential-like fields and literal secret values.

    Callers must opt in explicitly (for example `--show-raw`) when original
    external output is required for an authorized diagnostic session.
    """
    literal = sorted({str(s) for s in secrets if s}, key=len, reverse=True)

    def walk(v):
        if isinstance(v, dict):
            return {k: "***" if _SECRET_KEY.search(str(k)) else walk(x)
                    for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, str):
            out = redact(v)
            for s in literal:
                out = out.replace(s, "<redacted>")
            return out
        return v

    return walk(value)
