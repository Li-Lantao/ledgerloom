#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CSV 用例 → XMind（XMind 8 格式，对齐用户提供示例）。

样式/结构以示例文件为准：
  `进口直邮Promise改造/测试用例/20260923-1527-进口直邮Promise改造-promise侧测试用例（文本用例）.xmind`
  —— XMind 8 包结构（meta.xml / content.xml / styles.xml / META-INF/manifest.xml）、
     中心主题（可配置）、目录 `+` 前缀、二级模块目录折叠、`步骤` 关键字、
     操作节点 → `预期结果：…`、优先级 marker priority-1..3、无 notes/概要。

CSV 约定列：
    模块｜功能分组｜用例标题｜步骤｜预期结果｜优先级｜前置条件｜验证依据｜状态（备注可选）

层级映射（与示例一致）：
    L0 测试用例
    L1 +<需求名>            --root-title
    L2 +<模块>              branch=folded
    L3 +<功能分组>
    L4 <用例标题>           marker: P0→priority-1 / P1→priority-2 / P2→priority-3
    L5 步骤
    L6 <操作>（编号动作合并）
    L7 预期结果：<整条用例预期>

用法：
    python3 xmind_builder.py --csv <用例.csv> --out <产物.xmind> --root-title '+<需求名>' [--check]
    python3 xmind_builder.py --csv <用例.csv> --root-title '+<需求名>' --verify <产物.xmind>
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import uuid
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
TPL = HERE / 'xmind_tpl' / 'xmind8'
STYLES = TPL / 'styles.xml'
META = TPL / 'meta.xml'
MANIFEST = TPL / 'META-INF' / 'manifest.xml'

# 与示例文件保持一致：主题、结构、作者、时间戳（固定值保证可复现）
MODIFIED_BY = os.getenv('LEDGERLOOM_XMIND_AUTHOR', 'ledgerloom')
TIMESTAMP = '1790236223216'
THEME = '2r3s6ah7vnhpaemmaqau8vgjgv'
STRUCTURE = 'org.xmind.ui.map.unbalanced'
ROOT_TITLE = '测试用例'
WIDTH = '500'

PRIORITY_MARKER = {'P0': 'priority-1', 'P1': 'priority-2', 'P2': 'priority-3', 'P3': 'priority-4'}
CSV_REQUIRED_COLUMNS = ['模块', '功能分组', '用例标题', '步骤', '预期结果', '优先级', '前置条件', '验证依据', '状态']

ID_NS = uuid.UUID('6b1f0f5c-6c3a-5a7e-9b9e-2f4d1c8a0e77')
_ID_KEYS: set[str] = set()


def nid(key: str) -> str:
    """26 位确定性 id（与示例 id 风格一致，便于 diff）。"""
    if key in _ID_KEYS:
        sys.exit(f'[FAIL] 主题 id key 重复：{key}')
    _ID_KEYS.add(key)
    return uuid.uuid5(ID_NS, 'xmind8/' + key).hex[:26]


def flat(text: str) -> str:
    text = (text or '').replace('\r', '')
    text = '；'.join(p.strip() for p in text.split('\n') if p.strip())
    return ' '.join(text.replace('**', '').split())


def split_actions(raw: str) -> list[str]:
    """按「1. 2. 3.」拆动作；无编号则整体一步。"""
    text = flat(raw)
    if not text:
        return []
    parts = re.split(r'(?:(?<=[。；;])|^)\s*(\d+)[.、)]\s*', text)
    actions: list[str] = []
    if len(parts) >= 3 and parts[1].isdigit():
        i = 1
        while i + 1 < len(parts):
            actions.append(parts[i + 1].strip().rstrip('。；;'))
            i += 2
    actions = [a for a in actions if a]
    return actions or [text]


# ── XML 片段 ────────────────────────────────────────────────────────────────
def topic_open(tid: str, extra: str = '') -> str:
    return (f'<topic id="{tid}" modified-by="{MODIFIED_BY}"{extra} timestamp="{TIMESTAMP}">')


def title(text: str, width: bool = True) -> str:
    attr = f' svg:width="{WIDTH}"' if width else ''
    return f'<title{attr}>{escape(text)}</title>'


def marker_refs(priority: str) -> str:
    return f'<marker-refs><marker-ref marker-id="{PRIORITY_MARKER[priority]}"/></marker-refs>'


def leaf_topic(tid: str, text: str) -> str:
    return f'{topic_open(tid)}{title(text)}</topic>'


def topic_with_children(tid: str, text: str, children: list[str], *, width: bool = True,
                        extra: str = '', folded: bool = False) -> str:
    attrs = extra + (' branch="folded"' if folded else '')
    inner = ''.join(children)
    return (f'{topic_open(tid, attrs)}{title(text, width)}'
            f'<children><topics type="attached">{inner}</topics></children></topic>')


