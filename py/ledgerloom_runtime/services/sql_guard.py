# -*- coding: utf-8 -*-
"""Generic read-only SQL guard shared by database providers."""
from __future__ import annotations

import re

ALLOWED_FIRST = {"select", "show", "desc", "describe", "explain", "with"}
FORBIDDEN = re.compile(
    r"\b(insert|update|delete|replace|alter|drop|truncate|create|grant|revoke|call|load|lock|unlock)\b",
    re.I,
)
FORBIDDEN_INTO = re.compile(r"\binto\s+(outfile|dumpfile)\b", re.I)
TABLE_RE = re.compile(r"^[A-Za-z0-9_]+$")


def guard_sql(sql: str) -> str:
    """只读护栏：拒绝非 SELECT/SHOW/DESC/EXPLAIN 与多语句/导出写文件。"""
    if not sql or not sql.strip():
        raise ValueError("SQL 不能为空")
    cleaned = re.sub(r"^(?:\s*(?:--[^\n]*\n|/\*.*?\*/))*", "", sql.strip(), flags=re.S)
    m = re.match(r"([A-Za-z]+)", cleaned)
    if not m or m.group(1).lower() not in ALLOWED_FIRST:
        raise ValueError("只允许 SELECT/SHOW/DESC/EXPLAIN（ledgerloom_runtime 在本地拒绝写语句）")
    body = cleaned.rstrip().rstrip(";")
    if ";" in body:
        raise ValueError("只允许单条语句（检测到分号）")
    if FORBIDDEN_INTO.search(body):
        raise ValueError("不允许 SELECT ... INTO OUTFILE/DUMPFILE")
    if FORBIDDEN.search(body):
        raise ValueError("SQL 含写操作关键词，已拒绝")
    return cleaned
