#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""出「原风格」.eml，再把它转成 Word-HTML 正文。

为什么要分两步：三封历史邮件是 Outlook(Word) 存出来的 HTML —— 带 @font-face、p.MsoNormal、
table.MsoNormalTable 等 Word 样式，图片以 data URI 内嵌。直接手搓 HTML 视觉能像、但 Word 里的
段落/字体/表格语义对不齐。本脚本用同一套 Word 方言生成正文，先封成标准 .eml（图片走 cid），
再模拟「另存为 HTML」把 cid 换成 base64 —— 这样正文 HTML 与历史邮件同源同构。

用法
----
1) 生成 .eml（Outlook 可直接打开/导入，图片是内联附件）：
   python3 build_eml.py spec.json -o 邮件.eml

2) 生成带图正文 HTML（内部先建 eml 再转换，等价于「另存为 HTML」）：
   python3 build_eml.py spec.json -o 邮件-正文.html --html

3) 已有 .eml 想转 HTML：
   python3 build_eml.py --from-eml 邮件.eml -o 邮件-正文.html

spec.json 字段与 build_email.py 完全一致（同一份 spec 可出两种形态）。
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import os
import re
import sys
import uuid
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

HERE = os.path.dirname(os.path.abspath(__file__))
from .report_html import BUG_ROWS, DEFAULT_CONCLUSION, esc, validate  # noqa: E402

WORD_HEAD = os.path.join(HERE, "report_word", "head.html")
WORD_BODY_OPEN = os.path.join(HERE, "report_word", "body_open.html")
TAIL = "\n</div></body></html>\n"

# ---- Word 内联样式串（2026-12-10 对齐「全货机舱位监控」真实邮件，逐字复用） ----
S_BODY = "color:#333333;mso-ligatures:none"
S_CLEAN = "mso-ligatures:none"
S_LAT = 'font-family:"Helvetica Neue";color:#333333;mso-ligatures:none'
S_HEAD = "font-size:13.5pt;color:#2C3E50;mso-ligatures:none"
S_NOTE = "color:#2C3E50;mso-ligatures:none"
S_NUM = 'font-family:"Arial",sans-serif;color:#333333;mso-ligatures:none'
S_ITEM = "color:#333333;mso-ligatures:none"
EOP = '<span lang="EN-US" style="color:black;mso-ligatures:none"><o:p></o:p></span>'


# ---------------------------------------------------------------- Word 片段

def p_body(text: str) -> str:
    return (f'<p class="MsoNormal" style="vertical-align:baseline">'
            f'<span style="{S_BODY}">{text}</span>{EOP}</p>')


def p_blank() -> str:
    return ('<p class="MsoNormal" style="vertical-align:baseline">'
            f'<span lang="EN-US" style="{S_BODY}">&nbsp;<o:p></o:p></span></p>')


def p_head(text: str) -> str:
    return (f'<p class="MsoNormal" style="margin-bottom:7.5pt;vertical-align:baseline">'
            f'<b><span style="{S_HEAD}">{text}</span></b>{EOP}</p>')


def p_indent(text: str, n: int = 8) -> str:
    """结论句/测试人员：8 个 &nbsp; 缩进（对齐历史邮件）。"""
    sp = "&nbsp;" * n
    return ('<p class="MsoNormal" style="vertical-align:baseline">'
            f'<span lang="EN-US" style="{S_BODY}">{sp}</span>'
            f'<span style="{S_BODY}">{text}</span>{EOP}</p>')


def p_note(text: str) -> str:
    return (f'<p class="MsoNormal" style="margin-bottom:7.5pt;vertical-align:baseline">'
            f'<b><span style="{S_NOTE}">{text}</span></b>{EOP}</p>')


def p_item(text: str) -> str:
    return (f'<p class="MsoNormal" style="margin-bottom:7.5pt;vertical-align:baseline">'
            f'<span style="{S_ITEM}">{text}</span>{EOP}</p>')


