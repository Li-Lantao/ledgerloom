# -*- coding: utf-8 -*-
"""跨进程调度池：排队、并发上限、令牌桶限速、审计。

为什么需要池：
    CLI 一条命令一个进程，进程内信号量管不住并发；脚本里 `for` 循环调 100 次，
    就是 100 路并发。池用 UDS + 调度队列把“同时打同一 target”的调用排成队，
    并提供全局/单 target 并发上限与速率限制。

执行方式（刻意选择子进程）：
    池只做准入与调度，每个命令仍在独立进程里跑 `ledgerloom_runtime`（子进程带 LEDGERLOOM_PY_POOL=0 防递归）。
    这样 Playwright sync API、数据库连接等“不线程安全”的东西不会被多线程共享破坏；
    池带来的是队列/配额/审计，不是连接复用。

协议（UDS，newline-delimited JSON）：
    请求: {"op":"run","argv":["http","get","--url","..."],"target":"http","priority":0,"timeout":120}
    响应: {"ok":true,"id":"...","envelope":{...},"exitCode":0,"queueMs":3,"runMs":102}
    op: run | status | stop | ping
"""
from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field

PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRY = os.path.join(PKG_ROOT, "ledgerloom_runtime.py")
CACHE_DIR = os.path.expanduser(os.environ.get("LEDGERLOOM_POOL_DIR", "~/.cache/ledgerloom/pool"))
SOCK_PATH = os.path.join(CACHE_DIR, "pool.sock")
CONFIG_PATH = os.path.join(CACHE_DIR, "pool.json")
AUDIT_PATH = os.path.join(CACHE_DIR, "audit.jsonl")

DEFAULT_CONFIG = {
    "global": 2,
    "queueTimeout": 600,
    "targets": {
        "*": {"concurrency": 1, "rate": 4, "burst": 8},
    },
}

# Core-only aliases; extension families default to their own family name.
_GROUP_TARGET = {"browser": "page", "fn": "page", "run": "local", "lint": "local"}


def target_of(argv: list[str]) -> str:
    if not argv:
        return "local"
    family = argv[0]
    if family in _GROUP_TARGET:
        return _GROUP_TARGET[family]
    try:
        from core import extensions
        target = extensions.pool_target_for(family)
        if target:
            return target
    except Exception:  # noqa: BLE001
        pass
    return family


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            user = json.load(f)
        cfg.update({k: v for k, v in user.items() if k != "targets"})
        cfg["targets"].update(user.get("targets") or {})
    except FileNotFoundError:
        pass
    return cfg


def _target_cfg(cfg: dict, target: str) -> dict:
    return (cfg.get("targets") or {}).get(target) or (cfg.get("targets") or {}).get("*") \
        or {"concurrency": 1, "rate": 4, "burst": 8}


class TokenBucket:
    def __init__(self, rate: float, burst: float):
        self.rate = max(float(rate), 0.001)
        self.capacity = max(float(burst), 1.0)
        self.tokens = self.capacity
        self.updated = time.monotonic()

    def take(self, now: float | None = None) -> float:
        """取一个令牌；返回 0 表示拿到，否则返回还需等待的秒数（不消耗）。"""
        now = now or time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return 0.0
        return (1.0 - self.tokens) / self.rate


@dataclass
class Job:
    id: str
    target: str
    argv: list[str]
    priority: int = 0
    timeout: float = 300.0
    enqueued: float = field(default_factory=time.monotonic)
    future: queue.Queue = field(default_factory=queue.Queue)

    def result(self, value: dict) -> None:
        self.future.put(value)


def _run_cli(argv: list[str], timeout: float) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["LEDGERLOOM_PY_POOL"] = "0"  # 防递归：子进程直接本地执行
    p = subprocess.run([sys.executable, ENTRY, *argv], capture_output=True, text=True,
                       timeout=timeout, env=env)
    return p.returncode, p.stdout, p.stderr


