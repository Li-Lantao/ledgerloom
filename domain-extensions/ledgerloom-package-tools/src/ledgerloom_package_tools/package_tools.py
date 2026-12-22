# -*- coding: utf-8 -*-
"""LedgerLoom Package: standard zip + SKILL.md + package.json + checksums. Deterministic pack/install; no hooks."""
from __future__ import annotations
import argparse, hashlib, json, os, re, shutil, tempfile, uuid, zipfile
from pathlib import Path
ID_RE=re.compile(r'^[a-z0-9][a-z0-9._-]{1,100}$'); VER_RE=re.compile(r'^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$')
def sha(p:Path)->str: return hashlib.sha256(p.read_bytes()).hexdigest()
def root_dir()->Path:
 r=os.environ.get('LEDGERLOOM_VERSION_ROOT','').strip()
 if r: return Path(r)
 return Path.home()/'.local/share/ledgerloom/current'
def emit(ok,data=None,error=None): print(json.dumps({'ok':ok,'state':'completed' if ok else 'failed','data':data,'error':error},ensure_ascii=False)); return 0 if ok else 2
def valid_rel(name:str)->bool:
 p=Path(name); return not p.is_absolute() and '..' not in p.parts and '\\' not in name
def write_checksums(base:Path):
 files={p.relative_to(base).as_posix():sha(p) for p in sorted(base.rglob('*')) if p.is_file() and p.name!='checksums.json'}
 (base/'checksums.json').write_text(json.dumps({'algorithm':'sha256','files':files},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def read_package(src:Path):
 if not src.is_file(): raise ValueError('package file not found: '+str(src))
 with zipfile.ZipFile(src) as z:
  names=z.namelist(); bad=[n for n in names if not valid_rel(n.rstrip('/'))]
  if bad: raise ValueError('unsafe archive paths: '+bad[:3])
  if len(names)!=len(set(names)): raise ValueError('duplicate archive entries')
  if 'package.json' not in names or 'SKILL.md' not in names or 'checksums.json' not in names: raise ValueError('package requires SKILL.md, package.json, checksums.json')
  meta=json.loads(z.read('package.json')); sums=json.loads(z.read('checksums.json'))
  if sums.get('algorithm')!='sha256': raise ValueError('checksums algorithm must be sha256')
  listed=set(sums.get('files',{})); actual={n for n in names if n!='checksums.json' and not n.endswith('/')}
  if listed!=actual: raise ValueError('checksums file list mismatch')
  for n,d in sums['files'].items():
   if hashlib.sha256(z.read(n)).hexdigest()!=d: raise ValueError('checksum mismatch: '+n)
 return meta

def validate_meta(meta,entries:set[str]):
 for k in ('schemaVersion','id','name','version','kind'):
  if k not in meta: raise ValueError('package.json missing '+k)
 if meta['schemaVersion']!=1: raise ValueError('unsupported schemaVersion')
 if not ID_RE.match(meta['id']) or not VER_RE.match(meta['version']): raise ValueError('invalid id/version')
 wf=sorted({n.split('/')[1] for n in entries if n.startswith('workflows/') and len(n.split('/'))>2}); ex=sorted({n.split('/')[1] for n in entries if n.startswith('extensions/') and len(n.split('/'))>2})
 if not wf and not ex: raise ValueError('empty package: requires workflows/ or extensions/')
 if not any(n.startswith('workflows/') and n.endswith('/workflow-pack.json') for n in entries) and wf: raise ValueError('workflow source missing workflow-pack.json')
 for e in ex:
  if f'extensions/{e}/extension.json' not in entries and not any(n.endswith('/extension.json') and n.startswith(f'extensions/{e}/') for n in entries): raise ValueError('extension missing extension.json: '+e)
 expected='bundle' if wf and ex else ('workflow' if wf else 'tool')
 if meta['kind']!=expected: raise ValueError(f"kind={meta['kind']} expected {expected}")
 prov=meta.get('provides',{}); 
 if sorted(prov.get('workflows',[]))!=wf or sorted(prov.get('extensions',[]))!=ex: raise ValueError('provides mismatch with payload')
 return wf,ex

def cmd_pack(a):
 srcs_w=[]; srcs_e=[]
 for w in a.workflow or []:
  p=Path(w).resolve();
  if not (p/'workflow-pack.json').is_file(): raise ValueError('not a workflow pack: '+str(p))
  srcs_w.append(p)
 for e in a.extension or []:
  p=Path(e).resolve();
  if not any(p.glob('**/extension.json')): raise ValueError('extension dir missing extension.json: '+str(p))
  srcs_e.append(p)
 if not srcs_w and not srcs_e: raise ValueError('must provide --workflow and/or --extension')
 if not a.id or not a.version or not a.out: raise ValueError('--id --version --out are required when packing sources')
 with tempfile.TemporaryDirectory() as td:
  st=Path(td); (st/'workflows').mkdir(); (st/'extensions').mkdir()
  wids=[]; eids=[]
  for p in srcs_w:
   wf=json.loads((p/'workflow-pack.json').read_text(encoding='utf-8')); wid=wf.get('id') or ('workflow-'+p.name); wid=wid.split('.')[-1]
   dest=st/'workflows'/wid; shutil.copytree(p,dest,ignore=shutil.ignore_patterns('__pycache__','*.pyc','.git'))
   # normalize outer pack file to workflow-pack.json if source generator uses different nested layout
   if not (dest/'workflow-pack.json').exists():
    cand=list(dest.rglob('workflow-pack.json')); 
    if not cand: raise ValueError('workflow-pack.json missing in '+str(p))
   wids.append(wid)
  for p in srcs_e:
   man=next(p.glob('**/extension.json')); em=json.loads(man.read_text(encoding='utf-8')); eid=em['id']; dest=st/'extensions'/eid; dest.mkdir(parents=True)
   inner=man.parent
   # normalized installed layout: extension.json + importable Python package directory (or manifest-only Go binary).
   for child in list(inner.iterdir()):
    if child.is_file(): shutil.copy2(child,dest/child.name)
    elif child.is_dir(): shutil.copytree(child,dest/child.name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
   eids.append(eid)
  kind='bundle' if wids and eids else ('workflow' if wids else 'tool')
  meta={'schemaVersion':1,'id':a.id,'name':a.name or a.id,'version':a.version,'kind':kind,'description':a.description or '', 'publisher':a.publisher or 'official','license':'LicenseRef-MITNC-1.0','compatibility':{'ledgerloom':a.compat},'requires':{},'provides':{'workflows':sorted(wids),'extensions':sorted(eids)},'permissions':{},'migrations':{'from':[]}}
  if a.manifest:
   supplied=json.loads(Path(a.manifest).read_text(encoding='utf-8')); meta={**meta,**supplied}; meta['kind']=kind; meta['provides']={'workflows':sorted(wids),'extensions':sorted(eids)}
  (st/'package.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
  skill='---\nname: '+a.id+'\ndescription: "'+(a.description or meta['name']).replace('"','\\"')+'"\n---\n\n# '+meta['name']+'\n\nLedgerLoom Package（'+kind+'），版本 '+a.version+'。\n\n- Workflows: '+', '.join(wids or ['none'])+'\n- Extensions: '+', '.join(eids or ['none'])+'\n\n本包由 LedgerLoom package.install 机械登记；载荷为规范 Workflow Packs 和/或 MCP 工具扩展。默认不自动接入 Agent Skill 体系；可选由用户明确要求登记到 Agent Skill 索引。\n'
  skill=skill.replace('name: '+a.id+'\n','name: '+a.id+'\nlicense: LicenseRef-MITNC-1.0\n',1)
  root=Path(__file__).resolve().parents[4]
  for legal in ('LICENSE','NOTICE'):
   if (root/legal).is_file(): shutil.copy2(root/legal,st/legal)
  (st/'SKILL.md').write_text(skill,encoding='utf-8'); write_checksums(st)
  validate_meta(meta,{p.relative_to(st).as_posix() for p in st.rglob('*') if p.is_file()})
  out=Path(a.out); out.parent.mkdir(parents=True,exist_ok=True)
  with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
   for p in sorted(st.rglob('*')):
    if p.is_file(): z.write(p,p.relative_to(st).as_posix())
  return emit(True,{'path':str(out),'id':meta['id'],'version':meta['version'],'kind':kind,'sha256':sha(out),'workflows':sorted(wids),'extensions':sorted(eids)})

def cmd_verify(a): meta=read_package(Path(a.file)); validate_meta(meta,zipfile.ZipFile(a.file).namelist()); return emit(True,{'valid':True,'package':meta,'sha256':sha(Path(a.file))})
def cmd_inspect(a):
 meta=read_package(Path(a.file)); return emit(True,{'package':meta,'sha256':sha(Path(a.file)),'size':Path(a.file).stat().st_size})

def registry_path(root:Path): return root/'packages'/'registry.json'
def load_reg(root:Path):
 p=registry_path(root)
 return json.loads(p.read_text(encoding='utf-8')) if p.exists() else {'schemaVersion':1,'packages':{}}
def save_reg(root:Path,reg):
 p=registry_path(root); p.parent.mkdir(parents=True,exist_ok=True); p.write_text(json.dumps(reg,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def trust_file(root:Path): return root/'config'/'trusted-extensions.json'
def set_trusted(root:Path,eid:str,add:bool):
 p=trust_file(root); cfg={'extensions':[]}
 if p.exists(): cfg=json.loads(p.read_text(encoding='utf-8'))
 ids=[x for x in cfg.get('extensions',[]) if x!=eid]
 if add: ids.append(eid)
 cfg['extensions']=sorted(set(ids)); p.parent.mkdir(parents=True,exist_ok=True); p.write_text(json.dumps(cfg,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def cmd_install(a):
 src=Path(a.file); meta=read_package(src); validate_meta(meta,zipfile.ZipFile(src).namelist()); root=Path(a.root).resolve() if a.root else root_dir().resolve(); reg=load_reg(root); prior=reg['packages'].get(meta['id'])
 if prior and not a.upgrade and prior['version']!=meta['version']: raise ValueError('already installed different version; use package.upgrade')
 if prior and prior['version']==meta['version']: raise ValueError('same id/version already installed')
 # fail closed dependency checks declared package requires
 for dep in meta.get('requires',{}).get('packages',[]):
  if dep.get('id') not in reg['packages']: raise ValueError('missing required package: '+str(dep.get('id')))
 if a.dry_run: return emit(True,{'dryRun':True,'action':'upgrade' if prior else 'install','package':meta})
 backup=[]
 ext_root=root/'extensions-site'; wf_root=root/'workflow-packs'
 try:
  for eid in meta['provides']['extensions']:
   dest=ext_root/eid.replace('-','_'); tmp=root/'packages'/'.staging'/uuid.uuid4().hex
   tmp.mkdir(parents=True); 
   with zipfile.ZipFile(src) as z:
    for n in z.namelist():
     if n.startswith(f'extensions/{eid}/') and not n.endswith('/'):
      rel=Path(n).relative_to(f'extensions/{eid}'); t=tmp/rel; t.parent.mkdir(parents=True,exist_ok=True); t.write_bytes(z.read(n))
   if dest.exists(): shutil.copytree(dest,root/'packages'/'.backup'/uuid.uuid4().hex); backup.append(dest); shutil.rmtree(dest)
   dest.parent.mkdir(parents=True,exist_ok=True); shutil.move(str(tmp),str(dest)); set_trusted(root,eid,True)
  for wid in meta['provides']['workflows']:
   dest=wf_root/meta['id']/meta['version']
   if dest.exists(): shutil.move(str(dest),str(root/'packages'/'.backup'/uuid.uuid4().hex))
   dest.mkdir(parents=True,exist_ok=True)
   with zipfile.ZipFile(src) as z:
    for n in z.namelist():
     if n.startswith(f'workflows/{wid}/') and not n.endswith('/'):
      rel=Path(n).relative_to(f'workflows/{wid}'); t=dest/rel; t.parent.mkdir(parents=True,exist_ok=True); t.write_bytes(z.read(n))
  reg['packages'][meta['id']]={'id':meta['id'],'version':meta['version'],'kind':meta['kind'],'sha256':sha(src),'workflows':meta['provides']['workflows'],'extensions':meta['provides']['extensions']}; save_reg(root,reg)
  return emit(True,{'installed':meta['id'],'version':meta['version'],'root':str(root),'workflows':meta['provides']['workflows'],'extensions':meta['provides']['extensions']})
 except Exception as e:
  for b in backup:
   if b.exists(): shutil.rmtree(b)
  raise
def cmd_remove(a):
 root=Path(a.root).resolve() if a.root else root_dir().resolve(); reg=load_reg(root); pkg=reg['packages'].get(a.id)
 if not pkg: raise ValueError('package not installed: '+a.id)
 deps=[p['id'] for p in reg['packages'].values() if p['id']!=a.id]
 if a.dry_run: return emit(True,{'dryRun':True,'remove':pkg,'untracked_dependencies':deps})
 for eid in pkg['extensions']:
  d=root/'extensions-site'/eid.replace('-','_'); shutil.rmtree(d,ignore_errors=True); set_trusted(root,eid,False)
 for wid in pkg['workflows']:
  d=root/'workflow-packs'/a.id/pkg['version']; shutil.rmtree(d,ignore_errors=True)
 reg['packages'].pop(a.id); save_reg(root,reg); return emit(True,{'removed':a.id,'version':pkg['version']})
def cmd_list(a):
 root=Path(a.root).resolve() if a.root else root_dir().resolve(); return emit(True,{'root':str(root),'packages':list(load_reg(root)['packages'].values())})
def cmd_show(a):
 root=Path(a.root).resolve() if a.root else root_dir().resolve(); reg=load_reg(root); p=reg['packages'].get(a.id)
 if not p: raise ValueError('package not installed: '+a.id)
 return emit(True,{'package':p})

def cmd_migrate(a):
 root=Path(a.root).resolve() if a.root else root_dir().resolve(); reg=load_reg(root); found={}
 # Legacy installed MCP extensions -> registry package entries.
 ext_root=root/'extensions-site'
 if ext_root.is_dir():
  for man in sorted(ext_root.glob('*/extension.json')):
   try: m=json.loads(man.read_text(encoding='utf-8'))
   except Exception: continue
   if not m.get('id'): continue
   found[m['id']]={'id':m['id'],'version':str(m.get('version') or '0.0.0'),'kind':'tool','source':'migrated','workflows':[],'extensions':[m['id']]}
 # Legacy installed static Workflow Packs -> registry package entries.
 wf_root=root/'workflow-packs'
 if wf_root.is_dir():
  for manifest in sorted(wf_root.rglob('workflow-pack.json')):
   try: m=json.loads(manifest.read_text(encoding='utf-8'))
   except Exception: continue
   pid=str(m.get('id') or manifest.parent.name); ver=str(m.get('version') or manifest.parents[1].name if len(manifest.parents)>1 else '0.0.0')
   item=found.setdefault(pid,{'id':pid,'version':ver,'kind':'workflow','source':'migrated','workflows':[],'extensions':[]})
   base=manifest.parent/str(m.get('workflows') or 'assets/workflows')
   wfids=sorted(x.parent.name for x in base.glob('*/workflow.json')) if base.is_dir() else []
   if isinstance(m.get('workflows'),list): wfids=[str(x) for x in m['workflows']]
   if not wfids: wfids=[manifest.parent.name]
   for wfid in wfids:
    if wfid not in item['workflows']: item['workflows'].append(wfid)
 added=[]; skipped=[]
 changed=False
 for pid,item in found.items():
  item['kind']='bundle' if item['workflows'] and item['extensions'] else ('tool' if item['extensions'] else 'workflow')
  item['workflows']=sorted(item['workflows']); item['extensions']=sorted(item['extensions']); item['sha256']=''
  if pid in reg['packages']:
   oldp=reg['packages'][pid]
   if oldp.get('source')=='migrated' and (oldp.get('workflows')!=item['workflows'] or oldp.get('extensions')!=item['extensions'] or oldp.get('version')!=item['version']):
    oldp['workflows']=item['workflows']; oldp['extensions']=item['extensions']; oldp['version']=item['version']; oldp['kind']=item['kind']; changed=True
   else: skipped.append(pid)
   continue
  added.append(item)
 if not a.dry_run and (added or changed):
  for item in added: reg['packages'][item['id']]=item
  save_reg(root,reg)
 return emit(True,{'root':str(root),'dryRun':bool(a.dry_run),'migrated':added,'alreadyRegistered':skipped})

def run(argv):
 ap=argparse.ArgumentParser(prog='package'); sub=ap.add_subparsers(dest='cmd',required=True)
 p=sub.add_parser('pack'); p.add_argument('--workflow',action='append'); p.add_argument('--extension',action='append'); p.add_argument('--manifest'); p.add_argument('--id'); p.add_argument('--version'); p.add_argument('--name'); p.add_argument('--description'); p.add_argument('--publisher'); p.add_argument('--compat',default='>=1.0.0'); p.add_argument('--out'); p.set_defaults(fn=cmd_pack)
 for n in ('verify','inspect'): p=sub.add_parser(n); p.add_argument('file'); p.set_defaults(fn=cmd_verify if n=='verify' else cmd_inspect)
 for n in ('install','upgrade'): p=sub.add_parser(n); p.add_argument('file'); p.add_argument('--root'); p.add_argument('--dry-run',action='store_true'); p.add_argument('--upgrade',action='store_true',default=n=='upgrade'); p.add_argument('--allow-migrations',action='store_true'); p.set_defaults(fn=cmd_install)
 p=sub.add_parser('remove'); p.add_argument('id'); p.add_argument('--root'); p.add_argument('--dry-run',action='store_true'); p.set_defaults(fn=cmd_remove)
 p=sub.add_parser('list'); p.add_argument('--root'); p.set_defaults(fn=cmd_list)
 p=sub.add_parser('migrate'); p.add_argument('--root'); p.add_argument('--dry-run',action='store_true'); p.set_defaults(fn=cmd_migrate)
 p=sub.add_parser('show'); p.add_argument('id'); p.add_argument('--root'); p.set_defaults(fn=cmd_show)
 try:
  a=ap.parse_args(argv); return a.fn(a)
 except Exception as e: return emit(False,error={'kind':'package_error','message':str(e)})
if __name__=='__main__': raise SystemExit(run(__import__('sys').argv[1:]))
