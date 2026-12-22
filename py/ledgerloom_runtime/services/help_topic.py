# -*- coding: utf-8 -*-
"""help 能力语义：主题 → 工具说明文件 → 打印正文 + 工作流指引（只给路径，不贴内容）。

内容不复制：每次运行时读文件，文件是唯一真源。
"""
from __future__ import annotations

import json
from pathlib import Path

from contracts import Result

PKG = Path(__file__).resolve().parent.parent
REGISTRY = PKG / "config" / "help.json"


def _entries() -> dict[str, tuple[Path, dict]]:
    """Merge core topics with enabled extension help assets (metadata only)."""
    from core import extensions
    out: dict[str, tuple[Path, dict]] = {}
    for root, reg in extensions.help_assets():
        for name, entry in (reg.get("topics") or {}).items():
            if name not in out:
                out[name] = (root, entry)
    return out


def topics() -> list[str]:
    return sorted(_entries())


def _doc_path(rel: str, root: Path | None = None) -> Path:
    return ((root or PKG) / rel).resolve()


def show(topic: str = "") -> Result:
    table = _entries()
    if not topic:
        return Result.completed("help", data={"topics": topics(),
                                              "hint": "ledgerloom_runtime help <主题>；也可 ledgerloom_runtime help --search 关键词"})
    root_entry = table.get(topic)
    if not root_entry:
        near = [t for t in topics() if topic in t or t in topic]
        return Result.failed("help", error={
            "kind": "unknown_topic",
            "message": f"没有主题 {topic!r}；相近: {near or topics()}"})
    root, entry = root_entry
    path = _doc_path(entry.get("file", ""), root)
    if not path.is_file():
        return Result.failed("help", error={
            "kind": "doc_missing",
            "message": f"应读 {path}，但文件不存在（检查安装是否完整）"})
    body = path.read_text(encoding="utf-8")
    section = entry.get("section", "")
    if section:
        body = _slice(body, section)
    sees = entry.get("see") or []
    out = body.rstrip() + "\n"
    if sees:
        out += "\n---\n\n工作流要求（不在本工具内，见）：\n"
        out += "".join(f"- {s}\n" for s in sees)
    try:
        shown = str(path.relative_to(root))
    except ValueError:
        shown = str(path)
    return Result.completed("help", data={"topic": topic, "file": shown,
                                          "text": out, "see": sees})


def _slice(text: str, keyword: str) -> str:
    """取包含关键词的标题段（到下一个同级或更高级标题为止）。"""
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines)
                  if ln.startswith("#") and keyword in ln), None)
    if start is None:
        return text
    level = len(lines[start]) - len(lines[start].lstrip("#"))
    out = [lines[start]]
    for ln in lines[start + 1:]:
        if ln.startswith("#"):
            lv = len(ln) - len(ln.lstrip("#"))
            if lv <= level:
                break
        out.append(ln)
    return "\n".join(out) + "\n"


def search(keyword: str) -> Result:
    hits = []
    for name, (root, entry) in _entries().items():
        path = _doc_path(entry.get("file", ""), root)
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if keyword and keyword.lower() in text.lower():
            hits.append({"topic": name, "file": entry.get("file")})
    return Result.completed("help.search", data={"keyword": keyword, "hits": hits})
