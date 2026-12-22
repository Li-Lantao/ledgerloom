# -*- coding: utf-8 -*-
"""resources surface：查看生效的并发/限流配置，或解析某条命令的需求向量。"""
from __future__ import annotations

from cli import common
from contracts import Result
from core import resources


def run(a) -> int:
    if getattr(a, "command", None):
        argv = list(a.command)
        cls, needs = resources.lookup(argv)
        data = {"argv": argv, "class": cls, "needs": needs, "cost": resources.cost_for(argv),
                "capacities": {k: resources.capacity(k) for k in needs}}
        return common.emit(Result.completed("resources.resolve", data=data), a)

    data = {
        "sources": resources.SOURCES,
        "capacities": resources.capacities(),
        "free": list(resources.CONFIG.get("free") or []),
        "unknown": resources.CONFIG.get("unknown"),
        "commands": resources.CONFIG.get("commands") or {},
    }
    return common.emit(Result.completed("resources.show", data=data), a)
