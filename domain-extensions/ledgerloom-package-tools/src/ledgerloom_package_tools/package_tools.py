# -*- coding: utf-8 -*-
"""LedgerLoom Package: standard directory layout + optional zip transport.

A canonical package is a directory tree with SKILL.md, package.json,
checksums.json and optional workflows/, extensions/ (plus optional agent-skill
resources such as references/ or scripts/). A deterministic zip of the same
tree is an optional single-file transport wrapper. verify/inspect/install/upgrade
accept both forms; content identity is independent of the container. No hooks
are executed on install.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
import zipfile
from pathlib import Path

ID_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{1,100}$')
VER_RE = re.compile(r'^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$')
REQUIRED_TOP = ('SKILL.md', 'package.json', 'checksums.json')
# Runtime by-products that may appear when a package directory is used directly
# as an agent skill; they are neither verified nor installed.
VOLATILE_DIRS = {'__pycache__'}
VOLATILE_NAMES = {'.DS_Store'}
VOLATILE_SUFFIXES = ('.pyc', '.pyo')


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def root_dir() -> Path:
    r = os.environ.get('LEDGERLOOM_VERSION_ROOT', '').strip()
    if r:
        return Path(r)
    return Path.home() / '.local/share/ledgerloom/current'


def emit(ok, data=None, error=None):
    print(json.dumps({'ok': ok, 'state': 'completed' if ok else 'failed', 'data': data, 'error': error}, ensure_ascii=False))
    return 0 if ok else 2


def valid_rel(name: str) -> bool:
    p = Path(name)
    return not p.is_absolute() and '..' not in p.parts and '\\' not in name


def is_volatile(rel_parts: tuple[str, ...]) -> bool:
    if any(part in VOLATILE_DIRS for part in rel_parts[:-1]):
        return True
    last = rel_parts[-1]
    return last in VOLATILE_NAMES or last.endswith(VOLATILE_SUFFIXES)


def write_checksums(base: Path):
    files = {}
    for p in sorted(base.rglob('*')):
        if not p.is_file() or p.name == 'checksums.json':
            continue
        rel = p.relative_to(base).as_posix()
        if is_volatile(tuple(rel.split('/'))):
            continue
        files[rel] = sha(p)
    (base / 'checksums.json').write_text(json.dumps({'algorithm': 'sha256', 'files': files}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def _load_entries(src: Path):
    """Read package files from a directory or a zip without extracting to disk."""
    if src.is_dir():
        files: dict[str, bytes] = {}
        for root, dirs, names in os.walk(src, followlinks=False):
            rootp = Path(root)
            for d in list(dirs):
                dp = rootp / d
                if dp.is_symlink():
                    raise ValueError('unsafe symlink in package directory: ' + dp.relative_to(src).as_posix())
                if d in VOLATILE_DIRS:
                    dirs.remove(d)
            dirs.sort()
            names.sort()
            for n in names:
                p = rootp / n
                rel = p.relative_to(src)
                if is_volatile(rel.parts):
                    continue
                if p.is_symlink():
                    raise ValueError('unsafe symlink in package directory: ' + rel.as_posix())
                if not stat.S_ISREG(p.stat().st_mode):
                    raise ValueError('non-regular file in package directory: ' + rel.as_posix())
                files[rel.as_posix()] = p.read_bytes()
        return files, 'dir', ''
    if not src.is_file():
        raise ValueError('package path not found: ' + str(src))
    with zipfile.ZipFile(src) as z:
        names = z.namelist()
        bad = [n for n in names if not valid_rel(n.rstrip('/'))]
        if bad:
            raise ValueError('unsafe archive paths: ' + str(bad[:3]))
        if len(names) != len(set(names)):
            raise ValueError('duplicate archive entries')
        files = {}
        for info in z.infolist():
            if info.is_dir():
                continue
            n = info.filename
            mode = (info.external_attr >> 16) & 0o170000
            if mode and not stat.S_ISREG(mode):
                raise ValueError('unsafe archive entry type: ' + n)
            files[n] = z.read(n)
    return files, 'zip', sha(src)


def _verify_loaded(files: dict[str, bytes]) -> tuple[dict, str]:
    missing = [n for n in REQUIRED_TOP if n not in files]
    if missing:
        raise ValueError('package requires SKILL.md, package.json, checksums.json')
    meta = json.loads(files['package.json'])
    sums = json.loads(files['checksums.json'])
    if sums.get('algorithm') != 'sha256':
        raise ValueError('checksums algorithm must be sha256')
    listed = set(sums.get('files', {}))
    actual = {n for n in files if n != 'checksums.json'}
    if listed != actual:
        raise ValueError('checksums file list mismatch')
    for n, d in sums['files'].items():
        if sha_bytes(files[n]) != d:
            raise ValueError('checksum mismatch: ' + n)
    canonical = ''.join(f"{sums['files'][n]}  {n}\n" for n in sorted(actual))
    content_sha256 = sha_bytes(canonical.encode('utf-8'))
    return meta, content_sha256


def validate_meta(meta, entries: set[str]):
    for k in ('schemaVersion', 'id', 'name', 'version', 'kind'):
        if k not in meta:
            raise ValueError('package.json missing ' + k)
    if meta['schemaVersion'] != 1:
        raise ValueError('unsupported schemaVersion')
    if not ID_RE.match(meta['id']) or not VER_RE.match(meta['version']):
        raise ValueError('invalid id/version')
    # A package is one Agent Skill directory: require a minimal frontmatter.
    if not entries or not any(n == 'SKILL.md' for n in entries):
        raise ValueError('package requires SKILL.md')
    wf = sorted({n.split('/')[1] for n in entries if n.startswith('workflows/') and len(n.split('/')) > 2})
    ex = sorted({n.split('/')[1] for n in entries if n.startswith('extensions/') and len(n.split('/')) > 2})
    if not wf and not ex:
        raise ValueError('empty package: requires workflows/ or extensions/')
    if wf and not any(n.startswith('workflows/') and n.endswith('/workflow-pack.json') for n in entries):
        raise ValueError('workflow source missing workflow-pack.json')
    for e in ex:
        if f'extensions/{e}/extension.json' not in entries and not any(
            n.endswith('/extension.json') and n.startswith(f'extensions/{e}/') for n in entries
        ):
            raise ValueError('extension missing extension.json: ' + e)
    expected = 'bundle' if wf and ex else ('workflow' if wf else 'tool')
    if meta['kind'] != expected:
        raise ValueError(f"kind={meta['kind']} expected {expected}")
    prov = meta.get('provides', {})
    if sorted(prov.get('workflows', [])) != wf or sorted(prov.get('extensions', [])) != ex:
        raise ValueError('provides mismatch with payload')
    return wf, ex


def load_package(src: Path) -> dict:
    """Load and fully validate a package directory or zip."""
    src = Path(src)
    files, fmt, archive_sha256 = _load_entries(src)
    meta, content_sha256 = _verify_loaded(files)
    validate_meta(meta, set(files))
    return {
        'meta': meta,
        'files': files,
        'format': fmt,
        'archive_sha256': archive_sha256,
        'content_sha256': content_sha256,
    }


def read_package(src: Path):
    return load_package(Path(src))['meta']


def _copy_skill_source(st: Path, skill_arg: str):
    p = Path(skill_arg).resolve()
    if p.is_file():
        shutil.copy2(p, st / 'SKILL.md')
        return
    if not p.is_dir():
        raise ValueError('--skill path not found: ' + str(p))
    if not (p / 'SKILL.md').is_file():
        raise ValueError('--skill directory missing SKILL.md: ' + str(p))
    for child in sorted(p.iterdir()):
        if child.name in ('package.json', 'checksums.json', 'extensions', 'workflows'):
            raise ValueError('--skill directory must not contain package container files: ' + child.name)
        if child.is_file():
            if child.name in ('__pycache__', '.DS_Store') or child.suffix in ('.pyc', '.pyo'):
                continue
            shutil.copy2(child, st / child.name)
        elif child.is_dir():
            shutil.copytree(child, st / child.name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store', '.git'))


def _write_package_tree(st: Path, out: Path, layout: str):
    if layout == 'zip':
        if not out.name.endswith('.zip'):
            raise ValueError('zip layout requires --out ending with .zip: ' + str(out))
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
            for p in sorted(st.rglob('*')):
                if p.is_file():
                    z.write(p, p.relative_to(st).as_posix())
        return
    if out.is_symlink():
        raise ValueError('output path must not be a symlink: ' + str(out))
    if out.exists():
        if not out.is_dir():
            raise ValueError('output exists and is not a directory: ' + str(out))
        if any(out.iterdir()) and not (out / 'package.json').is_file():
            raise ValueError('output directory is not empty and not a package: ' + str(out))
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / ('.pack-' + uuid.uuid4().hex)
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(st, tmp)
    if out.exists():
        shutil.rmtree(out)
    shutil.move(str(tmp), str(out))


def cmd_pack(a):
    srcs_w = []
    srcs_e = []
    for w in a.workflow or []:
        p = Path(w).resolve()
        if not (p / 'workflow-pack.json').is_file():
            raise ValueError('not a workflow pack: ' + str(p))
        srcs_w.append(p)
    for e in a.extension or []:
        p = Path(e).resolve()
        if not any(p.glob('**/extension.json')):
            raise ValueError('extension dir missing extension.json: ' + str(p))
        srcs_e.append(p)
    if not srcs_w and not srcs_e:
        raise ValueError('must provide --workflow and/or --extension')
    if not a.id or not a.version or not a.out:
        raise ValueError('--id --version --out are required when packing sources')
    out = Path(a.out)
    layout = a.layout
    if layout == 'auto':
        layout = 'zip' if out.name.endswith('.zip') else 'dir'
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        (st / 'workflows').mkdir()
        (st / 'extensions').mkdir()
        wids = []
        eids = []
        for p in srcs_w:
            wf = json.loads((p / 'workflow-pack.json').read_text(encoding='utf-8'))
            wid = wf.get('id') or ('workflow-' + p.name)
            wid = wid.split('.')[-1]
            dest = st / 'workflows' / wid
            shutil.copytree(p, dest, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.git'))
            if not (dest / 'workflow-pack.json').exists():
                cand = list(dest.rglob('workflow-pack.json'))
                if not cand:
                    raise ValueError('workflow-pack.json missing in ' + str(p))
            wids.append(wid)
        for p in srcs_e:
            man = next(p.glob('**/extension.json'))
            em = json.loads(man.read_text(encoding='utf-8'))
            eid = em['id']
            dest = st / 'extensions' / eid
            dest.mkdir(parents=True)
            inner = man.parent
            # normalized package layout: manifest + importable package dirs / manifest-only reference
            for child in list(inner.iterdir()):
                if child.is_file():
                    shutil.copy2(child, dest / child.name)
                elif child.is_dir():
                    shutil.copytree(child, dest / child.name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            eids.append(eid)
        kind = 'bundle' if wids and eids else ('workflow' if wids else 'tool')
        meta = {
            'schemaVersion': 1,
            'id': a.id,
            'name': a.name or a.id,
            'version': a.version,
            'kind': kind,
            'description': a.description or '',
            'publisher': a.publisher or 'official',
            'license': 'LicenseRef-MITNC-1.0',
            'compatibility': {'ledgerloom': a.compat},
            'requires': {},
            'provides': {'workflows': sorted(wids), 'extensions': sorted(eids)},
            'permissions': {},
            'migrations': {'from': []},
        }
        if a.manifest:
            supplied = json.loads(Path(a.manifest).read_text(encoding='utf-8'))
            meta = {**meta, **supplied}
            meta['kind'] = kind
            meta['provides'] = {'workflows': sorted(wids), 'extensions': sorted(eids)}
        (st / 'package.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        if a.skill:
            _copy_skill_source(st, a.skill)
        else:
            skill = (
                '---\nname: ' + a.id + '\nlicense: LicenseRef-MITNC-1.0\n'
                'description: "' + (a.description or meta['name']).replace('"', '\\"') + '"\n---\n\n'
                '# ' + meta['name'] + '\n\nLedgerLoom Package（' + kind + '），版本 ' + a.version + '。\n\n'
                '- Workflows: ' + ', '.join(wids or ['none']) + '\n'
                '- Extensions: ' + ', '.join(eids or ['none']) + '\n\n'
                '本包由 LedgerLoom package.install 机械登记；载荷为规范 Workflow Packs 和/或 MCP 工具扩展。'
                '默认不自动接入 Agent Skill 体系；可选由用户明确要求登记到 Agent Skill 索引。\n'
            )
            (st / 'SKILL.md').write_text(skill, encoding='utf-8')
        root = Path(__file__).resolve().parents[4]
        for legal in ('LICENSE', 'NOTICE'):
            if (root / legal).is_file():
                shutil.copy2(root / legal, st / legal)
        write_checksums(st)
        validate_meta(meta, {p.relative_to(st).as_posix() for p in st.rglob('*') if p.is_file()})
        _write_package_tree(st, out, layout)
    pk = load_package(out)
    return emit(True, {
        'path': str(out),
        'id': meta['id'],
        'version': meta['version'],
        'kind': kind,
        'layout': layout,
        'sha256': pk['archive_sha256'] or pk['content_sha256'],
        'content_sha256': pk['content_sha256'],
        'workflows': sorted(wids),
        'extensions': sorted(eids),
    })


def cmd_verify(a):
    src = Path(a.file)
    pk = load_package(src)
    return emit(True, {
        'valid': True,
        'package': pk['meta'],
        'layout': pk['format'],
        'sha256': pk['archive_sha256'] or pk['content_sha256'],
        'content_sha256': pk['content_sha256'],
    })


def cmd_inspect(a):
    src = Path(a.file)
    pk = load_package(src)
    size = sum(len(b) for b in pk['files'].values()) if pk['format'] == 'dir' else src.stat().st_size
    return emit(True, {
        'package': pk['meta'],
        'layout': pk['format'],
        'sha256': pk['archive_sha256'] or pk['content_sha256'],
        'content_sha256': pk['content_sha256'],
        'size': size,
    })


def registry_path(root: Path) -> Path:
    return root / 'packages' / 'registry.json'


def load_reg(root: Path):
    p = registry_path(root)
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else {'schemaVersion': 1, 'packages': {}}


def save_reg(root: Path, reg):
    p = registry_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def trust_file(root: Path) -> Path:
    return root / 'config' / 'trusted-extensions.json'


def set_trusted(root: Path, eid: str, add: bool):
    p = trust_file(root)
    cfg = {'extensions': []}
    if p.exists():
        cfg = json.loads(p.read_text(encoding='utf-8'))
    ids = [x for x in cfg.get('extensions', []) if x != eid]
    if add:
        ids.append(eid)
    cfg['extensions'] = sorted(set(ids))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def _materialize(files: dict[str, bytes], prefix: str, dest: Path):
    wrote = False
    for n, data in files.items():
        if not n.startswith(prefix):
            continue
        rel = n[len(prefix):]
        if not rel or not valid_rel(rel):
            raise ValueError('unsafe package payload path: ' + n)
        t = dest / Path(rel)
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_bytes(data)
        wrote = True
    if not wrote:
        raise ValueError('package payload missing: ' + prefix)


def cmd_install(a):
    src = Path(a.file)
    pk = load_package(src)
    meta = pk['meta']
    files = pk['files']
    root = Path(a.root).resolve() if a.root else root_dir().resolve()
    reg = load_reg(root)
    prior = reg['packages'].get(meta['id'])
    if prior and not a.upgrade and prior['version'] != meta['version']:
        raise ValueError('already installed different version; use package.upgrade')
    if prior and prior['version'] == meta['version']:
        raise ValueError('same id/version already installed')
    # fail closed dependency checks declared package requires
    for dep in meta.get('requires', {}).get('packages', []):
        if dep.get('id') not in reg['packages']:
            raise ValueError('missing required package: ' + str(dep.get('id')))
    if a.dry_run:
        return emit(True, {'dryRun': True, 'action': 'upgrade' if prior else 'install', 'package': meta})
    backup = []
    ext_root = root / 'extensions-site'
    wf_root = root / 'workflow-packs'
    try:
        for eid in meta['provides']['extensions']:
            dest = ext_root / eid.replace('-', '_')
            tmp = root / 'packages' / '.staging' / uuid.uuid4().hex
            tmp.mkdir(parents=True)
            _materialize(files, f'extensions/{eid}/', tmp)
            if dest.exists():
                shutil.copytree(dest, root / 'packages' / '.backup' / uuid.uuid4().hex)
                backup.append(dest)
                shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp), str(dest))
            set_trusted(root, eid, True)
        for wid in meta['provides']['workflows']:
            dest = wf_root / meta['id'] / meta['version']
            if dest.exists():
                shutil.move(str(dest), str(root / 'packages' / '.backup' / uuid.uuid4().hex))
            dest.mkdir(parents=True, exist_ok=True)
            _materialize(files, f'workflows/{wid}/', dest)
        content = pk['content_sha256']
        reg['packages'][meta['id']] = {
            'id': meta['id'],
            'version': meta['version'],
            'kind': meta['kind'],
            'sha256': pk['archive_sha256'] or content,
            'content_sha256': content,
            'source_format': pk['format'],
            'workflows': meta['provides']['workflows'],
            'extensions': meta['provides']['extensions'],
        }
        save_reg(root, reg)
        return emit(True, {
            'installed': meta['id'],
            'version': meta['version'],
            'root': str(root),
            'source_format': pk['format'],
            'content_sha256': content,
            'workflows': meta['provides']['workflows'],
            'extensions': meta['provides']['extensions'],
        })
    except Exception:
        for b in backup:
            if b.exists():
                shutil.rmtree(b)
        raise


def cmd_remove(a):
    root = Path(a.root).resolve() if a.root else root_dir().resolve()
    reg = load_reg(root)
    pkg = reg['packages'].get(a.id)
    if not pkg:
        raise ValueError('package not installed: ' + a.id)
    deps = [p['id'] for p in reg['packages'].values() if p['id'] != a.id]
    if a.dry_run:
        return emit(True, {'dryRun': True, 'remove': pkg, 'untracked_dependencies': deps})
    for eid in pkg['extensions']:
        d = root / 'extensions-site' / eid.replace('-', '_')
        shutil.rmtree(d, ignore_errors=True)
        set_trusted(root, eid, False)
    wf_root = root / 'workflow-packs'
    for wid in pkg['workflows']:
        d = wf_root / a.id / pkg['version']
        shutil.rmtree(d, ignore_errors=True)
        parent = d.parent
        while parent != wf_root and parent.is_dir():
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
    reg['packages'].pop(a.id)
    save_reg(root, reg)
    return emit(True, {'removed': a.id, 'version': pkg['version']})


def cmd_list(a):
    root = Path(a.root).resolve() if a.root else root_dir().resolve()
    return emit(True, {'root': str(root), 'packages': list(load_reg(root)['packages'].values())})


def cmd_show(a):
    root = Path(a.root).resolve() if a.root else root_dir().resolve()
    reg = load_reg(root)
    p = reg['packages'].get(a.id)
    if not p:
        raise ValueError('package not installed: ' + a.id)
    return emit(True, {'package': p})


def cmd_migrate(a):
    root = Path(a.root).resolve() if a.root else root_dir().resolve()
    reg = load_reg(root)
    found = {}
    # Legacy installed MCP extensions -> registry package entries.
    ext_root = root / 'extensions-site'
    if ext_root.is_dir():
        for man in sorted(ext_root.glob('*/extension.json')):
            try:
                m = json.loads(man.read_text(encoding='utf-8'))
            except Exception:
                continue
            if not m.get('id'):
                continue
            found[m['id']] = {'id': m['id'], 'version': str(m.get('version') or '0.0.0'), 'kind': 'tool', 'source': 'migrated', 'workflows': [], 'extensions': [m['id']]}
    # Legacy installed static Workflow Packs -> registry package entries.
    wf_root = root / 'workflow-packs'
    if wf_root.is_dir():
        for manifest in sorted(wf_root.rglob('workflow-pack.json')):
            try:
                m = json.loads(manifest.read_text(encoding='utf-8'))
            except Exception:
                continue
            pid = str(m.get('id') or manifest.parent.name)
            ver = str(m.get('version') or manifest.parents[1].name if len(manifest.parents) > 1 else '0.0.0')
            item = found.setdefault(pid, {'id': pid, 'version': ver, 'kind': 'workflow', 'source': 'migrated', 'workflows': [], 'extensions': []})
            base = manifest.parent / str(m.get('workflows') or 'assets/workflows')
            wfids = sorted(x.parent.name for x in base.glob('*/workflow.json')) if base.is_dir() else []
            if isinstance(m.get('workflows'), list):
                wfids = [str(x) for x in m['workflows']]
            if not wfids:
                wfids = [manifest.parent.name]
            for wfid in wfids:
                if wfid not in item['workflows']:
                    item['workflows'].append(wfid)
    added = []
    skipped = []
    changed = False
    for pid, item in found.items():
        item['kind'] = 'bundle' if item['workflows'] and item['extensions'] else ('tool' if item['extensions'] else 'workflow')
        item['workflows'] = sorted(item['workflows'])
        item['extensions'] = sorted(item['extensions'])
        item['sha256'] = ''
        if pid in reg['packages']:
            oldp = reg['packages'][pid]
            if oldp.get('source') == 'migrated' and (oldp.get('workflows') != item['workflows'] or oldp.get('extensions') != item['extensions'] or oldp.get('version') != item['version']):
                oldp['workflows'] = item['workflows']
                oldp['extensions'] = item['extensions']
                oldp['version'] = item['version']
                oldp['kind'] = item['kind']
                changed = True
            else:
                skipped.append(pid)
            continue
        added.append(item)
    if not a.dry_run and (added or changed):
        for item in added:
            reg['packages'][item['id']] = item
        save_reg(root, reg)
    return emit(True, {'root': str(root), 'dryRun': bool(a.dry_run), 'migrated': added, 'alreadyRegistered': skipped})


def run(argv):
    ap = argparse.ArgumentParser(prog='package')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('pack')
    p.add_argument('--workflow', action='append')
    p.add_argument('--extension', action='append')
    p.add_argument('--manifest')
    p.add_argument('--skill', default='', help='author-provided SKILL.md or skill directory (replaces default stub)')
    p.add_argument('--layout', choices=['auto', 'dir', 'zip'], default='auto', help='auto: .zip suffix -> zip, otherwise directory')
    p.add_argument('--id')
    p.add_argument('--version')
    p.add_argument('--name')
    p.add_argument('--description')
    p.add_argument('--publisher')
    p.add_argument('--compat', default='>=1.0.0')
    p.add_argument('--out')
    p.set_defaults(fn=cmd_pack)
    for n in ('verify', 'inspect'):
        p = sub.add_parser(n)
        p.add_argument('file')
        p.set_defaults(fn=cmd_verify if n == 'verify' else cmd_inspect)
    for n in ('install', 'upgrade'):
        p = sub.add_parser(n)
        p.add_argument('file')
        p.add_argument('--root')
        p.add_argument('--dry-run', action='store_true')
        p.add_argument('--upgrade', action='store_true', default=n == 'upgrade')
        p.add_argument('--allow-migrations', action='store_true')
        p.set_defaults(fn=cmd_install)
    p = sub.add_parser('remove')
    p.add_argument('id')
    p.add_argument('--root')
    p.add_argument('--dry-run', action='store_true')
    p.set_defaults(fn=cmd_remove)
    p = sub.add_parser('list')
    p.add_argument('--root')
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser('migrate')
    p.add_argument('--root')
    p.add_argument('--dry-run', action='store_true')
    p.set_defaults(fn=cmd_migrate)
    p = sub.add_parser('show')
    p.add_argument('id')
    p.add_argument('--root')
    p.set_defaults(fn=cmd_show)
    try:
        a = ap.parse_args(argv)
        return a.fn(a)
    except Exception as e:
        return emit(False, error={'kind': 'package_error', 'message': str(e)})


if __name__ == '__main__':
    raise SystemExit(run(__import__('sys').argv[1:]))
