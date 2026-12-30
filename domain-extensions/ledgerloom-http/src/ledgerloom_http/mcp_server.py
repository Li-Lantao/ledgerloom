# -*- coding: utf-8 -*-
"""规范 MCP stdio Server for ledgerloom-http domain extension.
Maps MCP tool arguments to public CLI flags and delegates execution to the
existing HTTP implementation until it is rewritten as a native provider.
"""
from __future__ import annotations
import json, os, subprocess, sys
from pathlib import Path
MANIFEST = json.loads((Path(__file__).parent / "extension.json").read_text(encoding="utf-8"))
TOOLS = {c["mcp_tool"]: c for f in MANIFEST["families"].values() for c in f["commands"]}

def _call(tool, args):
    """Invoke the HTTP implementation in-process and convert to MCP structuredContent."""
    from argparse import Namespace
    import contextlib, io
    from cli import http as cli_http
    cmd = TOOLS[tool]["name"].split(".", 1)[1]
    ns = Namespace(cmd=cmd, url=args.get("url", ""), header=args.get("header", []), timeout=float(args.get("timeout", 30.0)),
                   site=args.get("site", ""), no_auth=bool(args.get("no_auth", False)), save=args.get("save", ""),
                   session=args.get("session", ""), out=args.get("out", ""), evidence_dir=args.get("evidence_dir", ""),
                   allow_partial=bool(args.get("allow_partial", False)), data=args.get("data", ""), json_body=args.get("json_body", ""),
                   json_file=args.get("json_file", ""), yes=bool(args.get("yes", False)), out_path=args.get("out_path", ""))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli_http.run(ns)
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
            _send({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{}},"serverInfo":{"name":"ledgerloom-http","version":"0.1.1"}}})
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
