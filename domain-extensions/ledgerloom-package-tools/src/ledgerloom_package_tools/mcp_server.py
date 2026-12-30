# -*- coding: utf-8 -*-
from __future__ import annotations
import json, sys
from pathlib import Path
from .package_tools import run
M=json.loads((Path(__file__).parent/'extension.json').read_text(encoding='utf-8'))
TOOLS={c['mcp_tool']:c for f in M['families'].values() for c in f['commands']}
def send(o): sys.stdout.write(json.dumps(o,ensure_ascii=False)+'\n'); sys.stdout.flush()
def main():
 for line in sys.stdin:
  try: req=json.loads(line)
  except ValueError: continue
  m=req.get('method'); rid=req.get('id')
  if m=='initialize': send({'jsonrpc':'2.0','id':rid,'result':{'protocolVersion':'2025-06-18','capabilities':{'tools':{}},'serverInfo':{'name':'ledgerloom-package-tools','version':'0.1.1'}}})
  elif m=='notifications/initialized': continue
  elif m=='tools/list': send({'jsonrpc':'2.0','id':rid,'result':{'tools':[{'name':c['mcp_tool'],'description':c['summary'],'inputSchema':c['input_schema']} for c in TOOLS.values()]}})
  elif m=='tools/call':
   import contextlib,io
   p=req.get('params') or {}; tool=p.get('name',''); args=p.get('arguments') or {}
   if tool not in TOOLS: send({'jsonrpc':'2.0','id':rid,'result':{'content':[{'type':'text','text':'unknown tool: '+tool}],'isError':True}}); continue
   argv=[a for a in args.get('argv',[]) if isinstance(a,str)]; sub=TOOLS[tool]['name'].split('.',1)[1]
   out=io.StringIO()
   with contextlib.redirect_stdout(out): rc=run([sub,*argv])
   try: env=json.loads(out.getvalue().strip())
   except Exception: env={'ok':False,'error':{'kind':'package_error','message':out.getvalue().strip() or 'package command produced no JSON output'}}
   failed=not env.get('ok',False)
   # 失败时 content 保留完整信封供 Executor 提取 error.*；成功时 result 直接给 data，避免 data.data 双嵌套
   payload=env if failed else env.get('data')
   send({'jsonrpc':'2.0','id':rid,'result':{'content':[{'type':'text','text':json.dumps(env,ensure_ascii=False)}],'structuredContent':{'exit_code':rc,'result':payload},'isError':failed}})
  elif rid is not None: send({'jsonrpc':'2.0','id':rid,'error':{'code':-32601,'message':'method not found'}})
if __name__=='__main__': main()
