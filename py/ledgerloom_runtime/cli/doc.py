# -*- coding: utf-8 -*-
"""doc surface：文档产物（邮件 HTML / eml / XMind）。纯本地计算，不出网。"""
from __future__ import annotations

from cli import common
from contracts import Result
from services import doc_build


def run(a) -> int:
    cmd = getattr(a, "cmd", "")
    if cmd == "mail":
        res = doc_build.mail(a.spec, a.out_path, embed_images=a.embed_images,
                             body_only=a.body_only,
                             allow_inconsistent=getattr(a, "allow_inconsistent", False))
        return common.emit(res, a)
    if cmd == "eml":
        res = doc_build.eml(a.spec, a.out_path, as_html=a.html, from_eml=getattr(a, "from_eml", ""))
        return common.emit(res, a)
    if cmd == "xmind":
        res = doc_build.xmind_build(a.csv, a.out_path, root_title=a.root_title,
                                    center=a.center, check=a.check,
                                    verify=getattr(a, "verify", ""))
        return common.emit(res, a)
    return common.emit(Result.failed("doc", error={
        "kind": "usage", "message": f"未知子命令 {cmd}"}), a)
