# -*- coding: utf-8 -*-
"""mysql-test —— MySQL 测试库只读直连（受保护密码；只读事务/回滚/行数上限）。"""
from __future__ import annotations

import argparse

from adapters.mysql_test import MySQLTestAdapter
from cli import common
from contracts import ExitCode, Fidelity, Result
from services.db_providers import query_mysql


def _emit_usage(a, msg):
    res = Result.failed("mysql-test.sql", error={"kind": "usage", "message": str(msg)})
    res.exit_override = int(ExitCode.USAGE)
    return common.emit(res, a)


def run(a, adapter_factory=None) -> int:
    try:
        factory = adapter_factory or MySQLTestAdapter
        with factory(host=a.host, port=a.port, user=a.user, database=a.db,
                     password_file=getattr(a, "password_file", "") or "") as adapter:
            data = query_mysql(adapter, a.sql, max_rows=int(getattr(a, "max_rows", 1000) or 1000))
        truncated = bool(data.get("truncated"))
        fidelity = Fidelity(row_count=data.get("rowCount", 0),
                            returned_rows=data.get("returnedRows", 0), truncated=truncated)
        cls = Result.partial if truncated else Result.completed
        res = cls("mysql-test.sql", boundary="adapters.mysql_test", data=data,
                  request={"host": a.host, "port": a.port, "db": a.db, "user": a.user,
                           "maxRows": getattr(a, "max_rows", 1000)}, fidelity=fidelity)
        res.allow_partial = bool(getattr(a, "allow_partial", False))
        return common.emit(res, a)
    except ValueError as e:
        return _emit_usage(a, e)
    except Exception as e:  # noqa: BLE001
        return common.emit(Result.failed("mysql-test.sql", error={
            "kind": type(e).__name__, "message": str(e)}), a)


def main(argv=None, adapter_factory=None) -> int:
    ap = argparse.ArgumentParser(prog="ledgerloom_runtime mysql-test", description="MySQL 测试库只读直连")
    ap.add_argument("--host", required=True); ap.add_argument("--port", type=int, default=3306)
    ap.add_argument("--user", required=True); ap.add_argument("--db", required=True)
    ap.add_argument("--password-file", dest="password_file", default="")
    ap.add_argument("--sql", required=True); ap.add_argument("--max-rows", dest="max_rows", type=int, default=1000)
    ap.add_argument("--allow-partial", dest="allow_partial", action="store_true")
    return run(ap.parse_args(argv), adapter_factory=adapter_factory)
