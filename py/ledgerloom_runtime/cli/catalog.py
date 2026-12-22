# -*- coding: utf-8 -*-
"""catalog surface：根类别 / 归属组 / 命令族 / 子命令 / 叶子命令 / 标签 / skill-only 声明的只读发现与校验。"""
from __future__ import annotations

from cli import common
from contracts import Result
from core import registry


def _fail(cmd: str, message: str, *, kind: str = "usage", exit_code: int = 2) -> int:
    res = Result.failed(cmd, error={"kind": kind, "message": message})
    res.exit_override = exit_code
    return common.emit(res, None)


def run(a) -> int:
    cmd = "catalog." + a.cmd
    if a.cmd == "groups":
        items = registry.groups(getattr(a, "category", "") or "")
        return common.emit(Result.completed(cmd, data={"count": len(items), "items": items}), a)
    if a.cmd == "list":
        tags = list(getattr(a, "tag", None) or [])
        if any("=" not in t for t in tags):
            return _fail(cmd, "--tag 需要 key=value 形式")
        items = registry.list_entries(
            category=getattr(a, "category", "") or "",
            group=getattr(a, "group_filter", "") or "",
            skill_source=getattr(a, "skill_source", "") or "",
            kind=getattr(a, "kind", "") or "",
            preset=getattr(a, "preset", "") or "",
            tags=tags,
            keyword=getattr(a, "keyword", "") or "",
        )
        data = {"count": len(items), "items": items}
        keyword = getattr(a, "keyword", "") or ""
        if keyword:
            data["keyword"] = keyword
            data["modules"] = registry.lookup(keyword)["modules"]
        return common.emit(Result.completed(cmd, data=data), a)
    if a.cmd == "show":
        item, err = registry.show(a.id)
        if err:
            return _fail(cmd, err, kind="not_found")
        return common.emit(Result.completed(cmd, data=item), a)
    if a.cmd == "export":
        tools = registry.mcp_tools()
        return common.emit(Result.completed(cmd, data={"count": len(tools), "tools": tools}), a)
    if a.cmd == "validate":
        report = registry.validate_all()
        if report["ok"]:
            return common.emit(Result.completed(cmd, data=report), a)
        res = Result.failed(cmd, data=report, error={
            "kind": "invalid_registry",
            "message": f"{len(report['errors'])} 个注册表问题",
        })
        return common.emit(res, a)
    return _fail(cmd, f"未知 catalog 子命令: {a.cmd}")
