#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试报告邮件 HTML 生成器（Outlook 可直接复制的富文本）。

单文件、零依赖。样式与结构对齐 2026-10 三封历史邮件实测（见 规范/测试报告邮件规范.md）。

用法
----
1) 出空模板（占位符版，手工改也行）：
   python3 build_email.py --template -o template.html

2) 由 JSON 出正式邮件：
   python3 build_email.py 示例/【xxx】-测试报告.json -o 示例/【xxx】-测试报告.html

3) 预览版（把 JSON 里 images 路径内嵌为 data URI，仅本地看效果；粘贴到 Outlook 图片不保证带得走）：
   python3 build_email.py spec.json -o preview.html --embed-images

JSON 字段（除 req_name / devs / pms / bugs 外均可省略）
-----------------------------------------------------
{
  "req_name": "全货机-新增改配方案查询功能",
  "devs": ["余晓宇"],
  "pms": ["王世东"],
  "testers": ["测试人员"],
  "signature": "",
  "conclusion": null,              // null → 用标准句式「经测试、开发和产品经理三方确认…」
  "risk": ["暂无"],
  "legacy_bracket": false,         // true → 姓名渲染成历史邮件的 ['花括号数组'] 形态
  "scope": {
    "link": null,                  // 测试范围首行的链接（可选）
    "lead": "模块清单一句话（加粗）",
    "lead_images": ["a.png"],
    "notes": ["取数规则说明（加粗）", "..."],
    "items": [{"text": "要点正文（自动编号 1、2、3）", "images": ["b.png"]}],
    "tail_images": ["c.png"]
  },
  "automation": {"heading": "自动化用例：", "texts": [], "images": []},  // 可选
  "bugs": {"Blocker致命": [0,0,0,0], "Critical严重": [0,0,0,0],
           "Major一般": [2,0,0,2], "Minor轻微": [0,0,0,0], "Suggestion建议": [0,0,0,0]},
  "mail": {"subject": null, "to": ["a@example.com"], "cc": ["b@example.com"]}
}
bugs 每行四元组 = [总数量, Open, Fixed, Close]，总数量应等于后三者之和。
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import os
import sys

# ---------------------------------------------------------------- 样式常量
FONT_CJK = "宋体, SimSun, 'Songti SC', serif"
FONT_LAT = "'Helvetica Neue', Helvetica, Arial, sans-serif"
C_BODY = "#333333"      # 正文
C_HEAD = "#2C3E50"      # 段标题
C_TABLE_HEAD_BG = "#AA0000"
C_TABLE_BG = "whitesmoke"
C_TABLE_ALT = "#FAFAFA"
BODY_PT = 10.5
HEAD_PT = 13.5
INDENT = "&nbsp;" * 8   # 结论 / 测试人员 的 8 个 nbsp 缩进（对齐原邮件）
IMG_W = 720             # 正文截图显示宽度（原邮件 1440px 源图按 7.5in=720px 显示）

BUG_ROWS = ["Blocker致命", "Critical严重", "Major一般", "Minor轻微", "Suggestion建议"]
DEFAULT_CONCLUSION = ("经测试、开发和产品经理三方确认【{req}】所有bug已基本修复，"
                      "当前系统内所有功能正常。")

# ---------------------------------------------------------------- 基础片段


def esc(s: str) -> str:
    return html.escape(str(s), quote=False)


def _p(inner: str, *, bold: bool = False, color: str = C_BODY, size: float = BODY_PT,
       bottom: float = 7.5, align: str = "left", extra: str = "") -> str:
    """一个 Word 风格段落（全部内联样式，保证粘贴进 Outlook 不走样）。"""
    b_open, b_close = ("<b>", "</b>") if bold else ("", "")
    return (
        f'<p style="margin:0 0 {bottom}pt 0;text-align:{align};'
        f'font-family:{FONT_CJK};font-size:{size}pt;color:{color};line-height:1.5;{extra}">'
        f'{b_open}{inner}{b_close}</p>'
    )


def heading(label: str) -> str:
    return _p(esc(label), bold=True, color=C_HEAD, size=HEAD_PT)


def spacer() -> str:
    # 段间空行（原邮件用 &nbsp; 空段落实现，这里保持一致）
    return (f'<p style="margin:0;font-family:{FONT_CJK};font-size:{BODY_PT}pt;'
            f'color:{C_BODY};line-height:1.5">&nbsp;</p>')