def p_img(src: str, w_px: int, h_px: int, img_w: int = 720, idx: int = 1) -> str:
    h = round(img_w * h_px / w_px)
    h_in = round(h / 96, 4)
    return ('<p class="MsoNormal" style="vertical-align:baseline">'
            '<span lang="EN-US" style="color:black">'
            f'<img width="{img_w}" height="{h}" style="width:7.5in;height:{h_in}in" '
            f'id="图片_x0020_{idx}" src="{esc(src)}" alt="">'
            f'</span>{EOP}</p>')


def p_signature(text: str) -> str:
    return ('<p class="MsoNormal">'
            f'<span lang="EN-US" style=\'font-family:"DengXian Regular";color:black;'
            f'mso-ligatures:none\'>{text}</span>{EOP}</p>')


def bug_table(bugs: dict) -> str:
    """5 行 × 5 列统计表；标记逐字对齐「全货机舱位监控」邮件（表头 #AA0000 白字加粗）。"""
    TD_HEAD = ('<td width="150" style="width:112.5pt;background:#AA0000;padding:0cm 0cm 0cm 0cm;'
               'height:26.25pt">')
    TD_ROW = ('<td width="150" style="width:112.5pt;padding:0cm 0cm 0cm 0cm;height:22.5pt">')
    heads = [("缺陷级别", ""), ("总数量", ""), ("激活状态", "(Open)"),
             ("已修正状态", "(Fixed)"), ("关闭状态", "(Close)")]
    th = []
    for zh, en in heads:
        latin = (f'<b><span lang="EN-US" style="font-family:&quot;Arial&quot;,sans-serif;'
                 f'color:white;mso-ligatures:none">{en}</span></b>') if en else ""
        th.append(f'{TD_HEAD}<p class="MsoNormal" align="center" style="text-align:center">'
                  f'<b><span style="color:white;mso-ligatures:none">{zh}</span></b>{latin}{EOP}</p></td>')

    rows = ['<tr style="height:26.25pt">' + "".join(th) + "</tr>"]
    for level in BUG_ROWS:
        vals = list(bugs.get(level) or [0, 0, 0, 0])
        vals += [0] * (4 - len(vals))
        m = re.match(r"^([A-Za-z]+)(.*)$", level)
        name, zh = (m.group(1), m.group(2)) if m else (level, "")
        cells = [f'{TD_ROW}<p class="MsoNormal" align="center" style="text-align:center">'
                 f'<span lang="EN-US" style="font-family:&quot;Arial&quot;,sans-serif;'
                 f'color:#333333;mso-ligatures:none">{name}</span>'
                 f'<span style="color:#333333;mso-ligatures:none">{zh}</span>{EOP}</p></td>']
        for v in vals:
            cells.append(f'{TD_ROW}<p class="MsoNormal" align="center" style="text-align:center">'
                         f'<span lang="EN-US" style="font-family:&quot;Arial&quot;,sans-serif;'
                         f'color:#333333;mso-ligatures:none">{esc(v)}</span>{EOP}</p></td>')
        rows.append('<tr style="height:22.5pt">' + "".join(cells) + "</tr>")

    return ('<table class="MsoNormalTable" border="0" cellspacing="0" cellpadding="0" width="750" '
            'style="width:562.5pt;background:whitesmoke;border-collapse:collapse">'
            "<thead>" + rows[0] + "</thead><tbody>" + "".join(rows[1:]) + "</tbody></table>")


# ---------------------------------------------------------------- 图片信息

def image_size(path: str) -> tuple[int, int]:
    """读 PNG/JPEG 尺寸，避免引入 Pillow 依赖。"""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:2] == b"\xff\xd8":
        i = 2
        while i < len(data) - 9:
            if data[i] != 0xFF:
                i += 1
                continue
            marker, seglen = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h = int.from_bytes(data[i + 5:i + 7], "big")
                w = int.from_bytes(data[i + 7:i + 9], "big")
                return w, h
            i += 2 + seglen
        raise ValueError(f"无法解析 JPEG 尺寸：{path}")
    raise ValueError(f"仅支持 PNG/JPEG 配图：{path}")


