# -*- coding: utf-8 -*-
"""ledgerloom_runtime 根类别 / 归属组 / 命令族 / 子命令 / 叶子命令 / 标签注册表。

树模型（术语基线见 docs/terminology.md；标签正交）：

    category (spec)
      └─ spec: group (核心 extension | 已安装扩展包 | 自定义扩展归属组)
           └─ command family (由 extension.json 声明)
                └─ subcommand (trace / sql / validate / ...)
                     └─ leaf command (spec/<group>/<family>.<action>)
                          └─ tags {preset, risk, stability, ...}

`spec` 叶子命令由 ledgerloom_runtime 负责解析、执行与治理。Agent Skill 不进入本注册表：
外部 Skill 由 External Integration 登记，工作流通过 execution.skill_refs 引用路径。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from argparse import _AppendAction, _HelpAction, _StoreFalseAction, _StoreTrueAction, _SubParsersAction
from pathlib import Path

from core import ledgerloomconfig

PKG_CONFIG = Path(__file__).resolve().parent.parent / "config"
GROUP_ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")
CMD_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
RISKS = {"read", "write", "execute", "local", "unknown", "external"}
STABILITIES = {"stable", "beta", "experimental", "deprecated", "external"}

CATEGORIES = [
    {
        "id": "spec",
        "name": "规范符合类",
        "kind": "native",
        "runtime": "ledgerloom_runtime",
        "runtime_guarantee": "ledgerloom_runtime 统一解析/校验/执行；Result 信封、状态机、退出码、写门禁、配额、调用索引与证据留档由 ledgerloom_runtime 负责",
        "spec_topic": "category-spec",
    },
]
CATEGORY_IDS = {c["id"] for c in CATEGORIES}

_LAST_TOP = None
_LAST_GROUPS: list[dict] = []
_LOAD_ISSUES: list[dict] = []


def _issue(scope: str, message: str, **extra) -> dict:
    return {"scope": scope, "message": message, **extra}


def _read_json(path: Path, issues: list[dict], scope: str):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        issues.append(_issue(scope, f"读取/解析失败: {e}", path=str(path)))
        return None
    if not isinstance(data, dict):
        issues.append(_issue(scope, "顶层必须是 JSON 对象", path=str(path)))
        return None
    return data


def _check_tags(tags, scope: str, issues: list[dict], path: str) -> None:
    if tags is None:
        return
    if not isinstance(tags, dict):
        issues.append(_issue(scope, "tags 必须是对象", path=path))
        return
    for k, v in tags.items():
        if not isinstance(k, str) or not k:
            issues.append(_issue(scope, f"tags 键非法: {k!r}", path=path))
            continue
        vals = v if isinstance(v, list) else [v]
        if not vals or any(not isinstance(x, (str, int, float, bool)) for x in vals):
            issues.append(_issue(scope, f"tags.{k} 值必须是标量或标量数组", path=path))
        if k == "risk" and any(x not in RISKS for x in vals):
            issues.append(_issue(scope, f"tags.risk 只能取 {sorted(RISKS)}", path=path))
        if k == "stability" and any(x not in STABILITIES for x in vals):
            issues.append(_issue(scope, f"tags.stability 只能取 {sorted(STABILITIES)}", path=path))
        if k == "preset" and not isinstance(v, bool):
            issues.append(_issue(scope, "tags.preset 必须是布尔值", path=path))


def _validate_group_manifest(data: dict, path: Path, source: str, issues: list[dict]) -> bool:
    scope = f"group:{data.get('id') or path.parent.name}"
    before = len(issues)
    if data.get("schema_version") != 1:
        issues.append(_issue(scope, "schema_version 必须为 1", path=str(path)))
    if data.get("category") != "spec":
        issues.append(_issue(scope, "category 必须为 spec", path=str(path)))
    gid = data.get("id")
    if not isinstance(gid, str) or not GROUP_ID_RE.match(gid):
        issues.append(_issue(scope, "id 必须匹配 ^[a-z][a-z0-9-]*$", path=str(path)))
    for key in ("name", "description", "owner", "version", "spec_version"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            issues.append(_issue(scope, f"缺少非空字符串字段 {key}", path=str(path)))
    if data.get("spec_version") not in (None, "1"):
        issues.append(_issue(scope, "当前仅支持 spec_version=1", path=str(path)))
    if not isinstance(data.get("preset"), bool):
        issues.append(_issue(scope, "preset 必须是布尔值", path=str(path)))
    _check_tags(data.get("tags"), scope, issues, str(path))
    if source == "builtin":
        families = data.get("families")
        if not isinstance(families, list) or not families:
            issues.append(_issue(scope, "内置组必须声明非空 families 数组", path=str(path)))
        else:
            if len(set(families)) != len(families) or any(
                    not isinstance(f, str) or not f for f in families):
                issues.append(_issue(scope, "families 必须是无重复的非空字符串数组", path=str(path)))
    else:
        if data.get("builtin") is True:
            issues.append(_issue(scope, "builtin=true 仅保留给随包内置组", path=str(path)))
        entry = data.get("entry")
        if not isinstance(entry, str) or not entry.strip():
            issues.append(_issue(scope, "自定义组必须声明 entry（相对组目录的 Python 文件）", path=str(path)))
        else:
            base = path.parent.resolve()
            target = (base / entry).resolve()
            try:
                target.relative_to(base)
            except ValueError:
                issues.append(_issue(scope, "entry 不得越出组目录", path=str(path)))
            else:
                if not target.is_file():
                    issues.append(_issue(scope, f"entry 文件不存在: {entry}", path=str(path)))
        commands = data.get("commands")
        if not isinstance(commands, list) or not commands:
            issues.append(_issue(scope, "自定义组必须声明非空 commands 数组", path=str(path)))
        else:
            seen = set()
            for i, cmd in enumerate(commands):
                if not isinstance(cmd, dict):
                    issues.append(_issue(scope, f"commands[{i}] 必须是对象", path=str(path)))
                    continue
                name = cmd.get("name")
                if not isinstance(name, str) or not CMD_NAME_RE.match(name):
                    issues.append(_issue(scope, f"commands[{i}].name 必须匹配 ^[a-z][a-z0-9-]*$", path=str(path)))
                elif name in seen:
                    issues.append(_issue(scope, f"commands 中命令重名: {name}", path=str(path)))
                seen.add(name)
                if not isinstance(cmd.get("summary", ""), str):
                    issues.append(_issue(scope, f"commands[{i}].summary 必须是字符串", path=str(path)))
                if "preset" in cmd and not isinstance(cmd["preset"], bool):
                    issues.append(_issue(scope, f"commands[{i}].preset 必须是布尔值", path=str(path)))
                _check_tags(cmd.get("tags"), f"{scope}/{name}", issues, str(path))
    return len(issues) == before


def _builtin_group_paths() -> list[Path]:
    base = PKG_CONFIG / "groups"
    return sorted(base.glob("*/group.json")) if base.is_dir() else []


def _custom_group_paths():
    seen = set()
    exts = []
    for base in reversed(ledgerloomconfig.candidates()):
        try:
            if base.resolve() == PKG_CONFIG.resolve():
                continue
        except OSError:
            continue
        gdir = base / "groups"
        if not gdir.is_dir():
            continue
        for path in sorted(gdir.glob("*/group.json")):
            resolved = str(path.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            exts.append(path)
    return exts


def discover_groups() -> tuple[list[dict], list[dict]]:
    """发现内置组 + 自定义自定义组；高优先级配置覆盖同名自定义组，内置组 ID 不可覆盖。"""
    issues: list[dict] = []
    groups: dict[str, dict] = {}
    builtins: dict[str, dict] = {}
    for path in _builtin_group_paths():
        data = _read_json(path, issues, f"group-manifest:{path}")
        if data is None:
            continue
        data = dict(data)
        data["_source"] = "builtin"
        data["_dir"] = str(path.parent)
        data["_path"] = str(path)
        if not _validate_group_manifest(data, path, "builtin", issues):
            continue
        gid = data["id"]
        if gid in groups:
            issues.append(_issue(f"group:{gid}", "内置组 ID 重复", path=str(path)))
            continue
        groups[gid] = data
        builtins[gid] = data
    # Extension manifests are metadata-only groups.  Core group.json remains
    # for compatibility and receives its command/risk metadata from the core manifest.
    from core import extensions as _extensions
    core_rec = _extensions.record_by_id("ledgerloom-official-tools")
    if core_rec is not None and "ledgerloom-official-tools" in groups:
        groups["ledgerloom-official-tools"]["_extension"] = core_rec
    for rec in _extensions.enabled_records():
        if rec.discovery == "core" or rec.id in groups or not rec.families():
            # Workflow-only extensions contribute read-only workflow assets, not native command groups.
            continue
        data = {
            "schema_version": 1, "category": "spec", "id": rec.id,
            "name": rec.manifest.get("name", rec.id),
            "description": rec.manifest.get("description", ""),
            "owner": rec.manifest.get("owner", rec.id),
            "version": rec.manifest.get("version", "0.0.0"),
            "spec_version": str(rec.manifest.get("spi_version", "1")),
            "builtin": True, "preset": bool(rec.manifest.get("preset", False)),
            "tags": dict(rec.manifest.get("tags") or {}),
            "families": list(rec.families().keys()),
            "_source": "builtin", "_dir": str(rec.root), "_path": str(rec.manifest_path),
            "_trusted": True, "_extension": rec,
        }
        groups[rec.id] = data
        builtins[rec.id] = data
    for path in _custom_group_paths():
        data = _read_json(path, issues, f"group-manifest:{path}")
        if data is None:
            continue
        data = dict(data)
        data["_source"] = "custom-group"
        data["_dir"] = str(path.parent)
        data["_path"] = str(path)
        if not _validate_group_manifest(data, path, "custom-group", issues):
            continue
        gid = data["id"]
        if gid in builtins:
            issues.append(_issue(f"group:{gid}", "自定义组 ID 与内置组冲突", path=str(path)))
            continue
        groups[gid] = data  # 高优先级候选覆盖同名自定义组
    trusted = _trusted_extension_ids()
    for g in groups.values():
        g["_trusted"] = True if g["_source"] == "builtin" else g["id"] in trusted
    return list(groups.values()), issues


def _trusted_extension_ids() -> set[str]:
    """显式信任清单：LEDGERLOOM_RUNTIME_TRUSTED_GROUPS 与配置链 trusted-groups.json。"""
    ids: set[str] = set()
    for raw in (os.getenv("LEDGERLOOM_RUNTIME_TRUSTED_GROUPS", "") or "").split(","):
        if raw.strip():
            ids.add(raw.strip())
    for base in ledgerloomconfig.candidates():
        p = base / "trusted-groups.json"
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        vals = data.get("groups", []) if isinstance(data, dict) else data
        if isinstance(vals, list):
            ids.update(str(x).strip() for x in vals if str(x).strip())
    return ids


def _load_custom_group_module(group: dict):
    entry = (Path(group["_dir"]) / group["entry"]).resolve()
    mod_name = "ledgerloom_runtime_custom_" + group["id"].replace("-", "_")
    spec = importlib.util.spec_from_file_location(mod_name, entry)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法创建模块 spec: {entry}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    gdir = str(entry.parent)
    old_path = list(sys.path)
    sys.path.insert(0, gdir)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = old_path
    return module


_CUSTOM_GROUPS: dict[str, dict] = {}
_LOADED_CUSTOM_GROUPS: dict[str, callable] = {}


def register_custom_groups(top):
    """发现自定义组但不执行其代码；只有显式信任且被调用时才按需加载。"""
    global _LAST_TOP, _LAST_GROUPS, _LOAD_ISSUES, _CUSTOM_GROUPS, _LOADED_CUSTOM_GROUPS
    _LAST_TOP = top
    groups, issues = discover_groups()
    _LAST_GROUPS = groups
    _LOAD_ISSUES = list(issues)
    _CUSTOM_GROUPS = {}
    _LOADED_CUSTOM_GROUPS = {}
    builtin_ids = {g["id"] for g in groups if g["_source"] == "builtin"}
    for g in groups:
        if g["_source"] == "builtin":
            continue
        gid = g["id"]
        if gid in builtin_ids or gid in getattr(top, "choices", {}):
            _LOAD_ISSUES.append(_issue(f"group:{gid}", "自定义组 ID 与已有顶层命令族冲突", path=g["_path"]))
            continue
        if not g.get("_trusted"):
            _LOAD_ISSUES.append(_issue(
                f"group:{gid}", "自定义组未显式信任，未加载；将组 ID 加入 LEDGERLOOM_RUNTIME_TRUSTED_GROUPS 或 config/trusted-groups.json 后显式调用",
                path=g["_path"], code="custom_group_not_trusted"))
            continue
        _CUSTOM_GROUPS[gid] = g
    return {}


def activate_custom_group(ap, argv: list[str] | None):
    """在解析参数前，仅当 argv 显式点名受信自定义组时加载其模块。"""
    global _LOAD_ISSUES
    if not argv:
        return {}
    top = next((a for a in ap._actions if isinstance(a, _SubParsersAction)), None)
    if top is None:
        return {}
    gid = argv[0]
    if gid in _LOADED_CUSTOM_GROUPS:
        return {gid: _LOADED_CUSTOM_GROUPS[gid]}
    g = _CUSTOM_GROUPS.get(gid)
    if g is None:
        return {}
    try:
        module = _load_custom_group_module(g)
        register = getattr(module, "register", None)
        run_fn = getattr(module, "run", None)
        if not callable(register) or not callable(run_fn):
            raise RuntimeError("扩展模块必须导出 register(subparsers, group_id) 与 run(args)")
        register(top, gid)
        if gid not in getattr(top, "choices", {}):
            raise RuntimeError("register() 未注册组 parser")
        group_parser = top.choices[gid]
        registered = set()
        for act in group_parser._actions:
            if getattr(act, "choices", None) and act.dest == "cmd":
                registered = set(act.choices)
        declared = {c["name"] for c in g.get("commands", [])}
        missing = sorted(declared - registered)
        if missing:
            raise RuntimeError(f"manifest 声明但未注册的子命令: {missing}")
        _LOADED_CUSTOM_GROUPS[gid] = run_fn
        return {gid: run_fn}
    except Exception as e:  # noqa: BLE001
        _LOAD_ISSUES.append(_issue(f"group:{gid}", f"自定义组加载失败: {type(e).__name__}: {e}", path=g["_path"]))
        return {}


def _top_choices(top) -> dict:
    return dict(getattr(top, "choices", {}) or {})


def _ensure_top():
    global _LAST_TOP
    if _LAST_TOP is None:
        import ledgerloom_runtime
        ledgerloom_runtime.build_parser()
    return _LAST_TOP


def _choice_helps(action) -> dict:
    return {ca.dest: (ca.help or "") for ca in (getattr(action, "_choices_actions", None) or [])}


def _builtin_commands(groups: list[dict], top, issues: list[dict]) -> list[dict]:
    """Flatten declared Extension manifests; no platform tables live in core."""
    from core import extensions as _extensions
    out: list[dict] = []
    assigned: set[str] = set()
    # ``external`` is the registration surface for community MCP/Skill entries;
    # it is intentionally NOT a spec tool family and contributes no catalog commands.
    # Domains migrated to规范 MCP extensions are no longer Python/core catalog tools;
    # their legacy parser implementations remain importable only as SDK/extension code.
    retired = {"page", "http", "doc", "mysql-test", "endpoint", "fn", "lint", "pool", "calls", "resources"}
    core_families = set(getattr(top, "choices", {}).keys()) - {"external"} - retired
    for g in groups:
        if g["_source"] != "builtin":
            continue
        rec = g.get("_extension")
        if rec is None:
            continue
        for fam in (rec.manifest.get("families") or {}):
            if fam in assigned:
                issues.append(_issue(f"group:{g['id']}", f"命令族 {fam} 重复声明"))
            assigned.add(fam)
        out.extend(_extensions.manifest_entries(rec))
    # Legacy v1 custom groups register one top-level family named after group id.
    assigned.update(g["id"] for g in groups if g["_source"] == "custom-group")
    # Every command family implemented by the core parser must have metadata.
    for fam in sorted(core_families - assigned):
        issues.append(_issue("registry", f"内置命令族 {fam} 未归属任何 spec 归属组"))
    # A manifest command family must be loadable either by core or an extension.
    for rec in _extensions.enabled_records():
        if rec.discovery == "core":
            continue
        for fam in rec.families():
            if fam in core_families:
                issues.append(_issue(f"extension:{rec.id}", f"命令族 {fam} 与核心命令冲突"))
    return out


def _entry(group: dict, cmd_name: str, summary: str, tags: dict, origin: str,
           *, family: str, subcommand: str = "") -> dict:
    return {
        "id": f"spec/{group['id']}/{cmd_name}",
        "kind": "command", "category": "spec", "group": group["id"],
        "family": family, "subcommand": subcommand, "name": cmd_name,
        "summary": summary or "", "origin": origin,
        "preset": bool(tags.get("preset", False)),
        "risk": tags.get("risk", "unknown"),
        "spec_version": str(group.get("spec_version", "1")), "tags": tags,
    }


def _custom_commands(groups: list[dict]) -> list[dict]:
    out = []
    for g in groups:
        if g["_source"] == "builtin" or not g.get("_trusted"):
            continue
        gpreset = bool(g.get("preset", False))
        gtags = dict(g.get("tags") or {})
        for cmd in g.get("commands") or []:
            tags = {"preset": gpreset, "stability": "experimental"}
            tags.update(gtags)
            tags.update(cmd.get("tags") or {})
            if "preset" in cmd:
                tags["preset"] = bool(cmd["preset"])
            out.append(_entry(g, cmd["name"], cmd.get("summary", ""), tags, "custom-group",
                              family=g["id"], subcommand=cmd["name"]))
    return out


def spec_commands() -> list[dict]:
    top = _ensure_top()
    groups, _ = discover_groups()
    return _builtin_commands(groups, top, []) + _custom_commands(groups)


# ---------------------------------------------------------------- 查询 / 校验

def categories() -> list[dict]:
    return [dict(c) for c in CATEGORIES]


def groups(category: str = "") -> list[dict]:
    out = []
    if not category or category == "spec":
        gs, _ = discover_groups()
        cmds = spec_commands()
        for g in gs:
            rec = g.get("_extension")
            is_core = bool(rec is not None and rec.discovery == "core")
            is_manifest = g["_source"] == "builtin"
            origin = "core" if is_core else ("extension" if is_manifest else "custom-group")
            out.append({
                "id": g["id"], "kind": "native-group", "category": "spec",
                "name": g.get("name", ""), "description": g.get("description", ""),
                "owner": g.get("owner", ""), "version": g.get("version", ""),
                "spec_version": g.get("spec_version", ""), "builtin": is_core,
                "origin": origin, "preset": bool(g.get("preset", False)),
                "trusted": bool(g.get("_trusted", is_manifest)),
                "tags": dict(g.get("tags") or {}),
                "families": list(g.get("families") or []),
                "command_count": sum(1 for c in cmds if c["group"] == g["id"]),
            })
    return out


def _tag_match(tags: dict, expr: str) -> bool:
    if "=" not in expr:
        return False
    k, want = expr.split("=", 1)
    if k not in tags:
        return False
    val = tags[k]
    if isinstance(val, bool):
        return want.lower() == ("true" if val else "false")
    if isinstance(val, list):
        return any(str(x) == want for x in val)
    return str(val) == want


def list_entries(category: str = "", group: str = "",
                 preset: str = "", tags: list[str] | None = None,
                 keyword: str = "") -> list[dict]:
    items: list[dict] = []
    if not category or category == "spec":
        cmds = spec_commands()
        for c in cmds:
            if group and c["group"] != group:
                continue
            items.append(c)
    else:
        return []
    if preset:
        items = [x for x in items if str(x["tags"].get("preset")).lower() == preset.lower()]
    for expr in tags or []:
        items = [x for x in items if _tag_match(x.get("tags") or {}, expr)]
    if keyword:
        kw = keyword.lower()
        def hit(x):
            blob = " ".join([str(x.get("id", "")), str(x.get("name", "")),
                             str(x.get("summary", "")), x.get("group", ""),
                             json.dumps(x.get("tags") or {}, ensure_ascii=False)])
            return kw in blob.lower()
        items = [x for x in items if hit(x)]
    return items


def lookup(keyword: str) -> dict:
    kw = keyword.lower()
    cmds = []
    for c in spec_commands():
        blob = " ".join([c["id"], c["name"], c["summary"], c["group"],
                         json.dumps(c.get("tags") or {}, ensure_ascii=False)]).lower()
        if kw in blob:
            cmds.append(c)
    return {"keyword": keyword, "commands": cmds}


def show(ident: str):
    if not ident:
        return None, "id 不能为空"
    for c in spec_commands():
        if c["id"] == ident:
            return c, ""
    hits = [c for c in spec_commands() if c["name"] == ident]
    if len(hits) == 1:
        return hits[0], ""
    if len(hits) > 1:
        return None, f"短名 {ident!r} 有歧义，请使用完整 ID: {[h['id'] for h in hits]}"
    return None, f"未找到 {ident!r}"


def validate_all() -> dict:
    groups, issues = discover_groups()
    top = _LAST_TOP or _ensure_top()
    cmds = _builtin_commands(groups, top, issues) + _custom_commands(groups)
    # 把 build_parser 时加载扩展的错误也纳入；去重
    for e in _LOAD_ISSUES:
        if e not in issues:
            issues.append(e)
    from core import extensions as _extensions
    for e in _extensions.issues():
        if e not in issues:
            issues.append(e)
    seen = {}
    for c in cmds:
        if c["id"] in seen:
            issues.append(_issue("registry", f"命令 ID 重复: {c['id']}"))
        seen[c["id"]] = c
    declared_groups = [g for g in groups if g["_source"] == "builtin"]
    custom_groups = [g for g in groups if g["_source"] != "builtin"]
    from core import extensions as _ext
    ext_records = [r for r in _ext.enabled_records() if r.discovery != "core"]
    core_groups = len(declared_groups) - len(ext_records)
    return {
        "ok": not issues,
        "errors": issues,
        "stats": {
            "categories": len(CATEGORIES),
            "declared_groups": len(declared_groups),
            "core_groups": core_groups,
            "extensions": len(ext_records),
            "custom_groups": len(custom_groups),
            "spec_commands": len(cmds),
            "spec_preset_commands": sum(1 for c in cmds if c.get("tags", {}).get("preset")),
            "spec_non_preset_commands": sum(1 for c in cmds if not c.get("tags", {}).get("preset")),
        },
    }


# ---------------------------------------------------------------- MCP 兼容导出

def _leaf_parsers(top) -> dict:
    out = {}
    for fam, parser in getattr(top, "choices", {}).items():
        subs = next((a for a in parser._actions if isinstance(a, _SubParsersAction)), None)
        if subs is None:
            out[fam] = parser
            continue
        for sub, leaf in subs.choices.items():
            out[f"{fam}.{sub}"] = leaf
    return out


def _mcp_input_schema(parser) -> dict:
    props, required = {}, []
    for act in getattr(parser, "_actions", []):
        if isinstance(act, (_HelpAction, _SubParsersAction)):
            continue
        opts = [o for o in act.option_strings if o.startswith("--")]
        if opts:
            name = opts[0].lstrip("-").replace("-", "_")
        else:
            name = act.dest
        if not name or name in ("help",) or name.startswith("_"):
            continue
        if isinstance(act, (_StoreTrueAction, _StoreFalseAction)):
            typ = "boolean"
        elif act.type is int:
            typ = "integer"
        elif act.type is float:
            typ = "number"
        elif act.nargs in ("*", "+"):
            typ = "array"
        else:
            typ = "string"
        prop = {"type": typ}
        if act.help:
            prop["description"] = act.help
        if act.choices:
            prop["enum"] = [str(x) for x in act.choices]
        default = act.default
        if default is not None and not callable(default) and default is not getattr(__import__("argparse"), "SUPPRESS", object()):
            if isinstance(default, (str, int, float, bool, list)):
                prop["default"] = default
        props[name] = prop
        if act.required:
            required.append(name)
    schema = {"type": "object", "properties": props, "additionalProperties": True}
    if required:
        schema["required"] = required
    return schema


def mcp_tools() -> list[dict]:
    """把 spec 叶子命令导出为 MCP tools/list 兼容描述（只读导出，不改变内部注册表）。"""
    top = _ensure_top()
    leaves = _leaf_parsers(top)
    tools = []
    for c in spec_commands():
        name = c["name"]
        static_schema = c.get("input_schema")
        leaf = leaves.get(name)
        if isinstance(static_schema, dict):
            schema = static_schema
        elif leaf is not None:
            schema = _mcp_input_schema(leaf)
        else:
            schema = {"type": "object", "properties": {}, "additionalProperties": True}
        risk = c.get("risk", "unknown")
        tools.append({
            "name": name,
            "title": c.get("summary") or name,
            "description": c.get("summary") or "",
            "inputSchema": schema,
            "annotations": {
                "title": c.get("summary") or name,
                "readOnlyHint": risk == "read",
                "destructiveHint": risk in ("write", "execute", "unknown"),
                "idempotentHint": risk in ("read", "local"),
                "openWorldHint": risk not in ("local",),
            },
            "_meta": {
                "ledgerloom_runtime/id": c["id"],
                "ledgerloom_runtime/group": c["group"],
                "ledgerloom_runtime/family": c["family"],
                "ledgerloom_runtime/subcommand": c["subcommand"],
                "ledgerloom_runtime/risk": risk,
                "ledgerloom_runtime/spec_version": c.get("spec_version", ""),
                "ledgerloom_runtime/origin": c.get("origin", ""),
            },
        })
    return tools