def img_tag(src: str, *, alt: str = "", width: int = IMG_W, embed: bool = False) -> str:
    if embed and os.path.isfile(src):
        mime = mimetypes.guess_type(src)[0] or "image/png"
        with open(src, "rb") as fh:
            payload = base64.b64encode(fh.read()).decode()
        url = f"data:{mime};base64,{payload}"
    else:
        url = src
    return (f'<p style="margin:0 0 7.5pt 0;line-height:1">'
            f'<img width="{width}" alt="{esc(alt)}" src="{esc(url)}" '
            f'style="width:{width}px;max-width:100%;border:0"></p>')


def placeholder(idx: int, label: str, width: int = IMG_W) -> str:
    """截图占位框：在 Outlook 里删掉框直接贴图（剪贴板带不走本地图片，这是稳妥做法）。"""
    return (
        f'<table cellpadding="0" cellspacing="0" border="0" width="{width}" '
        f'style="width:{width}px;border-collapse:collapse;margin:0 0 7.5pt 0">'
        f'<tr><td style="border:1px dashed #b0b0b0;background:#fafafa;padding:14pt 10pt;'
        f'text-align:center;font-family:{FONT_CJK};font-size:{BODY_PT}pt;color:#888888;'
        f'line-height:1.5">【截图占位 {idx}｜{esc(label)}】<br>'
        f'（删除本框后在此粘贴截图）</td></tr></table>'
    )


def bug_table(bugs: dict) -> str:
    head = ["缺陷级别", "总数量", "激活状态", "已修正状态", "关闭状态"]
    en = ["", "", "(Open)", "(Fixed)", "(Close)"]
    cells = []
    for i, (zh, e) in enumerate(zip(head, en)):
        latin = (f'<span style="font-family:{FONT_LAT};font-size:{BODY_PT}pt;'
                 f'color:#ffffff;font-weight:bold">{esc(e)}</span>') if e else ""
        cells.append(
            f'<td width="150" bgcolor="{C_TABLE_HEAD_BG}" align="center" '
            f'style="width:112.5pt;height:26.25pt;background:{C_TABLE_HEAD_BG};'
            f'padding:3pt 2pt;text-align:center">'
            f'<span style="font-family:{FONT_CJK};font-size:{BODY_PT}pt;color:#ffffff;'
            f'font-weight:bold">{esc(zh)}</span>{latin}</td>'
        )
    rows = [f'<tr style="height:26.25pt">{"".join(cells)}</tr>']

    for n, level in enumerate(BUG_ROWS):
        vals = bugs.get(level) or [0, 0, 0, 0]
        vals = list(vals) + [0] * (4 - len(vals))
        bg = f' bgcolor="{C_TABLE_ALT}"' if n % 2 == 1 else ""
        bg_style = f"background:{C_TABLE_ALT};" if n % 2 == 1 else ""
        tds = [
            f'<td width="150"{bg} align="center" style="width:112.5pt;height:22.5pt;'
            f'{bg_style}padding:2pt">'
            f'<span style="font-family:{FONT_CJK};font-size:{BODY_PT}pt;color:{C_BODY}">'
            f'{esc(level)}</span></td>'
        ]
        for v in vals:
            tds.append(
                f'<td width="150"{bg} align="center" style="width:112.5pt;height:22.5pt;'
                f'{bg_style}padding:2pt">'
                f'<span style="font-family:{FONT_LAT};font-size:{BODY_PT}pt;'
                f'color:{C_BODY}">{esc(v)}</span></td>'
            )
        rows.append(f'<tr style="height:22.5pt">{"".join(tds)}</tr>')

    return (
        f'<table cellpadding="0" cellspacing="0" border="0" width="750" '
        f'style="width:562.5pt;border-collapse:collapse;background:{C_TABLE_BG};'
        f'margin:0 0 7.5pt 0">'
        + "".join(rows) + "</table>"
    )


def names(lst, legacy: bool) -> str:
    out = str(lst[0]) if lst else ""
    if legacy:
        out = "['" + out + "']"
    return esc(out)


# ---------------------------------------------------------------- 正文


