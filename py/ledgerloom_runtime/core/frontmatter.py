# -*- coding: utf-8 -*-
"""SKILL.md frontmatter 解析与 Agent Skills 规范校验。

优先使用 PyYAML（若运行环境已安装）；否则使用内置的 YAML 1.2 frontmatter
子集解析器，覆盖 Agent Skills 常用形态：标量、引号、`|`/`>` 块、嵌套 map/list。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _strip_comment(line: str) -> str:
    out = []
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            out.append(ch)
            if ch == quote:
                if quote == "'" and i + 1 < len(line) and line[i + 1] == "'":
                    out.append(line[i + 1])
                    i += 2
                    continue
                quote = ""
            elif ch == "\\" and quote == '"' and i + 1 < len(line):
                out.append(line[i + 1])
                i += 2
                continue
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            break
        else:
            out.append(ch)
        i += 1
    return "".join(out).rstrip()


def _scalar(text: str):
    text = text.strip()
    if text == "":
        return ""
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if len(text) >= 2 and text[0] == text[-1] == '"':
        try:
            return json.loads(text)
        except Exception:
            return text[1:-1]
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", text):
        try:
            return int(text)
        except ValueError:
            pass
    if re.fullmatch(r"-?\d+\.\d+", text):
        try:
            return float(text)
        except ValueError:
            pass
    return text


def _parse_block(lines: list[str], start: int, indent: int):
    """解析缩进块，返回 (value, next_index)。"""
    # 跳过空行
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start >= len(lines):
        return {}, start
    first = lines[start]
    first_indent = len(first) - len(first.lstrip(" "))
    if first_indent < indent:
        return {}, start
    if first.lstrip(" ").startswith("- "):
        items = []
        i = start
        while i < len(lines):
            raw = lines[i]
            if not raw.strip():
                i += 1
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            if ind < indent or not raw.lstrip(" ").startswith("- "):
                break
            if ind > indent:
                i += 1
                continue
            items.append(_scalar(raw.lstrip(" ")[2:]))
            i += 1
        return items, i
    mapping = {}
    i = start
    while i < len(lines):
        raw = lines[i]
        if not raw.strip():
            i += 1
            continue
        ind = len(raw) - len(raw.lstrip(" "))
        if ind < indent:
            break
        if ind > indent:
            # 多行 plain scalar 的续行：拼到上一个标量值
            if mapping:
                last_key = list(mapping.keys())[-1]
                if isinstance(mapping[last_key], str):
                    mapping[last_key] = (mapping[last_key] + " " + raw.strip()).strip()
            i += 1
            continue
        stripped = raw.strip()
        if stripped.startswith("- "):
            break
        if ":" not in stripped:
            raise ValueError(f"frontmatter 行缺少冒号: {stripped!r}")
        key, rest = stripped.split(":", 1)
        key = key.strip()
        rest = rest.strip()
        if not key:
            raise ValueError("frontmatter key 不能为空")
        if rest in ("|", "|-", "|+", ">", ">-", ">+"):
            style = rest[0]
            chomp = rest[1:] if len(rest) > 1 else ""
            block = []
            j = i + 1
            block_indent = None
            while j < len(lines):
                nxt = lines[j]
                if not nxt.strip():
                    block.append("")
                    j += 1
                    continue
                nind = len(nxt) - len(nxt.lstrip(" "))
                if nind <= ind:
                    break
                if block_indent is None:
                    block_indent = nind
                block.append(nxt[min(block_indent, nind):])
                j += 1
            # 去掉尾部空行，再按 chomp 处理
            while block and block[-1] == "":
                block.pop()
            if style == "|":
                value = "\n".join(block)
            else:
                value = " ".join(x.strip() for x in block if x.strip())
                if any(x == "" for x in block):
                    value = value.replace("  ", "\n")
            if chomp != "-":
                value += "\n"
            mapping[key] = value
            i = j
            continue
        if rest == "":
            # 嵌套块；若下一行缩进不大于当前，则为空值
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                nind = len(lines[j]) - len(lines[j].lstrip(" "))
                if nind > ind:
                    value, i = _parse_block(lines, j, nind)
                    mapping[key] = value
                    continue
            mapping[key] = None
            i += 1
            continue
        mapping[key] = _scalar(rest)
        i += 1
    return mapping, i


def parse_yaml_frontmatter(text: str) -> dict:
    """解析 frontmatter 文本；优先 PyYAML，失败/缺失时用内置子集解析器。"""
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(text)
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ValueError("frontmatter 顶层必须是映射")
        return data
    except ImportError:
        pass
    except Exception:
        # PyYAML 解析失败时继续用子集解析器给出更稳定的错误信息
        pass
    lines = text.splitlines()
    value, _ = _parse_block(lines, 0, 0)
    if not isinstance(value, dict):
        raise ValueError("frontmatter 顶层必须是映射")
    return value


def split_frontmatter(text: str) -> tuple[str, str]:
    if not text.startswith("---"):
        raise ValueError("SKILL.md 必须以 YAML frontmatter 开头")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError("frontmatter 起始分隔符必须单独一行")
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        raise ValueError("frontmatter 缺少结束分隔符 ---")
    return "".join(lines[1:end]), "".join(lines[end + 1:])


def parse_skill_md(path: Path) -> tuple[dict, str, list[str]]:
    """返回 (metadata, body, issues)；issues 为格式/规范错误文本。"""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        return {}, "", [f"读取失败: {e}"]
    try:
        front, body = split_frontmatter(text)
    except ValueError as e:
        return {}, text, [str(e)]
    try:
        meta = parse_yaml_frontmatter(front)
    except Exception as e:  # noqa: BLE001
        return {}, body, [f"frontmatter YAML 解析失败: {e}"]
    issues = validate_skill_metadata(meta, Path(path).parent.name)
    return meta, body, issues


def validate_skill_metadata(meta: dict, dir_name: str) -> list[str]:
    issues: list[str] = []
    if not isinstance(meta, dict):
        return ["frontmatter 顶层必须是映射"]
    name = meta.get("name")
    if not isinstance(name, str) or not name:
        issues.append("缺少非空字符串字段 name")
    else:
        if len(name) > 64:
            issues.append("name 超过 64 字符")
        if not SKILL_NAME_RE.match(name):
            issues.append("name 只允许小写字母/数字/连字符，且不能以连字符开头/结尾或连续")
        if name != dir_name:
            issues.append(f"name ({name}) 必须与父目录名 ({dir_name}) 一致")
    desc = meta.get("description")
    if not isinstance(desc, str) or not desc.strip():
        issues.append("缺少非空字符串字段 description")
    elif len(desc) > 1024:
        issues.append("description 超过 1024 字符")
    for key, limit in (("license", None), ("compatibility", 500)):
        if key in meta and meta[key] is not None:
            val = meta[key]
            if not isinstance(val, str):
                issues.append(f"{key} 必须是字符串")
            elif limit is not None and len(val) > limit:
                issues.append(f"{key} 超过 {limit} 字符")
    if "allowed-tools" in meta and meta["allowed-tools"] is not None and not isinstance(meta["allowed-tools"], str):
        issues.append("allowed-tools 必须是空格分隔字符串")
    if "metadata" in meta and meta["metadata"] is not None:
        md = meta["metadata"]
        if not isinstance(md, dict):
            issues.append("metadata 必须是映射")
        else:
            for k, v in md.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    issues.append("metadata 的键和值都必须是字符串")
                    break
    return issues
