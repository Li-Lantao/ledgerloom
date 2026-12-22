# -*- coding: utf-8 -*-
"""Minimal MCP stdio client runtime for LedgerLoom tool Extensions.

The tool Extension manifest is the static governance authority.  Runtime talks
standard MCP JSON-RPC over stdio: initialize -> initialized -> tools/call.
Each invocation starts one server process and always reaps it.  tools/list is
never used to populate catalog; no MCP annotations influence risk/resource.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_OUTPUT = 4 * 1024 * 1024


class MCPRuntimeError(RuntimeError):
    code = "mcp_runtime_error"


class MCPTimeoutError(MCPRuntimeError):
    code = "mcp_timeout"


class MCPOutputLimitError(MCPRuntimeError):
    code = "mcp_output_limit"


@dataclass
class MCPCallResult:
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    structured: dict[str, Any] = field(default_factory=dict)
    is_error: bool = False


class _Session:
    def __init__(self, rec, timeout: float | None = None, max_output: int | None = None, extra_env: dict[str, str] | None = None):
        self.rec = rec
        self.extra_env = dict(extra_env or {})
        self.ep = rec.mcp_entrypoint() if hasattr(rec, "mcp_entrypoint") else {}
        command = self.ep.get("command") if isinstance(self.ep, dict) else None
        if not isinstance(command, list) or not command or any(not isinstance(x, str) or not x for x in command):
            raise MCPRuntimeError(f"扩展 {rec.id} 缺少 MCP stdio command")
        self.command = command
        self.timeout = float(timeout if timeout is not None else self.ep.get("timeout_seconds", DEFAULT_TIMEOUT))
        self.max_output = int(max_output if max_output is not None else self.ep.get("max_output_bytes", DEFAULT_MAX_OUTPUT))
        if self.timeout <= 0 or self.timeout > 3600:
            raise MCPRuntimeError("MCP timeout_seconds 必须在 (0,3600] 内")
        if self.max_output <= 0:
            raise MCPRuntimeError("MCP max_output_bytes 必须为正整数")
        self.deadline = 0.0
        self.proc: subprocess.Popen | None = None
        self._lines: queue.Queue = queue.Queue()
        self._stderr_file = None
        self._next_id = 0

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        # Core must be importable by Python-based server bridges; extension wheel
        # lives at extensions-site/<module>, so add its parent (src/ or site/).
        extra = [str(Path(__file__).resolve().parents[1]), str(self.rec.root.parent)]
        current = env.get("PYTHONPATH", "")
        parts = [p for p in extra if p]
        if current:
            parts.extend(current.split(os.pathsep))
        env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(p for p in parts if p))
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
        env.update(self.extra_env)
        return env

    def __enter__(self):
        self._stderr_file = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        kwargs = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True
        try:
            self.proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr_file,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=self._env(), **kwargs,
            )
        except OSError as e:
            self._stderr_file.close()
            self._stderr_file = None
            raise MCPRuntimeError(f"无法启动 MCP server {self.command[0]}: {e}") from e
        threading.Thread(target=self._reader, daemon=True).start()
        self.deadline = time.monotonic() + self.timeout
        try:
            init = self._request("initialize", {
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "ledgerloom_runtime", "version": "1.0"},
            })
            if not isinstance(init, dict) or not isinstance(init.get("protocolVersion"), str) or not init["protocolVersion"]:
                raise MCPRuntimeError("MCP initialize 响应缺少 protocolVersion")
            caps = init.get("capabilities")
            if not isinstance(caps, dict) or not isinstance(caps.get("tools"), dict):
                raise MCPRuntimeError("MCP server 未声明 tools 能力")
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _reader(self):
        assert self.proc is not None and self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self._lines.put(line)
        finally:
            # EOF sentinel so a crash/early exit fails immediately instead of waiting for timeout.
            self._lines.put("")

    def _send(self, msg: dict):
        assert self.proc is not None and self.proc.stdin is not None
        try:
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as e:
            raise MCPRuntimeError(f"MCP server 输入通道已关闭: {e}") from e

    def _stderr_text(self, limit: int = 8192) -> str:
        if self._stderr_file is None:
            return ""
        try:
            self._stderr_file.flush()
            self._stderr_file.seek(0)
            return self._stderr_file.read(limit)
        except Exception:  # noqa: BLE001
            return ""

    def _request(self, method: str, params: dict) -> Any:
        self._next_id += 1
        rid = self._next_id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            remain = self.deadline - time.monotonic()
            if remain <= 0:
                raise MCPTimeoutError(f"MCP {method} 超时（{self.timeout:g}s）")
            try:
                line = self._lines.get(timeout=remain)
            except queue.Empty:
                raise MCPTimeoutError(f"MCP {method} 超时（{self.timeout:g}s）") from None
            if line == "":
                detail = self._stderr_text().strip()
                raise MCPRuntimeError(f"MCP server 在 {method} 期间提前退出" + (f": {detail[:500]}" if detail else ""))
            if len(line.encode("utf-8")) > self.max_output:
                raise MCPOutputLimitError(f"MCP 响应超过 max_output_bytes={self.max_output}")
            try:
                msg = json.loads(line)
            except ValueError as e:
                raise MCPRuntimeError(f"MCP server 输出不是有效 JSON-RPC: {e}") from e
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                raise MCPRuntimeError("MCP server 输出缺少 jsonrpc=2.0")
            if msg.get("id") != rid:
                # Notifications (e.g. logging/progress) and unrelated IDs are ignored in v1.
                continue
            if "error" in msg:
                err = msg["error"]
                text = err.get("message") if isinstance(err, dict) else str(err)
                code = err.get("code") if isinstance(err, dict) else ""
                raise MCPRuntimeError(f"MCP {method} 错误 {code}: {text}")
            if "result" not in msg:
                raise MCPRuntimeError(f"MCP {method} 响应缺少 result")
            return msg["result"]

    def list_tools(self) -> list[dict]:
        result = self._request("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list):
            raise MCPRuntimeError("MCP tools/list 响应缺少 tools 数组")
        return [t for t in tools if isinstance(t, dict)]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> MCPCallResult:
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            raise MCPRuntimeError("MCP tools/call 返回不是对象")
        structured = result.get("structuredContent")
        structured = structured if isinstance(structured, dict) else {}
        content = result.get("content") or []
        texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        text = "\n".join(t for t in texts if isinstance(t, str))
        stdout = str(structured.get("stdout", "")) if structured else text
        stderr = str(structured.get("stderr", "")) if structured else ""
        if len(stdout.encode("utf-8")) + len(stderr.encode("utf-8")) > self.max_output:
            raise MCPOutputLimitError(f"MCP 工具输出超过 max_output_bytes={self.max_output}")
        is_error = bool(result.get("isError", False))
        rc = structured.get("exit_code", structured.get("exitCode")) if structured else None
        if is_error:
            rc = rc if isinstance(rc, int) and rc != 0 else 1
        rc = rc if isinstance(rc, int) else 0
        return MCPCallResult(exit_code=rc, stdout=stdout, stderr=stderr, structured=structured, is_error=is_error)

    def close(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                try:
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGTERM)
                    else:
                        proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    try:
                        if os.name == "posix":
                            os.killpg(proc.pid, signal.SIGKILL)
                        else:
                            proc.kill()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        proc.wait(timeout=1.0)
                    except Exception:  # noqa: BLE001
                        pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:  # noqa: BLE001
                pass
        if self._stderr_file is not None:
            try:
                self._stderr_file.close()
            except Exception:  # noqa: BLE001
                pass
            self._stderr_file = None


def call_tool(rec, mcp_tool: str, arguments: dict[str, Any], *, timeout: float | None = None,
              max_output: int | None = None, extra_env: dict[str, str] | None = None) -> MCPCallResult:
    """Invoke one explicitly declared MCP tool in a fresh server process."""
    if not isinstance(arguments, dict):
        raise MCPRuntimeError("MCP tools/call arguments 必须是 JSON object")
    if not isinstance(mcp_tool, str) or not mcp_tool:
        raise MCPRuntimeError("MCP tool 名缺失")
    with _Session(rec, timeout=timeout, max_output=max_output, extra_env=extra_env) as session:
        return session.call_tool(mcp_tool, arguments)


class CLIArgumentError(ValueError):
    """Invalid CLI invocation for a declared MCP tool."""


def _coerce_cli_value(name: str, prop: dict, raw: str):
    typ = prop.get("type")
    if typ == "integer":
        try:
            return int(raw)
        except ValueError:
            raise CLIArgumentError(f"--{name.replace('_', '-')} 需要 integer，收到 {raw!r}") from None
    if typ == "number":
        try:
            return float(raw)
        except ValueError:
            raise CLIArgumentError(f"--{name.replace('_', '-')} 需要 number，收到 {raw!r}") from None
    if typ == "boolean":
        low = raw.lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
        raise CLIArgumentError(f"--{name.replace('_', '-')} 需要 boolean，收到 {raw!r}")
    return raw


def cli_to_arguments(tokens: list[str], schema: dict) -> dict[str, Any]:
    """Convert --flag value CLI tokens to JSON object using the target tool's MCP inputSchema."""
    props = schema.get("properties") if isinstance(schema, dict) else {}
    if not isinstance(props, dict):
        props = {}
    if len(tokens) == 1 and tokens[0].startswith("--args-json="):
        tokens = ["--args-json", tokens[0].split("=", 1)[1]]
    if len(tokens) == 2 and tokens[0] == "--args-json":
        try:
            val = json.loads(tokens[1])
        except ValueError as e:
            raise CLIArgumentError(f"--args-json 不是有效 JSON: {e}") from e
        if not isinstance(val, dict):
            raise CLIArgumentError("--args-json 必须是 JSON object")
        return val
    out: dict[str, Any] = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tok.startswith("--") or tok == "--":
            raise CLIArgumentError(f"工具参数必须使用 --flag value 或 --args-json: {tok!r}")
        if "=" in tok:
            flag, raw = tok[2:].split("=", 1)
            inline = True
        else:
            flag, raw, inline = tok[2:], None, False
        key = flag.replace("-", "_")
        if key not in props:
            raise CLIArgumentError(f"未知工具参数 --{flag}（--args-json 可传复杂值）")
        prop = props[key] if isinstance(props[key], dict) else {}
        typ = prop.get("type")
        if typ == "boolean":
            if inline:
                out[key] = _coerce_cli_value(key, prop, raw or "")
            elif i + 1 < len(tokens) and tokens[i + 1].lower() in ("true", "false", "1", "0"):
                out[key] = _coerce_cli_value(key, prop, tokens[i + 1]); i += 1
            else:
                out[key] = True
            i += 1
            continue
        # Array flags may repeat --flag; accumulate values.
        if typ == "array":
            arr = out.setdefault(key, [])
            if inline:
                arr.append(_coerce_cli_value(key, {"type": "string"}, raw or ""))
                i += 1
                continue
            i += 1
            if i >= len(tokens) or tokens[i].startswith("--"):
                raise CLIArgumentError(f"--{flag} 缺少值")
            while i < len(tokens) and not tokens[i].startswith("--"):
                arr.append(_coerce_cli_value(key, {"type": "string"}, tokens[i])); i += 1
            continue
        if inline:
            value = raw or ""
            i += 1
        else:
            if i + 1 >= len(tokens) or tokens[i + 1].startswith("--"):
                raise CLIArgumentError(f"--{flag} 缺少值")
            value = tokens[i + 1]; i += 2
        out[key] = _coerce_cli_value(key, prop, value)
    return out


def call_from_cli(rec, mcp_tool: str, tokens: list[str], *, timeout: float | None = None,
                  max_output: int | None = None) -> MCPCallResult:
    """Resolve target tool schema at invocation time (never catalog), parse CLI flags and call it."""
    with _Session(rec, timeout=timeout, max_output=max_output) as session:
        if len(tokens) == 2 and tokens[0] == "--args-json" or (len(tokens) == 1 and tokens[0].startswith("--args-json=")):
            arguments = cli_to_arguments(tokens, {})
        else:
            tools = session.list_tools()
            match = next((t for t in tools if t.get("name") == mcp_tool), None)
            if match is None:
                raise MCPRuntimeError(f"MCP server 未提供清单映射的 tool {mcp_tool!r}")
            schema = match.get("inputSchema") if isinstance(match.get("inputSchema"), dict) else {}
            arguments = cli_to_arguments(tokens, schema)
        return session.call_tool(mcp_tool, arguments)
