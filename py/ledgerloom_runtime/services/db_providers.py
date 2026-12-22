# -*- coding: utf-8 -*-
"""通用只读 MySQL 查询语义：只读护栏、行数上限、截断声明。"""
from __future__ import annotations

import re

from services.sql_guard import guard_sql


def query_mysql(adapter, sql: str, max_rows: int = 1000) -> dict:
    guard_sql(sql)
    if max_rows < 1:
        raise ValueError("--max-rows 必须 >= 1")
    result = adapter.execute(sql, max_rows=max_rows)
    rows = list(result.get("rows") or [])
    columns = list(result.get("columns") or (list(rows[0].keys()) if rows and isinstance(rows[0], dict) else []))
    return {"columns": columns, "rows": rows[:max_rows],
            "rowCount": len(rows), "returnedRows": min(len(rows), max_rows),
            "truncated": bool(result.get("truncated")) or len(rows) > max_rows}
