# -*- coding: utf-8 -*-
"""规范 MCP stdio Server for ledgerloom-mysql-test domain extension.
Maps MCP tool arguments to public CLI flags and delegates execution to the
existing HTTP implementation until it is rewritten as a native provider.
"""
from __future__ import annotations
import json, os, subprocess, sys
from pathlib import Path
MANIFEST = json.loads((Path(__file__).parent / "extension.json").read_text(encoding="utf-8"))
TOOLS = {c["mcp_tool"]: c for f in MANIFEST["families"].values() for c in f["commands"]}

def _call(tool, args):
    from argparse import Namespace
    import contextlib, io
    from cli import mysql_test as cli_mysql
    ns = Namespace(host=args.get("host", ""), port=int(args.get("port", 3306)), user=args.get("user", ""), db=args.get("db", ""),
                   password_file=args.get("password_file", ""), sql=args.get("sql", ""), max_rows=int(args.get("max_rows", 1000)),
                   allow_partial=bool(args.get("allow_partial", False)))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf): rc = cli_mysql.run(ns)
    raw = buf.getvalue().strip()
    try: parsed = json.loads(raw) if raw else None
    except ValueError: parsed = None
    if parsed is None: return True, {"content":[{"type":"text","text":raw[:2000]}],"isError":True}
    failed = rc != 0 or parsed.get("ok") is False
    # 失败时必须保留完整信封（含 error）；成功时才取 data 作为结果
    payload = parsed if failed else (parsed.get("data") if parsed.get("data") is not None else parsed)
    return failed, {"content":[{"type":"text","text":json.dumps(payload, ensure_ascii=False)}], "structuredContent":{"exit_code":rc,"result":payload}, "isError":failed}

def _send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n"); sys.stdout.flush()
def main():
    for line in sys.stdin:
        try: req = json.loads(line)
        except ValueError: continue
        method = req.get("method"); rid = req.get("id")
        if method == "initialize":
            _send({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{}},"serverInfo":{"name":"ledgerloom-mysql-test","version":"0.1.1"}}})
        elif method == "notifications/initialized": continue
        elif method == "tools/call":
            params = req.get("params") or {}; tool = params.get("name",""); args = params.get("arguments") or {}
            try:
                if tool not in TOOLS: raise ValueError(f"unknown tool: {tool}")
                failed, result = _call(tool, args)
                _send({"jsonrpc":"2.0","id":rid,"result":result})
            except Exception as e:
                _send({"jsonrpc":"2.0","id":rid,"result":{"content":[{"type":"text","text":str(e)}],"isError":True}})
        elif method == "tools/list":
            _send({"jsonrpc":"2.0","id":rid,"result":{"tools":[{"name":c["mcp_tool"],"description":c["summary"],"inputSchema":c["input_schema"]} for c in TOOLS.values()]}})
        elif rid is not None:
            _send({"jsonrpc":"2.0","id":rid,"error":{"code":-32601,"message":"method not found"}})
if __name__ == "__main__": main()