# ---------------------------------------------------------------- 正文 & MIME

def build_word_body(spec: dict, images: list[dict]) -> str:
    """返回 Word 方言正文；images 为 [{cid,path,w,h}]，按出现顺序取用。"""
    req = spec["req_name"]
    legacy = bool(spec.get("legacy_bracket", True))  # 默认对齐历史邮件：['姓名']
    scope = spec.get("scope") or {}
    risks = spec.get("risk") or ["暂无"]
    only_short = len(risks) == 1 and len(str(risks[0])) <= 8
    it = iter(images)
    out: list[str] = []

    def name(lst):
        n = str(lst[0]) if lst else ""
        return f"['{n}']" if legacy else n

    _img_no = [0]

    def emit_imgs(n: int):
        for _ in range(n):
            im = next(it, None)
            if im:
                _img_no[0] += 1
                out.append(p_img(f"cid:{im['cid']}", im["w"], im["h"], idx=_img_no[0]))

    def count(paths):
        return len(paths or [])

    # ① 开场白（姓名按历史邮件写成 ['姓名']）
    out.append(p_body(
        f"以下是【{esc(req)}】-测试报告，非常感谢开发人员 {esc(name(spec.get('devs')))}"
        f" ，产品人员 {esc(name(spec.get('pms')))}，对测试工作的积极支持与配合；"))
    out.append(p_blank())

    # ② 测试结论
    out.append(p_head("测试结论："))
    conclusion = spec.get("conclusion") or DEFAULT_CONCLUSION.format(req=req)
    out.append(p_indent(esc(conclusion)))
    out.append(p_blank())

    # ③ 测试风险及注意事项
    out.append(p_head("测试风险及注意事项："))
    for r in risks:
        # 原邮件里「暂无」是加粗且前置一个 &nbsp;
        out.append(p_note("&nbsp;" + esc(r)) if only_short else p_item(esc(r)))
    out.append(p_blank())

    # ④ 测试人员
    out.append(p_head("测试人员："))
    for t in spec.get("testers") or [os.getenv("LEDGERLOOM_REPORT_TESTER", "测试人员")]:
        out.append(p_indent(esc(f"['{t}']" if legacy else str(t))))
    out.append(p_blank())

    # ⑤ 测试范围
    out.append(p_head("测试范围："))
    if scope.get("link"):
        out.append(p_body(f'<a href="{esc(scope["link"])}" style=\'{S_LAT}\'>'
                          f'{esc(scope["link"])}</a>'))
    if scope.get("lead"):
        out.append(p_note(esc(scope["lead"])))
    emit_imgs(count(scope.get("lead_images")))
    for note in scope.get("notes") or []:
        out.append(p_note(esc(note)))
    for i, item in enumerate(scope.get("items") or [], start=1):
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        raw = isinstance(item, dict) and item.get("raw")
        out.append(p_item(esc(text) if raw else f"{i}、{esc(text)}"))
        if isinstance(item, dict):
            emit_imgs(count(item.get("images")))
    emit_imgs(count(scope.get("tail_images")))
    out.append(p_blank())

    # ⑥ 自动化用例（可选）
    auto = spec.get("automation")
    if auto and (auto.get("texts") or auto.get("images")):
        out.append(p_head(auto.get("heading") or "自动化用例："))
        for t in auto.get("texts") or []:
            out.append(p_body(esc(t)))
        emit_imgs(count(auto.get("images")))
        out.append(p_blank())

    # ⑦ BUG 统计
    out.append(p_head("BUG统计："))
    out.append(bug_table(spec.get("bugs") or {}))
    out.append(p_blank())
    out.append(p_blank())

    # ⑧ 签名
    out.append(p_signature(esc(spec.get("signature") or os.getenv("LEDGERLOOM_REPORT_SIGNATURE", ""))))
    return "\n".join(out)


