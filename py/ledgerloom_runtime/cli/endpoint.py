# -*- coding: utf-8 -*-
"""endpoint：需求绑定端点注册表的只读命令。"""
from __future__ import annotations

from cli import common
from contracts import Result


def run(a) -> int:
    from core import endpoints
    try:
        data = endpoints.load(a.file)
        if a.cmd == "list":
            items = endpoints.list_items(data, system=getattr(a, "system", ""),
                                          env=getattr(a, "env", ""),
                                          status=getattr(a, "status", ""))
            return common.emit(Result.completed("endpoint.list", data={
                "requirement": data.get("requirement", ""), "file": data.get("_file"),
                "count": len(items), "items": items}), a)
        if a.cmd == "resolve":
            ep = endpoints.resolve(data, endpoint_id=getattr(a, "id", ""),
                                   system=getattr(a, "system", ""),
                                   env=getattr(a, "env", ""),
                                   status=getattr(a, "status", "active"))
            return common.emit(Result.completed("endpoint.resolve", data=ep), a)
        raise ValueError(f"未知 endpoint 命令: {a.cmd}")
    except ValueError as e:
        res = Result.failed(f"endpoint.{getattr(a, 'cmd', '')}",
                            error={"kind": "usage", "message": str(e)})
        res.exit_override = 2
        return common.emit(res, a)