def build_content(spec: dict, *, embed: bool = False) -> str:
    req = spec["req_name"]
    legacy = bool(spec.get("legacy_bracket"))
    testers = spec.get("testers") or [os.getenv("LEDGERLOOM_REPORT_TESTER", "测试人员")]
    signature = spec.get("signature") or os.getenv("LEDGERLOOM_REPORT_SIGNATURE", "")
    scope = spec.get("scope") or {}
    mail = spec.get("mail") or {}

    parts: list[str] = []
    img_no = 0

    def render_images(paths):
        """每项可为 路径字符串，或 {"path": ..., "label": "占位框标题"}。"""
        nonlocal img_no
        outs = []
        for it in paths or []:
            img_no += 1
            if isinstance(it, dict):
                path, label = it.get("path", ""), it.get("label")
            else:
                path, label = it, None
            label = label or (os.path.splitext(os.path.basename(path))[0]
                              if path else f"截图{img_no}")
            if embed and path and os.path.isfile(path):
                outs.append(img_tag(path, alt=label, embed=True))
            else:
                outs.append(placeholder(img_no, label))
        return outs

    # ① 开场
    parts.append(_p(
        f"以下是【{esc(req)}】-测试报告，非常感谢开发人员 "
        f"{names(spec.get('devs'), legacy)} ，产品人员 {names(spec.get('pms'), legacy)}，"
        f"对测试工作的积极支持与配合；", color=C_BODY))
    parts.append(spacer())

    # ② 测试结论
    parts.append(heading("测试结论："))
    conclusion = spec.get("conclusion") or DEFAULT_CONCLUSION.format(req=req)
    parts.append(_p(f"{INDENT}{esc(conclusion)}"))
    parts.append(spacer())

    # ③ 测试风险及注意事项
    parts.append(heading("测试风险及注意事项："))
    risks = spec.get("risk") or ["暂无"]
    # 单行短占位（如「暂无」）加粗对齐历史邮件；多条风险逐条写、不加粗，避免整段加粗难读
    only_short = len(risks) == 1 and len(str(risks[0])) <= 8
    for r in risks:
        parts.append(_p(esc(r), bold=only_short))
    parts.append(spacer())

    # ④ 测试人员
    parts.append(heading("测试人员："))
    for t in testers:
        txt = str(t)
        shown = "['" + txt + "']" if legacy else txt
        parts.append(_p(f"{INDENT}{esc(shown)}"))
    parts.append(spacer())

    # ⑤ 测试范围
    parts.append(heading("测试范围："))
    if scope.get("link"):
        parts.append(_p(f'<a href="{esc(scope["link"])}" '
                        f'style="color:#0563C1;text-decoration:underline;'
                        f'font-family:{FONT_LAT}">{esc(scope["link"])}</a>'))
    if scope.get("lead"):
        parts.append(_p(esc(scope["lead"]), bold=True, color=C_HEAD))
    parts.extend(render_images(scope.get("lead_images")))
    for note in scope.get("notes") or []:
        parts.append(_p(esc(note), bold=True, color=C_HEAD))
    for i, item in enumerate(scope.get("items") or [], 1):
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        if isinstance(item, dict) and item.get("raw"):
            parts.append(_p(esc(text)))
        else:
            parts.append(_p(f"{i}、{esc(text)}"))
        if isinstance(item, dict):
            parts.extend(render_images(item.get("images")))
    parts.extend(render_images(scope.get("tail_images")))
    parts.append(spacer())

    # ⑥ 自动化用例（可选段）
    auto = spec.get("automation")
    if auto and (auto.get("texts") or auto.get("images")):
        parts.append(heading(auto.get("heading") or "自动化用例："))
        for t in auto.get("texts") or []:
            parts.append(_p(esc(t)))
        parts.extend(render_images(auto.get("images")))
        parts.append(spacer())

    # ⑦ BUG 统计
    parts.append(heading("BUG统计："))
    parts.append(bug_table(spec.get("bugs") or {}))
    parts.append(spacer())
    parts.append(spacer())

    # ⑧ 签名
    parts.append(_p(esc(signature), size=BODY_PT))
    return "\n".join(parts)