class Scheduler:
    """单 dispatcher + 每 job 一线程执行；准入条件：全局槽 + target 槽 + 令牌。"""

    def __init__(self, cfg: dict | None = None, runner=_run_cli, audit_path: str = AUDIT_PATH):
        self.cfg = cfg or load_config()
        self.runner = runner
        self.audit_path = audit_path
        self._cv = threading.Condition()
        self._queues: dict[str, list[Job]] = {}
        self._buckets: dict[str, TokenBucket] = {}
        self._active_global = 0
        self._active: dict[str, int] = {}
        self._stop = False
        self._thread: threading.Thread | None = None
        self._stats = {"submitted": 0, "completed": 0, "blocked": 0, "failed": 0}

    # ---------- 生命周期 ----------
    def start(self) -> "Scheduler":
        self._thread = threading.Thread(target=self._dispatch_loop, name="pool-dispatcher",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        if self._thread:
            self._thread.join(timeout=3)

    # ---------- 对外 ----------
    def submit(self, argv: list[str], target: str = "", priority: int = 0,
               timeout: float = 300.0) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], target=target or target_of(argv),
                  argv=list(argv), priority=int(priority), timeout=float(timeout))
        with self._cv:
            self._queues.setdefault(job.target, []).append(job)
            self._stats["submitted"] += 1
            self._cv.notify_all()
        return job

    def run_sync(self, argv: list[str], target: str = "", priority: int = 0,
                 timeout: float = 300.0) -> dict:
        return self.submit(argv, target, priority, timeout).future.get()

    def stats(self) -> dict:
        with self._cv:
            return {
                "active": {k: v for k, v in self._active.items() if v},
                "activeGlobal": self._active_global,
                "queues": {k: len(v) for k, v in self._queues.items() if v},
                "global": self.cfg.get("global", 2),
                **self._stats,
            }

    # ---------- 调度 ----------
    def _pick(self, now: float) -> Job | None:
        best = None
        for target, q in self._queues.items():
            if not q:
                continue
            tc = _target_cfg(self.cfg, target)
            if self._active.get(target, 0) >= int(tc.get("concurrency", 1)):
                continue
            bucket = self._buckets.setdefault(target, TokenBucket(tc.get("rate", 4),
                                                                  tc.get("burst", 8)))
            if bucket.take(now) > 0:
                continue
            head = min(q, key=lambda j: (j.priority, j.enqueued))
            if best is None or (head.priority, head.enqueued) < (best.priority, best.enqueued):
                best = head
        return best

    def _dispatch_loop(self) -> None:
        while True:
            with self._cv:
                if self._stop:
                    return
                now = time.monotonic()
                self._expire(now)
                job = None
                if self._active_global < int(self.cfg.get("global", 2)):
                    job = self._pick(now)
                if job is None:
                    self._cv.wait(0.05)
                    continue
                self._queues[job.target].remove(job)
                self._active_global += 1
                self._active[job.target] = self._active.get(job.target, 0) + 1
            threading.Thread(target=self._execute, args=(job,), daemon=True).start()

    def _expire(self, now: float) -> None:
        limit = float(self.cfg.get("queueTimeout", 600))
        for target, q in self._queues.items():
            keep = []
            for job in q:
                if now - job.enqueued > limit:
                    self._stats["blocked"] += 1
                    job.result({"ok": False, "id": job.id, "target": job.target,
                                "envelope": _blocked_envelope(
                                    job, f"排队超过 {limit:.0f}s，未执行"),
                                "exitCode": 6,
                                "queueMs": int((now - job.enqueued) * 1000), "runMs": 0})
                else:
                    keep.append(job)
            self._queues[target] = keep

    def _execute(self, job: Job) -> None:
        t0 = time.monotonic()
        queue_ms = int((t0 - job.enqueued) * 1000)
        try:
            code, out, err = self.runner(job.argv, job.timeout)
            envelope = _parse_envelope(out, job, code, err)
        except subprocess.TimeoutExpired:
            code, envelope = 4, _failed_envelope(job, "timeout", f"超过 {job.timeout:.0f}s")
        except Exception as exc:  # noqa: BLE001
            code, envelope = 1, _failed_envelope(job, type(exc).__name__, str(exc))
        run_ms = int((time.monotonic() - t0) * 1000)
        if code == 0:
            self._stats["completed"] += 1
        elif envelope.get("state") == "blocked":
            self._stats["blocked"] += 1
        else:
            self._stats["failed"] += 1
        with self._cv:
            self._active_global -= 1
            self._active[job.target] = max(0, self._active.get(job.target, 1) - 1)
            self._cv.notify_all()
        job.result({"ok": envelope.get("ok", False), "id": job.id, "target": job.target,
                    "envelope": envelope, "exitCode": code,
                    "queueMs": queue_ms, "runMs": run_ms})
        self._audit(job, code, queue_ms, run_ms)

    def _audit(self, job: Job, code: int, queue_ms: int, run_ms: int) -> None:
        try:
            os.makedirs(os.path.dirname(self.audit_path), exist_ok=True)
            rec = {"ts": int(time.time() * 1000), "id": job.id, "target": job.target,
                   "argv": job.argv[:4], "exitCode": code, "queueMs": queue_ms, "runMs": run_ms}
            with open(self.audit_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass


def _failed_envelope(job: Job, kind: str, message: str) -> dict:
    return {"schemaVersion": "1.0", "tool": {"name": "ledgerloom_runtime"}, "command": "pool",
            "ok": False, "state": "failed", "exitCode": 5,
            "error": {"kind": kind, "message": message},
            "request": {"argv": job.argv, "target": job.target}, "data": None,
            "warnings": [], "lossy": [], "fidelity": None}


def _blocked_envelope(job: Job, message: str) -> dict:
    env = _failed_envelope(job, "queue_timeout", message)
    env.update({"state": "blocked", "exitCode": 6})
    return env


def _parse_envelope(out: str, job: Job, code: int, err: str) -> dict:
    text = (out or "").strip()
    if text:
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # 可能前面有非 JSON 输出；取最后一个完整 JSON 对象
            idx = text.find("{")
            if idx >= 0:
                try:
                    return json.loads(text[idx:])
                except json.JSONDecodeError:
                    pass
    env = _failed_envelope(job, "bad_output", "子命令未输出可解析 JSON")
    env["exitCode"] = code or 1
    if err:
        env["error"]["stderr"] = err[-800:]
    return env


# ---------------------------------------------------------------- 客户端
def _connect() -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(SOCK_PATH)
    return s


def request(payload: dict, timeout: float = 3600) -> dict:
    s = _connect()
    try:
        s.settimeout(timeout)
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf.decode() or "{}")
    finally:
        s.close()


