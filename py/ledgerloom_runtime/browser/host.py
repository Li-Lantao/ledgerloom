# -*- coding: utf-8 -*-
"""外部 Chrome 宿主：起一个可被多方 attach 的长命浏览器进程。

为什么不用 playwright 的 launch()：
    那样浏览器是 driver 的子进程，CLI 一退出浏览器就没了，agent 无从“随时接管”。

约定：
- 浏览器是唯一长命资源；客户端只 attach/detach，不 close context、不杀进程；
- 端口交给 Chrome 自己选（--remote-debugging-port=0），从 <profile>/DevToolsActivePort 读回；
- 必须用独立 --user-data-dir：Chrome 136+ 在默认 profile 下会忽略 --remote-debugging-port。

会话目录：$LEDGERLOOM_PAGE_ROOT（默认 ~/.cache/ledgerloom/page-sessions）/<session>/
    endpoint.json   当前 endpoint / pid / ttl / lastUsedAt
    profile/        持久 profile（SSO cookie 落在这里，所有客户端共用）
    chrome.log      浏览器 stderr/stdout
    fingerprint.json 最近一次页面指纹（由 cli/page 写）
    closed.json     最近一次 down 的现场
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

SCHEMA = 1
HARD_MAX_SECONDS = 8 * 3600
DEFAULT_TTL = 1800
DEFAULT_PIN_TTL = 4 * 3600
START_TIMEOUT = 25.0
LOCK_STALE_SECONDS = 90


def root_dir() -> Path:
    return Path(os.getenv("LEDGERLOOM_PAGE_ROOT", "~/.cache/ledgerloom/page-sessions")).expanduser()


def _slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip())
    return s.strip("-") or "default"


def session_dir(name: str) -> Path:
    return root_dir() / _slug(name)


def endpoint_path(name: str) -> Path:
    return session_dir(name) / "endpoint.json"


def chrome_binary(explicit: str = "") -> str:
    cands = [explicit, os.getenv("CHROME_PATH", ""),
             "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
             shutil.which("google-chrome") or "", shutil.which("chromium") or "",
             shutil.which("chromium-browser") or "", shutil.which("chrome") or ""]
    for c in cands:
        if c and os.path.exists(c):
            return c
    raise RuntimeError("找不到 Chrome：设置 CHROME_PATH，或传 --chrome")


def parse_devtools_active_port(text: str) -> tuple[int, str]:
    """DevToolsActivePort：第一行端口，第二行 /devtools/browser/<uuid>。"""
    lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
    if not lines:
        raise ValueError("DevToolsActivePort 为空")
    port = int(lines[0])
    ws_path = lines[1] if len(lines) > 1 else ""
    if not port or not ws_path.startswith("/devtools/browser/"):
        raise ValueError(f"DevToolsActivePort 内容不合法: {lines[:2]}")
    return port, ws_path


def http_ready(http_endpoint: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(http_endpoint.rstrip("/") + "/json/version", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def load(name: str) -> dict | None:
    p = endpoint_path(name)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save(name: str, meta: dict) -> dict:
    d = session_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    endpoint_path(name).write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return meta


def alive(meta: dict | None) -> bool:
    return bool(meta) and _pid_alive(int(meta.get("pid") or 0)) and http_ready(meta.get("http", ""))


def idle_seconds(meta: dict, now: float | None = None) -> float:
    now = time.time() if now is None else now
    last = max(float(meta.get("lastUsedAt") or 0), float(meta.get("createdAt") or 0))
    return now - last


def should_reap(meta: dict, now: float | None = None) -> str:
    """返回回收原因；空串表示保留。纯函数，便于离线测试。"""
    now = time.time() if now is None else now
    if meta.get("pinned"):
        return ""
    born = float(meta.get("createdAt") or 0)
    if born and now - born > HARD_MAX_SECONDS:
        return "hard-max"
    ttl = float(meta.get("ttl") or DEFAULT_TTL)
    if idle_seconds(meta, now) > ttl:
        return "idle-ttl"
    return ""


def _acquire_lock(name: str):
    d = session_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    lock = d / "up.lock"
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return lock
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS:
                    lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            raise RuntimeError(f"session {name} 正在启动中（{lock}），稍后重试")
    raise RuntimeError(f"拿不到启动锁: {lock}")


def up(name: str, *, headed: bool = False, ttl: int = DEFAULT_TTL, chrome: str = "",
       profile: str = "", args: list[str] | None = None, extra_args: list[str] | None = None,
       locale: str = "", timezone: str = "") -> dict:
    """起浏览器（或复用已活的）。返回 endpoint 元数据。"""
    cur = load(name)
    if alive(cur):
        cur["lastUsedAt"] = int(time.time())
        return _save(name, cur) | {"reused": True}

    lock = _acquire_lock(name)
    try:
        if alive(load(name)):
            cur = load(name)
            cur["lastUsedAt"] = int(time.time())
            return _save(name, cur) | {"reused": True}

        d = session_dir(name)
        prof = Path(profile).expanduser() if profile else d / "profile"
        prof.mkdir(parents=True, exist_ok=True)
        (d / "DevToolsActivePort").unlink(missing_ok=True)
        log_path = d / "chrome.log"
        from browser.session import DEFAULT_ARGS
        argv = [chrome_binary(chrome), "--remote-debugging-port=0",
                f"--user-data-dir={prof}", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking"]
        # 与自起浏览器保持同一套默认参数，否则 http 内网站在 hosted Chrome 里会被 HTTPS-First 拦掉
        argv += list(args or DEFAULT_ARGS)
        if not headed:
            argv.append("--headless=new")
        argv += list(extra_args or [])
        if locale:
            argv.append(f"--lang={locale}")
        argv.append("about:blank")
        env = None
        if timezone:
            env = dict(os.environ, TZ=timezone)   # Chrome 的时区来自进程环境变量
        with open(log_path, "ab") as log:
            proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True, env=env)

        port, ws_path = 0, ""
        deadline = time.time() + START_TIMEOUT
        while time.time() < deadline:
            if proc.poll() is not None:
                tail = log_path.read_text(encoding="utf-8", errors="ignore")[-800:]
                raise RuntimeError(f"Chrome 启动后退出（code={proc.returncode}）：{tail}")
            f = prof / "DevToolsActivePort"
            if f.is_file():
                try:
                    port, ws_path = parse_devtools_active_port(f.read_text())
                    break
                except Exception:
                    pass
            time.sleep(0.2)
        if not port:
            proc.terminate()
            raise RuntimeError(f"等待 DevToolsActivePort 超时（{START_TIMEOUT:.0f}s），看 {log_path}")

        http_ep = f"http://127.0.0.1:{port}"
        for _ in range(50):
            if http_ready(http_ep):
                break
            time.sleep(0.2)
        else:
            raise RuntimeError(f"DevTools 端口 {port} 不通")

        now = int(time.time())
        meta = {
            "schema": SCHEMA, "session": _slug(name), "pid": proc.pid, "port": port,
            "http": http_ep, "ws": f"ws://127.0.0.1:{port}{ws_path}",
            "profile": str(prof), "chrome": argv[0], "headed": bool(headed),
            "createdAt": now, "lastUsedAt": now, "ttl": int(ttl),
            "args": list(args or DEFAULT_ARGS),
            "locale": locale, "timezone": timezone,
            "pinned": False, "log": str(log_path),
        }
        return _save(name, meta) | {"reused": False}
    finally:
        try:
            lock.unlink(missing_ok=True)
        except Exception:
            pass


def touch(name: str) -> dict | None:
    meta = load(name)
    if meta:
        meta["lastUsedAt"] = int(time.time())
        _save(name, meta)
    return meta


def pin(name: str, ttl: int = DEFAULT_PIN_TTL) -> dict:
    meta = load(name) or {}
    if not meta:
        raise RuntimeError(f"没有该 session: {name}")
    meta["pinned"] = True
    meta["pinnedUntil"] = int(time.time()) + int(ttl)
    meta["ttl"] = int(ttl)
    meta["lastUsedAt"] = int(time.time())
    return _save(name, meta)


def unpin(name: str) -> dict:
    meta = load(name) or {}
    if not meta:
        raise RuntimeError(f"没有该 session: {name}")
    meta["pinned"] = False
    meta["ttl"] = DEFAULT_TTL
    meta["lastUsedAt"] = int(time.time())
    return _save(name, meta)


def down(name: str) -> dict:
    meta = load(name) or {}
    pid = int(meta.get("pid") or 0)
    killed = False
    if _pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _ in range(30):
            if not _pid_alive(pid):
                break
            time.sleep(0.2)
        if _pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            killed = True
        time.sleep(0.2)
    endpoint_path(name).unlink(missing_ok=True)
    d = session_dir(name)
    if meta:
        rec = {k: meta.get(k) for k in ("session", "pid", "port", "http", "profile", "createdAt", "ttl")}
        rec.update({"closedAt": int(time.time()), "forced": killed})
        (d / "closed.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"session": _slug(name), "closed": True, "pid": pid, "forced": killed}


def status(name: str) -> dict:
    meta = load(name)
    if not meta:
        return {"session": _slug(name), "exists": False, "alive": False}
    return {**meta, "exists": True, "alive": alive(meta),
            "idleSeconds": int(idle_seconds(meta))}


def list_sessions() -> list[dict]:
    out = []
    root = root_dir()
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not (d / "endpoint.json").is_file():
            continue
        out.append(status(d.name))
    return out


def reap(now: float | None = None) -> list[dict]:
    """回收过期会话；返回被回收的会话列表。"""
    done = []
    for meta in list_sessions():
        if not meta.get("alive"):
            continue
        reason = should_reap(meta, now)
        if reason:
            r = down(meta["session"])
            done.append({"session": meta["session"], "reason": reason, **r})
    return done


def write_fingerprint(name: str, data: dict) -> Path:
    d = session_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    p = d / "fingerprint.json"
    p.write_text(json.dumps({"ts": int(time.time()), **data}, ensure_ascii=False, indent=1) + "\n",
                 encoding="utf-8")
    return p


def free_port() -> int:
    """仅用于文档/调试；正常启动由 Chrome 自己选端口。"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