TOOLBAR_HTML = """<div id="dsh-toolbar">
  <div class="row title">{subject} <span class="meta">测试报告邮件 · 复制后粘贴到 Outlook</span></div>
  <div class="row"><span class="k">主题</span><code id="t-subject">{subject}</code>
       <button onclick="cpText('t-subject')">复制</button></div>
  <div class="row"><span class="k">收件人</span><code id="t-to">{to}</code>
       <button onclick="cpText('t-to')">复制</button></div>
  <div class="row"><span class="k">抄送</span><code id="t-cc">{cc}</code>
       <button onclick="cpText('t-cc')">复制</button></div>
  <div class="row">
    <button class="primary" onclick="cpBody()">① 复制正文（富文本）</button>
    <button onclick="cpText('t-subject')">② 复制主题</button>
    <span class="tip">粘贴时选「保留源格式」；虚线框是截图占位，删框后在原位 Ctrl+V 贴图。若浏览器拦截复制：从「以下是」拖选到末尾「{signature}」再 Ctrl+C</span>
  </div>
  <div id="toast">已复制</div>
</div>
<style>
  body{{margin:0;background:#f4f5f7;font-family:-apple-system,"PingFang SC",sans-serif}}
  #dsh-toolbar{{position:sticky;top:0;z-index:9;background:#1f2937;color:#fff;
    padding:10px 16px 12px;font-size:12px;box-shadow:0 2px 8px rgba(0,0,0,.18)}}
  #dsh-toolbar .row{{display:flex;align-items:center;gap:8px;margin:4px 0;flex-wrap:wrap}}
  #dsh-toolbar .title{{font-size:14px;font-weight:700}}
  #dsh-toolbar .meta{{font-weight:400;color:#9ca3af;font-size:12px;margin-left:6px}}
  #dsh-toolbar .k{{color:#9ca3af;min-width:38px}}
  #dsh-toolbar code{{background:#111827;padding:3px 7px;border-radius:4px;
    font-family:ui-monospace,Menlo,monospace;font-size:12px;color:#d1d5db;max-width:62vw;
    overflow-x:auto;white-space:nowrap}}
  #dsh-toolbar button{{background:#374151;color:#e5e7eb;border:1px solid #4b5563;
    border-radius:5px;padding:4px 10px;font-size:12px;cursor:pointer}}
  #dsh-toolbar button:hover{{background:#4b5563}}
  #dsh-toolbar button.primary{{background:#AA0000;border-color:#AA0000;color:#fff;
    font-weight:600;padding:6px 14px}}
  #dsh-toolbar .tip{{color:#9ca3af}}
  #toast{{position:fixed;right:18px;bottom:18px;background:#16a34a;color:#fff;
    padding:8px 14px;border-radius:6px;font-size:13px;opacity:0;transition:opacity .25s}}
  #toast.show{{opacity:1}}
  #dsh-paper{{background:#fff;max-width:820px;margin:20px auto 60px;padding:28px 34px;
    box-shadow:0 1px 3px rgba(0,0,0,.12)}}
  @media print{{#dsh-toolbar{{display:none}}#dsh-paper{{box-shadow:none;margin:0;padding:0}}}}
</style>
<script>
function flash(){{const t=document.getElementById('toast');t.classList.add('show');
  setTimeout(()=>t.classList.remove('show'),1200);}}
function cpText(id){{const txt=document.getElementById(id).innerText.trim();
  navigator.clipboard.writeText(txt).then(flash).catch(()=>{{
    const ta=document.createElement('textarea');ta.value=txt;document.body.appendChild(ta);
    ta.select();document.execCommand('copy');ta.remove();flash();}});}}
function cpBody(){{
  const el=document.getElementById('dsh-mail');
  const sel=window.getSelection();sel.removeAllRanges();
  const r=document.createRange();r.selectNodeContents(el);sel.addRange(r);
  const ok=document.execCommand('copy');sel.removeAllRanges();
  if(ok){{flash();}}else{{alert('浏览器阻止了自动复制：请手动从「以下是」拖选到「{signature}」后 Ctrl+C');}}
}}
</script>"""


