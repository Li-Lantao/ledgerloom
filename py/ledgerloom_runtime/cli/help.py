# -*- coding: utf-8 -*-
"""help surface：读工具说明并打印（不复制内容，运行时读文件）。"""
from __future__ import annotations

import sys

from cli import common
from contracts import Result
from services import help_topic


AXIS = {
    "page": "页面", "fn": "页面",
    "http": "媒介", "mysql-test": "数据",
    "doc": "交付", "run": "交付", "lint": "交付",
    "pool": "元信息", "calls": "元信息", "resources": "元信息", "endpoint": "元信息",
    "help": "元信息", "catalog": "元信息",
}


def _tree() -> int:
    """命令树：命令族 → 子命令 + 所属轴（供人看结构，不进 JSON 信封）。"""
    import ledgerloom_runtime
    ap = ledgerloom_runtime.build_parser()
    rows = []
    for action in ap._actions:
        if not getattr(action, "choices", None) or action.dest != "group":
            continue
        helps = {ca.dest: ca.help for ca in (action._choices_actions or []) if ca.help}
        for name, sub in action.choices.items():
            subs = []
            for a in sub._actions:
                if getattr(a, "choices", None) and a.dest == "cmd":
                    subs = list(a.choices)
            rows.append((name, AXIS.get(name, "其他"), subs, helps.get(name, "")))
    width = max(len(r[0]) for r in rows) if rows else 10
    print(f"ledgerloom_runtime 命令树（{len(rows)} 个命令族）\n")
    last_axis = None
    for name, axis, subs, desc in sorted(rows, key=lambda r: (["系统", "媒介", "页面", "数据", "交付", "元信息", "其他"].index(r[1]), r[0])):
        if axis != last_axis:
            print(f"[{axis}]")
            last_axis = axis
        line = f"  {name:<{width}}  {desc[:40]}"
        if subs:
            line += "\n" + f"  {' ' * width}  └ " + " ".join(subs)
        print(line)
    print("\n用法：ledgerloom_runtime help <命令族> 看说明；ledgerloom_runtime <命令族> --help 看语法")
    return 0


def run(a) -> int:
    kw = getattr(a, "search", "") or ""
    if (getattr(a, "topic_path", None) or []) == ["tree"]:
        return _tree()
    topic = getattr(a, "topic_path", None) or []
    if kw:
        res = help_topic.search(kw)
        if res.ok:
            hits = (res.data or {}).get("hits") or []
            for h in hits:
                print(f"  {h['topic']:14s} {h['file']}")
            if not hits:
                print(f"没有命中 {kw!r}")
            return 0
        return common.emit(res, a)
    name = " ".join(topic).strip()
    res = help_topic.show(name)
    if not res.ok and getattr(a, "plain", False):
        print((res.error or {}).get("message", ""), file=sys.stderr)
        return res.exit_code
    if res.ok and getattr(a, "plain", True):
        text = (res.data or {}).get("text")
        if text:
            print(text)
        else:                                   # 无主题：列清单
            for t in (res.data or {}).get("topics") or []:
                print(" ", t)
            print("\n用法: ledgerloom_runtime help <主题>；ledgerloom_runtime help --search <关键词>")
        return 0
    return common.emit(res, a)


def emit(a, res: Result) -> int:
    return common.emit(res, a)
