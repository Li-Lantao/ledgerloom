# -*- coding: utf-8 -*-
"""CLI for External Integration registration (community MCP / Skill entry only)."""
from __future__ import annotations

import json
from pathlib import Path

from cli import common
from contracts import Result
from core import external


def _fail(cmd: str, message: str, *, kind: str = "usage", exit_code: int = 2) -> int:
    res = Result.failed(cmd, error={"kind": kind, "message": message})
    res.exit_override = exit_code
    return common.emit(res, None)


def _report_issues(cmd: str, issues: list[dict], *, kind: str = "invalid_registration", exit_code: int = 2) -> int:
    msg = "; ".join(str(i.get("message") or i) for i in issues[:3]) or "外部接入注册表无效"
    return _fail(cmd, msg, kind=kind, exit_code=exit_code)


def _parse_env(values: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in values or []:
        if "=" not in raw:
            raise ValueError(f"--env 需要 KEY=VALUE: {raw!r}")
        k, v = raw.split("=", 1)
        k = k.strip()
        if not k:
            raise ValueError(f"--env 变量名为空: {raw!r}")
        out[k] = v
    return out


def run(a) -> int:
    cmd = "external." + a.cmd
    try:
        if a.cmd == "list":
            items, issues = external.list_integrations(getattr(a, "kind", "") or "")
            if issues:
                return _report_issues(cmd, issues, exit_code=4)
            return common.emit(Result.completed(cmd, data={"count": len(items), "mode": external.MODE, "items": items}), a)
        if a.cmd == "show":
            item, issues = external.show_integration(a.id)
            if item is None:
                return _report_issues(cmd, issues, kind="not_found", exit_code=2)
            if issues:
                return _report_issues(cmd, issues, exit_code=4)
            return common.emit(Result.completed(cmd, data=item), a)
        if a.cmd == "validate":
            report = external.validate_registry()
            if report["ok"]:
                return common.emit(Result.completed(cmd, data=report), a)
            res = Result.failed(cmd, data=report, error={"kind": "invalid_registration", "message": f"{len(report['issues'])} 个外部接入问题"})
            return common.emit(res, a)
        if a.cmd == "remove":
            removed, issues = external.remove_integration(a.id)
            if removed is None:
                return _report_issues(cmd, issues, kind=str((issues[0] if issues else {}).get("code") or "not_registered"), exit_code=2)
            return common.emit(Result.completed(cmd, data={"removed": removed, "count_removed": 1}), a)
        if a.cmd == "add":
            kind = a.kind
            rid = a.id
            source = {"origin": "external", "ref": a.source}
            for key, val in (("version", a.source_version), ("registry", a.registry), ("url", a.url)):
                if val:
                    source[key] = val
            if kind == "mcp":
                if a.path or a.command or a.cwd or a.env:
                    pass
                if a.path:
                    return _fail(cmd, "MCP 入口不接受 --path；请使用 --command-json/--command")
                if a.command_json and a.command:
                    return _fail(cmd, "--command-json 与 --command 不能同时使用")
                if a.command_json:
                    try:
                        command = json.loads(a.command_json)
                    except ValueError as e:
                        return _fail(cmd, f"--command-json 不是有效 JSON: {e}")
                else:
                    command = list(a.command or [])
                env = _parse_env(a.env)
                entry = {"transport": "stdio", "command": command}
                if a.cwd:
                    entry["cwd"] = a.cwd
                if env:
                    entry["env"] = env
            else:
                if a.command_json or a.command or a.cwd or a.env:
                    return _fail(cmd, "Skill 入口不接受 --command/--cwd/--env；仅登记 --path")
                if not a.path:
                    return _fail(cmd, "Skill 入口必须提供 --path")
                entry = {"path": str(Path(a.path).expanduser().resolve())}
            record = {"id": rid, "name": a.name or rid, "description": a.description or "",
                      "kind": kind, "source": source, "entry": entry}
            saved, issues = external.add_integration(record, force=bool(a.force))
            if saved is None:
                kind_err = str((issues[0] if issues else {}).get("code") or "invalid_registration") if issues else "invalid_registration"
                code = 4 if kind_err == "already_registered" else 2
                return _report_issues(cmd, issues, kind=kind_err, exit_code=code)
            return common.emit(Result.completed(cmd, data={"registered": saved, "registration": external.REGISTRATION, "mode": external.MODE}), a)
        return _fail(cmd, f"未知 external 子命令: {a.cmd}")
    except ValueError as e:
        return _fail(cmd, str(e))
    except OSError as e:
        return _fail(cmd, f"外部接入注册表写入/读取失败: {e}", kind="io_error", exit_code=5)
