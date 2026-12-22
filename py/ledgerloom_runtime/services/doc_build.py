# -*- coding: utf-8 -*-
"""文档产物能力语义：邮件 HTML / eml / XMind（纯本地计算，不出网）。

与 adapters 的分工：这里只做参数校验、产物声明与保真信息，排版逻辑在 adapters。
"""
from __future__ import annotations

import os

from adapters import report_eml, report_html, xmind
from contracts import Fidelity, Result


def mail(spec_path: str, out: str, *, embed_images: bool = False,
         body_only: bool = False, allow_inconsistent: bool = False) -> Result:
    import json
    try:
        with open(spec_path, encoding="utf-8") as fh:
            spec = json.load(fh)
        warns = report_html.validate(spec)
        if warns and not allow_inconsistent:
            raise ValueError("统计口径告警（加 --allow-inconsistent 可忽略）：" + "；".join(warns))
        html = report_html.build_page(spec, embed=embed_images, body_only=body_only)
    except Exception as e:  # noqa: BLE001
        return Result.failed("doc.mail", request={"spec": spec_path, "out": out},
                             error={"kind": type(e).__name__, "message": str(e)[:300]})
    _write(out, html)
    return Result.completed("doc.mail", request={"spec": spec_path, "out": out},
                            data={"path": out, "bytes": len(html.encode("utf-8")),
                                  "embedImages": embed_images, "bodyOnly": body_only},
                            fidelity=Fidelity())


def eml(spec_path: str, out: str, *, as_html: bool = False,
        from_eml: str = "") -> Result:
    import json
    try:
        if from_eml:
            with open(from_eml, "rb") as fh:
                text = report_eml.eml_to_html(fh.read())
        else:
            with open(spec_path, encoding="utf-8") as fh:
                spec = json.load(fh)
            built = report_eml.build_eml_bytes(spec)
            text = report_eml.eml_to_html(built) if as_html else built
    except Exception as e:  # noqa: BLE001
        return Result.failed("doc.eml", request={"spec": spec_path, "out": out},
                             error={"kind": type(e).__name__, "message": str(e)[:300]})
    mode = "wb" if not as_html and not from_eml else "w"
    _write(out, text, binary=(mode == "wb"))
    return Result.completed("doc.eml",
                            request={"spec": spec_path or from_eml, "out": out},
                            data={"path": out, "bytes": os.path.getsize(out),
                                  "mode": "eml" if mode == "wb" else "html"},
                            fidelity=Fidelity())


def xmind_build(csv_path: str, out: str, *, root_title: str = "+用例集",
                center: str = "promise", check: bool = False,
                verify: str = "") -> Result:
    cmd = "doc.xmind"
    try:
        rows = xmind.load_rows(__import__("pathlib").Path(csv_path))
        content, stats = xmind.build_content(rows, root_title, center)
        data = {"cases": stats["cases"], "modules": stats["modules"],
                "groups": stats["groups"]}
        if verify:
            errs = xmind.verify(__import__("pathlib").Path(verify), rows, root_title, center)
            data.update({"verified": verify, "errors": errs[:20], "errorCount": len(errs)})
            if errs:
                return Result.failed(cmd, request={"csv": csv_path, "verify": verify},
                                     data=data, error={"kind": "verify_failed",
                                                       "message": f"{len(errs)} 项不一致"})
            return Result.completed(cmd, request={"csv": csv_path, "verify": verify},
                                    data=data, fidelity=Fidelity())
        if check:
            return Result.completed(cmd, request={"csv": csv_path}, data=data,
                                    fidelity=Fidelity())
        xmind.write_xmind(__import__("pathlib").Path(out), content)
        data["path"] = out
        return Result.completed(cmd, request={"csv": csv_path, "out": out},
                                data=data, fidelity=Fidelity())
    except Exception as e:  # noqa: BLE001
        return Result.failed(cmd, request={"csv": csv_path, "out": out},
                             error={"kind": type(e).__name__, "message": str(e)[:300]})


def _write(path: str, text, *, binary: bool = False) -> None:
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    if binary:
        with open(path, "wb") as fh:
            fh.write(text)
    else:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
