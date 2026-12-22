# -*- coding: utf-8 -*-
"""准入：调用前按资源向量拿配额，拿不到就排队/超时阻塞。

不设守护进程，用**文件锁**做跨进程计数信号量：
- 每个资源有 `capacity` 个槽位（`resources.capacity()`），槽位文件各一把 flock；
- 申请时按资源名排序依次拿（固定顺序 → 不会循环等待，无死锁）；
- 任一资源在截止时间内拿不到 → 释放已拿到的槽位，返回 Busy；
- 进程崩溃时内核自动释放 flock，不会残留（比写 pid 文件稳）。

环境变量：
- `LEDGERLOOM_LOCK_DIR`  槽位目录（默认 ~/.cache/ledgerloom/locks）
- `LG_NO_LIMIT=1`    关闭准入（临时排障用）
- `LG_ACQUIRE_TIMEOUT` 排队超时秒数（默认 120）
"""
from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

LOCK_DIR = Path(os.path.expanduser(
    os.environ.get("LEDGERLOOM_LOCK_DIR", "~/.cache/ledgerloom/locks")))
POLL = 0.05


class Busy(RuntimeError):
    """在超时内没拿到配额。"""

    def __init__(self, waiting: dict, waited_ms: int):
        self.waiting = waiting
        self.waited_ms = waited_ms
        super().__init__(f"资源忙，等待 {waited_ms}ms 仍未拿到: {waiting}")


def _slot_file(resource: str, index: int) -> Path:
    key = hashlib.sha1(resource.encode()).hexdigest()[:12]
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    return LOCK_DIR / f"{key}.{index}.lock"


def _try_lock(path: Path) -> int | None:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError as e:
        os.close(fd)
        if e.errno in (errno.EACCES, errno.EAGAIN):
            return None
        raise


def _unlock(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


class Lease:
    def __init__(self):
        self.held: list[tuple[str, int]] = []
        self.waited_ms = 0
        self.granted: dict[str, int] = {}

    def release(self) -> None:
        while self.held:
            _fd = self.held.pop()[1]
            _unlock(_fd)


def acquire(needs: dict, *, timeout: float | None = None,
            capacity=None) -> Lease:
    """按资源向量申请槽位；超时抛 Busy。needs: {"resource-a":1, "site:x":1}。"""
    if os.environ.get("LG_NO_LIMIT") == "1" or not needs:
        return Lease()
    from core import resources
    cap_of = capacity or resources.capacity
    timeout = float(os.environ.get("LG_ACQUIRE_TIMEOUT", 120) if timeout is None else timeout)
    lease = Lease()
    deadline = time.monotonic() + timeout
    started = time.monotonic()
    # 固定顺序申请，避免不同资源集合的调用形成环形等待
    for resource in sorted(needs):
        count = max(int(needs[resource] or 1), 1)
        cap = max(int(cap_of(resource)), 1)
        need_slots = min(count, cap)
        got = 0
        while got < need_slots:
            if time.monotonic() > deadline:
                lease.waited_ms = int((time.monotonic() - started) * 1000)
                lease.release()
                raise Busy({resource: need_slots - got}, lease.waited_ms)
            for idx in range(cap):
                fd = _try_lock(_slot_file(resource, idx))
                if fd is not None:
                    lease.held.append((f"{resource}#{idx}", fd))
                    got += 1
                    break
            else:
                time.sleep(POLL)
        lease.granted[resource] = need_slots
    lease.waited_ms = int((time.monotonic() - started) * 1000)
    return lease


class lease:  # noqa: N801  上下文用法：with lease(needs): ...
    def __init__(self, needs: dict, *, timeout: float | None = None):
        self._needs = needs
        self._timeout = timeout
        self.lease: Lease | None = None

    def __enter__(self) -> Lease:
        self.lease = acquire(self._needs, timeout=self._timeout)
        return self.lease

    def __exit__(self, exc_type, exc, tb):
        if self.lease:
            self.lease.release()
        return False


# ---------------------------------------------------------------- 配额窗口
QUOTA_DIR = LOCK_DIR / "quota"


def _quota_file(script: str, cls: str) -> Path:
    key = hashlib.sha1(f"{script}|{cls}".encode()).hexdigest()[:12]
    return QUOTA_DIR / f"{key}.json"


def _read_window(path: Path) -> list[float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [float(x) for x in (data.get("ts") or [])]
    except (OSError, ValueError, AttributeError):
        return []


def _write_window(path: Path, ts: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ts": ts[-600:]}), encoding="utf-8")


def quota_acquire(cls: str, *, script: str = "", timeout: float | None = None,
                  spec: dict | None = None) -> tuple[int, dict]:
    """滑动窗口配额：同一 script×class 在 windowSec 内最多 calls 次。

    满了**先排队**（等到最早那次滑出窗口），超过 timeout 才抛 Busy——
    对调用方无感：只是变慢，不会莫名失败。
    返回 (等待毫秒, {"calls":N,"windowSec":W,"used":U})。
    """
    if os.environ.get("LG_NO_LIMIT") == "1" or not cls:
        return 0, {}
    from core import resources
    spec = spec or resources.quota_for(cls)
    calls, window = int(spec["calls"]), float(spec["windowSec"])
    script = script or os.environ.get("LG_SCRIPT", "") or "cli"
    timeout = float(os.environ.get("LG_ACQUIRE_TIMEOUT", 120) if timeout is None else timeout)
    path = _quota_file(script, cls)
    lock = Path(str(path) + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    deadline = started + timeout
    slept = 0.0
    while True:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            now = time.time()
            ts = [t for t in _read_window(path) if now - t < window]
            if len(ts) < calls:
                ts.append(now)
                _write_window(path, ts)
                return int(slept * 1000), {"calls": calls, "windowSec": window,
                                           "used": len(ts)}
            sleep_for = max(0.05, min(window - (now - ts[0]) + 0.01, 0.5))
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)
        if time.monotonic() + sleep_for > deadline:
            raise Busy({f"quota:{script}|{cls}": calls}, int(slept * 1000))
        time.sleep(sleep_for)
        slept += sleep_for


def quota_usage(cls: str, *, script: str = "") -> dict:
    from core import resources
    spec = resources.quota_for(cls)
    script = script or os.environ.get("LG_SCRIPT", "") or "cli"
    path = _quota_file(script, cls)
    now = time.time()
    ts = [t for t in _read_window(path) if now - t < float(spec["windowSec"])]
    return {"calls": spec["calls"], "windowSec": spec["windowSec"], "used": len(ts)}


def stats(needs: dict) -> dict:
    """当前占用（不阻塞、只探测一次）。"""
    from core import resources
    out = {}
    for resource in sorted(needs or {}):
        cap = max(int(resources.capacity(resource)), 1)
        used = 0
        for idx in range(cap):
            fd = _try_lock(_slot_file(resource, idx))
            if fd is None:
                used += 1
            else:
                _unlock(fd)
        out[resource] = {"cap": cap, "used": used}
    return out
