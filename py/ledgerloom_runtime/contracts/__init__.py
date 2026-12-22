# -*- coding: utf-8 -*-
"""契约叶子：所有层共享的结果信封、保真信息与状态机。

这一层不依赖任何业务模块，也不打印/退出；只定义“什么叫完成、什么叫有损、怎么退出”。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Any

TOOL_NAME = "ledgerloom_runtime"
SCHEMA_VERSION = "1.0"


class State(str, Enum):
    PLANNED = "planned"
    SUBMITTED = "submitted"
    ACCEPTED = "accepted"
    OBSERVED = "observed"
    COMPLETED = "completed"
    PARTIAL = "partial"
    UNKNOWN = "unknown"
    FAILED = "failed"
    BLOCKED = "blocked"


class ExitCode(IntEnum):
    OK = 0
    INTERNAL = 1
    USAGE = 2
    PARTIAL = 3
    UNKNOWN = 4
    UPSTREAM = 5
    BLOCKED = 6


@dataclass
class Lossy:
    """一次有损转换：分页/截断/采样/裁剪/默认值/类型/单位/去重/聚合……"""

    kind: str
    detail: str
    recoverable: bool = True
    how: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Result":
        """从信封 JSON 还原（脚本门面/池返回值用）；保留原 exitCode。"""
        fid = d.get("fidelity")
        # 信封是 camelCase，dataclass 是 snake_case
        _map = {"rowCount": "row_count", "returnedRows": "returned_rows",
                "nextPage": "next_page", "sampled": "sampled",
                "normalized": "normalized", "unit": "unit", "timezone": "timezone",
                "truncated": "truncated"}
        fidelity = (Fidelity(**{_map.get(k, k): v for k, v in fid.items()})
                    if isinstance(fid, dict) else None)
        lossy = [Lossy(**x) for x in (d.get("lossy") or []) if isinstance(x, dict)]
        res = cls(command=d.get("command", ""), ok=bool(d.get("ok")),
                  state=State(d.get("state", "failed")),
                  boundary=d.get("boundary", ""), data=d.get("data"),
                  request=d.get("request") or {}, response=d.get("response") or {},
                  correlation=d.get("correlation") or {}, fidelity=fidelity, lossy=lossy,
                  evidence=d.get("evidence"), warnings=list(d.get("warnings") or []),
                  error=d.get("error"), elapsed_ms=d.get("elapsedMs"),
                  tool_version=(d.get("tool") or {}).get("version", ""))
        if d.get("exitCode") is not None:
            res.exit_override = int(d["exitCode"])
        return res

    def to_dict(self) -> dict:
        return {"kind": self.kind, "detail": self.detail,
                "recoverable": self.recoverable, "how": self.how}


@dataclass
class Fidelity:
    """结果保真度：让调用方知道“看到的是不是全部”。"""

    row_count: int | None = None
    returned_rows: int | None = None
    truncated: bool = False
    next_page: int | None = None
    sampled: bool = False
    normalized: list[str] = field(default_factory=list)
    unit: str = ""
    timezone: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Result":
        """从信封 JSON 还原（脚本门面/池返回值用）；保留原 exitCode。"""
        fid = d.get("fidelity")
        # 信封是 camelCase，dataclass 是 snake_case
        _map = {"rowCount": "row_count", "returnedRows": "returned_rows",
                "nextPage": "next_page", "sampled": "sampled",
                "normalized": "normalized", "unit": "unit", "timezone": "timezone",
                "truncated": "truncated"}
        fidelity = (Fidelity(**{_map.get(k, k): v for k, v in fid.items()})
                    if isinstance(fid, dict) else None)
        lossy = [Lossy(**x) for x in (d.get("lossy") or []) if isinstance(x, dict)]
        res = cls(command=d.get("command", ""), ok=bool(d.get("ok")),
                  state=State(d.get("state", "failed")),
                  boundary=d.get("boundary", ""), data=d.get("data"),
                  request=d.get("request") or {}, response=d.get("response") or {},
                  correlation=d.get("correlation") or {}, fidelity=fidelity, lossy=lossy,
                  evidence=d.get("evidence"), warnings=list(d.get("warnings") or []),
                  error=d.get("error"), elapsed_ms=d.get("elapsedMs"),
                  tool_version=(d.get("tool") or {}).get("version", ""))
        if d.get("exitCode") is not None:
            res.exit_override = int(d["exitCode"])
        return res

    def to_dict(self) -> dict:
        return {
            "rowCount": self.row_count,
            "returnedRows": self.returned_rows,
            "truncated": self.truncated,
            "nextPage": self.next_page,
            "sampled": self.sampled,
            "normalized": list(self.normalized),
            "unit": self.unit,
            "timezone": self.timezone,
        }


@dataclass
class Result:
    """统一结果信封；由 surface 组装并输出，adapter/service 只返回结构化结果。"""

    command: str
    ok: bool
    state: State
    boundary: str = ""
    data: Any = None
    request: dict = field(default_factory=dict)
    response: dict = field(default_factory=dict)
    correlation: dict = field(default_factory=dict)
    fidelity: Fidelity | None = None
    lossy: list[Lossy] = field(default_factory=list)
    evidence: dict | None = None
    warnings: list[str] = field(default_factory=list)
    error: dict | None = None
    elapsed_ms: int | None = None
    tool_version: str = ""
    allow_partial: bool = False
    exit_override: int | None = None

    @property
    def exit_code(self) -> int:
        if self.exit_override is not None:
            return int(self.exit_override)
        if self.state in (State.FAILED,):
            return int(ExitCode.UPSTREAM)
        if self.state is State.BLOCKED:
            return int(ExitCode.BLOCKED)
        if self.state is State.UNKNOWN:
            return int(ExitCode.UNKNOWN)
        if self.state in (State.SUBMITTED, State.ACCEPTED, State.OBSERVED, State.PARTIAL):
            return int(ExitCode.OK) if self.allow_partial else int(ExitCode.PARTIAL)
        if self.state is State.COMPLETED and self.fidelity and (
                self.fidelity.truncated or self.fidelity.sampled):
            return int(ExitCode.OK) if self.allow_partial else int(ExitCode.PARTIAL)
        return int(ExitCode.OK)

    @classmethod
    def from_dict(cls, d: dict) -> "Result":
        """从信封 JSON 还原（脚本门面/池返回值用）；保留原 exitCode。"""
        fid = d.get("fidelity")
        # 信封是 camelCase，dataclass 是 snake_case
        _map = {"rowCount": "row_count", "returnedRows": "returned_rows",
                "nextPage": "next_page", "sampled": "sampled",
                "normalized": "normalized", "unit": "unit", "timezone": "timezone",
                "truncated": "truncated"}
        fidelity = (Fidelity(**{_map.get(k, k): v for k, v in fid.items()})
                    if isinstance(fid, dict) else None)
        lossy = [Lossy(**x) for x in (d.get("lossy") or []) if isinstance(x, dict)]
        res = cls(command=d.get("command", ""), ok=bool(d.get("ok")),
                  state=State(d.get("state", "failed")),
                  boundary=d.get("boundary", ""), data=d.get("data"),
                  request=d.get("request") or {}, response=d.get("response") or {},
                  correlation=d.get("correlation") or {}, fidelity=fidelity, lossy=lossy,
                  evidence=d.get("evidence"), warnings=list(d.get("warnings") or []),
                  error=d.get("error"), elapsed_ms=d.get("elapsedMs"),
                  tool_version=(d.get("tool") or {}).get("version", ""))
        if d.get("exitCode") is not None:
            res.exit_override = int(d["exitCode"])
        return res

    def to_dict(self) -> dict:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "tool": {"name": TOOL_NAME, "version": self.tool_version},
            "command": self.command,
            "ok": self.ok,
            "state": self.state.value,
            "boundary": self.boundary,
            "correlation": self.correlation,
            "request": self.request,
            "response": self.response,
            "data": self.data,
            "fidelity": self.fidelity.to_dict() if self.fidelity else None,
            "lossy": [x.to_dict() for x in self.lossy],
            "evidence": self.evidence,
            "warnings": list(self.warnings),
            "error": self.error,
            "elapsedMs": self.elapsed_ms,
            "exitCode": self.exit_code,
        }

    # ---- 构造快捷方式：让上层不必手写状态与 ok ----
    @classmethod
    def planned(cls, command: str, **kw) -> "Result":
        return cls(command=command, ok=True, state=State.PLANNED, **kw)

    @classmethod
    def completed(cls, command: str, **kw) -> "Result":
        return cls(command=command, ok=True, state=State.COMPLETED, **kw)

    @classmethod
    def partial(cls, command: str, **kw) -> "Result":
        # 命令本身执行成功，但结果不完整；用 state=partial 表达，不用 ok=false 误伤旧调用方。
        return cls(command=command, ok=True, state=State.PARTIAL, **kw)

    @classmethod
    def unknown(cls, command: str, **kw) -> "Result":
        return cls(command=command, ok=False, state=State.UNKNOWN, **kw)

    @classmethod
    def failed(cls, command: str, **kw) -> "Result":
        return cls(command=command, ok=False, state=State.FAILED, **kw)

    @classmethod
    def blocked(cls, command: str, **kw) -> "Result":
        return cls(command=command, ok=False, state=State.BLOCKED, **kw)
