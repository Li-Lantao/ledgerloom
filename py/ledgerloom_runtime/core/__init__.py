# -*- coding: utf-8 -*-
"""通用测试工具·核心层：会话 / HTTP 通道 / 落档 / 异常 / 资源 / 池。"""
from .errors import (ServiceError, AuthError, ApiError, BlockedError, ParseError, TimeoutError)  # noqa: F401
from .http import (C1_DIRECT, C2_INPAGE, C3_PAGE, call, request_direct,  # noqa: F401
                   request_inpage, normalize_api_error)
from .httpclient import check_blocked, fetch, site_of  # noqa: F401
from .session import open_session  # noqa: F401
from .evidence import save_call  # noqa: F401
