"""目标可达性预检：把「内网不可达」从 30-75 秒等待变成 3 秒明确报错。

Playwright / requests 在目标不可达时会一直等超时（实测 31s、76s），
错误信息也不指向「不可达」。这里在真正连接前做一次 DNS + TCP 探测。
"""
from __future__ import annotations

import os
import socket
from urllib.parse import urlparse

DEFAULT_TIMEOUT = float(os.getenv("LG_REACH_TIMEOUT_MS", "3000")) / 1000.0

# 同一进程内成功过的 host:port 不再重复探测（批量调用别为每次预检再等一遍）
_OK: dict[tuple[str, int], int] = {}


class Unreachable(RuntimeError):
    """目标不可达（DNS 解析失败 / TCP 连不上 / 超时）。"""

    def __init__(self, host: str, port: int, reason: str, elapsed_ms: int):
        self.host, self.port, self.reason = host, port, reason
        self.elapsed_ms = elapsed_ms
        super().__init__(f"目标不可达: {host}:{port}（{reason}）")


def disabled() -> bool:
    return os.getenv("LG_NO_PREFLIGHT", "").strip() in ("1", "true", "yes")


def host_port(url: str, default_port: int | None = None) -> tuple[str, int]:
    u = url if "://" in url else f"http://{url}"
    p = urlparse(u)
    host = p.hostname or ""
    if p.port:
        return host, int(p.port)
    if default_port:
        return host, default_port
    return host, 443 if p.scheme == "https" else 80


def probe(host: str, port: int, timeout: float | None = None) -> int:
    """探测 host:port；可达返回耗时毫秒，不可达抛 Unreachable。"""
    import time
    if not host:
        raise Unreachable(host, port, "URL 缺少主机名", 0)
    if (host, port) in _OK:
        return 0
    t0 = time.time()
    to = DEFAULT_TIMEOUT if timeout is None else timeout

    def ms() -> int:
        return int((time.time() - t0) * 1000)

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise Unreachable(host, port, f"DNS 解析失败: {e.strerror or e}", ms()) from None
    last = ""
    for family, socktype, proto, _canon, addr in infos:
        s = socket.socket(family, socktype, proto)
        s.settimeout(to)
        try:
            s.connect(addr)
            _OK[(host, port)] = ms()
            return ms()
        except OSError as e:
            last = e.strerror or str(e)
        finally:
            s.close()
    raise Unreachable(host, port, f"TCP 连接失败: {last or '超时'}", ms())


def check_url(url: str, default_port: int | None = None) -> int:
    """URL 级预检；被 LG_NO_PREFLIGHT=1 关闭时直接返回 0。"""
    if disabled():
        return 0
    host, port = host_port(url, default_port)
    return probe(host, port)
