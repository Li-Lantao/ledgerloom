# -*- coding: utf-8 -*-
"""pool 命令 surface：调度池的起停、状态与提交。

- `pool serve`   启动调度池（前台；--detach 后台）
- `pool status`  队列/在飞/配额
- `pool stop`    停池
- `pool run ...` 把一条 ledgerloom_runtime 命令提交给池，输出内层信封并镜像退出码
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from cli import common
from contracts import Result
from core import pool


def _status() -> dict:
    try:
        return pool.request({"op": "status"}, timeout=5)
    except OSError as exc:
        return {"ok": False, "error": f"池不可用: {exc}"}


def _serve_detached() -> int:
    os.makedirs(pool.CACHE_DIR, exist_ok=True)
    log = open(os.path.join(pool.CACHE_DIR, "serve.log"), "ab")
    subprocess.Popen([sys.executable, pool.ENTRY, "pool", "serve"],
                     stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     start_new_session=True)
    for _ in range(50):
        if pool.available():
            try:
                if pool.request({"op": "ping"}, timeout=1).get("pong"):
                    print(json.dumps({"ok": True, "sock": pool.SOCK_PATH,
                                      "pid": _status().get("pid")}, ensure_ascii=False))
                    return 0
            except OSError:
                pass
        time.sleep(0.1)
    print(json.dumps({"ok": False, "error": "池启动超时，看 ~/.cache/ledgerloom/pool/serve.log"},
                     ensure_ascii=False))
    return 5


def run(a) -> int:
    cmd = a.cmd
    if cmd == "serve":
        if a.detach:
            return _serve_detached()
        srv = pool.Server()
        print(json.dumps({"ok": True, "sock": pool.SOCK_PATH, "pid": os.getpid(),
                          "foreground": True}, ensure_ascii=False), flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0

    if cmd == "status":
        st = _status()
        res = (Result.completed if st.get("ok") else Result.failed)(
            "pool.status", data=st, error=None if st.get("ok") else {"kind": "pool", "message": st.get("error", "")})
        return common.emit(res, a)

    if cmd == "stop":
        try:
            pool.request({"op": "stop"}, timeout=5)
            for _ in range(30):
                if not pool.available():
                    break
                time.sleep(0.1)
            return common.emit(Result.completed("pool.stop", data={"stopped": True}), a)
        except OSError as exc:
            return common.emit(Result.blocked("pool.stop", error={
                "kind": "pool", "message": f"池未运行: {exc}"}), a)

    if cmd == "run":
        argv = list(getattr(a, "argv", []) or [])
        if not argv:
            return common.emit(Result.failed("pool.run", error={
                "kind": "usage", "message": "用法: ledgerloom_runtime pool run <group> <cmd> [args...]"}), a)
        try:
            resp = pool.request({"op": "run", "argv": argv,
                                 "target": pool.target_of(argv), "timeout": a.timeout})
        except OSError as exc:
            return common.emit(Result.blocked("pool.run", error={
                "kind": "pool", "message": f"池不可用: {exc}（先 ledgerloom_runtime pool serve --detach）"}), a)
        print(json.dumps(resp.get("envelope") or {}, ensure_ascii=False, indent=1))
        return int(resp.get("exitCode", 1))

    return common.emit(Result.failed("pool", error={"kind": "usage", "message": f"未知命令 {cmd}"}), a)
