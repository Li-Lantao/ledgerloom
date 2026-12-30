# -*- coding: utf-8 -*-
"""Extension discovery and manifest loading (manifest_version=1, no extension code is imported).

Sources, lowest to highest precedence:
1. built-in core manifest ``py/ledgerloom_runtime/config/extension.json``;
2. installed packages under ``extensions-site/`` (unpacked ``<package>/extension.json``
   or legacy wheels located via dist-info RECORD);
3. source-checkout tool packages under ``packages/*/src/*/extension.json``;
4. explicit directories/files from ``LEDGERLOOM_EXTENSIONS_DIR``.

Extension metadata is read from JSON only.  Tool Extensions use ``runtime=mcp``
and declare a stdio MCP server entrypoint; tool calls are executed by
``core.mcp_runtime``.  Python modules are never imported by core: tool execution
and optional host auth hooks both use MCP stdio tools.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core import ledgerloomconfig
from core.extension_api import SPI_VERSION, ExecutionPlan
from core.semver import parse_version, satisfies, validate_constraint

PKG_CONFIG = Path(__file__).resolve().parent.parent / "config"
REPO_ROOT = Path(__file__).resolve().parents[3]
RISKS = {"read", "write", "execute", "local", "unknown", "external"}


def class_pool_target(resource_class: str) -> str:
    cls = (resource_class or "").strip()
    if cls in ("", "local"):
        return ""
    if cls.endswith(".read"):
        return cls[:-5] or cls
    if cls.endswith(".write"):
        return cls[:-6] or cls
    return cls.split(".", 1)[0]


@dataclass
class ExtensionRecord:
    id: str
    manifest: dict
    root: Path
    manifest_path: Path
    discovery: str = "installed"
    trusted: bool = False
    issues: list[str] = field(default_factory=list)
    dependency_issues: list[dict] = field(default_factory=list)

    @property
    def enabled(self) -> bool:
        return not self.issues and not self.dependency_issues and (self.discovery == "core" or self.trusted)

    def families(self) -> dict:
        return self.manifest.get("families") or {}

    @property
    def runtime(self) -> str:
        if self.discovery == "core":
            return "core"
        return str(self.manifest.get("runtime") or "")

    def mcp_entrypoint(self) -> dict:
        ep = self.manifest.get("entrypoint")
        return ep if isinstance(ep, dict) else {}

    def plan_command(self, command_name: str) -> ExecutionPlan:
        family = command_name.split(".", 1)[0]
        spec = self.families().get(family) or {}
        cmd = next((c for c in (spec.get("commands") or []) if isinstance(c, dict) and c.get("name") == command_name), None)
        if cmd is None:
            raise RuntimeError(f"扩展 {self.id} 未声明命令 {command_name}")
        rule = (spec.get("resource_rules") or {}).get(command_name) or {}
        risk = str(cmd.get("risk") or "unknown")
        cls = str(rule.get("class") or ("http.call" if risk in ("read", "write", "execute") else "local"))
        needs = dict(rule.get("needs") or ({} if cls == "local" else {"site:unknown": 1}))
        cost = int(rule.get("cost", 1) or 1)
        return ExecutionPlan(
            command_id=command_id(self.id, command_name), risk=risk, resource_class=cls,
            needs=needs, cost=cost, requires_confirmation=risk in ("write", "execute"),
            pool_target=str(spec.get("pool_target") or (self.manifest.get("pool_targets") or {}).get(family) or family),
        )

    def provides(self) -> list[str]:
        raw = self.manifest.get("provides")
        return [x for x in raw if isinstance(x, str)] if isinstance(raw, list) else []

    def dependencies(self) -> list[tuple[str, str, str]]:
        raw = ((self.manifest.get("requires") or {}).get("extensions") or []) if isinstance(self.manifest.get("requires"), dict) else []
        out: list[tuple[str, str, str]] = []
        if not isinstance(raw, list):
            return out
        for item in raw:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                out.append((item["id"], str(item.get("version") or ""), str(item.get("reason") or "")))
        return out


_CACHE: list[ExtensionRecord] | None = None
_ISSUES: list[dict] = []


def _validate(data: dict, discovery: str) -> list[str]:
    issues: list[str] = []
    if data.get("manifest_version") != 1:
        issues.append("manifest_version 必须为 1")
    for k in ("id", "name", "version"):
        if not isinstance(data.get(k), str) or not data[k].strip():
            issues.append(f"缺少非空字符串字段 {k}")
    if isinstance(data.get("version"), str) and data["version"].strip():
        try:
            parse_version(data["version"])
        except ValueError:
            issues.append(f"version 必须为 SemVer: {data['version']!r}")
    if data.get("spi_version") not in (None, SPI_VERSION):
        issues.append(f"不支持的 spi_version: {data.get('spi_version')}")
    for legacy in ("schema_version", "api_version", "distribution", "capabilities", "vector_overrides", "free"):
        if legacy in data:
            issues.append(f"已废弃字段 {legacy}，请使用 Extension manifest v1 字段")
    provides = data.get("provides")
    if provides is None:
        provides = []
    if not isinstance(provides, list) or any(not isinstance(x, str) or not x.strip() for x in provides):
        issues.append("provides 必须是字符串数组")
        provides = []
    assets = data.get("assets")
    if assets is not None and not isinstance(assets, dict):
        issues.append("assets 必须是对象")
        assets = {}
    families = data.get("families")
    mcp_tools_seen: set[str] = set()
    if not isinstance(families, dict) or not families:
        issues.append("families 必须是非空对象")
    else:
        for family, spec in families.items():
            if not isinstance(family, str) or not family or "." in family:
                issues.append(f"非法命令族名: {family!r}")
            if not isinstance(spec, dict):
                issues.append(f"{family}: 定义必须是对象")
                continue
            cmds = spec.get("commands")
            if not isinstance(cmds, list) or not cmds:
                issues.append(f"{family}: commands 必须是非空数组")
                continue
            seen = set()
            for c in cmds:
                if not isinstance(c, dict) or not isinstance(c.get("name"), str):
                    issues.append(f"{family}: 命令缺少 name")
                    continue
                name = c["name"]
                if name != family and not name.startswith(family + "."):
                    issues.append(f"{family}: 命令 {name} 必须以 {family}. 开头")
                if name in seen:
                    issues.append(f"{family}: 命令重复 {name}")
                seen.add(name)
                if c.get("risk") not in RISKS:
                    issues.append(f"{name}: risk 非法 {c.get('risk')!r}")
                if discovery != "core":
                    tool = c.get("mcp_tool", name.replace(".", "_"))
                    import re as _re
                    if not isinstance(tool, str) or not _re.fullmatch(r"[A-Za-z0-9_-]{1,128}", tool):
                        issues.append(f"{name}: mcp_tool 必须是 1-128 位字母/数字/下划线/连字符")
                    elif tool in mcp_tools_seen:
                        issues.append(f"{name}: mcp_tool 重复 {tool}")
                    else:
                        mcp_tools_seen.add(tool)
    capacities = data.get("capacities")
    if capacities is not None and not isinstance(capacities, dict):
        issues.append("capacities 必须是对象")
    local = data.get("local_families")
    if local is not None and (not isinstance(local, list) or any(not isinstance(x, str) for x in local)):
        issues.append("local_families 必须是字符串数组")
    for family, spec in (families.items() if isinstance(families, dict) else []):
        if not isinstance(spec, dict):
            continue
        for legacy in ("resources",):
            if legacy in spec:
                issues.append(f"{family}: 已废弃字段 {legacy}，请使用 resource_rules")
        rules = spec.get("resource_rules")
        if rules is not None and not isinstance(rules, dict):
            issues.append(f"{family}: resource_rules 必须是对象")
    overrides = data.get("resource_overrides")
    if overrides is not None and not isinstance(overrides, dict):
        issues.append("resource_overrides 必须是对象")
    # Optional extension-level dependencies: requires.extensions[] {id, version?, reason?}.
    requires = data.get("requires")
    if requires is not None:
        if not isinstance(requires, dict):
            issues.append("requires 必须是对象")
        else:
            unknown = sorted(set(requires) - {"extensions"})
            if unknown:
                issues.append(f"requires 不支持字段: {', '.join(unknown)}")
            deps = requires.get("extensions", [])
            if not isinstance(deps, list):
                issues.append("requires.extensions 必须是数组")
            else:
                import re as _re
                seen_dep = set()
                for i, dep in enumerate(deps):
                    if not isinstance(dep, dict):
                        issues.append(f"requires.extensions[{i}] 必须是对象")
                        continue
                    unknown_dep = sorted(set(dep) - {"id", "version", "reason"})
                    if unknown_dep:
                        issues.append(f"requires.extensions[{i}] 不支持字段: {', '.join(unknown_dep)}")
                    did = dep.get("id")
                    if not isinstance(did, str) or not _re.fullmatch(r"[a-z][a-z0-9-]*", did):
                        issues.append(f"requires.extensions[{i}].id 必须匹配 ^[a-z][a-z0-9-]*$")
                    else:
                        if did == data.get("id"):
                            issues.append(f"requires.extensions[{i}] 不能依赖自身: {did}")
                        if did in seen_dep:
                            issues.append(f"requires.extensions 重复依赖: {did}")
                        seen_dep.add(did)
                    if "version" in dep and dep["version"] is not None:
                        if not isinstance(dep["version"], str):
                            issues.append(f"requires.extensions[{i}].version 必须是字符串")
                        else:
                            try:
                                validate_constraint(dep["version"])
                            except ValueError as e:
                                issues.append(f"requires.extensions[{i}].version: {e}")
                    if "reason" in dep and dep["reason"] is not None and not isinstance(dep["reason"], str):
                        issues.append(f"requires.extensions[{i}].reason 必须是字符串")
    if discovery != "core":
        if data.get("runtime") != "mcp":
            issues.append("工具扩展必须声明 runtime='mcp'")
        ep = data.get("entrypoint")
        if not isinstance(ep, dict):
            issues.append("MCP 工具扩展必须声明 entrypoint={transport:'stdio',command:[...]}")
        else:
            if ep.get("transport") != "stdio":
                issues.append("MCP runtime v1 仅支持 entrypoint.transport='stdio'")
            cmd = ep.get("command")
            if not isinstance(cmd, list) or not cmd or any(not isinstance(x, str) or not x for x in cmd):
                issues.append("entrypoint.command 必须是非空字符串 argv 数组")
            timeout = ep.get("timeout_seconds", 60)
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not (0 < timeout <= 3600):
                issues.append("entrypoint.timeout_seconds 必须在 (0,3600] 内")
            limit = ep.get("max_output_bytes", 4 * 1024 * 1024)
            if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
                issues.append("entrypoint.max_output_bytes 必须为正整数")
        hooks = data.get("auth_hooks")
        if hooks is not None:
            if not isinstance(hooks, dict):
                issues.append("auth_hooks 必须是 hook→MCP tool 名对象")
            else:
                for hook, tool_name in hooks.items():
                    if hook not in ("default_site", "sites", "cookie_header", "http_cookies", "prepare_session", "login", "is_blocked", "resolve"):
                        issues.append(f"auth_hooks 不支持 hook: {hook}")
                    if not isinstance(tool_name, str) or not tool_name:
                        issues.append(f"auth_hooks.{hook} 必须是非空 MCP tool 名")
        if data.get("origin") is not None:
            issues.append("已废弃字段 origin；核心扩展由 discovery=core 识别，manifest 不再声明 origin")
    return issues

def _normalized_name(value: str) -> str:
    import re
    return re.sub(r"[-_.]+", "-", value).strip().lower()


def _read_record(path: Path, discovery: str, dist_name: str = "") -> ExtensionRecord | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        _ISSUES.append({"scope": str(path), "code": "extension_manifest_invalid",
                        "message": f"读取/解析 extension.json 失败: {e}"})
        return None
    if not isinstance(data, dict):
        return None
    issues = _validate(data, discovery)
    pid = str(data.get("id") or path.parent.name)
    if dist_name and _normalized_name(dist_name) != _normalized_name(pid):
        issues.append(f"发行包名 {dist_name} 与 extension id {pid} 不一致")
    rec = ExtensionRecord(
        id=pid, manifest=data, root=path.parent, manifest_path=path,
        discovery=discovery, issues=issues,
    )
    return rec


def _env_extension_paths() -> list[Path]:
    raw = os.environ.get("LEDGERLOOM_EXTENSIONS_DIR", "").strip()
    out: list[Path] = []
    for item in raw.split(os.pathsep) if raw else []:
        if not item.strip():
            continue
        base = Path(item).expanduser()
        if base.is_file() and base.name == "extension.json":
            out.append(base)
            continue
        if not base.is_dir():
            continue
        direct = base / "extension.json"
        if direct.is_file():
            out.append(direct)
        if (base / "src").is_dir():
            out.extend(sorted(base.glob("src/*/extension.json")))
        # extension package root, or a directory containing several extensions
        for child in sorted(base.iterdir()) if base.is_dir() else []:
            if child.is_dir() and (child / "extension.json").is_file():
                out.append(child / "extension.json")
            elif child.is_dir() and (child / "src").is_dir():
                out.extend(sorted(child.glob("src/*/extension.json")))
    return out


def _installed_records() -> list[ExtensionRecord]:
    out: list[ExtensionRecord] = []
    try:
        dists = list(importlib.metadata.distributions())
    except Exception:  # noqa: BLE001
        return out
    for dist in dists:
        # All tool/auth wheels are MCP-only and emit no Python entry points.
        # Locate their top-level manifest through dist-info RECORD metadata only.
        try:
            files = list(dist.files or [])
        except Exception:  # noqa: BLE001
            files = []
        for f in files:
            rel = str(f).replace("\\", "/")
            parts = rel.split("/")
            if len(parts) != 2 or parts[1] != "extension.json":
                continue
            try:
                path = Path(str(dist.locate_file(f)))
            except Exception:  # noqa: BLE001
                continue
            if not path.is_file():
                continue
            rec = _read_record(path, "installed", dist_name=dist.metadata.get("Name") or "")
            if rec is not None:
                out.append(rec)
    # LedgerLoom Package 安装器把扩展直接解包到 <version>/extensions-site/<pkg>/，
    # 没有 dist-info。安装态 MCP 扩展进程内再次发现 auth hooks 时也必须能看到它们。
    site = REPO_ROOT / "extensions-site"
    if site.is_dir():
        known = {rec.id for rec in out}
        for path in sorted(site.glob("*/extension.json")):
            if not path.is_file():
                continue
            rec = _read_record(path, "installed")
            if rec is not None and rec.id not in known:
                out.append(rec)
                known.add(rec.id)
    return out


def _dev_records() -> list[ExtensionRecord]:
    out: list[ExtensionRecord] = []
    pkgs = REPO_ROOT / "packages"
    if not (REPO_ROOT / "py").is_dir() or not pkgs.is_dir():
        return out
    for path in sorted(pkgs.glob("*/src/*/extension.json")):
        rec = _read_record(path, "development")
        if rec is not None:
            rec.trusted = True  # only repository-owned source-checkout packages
            out.append(rec)
    return out


def _trusted_ids() -> set[str]:
    ids: set[str] = set()
    for raw in (os.environ.get("LEDGERLOOM_TRUSTED_EXTENSIONS", "") or "").split(","):
        if raw.strip():
            ids.add(raw.strip())
    for base in ledgerloomconfig.candidates():
        p = base / "trusted-extensions.json"
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        vals = data.get("extensions", []) if isinstance(data, dict) else data
        if isinstance(vals, list):
            ids.update(str(x).strip() for x in vals if str(x).strip())
    return ids


def _family_conflicts(records: list[ExtensionRecord]) -> None:
    seen: dict[str, str] = {}
    for rec in records:
        if not rec.enabled:
            continue
        for fam in rec.families():
            if fam in seen and seen[fam] != rec.id:
                rec.issues.append(f"命令族 {fam} 已被 {seen[fam]} 声明")
            else:
                seen[fam] = rec.id


def _base_eligible(rec: ExtensionRecord) -> bool:
    """Own metadata/trust eligibility before dependency resolution or family conflicts."""
    return not rec.issues and (rec.discovery == "core" or rec.trusted)


def _dep_issue(rec: ExtensionRecord, dep_id: str, kind: str, message: str) -> dict:
    return {"scope": f"extension:{rec.id}", "code": "extension_dependency_unmet",
            "kind": kind, "dependency": dep_id, "message": message, "path": str(rec.manifest_path)}


def _propagate_disabled_dependencies(records: list[ExtensionRecord]) -> None:
    """Fail closed transitively: a dependent is disabled if any required extension is disabled."""
    by_id = {r.id: r for r in records}
    changed = True
    while changed:
        changed = False
        for rec in records:
            if not _base_eligible(rec) or rec.dependency_issues:
                continue
            for dep_id, _constraint, _reason in rec.dependencies():
                target = by_id.get(dep_id)
                if target is not None and not target.enabled:
                    rec.dependency_issues.append(_dep_issue(
                        rec, dep_id, "disabled",
                        f"依赖扩展 {dep_id} 未启用（trust/元数据/自身依赖或命令族冲突未满足）"))
                    changed = True
                    break


def _resolve_dependencies(records: list[ExtensionRecord]) -> None:
    """Validate requires.extensions: missing, disabled/untrusted, version mismatch and cycles.

    Dependency failures are fail-closed and attached to the dependent record, so it is not
    exposed through catalog/family lookup/runtime loading. Transitive dependents are disabled too.
    """
    by_id = {r.id: r for r in records}
    for rec in records:
        rec.dependency_issues.clear()
    base = {r.id: _base_eligible(r) for r in records}
    edges: dict[str, list[str]] = {}
    for rec in records:
        if not base[rec.id]:
            continue
        edges[rec.id] = []
        for dep_id, constraint, _reason in rec.dependencies():
            target = by_id.get(dep_id)
            if target is None:
                rec.dependency_issues.append(_dep_issue(
                    rec, dep_id, "missing", f"缺少依赖扩展 {dep_id}（需要安装、显式信任并启用）"))
                continue
            if not base[dep_id]:
                rec.dependency_issues.append(_dep_issue(
                    rec, dep_id, "disabled",
                    f"依赖扩展 {dep_id} 未启用或元数据无效（需要显式信任且 manifest 合法）"))
                continue
            try:
                ok = satisfies(str(target.manifest.get("version") or ""), constraint or "*")
            except ValueError as e:
                rec.dependency_issues.append(_dep_issue(rec, dep_id, "version_invalid", f"依赖 {dep_id} 版本约束无效: {e}"))
                continue
            if not ok:
                rec.dependency_issues.append(_dep_issue(
                    rec, dep_id, "version_mismatch",
                    f"依赖扩展 {dep_id} 版本 {target.manifest.get('version')} 不满足约束 {constraint!r}"))
                continue
            edges[rec.id].append(dep_id)

    # Detect cycles among otherwise eligible dependency edges.
    state: dict[str, int] = {}
    stack: list[str] = []

    def dfs(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in edges.get(node, []):
            if state.get(nxt, 0) == 0:
                dfs(nxt)
            elif state.get(nxt) == 1:
                idx = stack.index(nxt)
                cycle = stack[idx:] + [nxt]
                for member in stack[idx:]:
                    rec = by_id[member]
                    if not any(x.get("kind") == "cycle" for x in rec.dependency_issues):
                        rec.dependency_issues.append(_dep_issue(
                            rec, nxt, "cycle", "扩展依赖环: " + " -> ".join(cycle)))
        stack.pop()
        state[node] = 2

    for rec_id in sorted(edges):
        if state.get(rec_id, 0) == 0:
            dfs(rec_id)
    _propagate_disabled_dependencies(records)


def reload() -> list[ExtensionRecord]:
    global _CACHE, _ISSUES
    _CACHE = None
    _ISSUES = []
    records: list[ExtensionRecord] = []
    # Installer convention: optional wheels live next to the core in this
    # version's extensions-site/ and expose standard package metadata.
    site = REPO_ROOT / "extensions-site"
    if site.is_dir() and str(site) not in sys.path:
        sys.path.insert(0, str(site))
    # Explicit env paths override same-id extensions discovered elsewhere.
    core_only = os.environ.get("LEDGERLOOM_CORE_ONLY", "").strip() in ("1", "true", "yes")
    env_recs = [] if core_only else [r for p in _env_extension_paths() if (r := _read_record(p, "explicit")) is not None]
    installed = [] if core_only else _installed_records()
    dev = [] if core_only else _dev_records()
    core = _read_record(PKG_CONFIG / "extension.json", "core")
    if core is not None:
        core.trusted = True
        records.append(core)
    trusted = set() if core_only else _trusted_ids()
    override_ids = {r.id for r in env_recs}
    for rec in env_recs + installed + dev:
        if rec.id in override_ids and rec.discovery != "explicit":
            continue
        if any(x.id == rec.id for x in records):
            continue
        if rec.id in trusted:
            rec.trusted = True
        records.append(rec)
    # Parse errors were accumulated in the first pass; rebuild cleanly in case
    # an invalid duplicate file was read more than once.
    _resolve_dependencies(records)
    _family_conflicts(records)
    _propagate_disabled_dependencies(records)
    _CACHE = records
    return records


def records() -> list[ExtensionRecord]:
    return _CACHE if _CACHE is not None else reload()


def issues() -> list[dict]:
    recs = records()
    out = list(_ISSUES)
    for r in recs:
        for msg in r.issues:
            out.append({"scope": f"extension:{r.id}", "code": "extension_invalid",
                        "message": msg, "path": str(r.manifest_path)})
        out.extend(r.dependency_issues)
        if r.discovery not in ("core", "development") and not r.trusted and not r.issues:
            out.append({"scope": f"extension:{r.id}", "code": "extension_not_trusted",
                        "message": "扩展包未显式启用；加入 LEDGERLOOM_TRUSTED_EXTENSIONS 或 config/trusted-extensions.json",
                        "path": str(r.manifest_path)})
    return out


def enabled_records() -> list[ExtensionRecord]:
    return [r for r in records() if r.enabled]


def record_for_family(family: str) -> ExtensionRecord | None:
    for rec in enabled_records():
        if rec.discovery != "core" and family in rec.families():
            return rec
    return None


def record_by_id(pid: str) -> ExtensionRecord | None:
    return next((r for r in records() if r.id == pid), None)


def command_id(pid: str, name: str) -> str:
    return f"spec/{pid}/{name}"


def manifest_entries(rec: ExtensionRecord, origin: str = "") -> list[dict]:
    """Flatten extension.json into catalog entries without importing code."""
    out: list[dict] = []
    tags_base = dict(rec.manifest.get("tags") or {})
    for family, spec in rec.families().items():
        for cmd in spec.get("commands") or []:
            tags = dict(tags_base)
            tags.update(cmd.get("tags") or {})
            tags["preset"] = bool(spec.get("preset", rec.manifest.get("preset", False)))
            tags.setdefault("risk", cmd.get("risk", "unknown"))
            tags.setdefault("stability", cmd.get("stability", rec.manifest.get("stability", "stable")))
            out.append({
                "id": command_id(rec.id, cmd["name"]),
                "kind": "command", "category": "spec", "group": rec.id,
                "family": family, "subcommand": cmd["name"].split(".", 1)[1] if "." in cmd["name"] else "",
                "name": cmd["name"], "summary": cmd.get("summary", ""),
                "origin": origin or ("builtin" if rec.discovery == "core" else "extension"),
                "preset": bool(tags.get("preset", False)), "risk": tags.get("risk", "unknown"),
                "spec_version": str(rec.manifest.get("spi_version", SPI_VERSION)), "tags": tags,
                "extension": rec.id,
                **({"input_schema": cmd["input_schema"]} if isinstance(cmd.get("input_schema"), dict) else {}),
            })
    return out


def command_meta(family: str, command: str) -> dict | None:
    for rec in enabled_records():
        spec = rec.families().get(family)
        if not spec:
            continue
        full = f"{family}.{command}" if command else family
        for cmd in spec.get("commands") or []:
            if cmd.get("name") in (full, command, family):
                return {"extension": rec, "family": spec, "command": cmd,
                        "resource_rule": (spec.get("resource_rules") or {}).get(cmd["name"]) or {}}
    return None


def _merge_unique(base: list, extra: list) -> list:
    out = list(base)
    for x in extra or []:
        if x not in out:
            out.append(x)
    return out


def resource_shards() -> list[dict]:
    """Translate extension manifest vocabulary into the core resource engine shards."""
    shards: list[dict] = []
    for rec in enabled_records():
        if rec.discovery == "core":
            continue
        shard: dict = {"resources": {}, "commands": {},
                       "free": list(rec.manifest.get("local_families") or []),
                       "quota": dict(rec.manifest.get("quota") or {})}
        for family, spec in rec.families().items():
            rules = spec.get("resource_rules") or {}
            if rules:
                shard["commands"][family] = dict(rules)
        # Extension-level concurrency capacities / quotas.
        for k, v in (rec.manifest.get("capacities") or {}).items():
            shard["resources"][k] = v
        assets = rec.manifest.get("assets") or {}
        rp = assets.get("resources")
        if rp:
            p = rec.root / rp
            if p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    shard["resources"].update(data.get("capacities") or {})
                    for fam, cmds in (data.get("resource_rules") or {}).items():
                        shard["commands"].setdefault(fam, {}).update(cmds or {})
                    shard["free"] = _merge_unique(shard["free"], data.get("local_families") or [])
                except (OSError, ValueError):
                    pass
        shards.append(shard)
    return shards

def family_resource(family: str, command: str) -> dict:
    meta = command_meta(family, command)
    return dict((meta or {}).get("resource_rule") or {})


def resource_override(family: str, command: str = "") -> dict:
    """Declarative dynamic resource needs contributed by an enabled extension."""
    for rec in enabled_records():
        if rec.discovery == "core":
            continue
        rules = rec.manifest.get("resource_overrides") or {}
        fam = rules.get(family)
        if not isinstance(fam, dict):
            continue
        hit = fam.get(command) if command else None
        if hit is None:
            hit = fam.get("*")
        if hit is not None:
            return dict(hit)
    return {}


def pool_target_for(family: str) -> str:
    for rec in enabled_records():
        spec = rec.families().get(family)
        if spec:
            return str(spec.get("pool_target") or (rec.manifest.get("pool_targets") or {}).get(family) or family)
    return ""


def asset_dirs(kind: str) -> list[Path]:
    """Return existing asset roots for enabled extensions and the core."""
    key = {"page-profiles": "page_profiles", "page_profiles": "page_profiles",
           "functions": "functions"}.get(kind, kind)
    out: list[Path] = []
    # Workspace/core configuration keeps highest priority.
    for base in ledgerloomconfig.candidates():
        p = base / kind
        if p.is_dir():
            out.append(p)
            break
    for rec in enabled_records():
        if rec.discovery == "core":
            continue
        rel = (rec.manifest.get("assets") or {}).get(key)
        if rel:
            p = rec.root / rel
            if p.is_dir() and p not in out:
                out.append(p)
    pkg = ledgerloomconfig.PKG_CONFIG / kind
    if pkg.is_dir() and pkg not in out:
        out.append(pkg)
    return out


def help_assets() -> list[tuple[Path, dict]]:
    """Return (root, registry) pairs; core first, then enabled extensions."""
    out: list[tuple[Path, dict]] = []
    core_file = PKG_CONFIG / "help.json"
    if core_file.is_file():
        try:
            out.append((PKG_CONFIG.parent, json.loads(core_file.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            pass
    for rec in enabled_records():
        if rec.discovery == "core":
            continue
        rel = (rec.manifest.get("assets") or {}).get("help")
        if not rel:
            continue
        p = rec.root / rel
        if p.is_file():
            try:
                out.append((rec.root, json.loads(p.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                pass
    return out
