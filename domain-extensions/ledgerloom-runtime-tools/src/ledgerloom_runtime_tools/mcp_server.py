# -*- coding: utf-8 -*-
"""规范 MCP stdio Server for runtime/governance domain tools (endpoint/fn/lint/pool/calls/resources)."""
from __future__ import annotations
import contextlib, io, json, sys
from pathlib import Path
MANIFEST=json.loads((Path(__file__).parent/'extension.json').read_text(encoding='utf-8'))
TOOLS={c['mcp_tool']:c for f in MANIFEST['families'].values() for c in f['commands']}
def _argv(tool,args):
 c=TOOLS[tool]; props=c['input_schema']['properties']; parts=c['name'].split('.',1); dom=parts[0]; out=[dom]+([parts[1]] if len(parts)>1 else [])
 for k,spec in props.items():
  if k not in args: continue
  v=args[k]; typ=spec.get('type')
  if spec.get('x-positional'):
   if isinstance(v,list): out += [str(x) for x in v]
   elif v is not None: out.append(str(v))
   continue
  flag=spec.get('x-flag') or ('--'+k.replace('_','-'))
  if typ=='boolean':
   if v: out.append(flag)
  elif typ=='array':
   for x in (v or []): out += [flag,str(x)]
  elif spec.get('x-flag-value',True): out += [flag,str(v)]
  else: out.append(flag)
 return out
def _call(tool,args):
 import ledgerloom_runtime
 argv=_argv(tool,args); ns=ledgerloom_runtime.build_parser().parse_args(argv); dom=argv[0]; sub=getattr(ns,'cmd',None) or getattr(ns,'target',None)
 fn=ledgerloom_runtime.DISPATCH.get((dom,sub)); 
 if fn is None: return True,{'content':[{'type':'text','text':f'unsupported tool {tool}'}],'isError':True}
 buf=io.StringIO()
 try:
  with contextlib.redirect_stdout(buf): rc=fn(ns) or 0
 except Exception as e: return True,{'content':[{'type':'text','text':str(e)}],'isError':True}
 raw=buf.getvalue().strip()
 try: parsed=json.loads(raw) if raw else None
 except ValueError: parsed=None
 if parsed is None:
  if dom=='help' and rc==0:
   payload={'text':raw}; return False,{'content':[{'type':'text','text':raw[:2000]}],'structuredContent':{'exit_code':rc,'result':payload},'isError':False}
  return True,{'content':[{'type':'text','text':raw[:2000]}],'isError':True}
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
  if method=='initialize': _send({'jsonrpc':'2.0','id':rid,'result':{'protocolVersion':'2025-06-18','capabilities':{'tools':{}},'serverInfo':{'name':'ledgerloom-runtime-tools','version':'0.1.1'}}})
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
