"""系统/页面 profile + 会话级页面原子操作。

agent 始终可以通过 `PageSession.page/.context/.browser/.playwright` 直接使用 Playwright。
"""
from .errors import PageNotReady, PageOpsError, PageStructureChanged
from .session import PageAdapter, PageSession
from .spec import default_root, load_system
from .table import TableData

__all__ = [
    "PageSession", "PageAdapter", "TableData", "PageOpsError", "PageNotReady",
    "PageStructureChanged", "load_system", "default_root",
]
