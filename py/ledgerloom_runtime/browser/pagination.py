#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通用分页壳解析（不属于 SSO/业务）。"""


def rows_of(data):
    """兼容常见分页壳：list / result / list / originList / records / page.result。"""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for k in ("result", "list", "originList", "records"):
        if isinstance(data.get(k), list):
            return data[k]
    pg = data.get("page")
    if isinstance(pg, dict):
        for k in ("result", "list"):
            if isinstance(pg.get(k), list):
                return pg[k]
    return []
