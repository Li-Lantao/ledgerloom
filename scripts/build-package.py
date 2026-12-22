#!/usr/bin/env python3
"""Build a standard LedgerLoom Package zip directly from a workflow pack or extension project."""
from __future__ import annotations
import argparse, glob, json, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'domain-extensions/ledgerloom-package-tools/src'))
from ledgerloom_package_tools.package_tools import run
def main():
 ap=argparse.ArgumentParser(); ap.add_argument('--workflow',action='append',default=[]); ap.add_argument('--extension',action='append',default=[]); ap.add_argument('--out',default='dist'); a=ap.parse_args()
 ids=[]; vers=[]
 for w in a.workflow:
  m=json.loads((Path(w)/'workflow-pack.json').read_text(encoding='utf-8')); ids.append(m['id']); vers.append(m['version'])
 for e in a.extension:
  man=glob.glob(str(Path(e)/'**/extension.json'),recursive=True)[0]; m=json.loads(Path(man).read_text(encoding='utf-8')); ids.append(m['id']); vers.append(m['version'])
 if len(set(vers))!=1: raise SystemExit('combined package sources must have matching versions: '+str(vers))
 pid='.'.join(ids) if len(ids)>1 else ids[0]
 argv=['pack','--id',pid,'--version',vers[0],'--name',pid,'--description','LedgerLoom Package '+pid,'--out',str(Path(a.out)/(pid+'-'+vers[0]+'.zip'))]
 for w in a.workflow: argv+=['--workflow',w]
 for e in a.extension: argv+=['--extension',e]
 return run(argv)
if __name__=='__main__': raise SystemExit(main())