def build_page(spec: dict, *, embed: bool = False, body_only: bool = False) -> str:
    mail = spec.get("mail") or {}
    subject = mail.get("subject") or f"【{spec['req_name']}】-测试报告"
    to = ", ".join(mail.get("to") or [])
    cc = ", ".join(mail.get("cc") or [])
    content = build_content(spec, embed=embed)
    if body_only:
        # 纯正文版：无工具栏、无页面外壳，浏览器里 Ctrl+A / Ctrl+C 即是整封邮件内容
        return (f'<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
                f'<title>{esc(subject)}</title>\n</head>\n<body>\n{content}\n</body>\n</html>\n')
    toolbar = TOOLBAR_HTML.format(subject=esc(subject), to=esc(to) or "（未填）",
                                  cc=esc(cc) or "（未填）",
                                  signature=esc(spec.get("signature") or os.getenv("LEDGERLOOM_REPORT_SIGNATURE", "")))
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{esc(subject)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
</head>
<body>
{toolbar}
<div id="dsh-paper"><div id="dsh-mail">
{content}
</div></div>
</body>
</html>
"""


# ---------------------------------------------------------------- 模板 spec

def template_spec() -> dict:
    return {
        "req_name": "填写需求名（不要外层方括号）",
        "devs": ["开发姓名"],
        "pms": ["产品姓名"],
        "testers": ["测试人员"],
        "signature": "",
        "conclusion": None,
        "risk": ["暂无"],
        "legacy_bracket": False,
        "scope": {
            "link": None,
            "lead": "【模块清单一句话：N 个查询条件（…）+ M 列列表 + 标绿/标红】",
            "lead_images": [],
            "notes": ["【取数/实现规则说明，加粗行；可用 → 表示链路】"],
            "items": [
                {"text": "【要点 1：核心规则，自动编号】", "images": []},
                {"text": "【要点 2：排序与标记规则】", "images": []},
                {"text": "【要点 3：条件校验与异常场景】", "images": []},
            ],
            "tail_images": [],
        },
        "automation": {"heading": "自动化用例：", "images": [],
                       "texts": ["【可选段｜没有自动化/接口用例就整段删除：贴用例模块地址 + 执行结果截图】"]},
        "bugs": {k: [0, 0, 0, 0] for k in BUG_ROWS},
        "mail": {"subject": None, "to": ["dev@example.com"], "cc": [
            "qa@example.com"]},
    }


# ---------------------------------------------------------------- 校验 / CLI

def validate(spec: dict) -> list[str]:
    warn: list[str] = []
    for key in ("req_name", "devs", "pms", "bugs"):
        if not spec.get(key):
            warn.append(f"缺少必填字段：{key}")
    for level in BUG_ROWS:
        v = spec.get("bugs", {}).get(level)
        if v is None:
            warn.append(f"BUG 统计缺少行：{level}")
            continue
        if len(v) != 4:
            warn.append(f"{level} 需要 4 个数 [总数, Open, Fixed, Close]，实际 {v}")
            continue
        if v[0] != v[1] + v[2] + v[3]:
            warn.append(f"{level} 总数量 {v[0]} ≠ Open+Fixed+Close={v[1] + v[2] + v[3]}（口径：总数=四状态之和）")
    total_bug = sum(int((spec.get("bugs") or {}).get(k, [0])[0]) for k in BUG_ROWS)
    conclusion = spec.get("conclusion") or DEFAULT_CONCLUSION.format(req=spec.get("req_name", ""))
    if total_bug == 0 and "已基本修复" in conclusion:
        warn.append("缺陷总数为 0 但结论写「bug 已基本修复」，措辞不贴切（0 缺陷宜写「本轮未发现缺陷」，见规范 §五.1）")
    return warn


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="测试报告邮件 HTML 生成器")
    ap.add_argument("spec", nargs="?", help="spec JSON 路径；与 --template 二选一")
    ap.add_argument("-o", "--out", help="输出 HTML 路径")
    ap.add_argument("--template", action="store_true", help="输出空白占位模板")
    ap.add_argument("--embed-images", action="store_true",
                    help="把 images 内嵌为 data URI（图片随 HTML 走，出「正文」版时与 --body-only 搭配）")
    ap.add_argument("--body-only", action="store_true",
                    help="只输出邮件正文（无工具栏/无页面外壳），配合 --embed-images 即得带图正文版")
    ap.add_argument("--allow-inconsistent", action="store_true", help="忽略 BUG 统计口径告警")
    args = ap.parse_args(argv)

    if args.template:
        spec = template_spec()
    elif args.spec:
        with open(args.spec, encoding="utf-8") as fh:
            spec = json.load(fh)
    else:
        ap.error("需要 spec JSON 路径，或使用 --template")

    warns = [] if args.template else validate(spec)
    if warns and not args.allow_inconsistent:
        for w in warns:
            print(f"[warn] {w}", file=sys.stderr)
    page = build_page(spec, embed=args.embed_images, body_only=args.body_only)

    out = args.out or (os.path.splitext(args.spec)[0] + ".html" if args.spec else "template.html")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    print(f"已生成：{out}  （{len(page)} 字符）")
    if warns:
        print(f"还有 {len(warns)} 条口径告警，落盘前请确认。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