def build_plain(spec: dict) -> str:
    """text/plain 备选部分（与历史邮件的纯文本近似）。"""
    req = spec["req_name"]
    scope = spec.get("scope") or {}
    legacy = bool(spec.get("legacy_bracket", True))

    def pn(lst):
        n = (lst or [""])[0]
        return f"['{n}']" if legacy else n

    lines = [f"以下是【{req}】-测试报告，非常感谢开发人员 "
             f"{pn(spec.get('devs'))} ，产品人员 {pn(spec.get('pms'))}，"
             f"对测试工作的积极支持与配合；", "",
             "测试结论：", "",
             "        " + (spec.get("conclusion") or DEFAULT_CONCLUSION.format(req=req)), "",
             "测试风险及注意事项：", ""]
    lines += ["  " + r for r in (spec.get("risk") or ["暂无"])]
    lines += ["", "测试人员：", ""]
    for t in spec.get("testers") or [os.getenv("LEDGERLOOM_REPORT_TESTER", "测试人员")]:
        lines.append("        " + (f"['{t}']" if legacy else str(t)))
    lines += ["", "测试范围：", ""]
    if scope.get("link"):
        lines.append(scope["link"])
    if scope.get("lead"):
        lines.append(scope["lead"])
    lines += list(scope.get("notes") or [])
    for i, item in enumerate(scope.get("items") or [], start=1):
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        lines.append(f"{i}、{text}")
    if (spec.get("automation") or {}).get("texts"):
        lines += ["", "自动化用例：", ""] + list(spec["automation"]["texts"])
    lines += ["", "", "BUG统计：", "",
              "缺陷级别 总数量 激活状态(Open) 已修正状态(Fixed) 关闭状态(Close)"]
    for level in BUG_ROWS:
        v = list(spec.get("bugs", {}).get(level) or [0, 0, 0, 0])
        lines.append(f"{level} " + " ".join(str(x) for x in v))
    lines += ["", "", spec.get("signature") or os.getenv("LEDGERLOOM_REPORT_SIGNATURE", ""), ""]
    return "\n".join(lines)


def collect_images(spec: dict) -> list[dict]:
    """按正文出现顺序收集配图，过滤不存在的文件（降级为不出图）。"""
    seq: list[dict] = []

    def add(items):
        for it in items or []:
            path = it.get("path") if isinstance(it, dict) else it
            if path and os.path.isfile(path):
                w, h = image_size(path)
                ext = (os.path.splitext(path)[1].lstrip(".") or "png").lower()
                seq.append({"path": path, "w": w, "h": h,
                            "subtype": "jpeg" if ext in ("jpg", "jpeg") else "png",
                            "cid": f"image{len(seq) + 1:03d}.{ext}@dsh.mail"})

    sc = spec.get("scope") or {}
    add(sc.get("lead_images"))
    for item in sc.get("items") or []:
        if isinstance(item, dict):
            add(item.get("images"))
    add(sc.get("tail_images"))
    if spec.get("automation"):
        add(spec["automation"].get("images"))
    return seq


def as_address(raw: str):
    """`中文名(备注) <erp@jd.com>` → Address；括号作为显示名的一部分，
    避免被 RFC5322 当注释吞掉（例如 "Name (Alias)" 形态的显示名）。"""
    m = re.match(r"\s*(.*?)\s*<([^>]+)>\s*$", raw or "")
    if not m:
        return raw
    return Address(display_name=m.group(1) or None, addr_spec=m.group(2))