# ── 装载 ────────────────────────────────────────────────────────────────────
def load_rows(csv_path: Path) -> list[dict]:
    if not csv_path.exists():
        sys.exit(f'[FAIL] 缺 CSV：{csv_path}')
    with csv_path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        missing = [c for c in CSV_REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            sys.exit(f'[FAIL] CSV 缺列：{missing}')
        rows = [r for r in reader if flat(r.get('用例标题'))]
    if not rows:
        sys.exit('[FAIL] CSV 无数据行')
    for idx, row in enumerate(rows, 1):
        p = flat(row['优先级'])
        if p not in PRIORITY_MARKER:
            sys.exit(f'[FAIL] 第 {idx} 行优先级非法：{p}')
    return rows


def build_content(rows: list[dict], root_title: str, center: str = ROOT_TITLE) -> tuple[str, dict]:
    """返回 content.xml 文本与统计（便于校验）。"""
    # 模块 → 功能分组 → 用例
    tree: dict[str, dict[str, list[dict]]] = {}
    for row in rows:
        module = flat(row['模块'])
        group = flat(row['功能分组'])
        tree.setdefault(module, {}).setdefault(group, []).append(row)

    l2_nodes = []
    for module, groups in tree.items():
        l3_nodes = []
        for group, cases in groups.items():
            l4_nodes = []
            for case in cases:
                cid = flat(case['用例标题'])
                actions = split_actions(case['步骤'])
                expect = flat(case['预期结果'])
                if not actions or not expect:
                    sys.exit(f'[FAIL] 步骤或预期为空：{cid}')
                action_text = '；'.join(f'{n}. {a}' for n, a in enumerate(actions, 1))
                l7 = leaf_topic(nid(f'{module}/{group}/{cid}/expect'), f'预期结果：{expect}')
                l6 = topic_with_children(nid(f'{module}/{group}/{cid}/action'), action_text, [l7])
                step = topic_with_children(nid(f'{module}/{group}/{cid}/step'), '步骤', [l6])
                l4_nodes.append(
                    f'{topic_open(nid(f"{module}/{group}/{cid}/case"))}'
                    f'{title(cid)}{marker_refs(flat(case["优先级"]))}'
                    f'<children><topics type="attached">{step}</topics></children></topic>')
            l3_nodes.append(topic_with_children(
                nid(f'{module}/{group}'), f'+{group}', l4_nodes, folded=False))
        l2_nodes.append(topic_with_children(
            nid(module), f'+{module}', l3_nodes, width=False, folded=True))

    # 中心主题下挂 L1 目录（+需求名），再挂模块
    l1 = topic_with_children(nid('req'), root_title, l2_nodes)
    root = (f'{topic_open(nid("root"))}{title(center)}'
            f'<children><topics type="attached">{l1}</topics></children></topic>')

    content = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
        '<xmap-content xmlns="urn:xmind:xmap:xmlns:content:2.0" '
        'xmlns:fo="http://www.w3.org/1999/XSL/Format" '
        'xmlns:svg="http://www.w3.org/2000/svg" '
        'xmlns:xhtml="http://www.w3.org/1999/xhtml" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'modified-by="{MODIFIED_BY}" timestamp="{TIMESTAMP}" version="2.0">'
        f'<sheet id="{nid("sheet")}" modified-by="{MODIFIED_BY}" theme="{THEME}" timestamp="{TIMESTAMP}">'
        f'{root}</sheet></xmap-content>'
    )
    stats = {
        'modules': len(tree),
        'groups': sum(len(g) for g in tree.values()),
        'cases': len(rows),
    }
    return content, stats


def write_xmind(dst: Path, content: str) -> None:
    for part in (STYLES, META, MANIFEST):
        if not part.exists():
            sys.exit(f'[FAIL] 缺模板部件：{part}')
    dst.parent.mkdir(parents=True, exist_ok=True)
    fixed = (2026, 10, 21, 13, 11, 0)   # 固定 zip 时间戳，保证同源重跑字节一致
    entries = [
        ('meta.xml', META.read_bytes()),
        ('content.xml', content.encode('utf-8')),
        ('styles.xml', STYLES.read_bytes()),
        ('META-INF/manifest.xml', MANIFEST.read_bytes()),
    ]
    with zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date_time=fixed)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)


