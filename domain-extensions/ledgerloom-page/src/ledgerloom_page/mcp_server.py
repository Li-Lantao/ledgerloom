# -*- coding: utf-8 -*-
"""规范 MCP stdio Server for ledgerloom-page. Reuses the existing page implementation in-process."""
from __future__ import annotations
import contextlib, io, json, os, sys
from pathlib import Path
MANIFEST=json.loads((Path(__file__).parent/'extension.json').read_text(encoding='utf-8'))
TOOLS={c['mcp_tool']:c for f in MANIFEST['families'].values() for c in f['commands']}
def _argv(tool,args):
 c=TOOLS[tool]; sub=c['name'].split('.',1)[1]; out=['page',sub]; props=c['input_schema']['properties']
 for k,v in args.items():
  if k not in props: raise ValueError(f'unknown argument: {k}')
  typ=props[k].get('type'); flag='--'+k.replace('_','-')
  if typ=='boolean':
   if v: out.append(flag)
  elif typ=='array':
   for x in (v or []): out += [flag,json.dumps(x,ensure_ascii=False) if isinstance(x,(dict,list)) else str(x)]
  elif v is not None: out += [flag,str(v)]
 return out
def _call(tool,args):
 from cli import page as cli_page
 import ledgerloom_runtime
 argv=_argv(tool,args); ns=ledgerloom_runtime.build_parser().parse_args(argv); sub=ns.cmd
 buf=io.StringIO()
 try:
  with contextlib.redirect_stdout(buf): rc=cli_page.run(ns) or 0
 except Exception as e: return True,{'content':[{'type':'text','text':str(e)}],'isError':True}
 raw=buf.getvalue().strip()
 try: parsed=json.loads(raw) if raw else None
 except ValueError: parsed=None
 if parsed is None: return True,{'content':[{'type':'text','text':raw[:2000]}],'isError':True}
 failed=rc!=0 or parsed.get('ok') is False
 # 失败时保留完整信封（含 error），避免 data 非空时丢失错误
 payload=parsed if failed else (parsed.get('data') if parsed.get('data') is not None else parsed)
 return failed,{'content':[{'type':'text','text':json.dumps(payload,ensure_ascii=False)}],'structuredContent':{'exit_code':rc,'result':payload},'isError':failed}
def _send(obj): sys.stdout.write(json.dumps(obj,ensure_ascii=False)+'\n'); sys.stdout.flush()
def main():
 for line in sys.stdin:
  try: req=json.loads(line)
  except ValueError: continue
  method=req.get('method'); rid=req.get('id')
  if method=='initialize': _send({'jsonrpc':'2.0','id':rid,'result':{'protocolVersion':'2025-06-18','capabilities':{'tools':{}},'serverInfo':{'name':'ledgerloom-page','version':'0.1.1'}}})
  elif method=='notifications/initialized': continue
  elif method=='tools/call':
   params=req.get('params') or {}; tool=params.get('name','')
   try:
    if tool not in TOOLS: raise ValueError(f'unknown tool: {tool}')
    failed,result=_call(tool,params.get('arguments') or {}); _send({'jsonrpc':'2.0','id':rid,'result':result})
   except Exception as e: _send({'jsonrpc':'2.0','id':rid,'result':{'content':[{'type':'text','text':str(e)}],'isError':True}})
  elif method=='tools/list': _send({'jsonrpc':'2.0','id':rid,'result':{'tools':[{'name':c['mcp_tool'],'description':c['summary'],'inputSchema':c['input_schema']} for c in TOOLS.values()]}})
  elif rid is not None: _send({'jsonrpc':'2.0','id':rid,'error':{'code':-32601,'message':'method not found'}})
if __name__=='__main__': main()