def available() -> bool:
    return os.path.exists(SOCK_PATH)


def forward(argv: list[str], quiet: bool = False) -> int | None:
    """透明转发：池不可用时返回 None（调用方回退本地执行）。"""
    if not available():
        return None
    try:
        resp = request({"op": "run", "argv": list(argv), "target": target_of(argv)})
    except (OSError, socket.timeout, json.JSONDecodeError):
        return None
    env = resp.get("envelope") or {}
    print(json.dumps(env, ensure_ascii=False, indent=1))
    if not quiet:
        print(f"[pool] target={resp.get('target')} queue={resp.get('queueMs')}ms "
              f"run={resp.get('runMs')}ms id={resp.get('id')}", file=sys.stderr)
    return int(resp.get("exitCode", 1))


# ---------------------------------------------------------------- 服务端
class Server:
    """把调度器包成 UDS 服务；每个连接一请求一响应。"""

    def __init__(self, cfg: dict | None = None, sock_path: str = SOCK_PATH,
                 runner=_run_cli, audit_path: str = AUDIT_PATH):
        self.sock_path = sock_path
        self.scheduler = Scheduler(cfg, runner=runner, audit_path=audit_path).start()
        self._server = None
        self._stop = threading.Event()

    def serve_forever(self) -> None:
        import socketserver

        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    req = json.loads(self.rfile.readline().decode() or "{}")
                    resp = outer.dispatch(req)
                except Exception as exc:  # noqa: BLE001
                    resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                self.wfile.write((json.dumps(resp, ensure_ascii=False) + "\n").encode())

        os.makedirs(os.path.dirname(self.sock_path), exist_ok=True)
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)
        self._server = socketserver.ThreadingUnixStreamServer(self.sock_path, Handler)
        self._server.daemon_threads = True
        os.chmod(self.sock_path, 0o600)
        try:
            self._server.serve_forever(poll_interval=0.2)
        finally:
            self._server.server_close()
            self.scheduler.stop()
            if os.path.exists(self.sock_path):
                os.unlink(self.sock_path)

    def dispatch(self, req: dict) -> dict:
        op = req.get("op")
        if op == "ping":
            return {"ok": True, "pong": True, "pid": os.getpid()}
        if op == "status":
            return {"ok": True, "pid": os.getpid(), "sock": self.sock_path,
                    **self.scheduler.stats()}
        if op == "run":
            argv = req.get("argv") or []
            if not argv:
                return {"ok": False, "error": "argv 不能为空"}
            timeout = float(req.get("timeout") or 300)
            return self.scheduler.run_sync(argv, target=req.get("target", ""),
                                           priority=int(req.get("priority") or 0),
                                           timeout=timeout)
        if op == "stop":
            threading.Thread(target=self.stop, daemon=True).start()
            return {"ok": True, "stopping": True}
        return {"ok": False, "error": f"未知 op: {op}"}

    def stop(self) -> None:
        self._stop.set()
        if self._server:
            self._server.shutdown()