# ── 校验（独立复读 XML）────────────────────────────────────────────────────
def verify(dst: Path, rows: list[dict], root_title: str, center: str = ROOT_TITLE) -> list[str]:
    import xml.etree.ElementTree as ET
    errs: list[str] = []
    if not dst.exists():
        return [f'产物不存在：{dst}']
    with zipfile.ZipFile(dst) as z:
        names = z.namelist()
        for req in ('meta.xml', 'content.xml', 'styles.xml', 'META-INF/manifest.xml'):
            if req not in names:
                errs.append(f'缺包内条目 {req}')
        try:
            root = ET.fromstring(z.read('content.xml').decode('utf-8'))
        except ET.ParseError as e:
            return errs + [f'content.xml 不是合法 XML：{e}']
    ns = {'c': 'urn:xmind:xmap:xmlns:content:2.0'}
    sheet = root.find('c:sheet', ns)
    if sheet is None:
        return errs + ['缺 sheet']
    if sheet.attrib.get('theme') != THEME:
        errs.append(f'theme 不符：{sheet.attrib.get("theme")}')
    topic = sheet.find('c:topic', ns)
    if topic is None:
        return errs + ['sheet 缺中心主题']
    if (topic.find('c:title', ns).text or '') != center:
        errs.append(f'中心主题不是 {center}')

    def kids(t):
        ch = t.find('c:children', ns)
        if ch is None:
            return []
        return [k for sub in ch.findall('c:topics', ns)
                if sub.attrib.get('type') == 'attached' for k in sub.findall('c:topic', ns)]

    def ttl(t):
        e = t.find('c:title', ns)
        return e.text if e is not None else ''

    l1 = kids(topic)
    if len(l1) != 1 or ttl(l1[0]) != root_title:
        errs.append(f'L1 目录异常：{[ttl(x) for x in l1]}')
        return errs
    modules = kids(l1[0])
    cases = []
    for m in modules:
        if not ttl(m).startswith('+'):
            errs.append(f'L2 模块缺 + 前缀：{ttl(m)}')
        if m.attrib.get('branch') != 'folded':
            errs.append(f'L2 模块未折叠：{ttl(m)}')
        for g in kids(m):
            if not ttl(g).startswith('+'):
                errs.append(f'L3 分组缺 + 前缀：{ttl(g)}')
            for c in kids(g):
                cases.append(c)
    if len(cases) != len(rows):
        errs.append(f'用例数应为 {len(rows)}，实际 {len(cases)}')
    expected_titles = [flat(r['用例标题']) for r in rows]
    actual_titles = [ttl(c) for c in cases]
    # 按模块/分组重排后顺序应与 CSV 一致；这里做集合+数量校验，逐条内容另查
    if sorted(expected_titles) != sorted(actual_titles):
        errs.append('用例标题集合与 CSV 不一致')
    for c in cases:
        markers = [m.attrib.get('marker-id') for m in c.findall('c:marker-refs/c:marker-ref', ns)]
        if len(markers) != 1 or markers[0] not in PRIORITY_MARKER.values():
            errs.append(f'用例 {ttl(c)} marker 异常：{markers}')
        st = kids(c)
        if len(st) != 1 or ttl(st[0]) != '步骤':
            errs.append(f'用例 {ttl(c)} 缺少唯一「步骤」')
            continue
        acts = kids(st[0])
        if len(acts) != 1:
            errs.append(f'用例 {ttl(c)} 步骤数异常：{len(acts)}')
            continue
        exp = kids(acts[0])
        if len(exp) != 1 or not ttl(exp[0]).startswith('预期结果：'):
            errs.append(f'用例 {ttl(c)} 预期节点异常')
    return errs


def main() -> int:
    ap = argparse.ArgumentParser(description='CSV 用例 → XMind 8（对齐用户示例）')
    ap.add_argument('--csv', type=Path, required=True)
    ap.add_argument('--out', type=Path)
    ap.add_argument('--root-title', default='+用例集', help='L1 目录名，建议以 + 开头')
    ap.add_argument('--center', default=ROOT_TITLE, help='中心主题名（默认：测试用例）')
    ap.add_argument('--check', action='store_true', help='只校验源与构造，不写文件')
    ap.add_argument('--verify', type=Path, help='只复读已有 .xmind 并校验，不生成')
    args = ap.parse_args()

    rows = load_rows(args.csv)
    content, stats = build_content(rows, args.root_title, args.center)
    print(f"源用例 {stats['cases']} 条｜模块 {stats['modules']}｜分组 {stats['groups']}")

    if args.verify:
        errs = verify(args.verify, rows, args.root_title, args.center)
        for e in errs:
            print('[FAIL]', e)
        print(f'[{"OK" if not errs else "FAIL"}] 校验 {args.verify}')
        return 1 if errs else 0

    if args.check:
        print('[CHECK] 未写文件')
        return 0
    if not args.out:
        sys.exit('[FAIL] 缺少 --out')
    write_xmind(args.out, content)
    errs = verify(args.out, rows, args.root_title, args.center)
    for e in errs:
        print('[FAIL]', e)
    if errs:
        return 1
    print(f'[OK] 已写出 {args.out}（{args.out.stat().st_size} B）')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
