# -*- coding: utf-8 -*-
"""统一异常类型（便于上层区分"没登录 / 被封 / 解析失败 / 超时"）。"""


class ServiceError(Exception):
    """服务调用失败基类：含 service/url/channel 便于诊断。"""

    def __init__(self, message, service="", url="", channel="", status=None, body=""):
        super().__init__(message)
        self.service, self.url, self.channel = service, url, channel
        self.status, self.body = status, (body or "")[:300]

    def to_dict(self):
        return {"error": str(self), "service": self.service, "url": self.url,
                "channel": self.channel, "status": self.status, "body": self.body}


class AuthError(ServiceError):
    """登录态缺失/过期（需重新登录或取票据）。"""


class ApiError(ServiceError):
    """API 返回业务错误（code != 0）。"""


class BlockedError(ServiceError):
    """站点级封锁（由已安装扩展/AuthProvider 的规则识别）。"""


class TargetNotFoundError(ServiceError):
    """目标对象不存在或不可见。"""


class ParseError(ServiceError):
    """页面解析失败（结构变化/选择器失效）。"""


class TimeoutError(ServiceError):  # noqa: A001
    """请求/页面超时。"""