def build_eml_bytes(spec: dict) -> bytes:
    images = collect_images(spec)
    body = build_word_body(spec, images)
    head = open(WORD_HEAD, encoding="utf-8").read().rstrip("\n")
    prefix = open(WORD_BODY_OPEN, encoding="utf-8").read().strip()
    html_doc = f"{head}\n{prefix}\n{body}{TAIL}"

    mail = spec.get("mail") or {}
    subject = mail.get("subject") or f"【{spec['req_name']}】-测试报告"

    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = as_address(os.getenv("LEDGERLOOM_REPORT_FROM", "Tester <tester@example.com>"))
    to_list = [as_address(a) for a in (mail.get("to") or [])]
    if to_list:
        msg["To"] = to_list
    cc_list = [as_address(a) for a in (mail.get("cc") or [])]
    if cc_list:
        msg["Cc"] = cc_list
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="jd.com")
    msg["MIME-Version"] = "1.0"
    msg.make_mixed()

    related = EmailMessage(policy=policy.SMTP)
    related.make_related()
    alt = EmailMessage(policy=policy.SMTP)
    alt.set_content(build_plain(spec), subtype="plain", charset="utf-8")
    alt.add_alternative(html_doc, subtype="html", charset="utf-8")
    related.attach(alt)

    for im in images:
        with open(im["path"], "rb") as fh:
            data = fh.read()
        related.add_related(data, maintype="image", subtype=im["subtype"],
                            cid=f"<{im['cid']}>", filename=im["cid"].split("@")[0],
                            disposition="inline")
    msg.attach(related)
    return msg.as_bytes()


def eml_to_html(eml_bytes: bytes) -> str:
    """模拟「另存为 HTML」：cid 引用换成 data URI，其余 Word 标记原样保留。"""
    from email import message_from_bytes
    msg = message_from_bytes(eml_bytes, policy=policy.default)
    html_part, mapping = None, {}
    for part in msg.walk():
        ctype = part.get_content_type()
        cid = (part.get("Content-ID") or "").strip("<>")
        if ctype == "text/html" and html_part is None:
            html_part = part.get_content()
        elif ctype.startswith("image/") and cid:
            b64 = base64.b64encode(part.get_payload(decode=True)).decode()
            mapping[cid] = f"data:{ctype};base64,{b64}"
    if html_part is None:
        raise ValueError("eml 里没有 text/html 部分")
    for cid, uri in mapping.items():
        html_part = html_part.replace(f"cid:{cid}", uri)
    # 兜底：清掉仍指向 cid 的 link/图片引用
    html_part = re.sub(r"<link rel=(File-List|Edit-Time-Data)[^>]*>", "", html_part)
    return html_part


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="原风格 eml / Word-HTML 正文生成器")
    ap.add_argument("spec", nargs="?", help="spec JSON（与 build_email.py 同格式）")
    ap.add_argument("-o", "--out", required=True, help="输出路径")
    ap.add_argument("--html", action="store_true",
                    help="输出正文 HTML（内部先建 eml，再把 cid 换成 base64）")
    ap.add_argument("--from-eml", metavar="EML", help="把已有 eml 转成正文 HTML")
    args = ap.parse_args(argv)

    if args.from_eml:
        with open(args.from_eml, "rb") as fh:
            page = eml_to_html(fh.read())
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(page)
        print(f"已生成：{args.out}  （{len(page)} 字符，源自 {args.from_eml}）")
        return 0

    if not args.spec:
        ap.error("需要 spec JSON，或 --from-eml")
    with open(args.spec, encoding="utf-8") as fh:
        spec = json.load(fh)
    for w in validate(spec):
        print(f"[warn] {w}", file=sys.stderr)

    eml = build_eml_bytes(spec)
    if args.html:
        page = eml_to_html(eml)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(page)
        print(f"已生成：{args.out}  （{len(page)} 字符，含内嵌配图）")
    else:
        with open(args.out, "wb") as fh:
            fh.write(eml)
        print(f"已生成：{args.out}  （{len(eml)} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
