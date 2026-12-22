# -*- coding: utf-8 -*-
"""MySQL 测试库只读直连适配器（可选 PyMySQL；不绑定 macOS 钥匙串）。"""
from __future__ import annotations

import os

from core.errors import ServiceError


class MySQLTestAdapter:
    def __init__(self, *, host: str, port: int, user: str, database: str,
                 password_file: str = "", connection_factory=None, timeout: int = 30):
        self.host, self.port, self.user, self.database = host, int(port), user, database
        self.password_file = password_file
        self.connection_factory = connection_factory
        self.timeout = timeout
        self._conn = None

    def _password(self) -> str:
        if self.password_file:
            try:
                with open(os.path.expanduser(self.password_file), encoding="utf-8") as f:
                    return f.read().rstrip("\r\n")
            except OSError as e:
                raise ServiceError("password-file 不可读取") from e
        return os.environ.get("MYSQL_TEST_PASSWORD", "")

    def __enter__(self):
        if not self.host or not self.user or not self.database:
            raise ValueError("需要 --host/--user/--db（或对应受保护配置）")
        password = self._password()
        if not password:
            raise ValueError("需要 --password-file 或环境变量 MYSQL_TEST_PASSWORD")
        factory = self.connection_factory
        if factory is None:
            try:
                import pymysql
            except ImportError as e:  # pragma: no cover - environment dependent
                raise ServiceError("缺少 PyMySQL；请安装后使用 mysql-test 直连能力") from e
            factory = lambda **kw: pymysql.connect(**kw)
            cursorclass = pymysql.cursors.DictCursor
        else:
            cursorclass = None
        kw = dict(host=self.host, port=self.port, user=self.user, password=password,
                  database=self.database, charset="utf8mb4", autocommit=False,
                  connect_timeout=10, read_timeout=self.timeout, write_timeout=10)
        if cursorclass is not None:
            kw["cursorclass"] = cursorclass
        self._conn = factory(**kw)
        return self

    def __exit__(self, *exc):
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
        return False

    def execute(self, sql: str, max_rows: int = 1000) -> dict:
        """在只读事务内执行 SELECT，返回列与行；永远 rollback。"""
        conn = self._conn
        if conn is None:
            raise ServiceError("MySQL 连接未建立")
        cur = conn.cursor()
        try:
            try:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
            except Exception:
                try:
                    cur.execute("START TRANSACTION READ ONLY")
                except Exception as e:
                    raise ServiceError("无法建立只读事务，拒绝执行查询") from e
            try:
                conn.begin()
            except Exception:
                pass
            cur.execute(sql)
            rows = list(cur.fetchmany(max_rows + 1))
            try:
                conn.rollback()
            except Exception:
                pass
            columns = []
            try:
                columns = [d[0] for d in (cur.description or [])]
            except Exception:
                columns = []
            return {"columns": columns, "rows": rows[:max_rows],
                    "returnedRows": min(len(rows), max_rows),
                    "truncated": len(rows) > max_rows}
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            raise ServiceError(f"MySQL 只读查询失败: {type(e).__name__}: {e}") from e
        finally:
            try:
                cur.close()
            except Exception:
                pass
