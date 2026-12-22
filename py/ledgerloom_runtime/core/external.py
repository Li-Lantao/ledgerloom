# -*- coding: utf-8 -*-
"""External Integration registry: registration-only entries for community MCP servers and Skills.

Naming/boundary:
- LedgerLoom Runtime Extension: compliant managed package (extension.json + MCP runtime + governance).
- External Integration: a community MCP server or Skill source registered by entry only.

This module NEVER launches an MCP server, never executes Skill scripts, never adds
spec commands/catalog entries or Extension dependencies, and never treats registration
as execution approval. Runtime integration is intentionally outside this registry.
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from core import ledgerloomconfig
from core.frontmatter import parse_skill_md

SCHEMA_VERSION = 1
REGISTRY_FILENAME = "external-integrations.json"
REGISTRATION = "external-integration"
MODE = "registration-only"
ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TOP_KEYS = {"schema_version", "integrations"}
RECORD_KEYS = {"id", "name", "description", "kind", "source", "entry"}
SOURCE_KEYS = {"origin", "ref", "version", "registry", "url"}
MCP_ENTRY_KEYS = {"transport", "command", "cwd", "env"}
SKILL_ENTRY_KEYS = {"path"}


def registry_path() -> Path:
    """Write/read the registration file under LG_CONFIG or workspace config."""
    explicit = os.environ.get("LG_CONFIG", "").strip()
    base = Path(explicit).expanduser() if explicit else ledgerloomconfig.workspace() / "config"
    return base / REGISTRY_FILENAME


def _issue(code: str, message: str, *, id: str = "", path: str = "") -> dict:
    out = {"code": code, "message": message}
    if id:
        out["id"] = id
    if path:
        out["path"] = path
    return out


def _empty() -> dict:
    return {"schema_version": SCHEMA_VERSION, "integrations": []}


def _skill_files(path_value: str, registry_file: Path) -> list[Path]:
    raw = Path(path_value).expanduser()
    p = raw if raw.is_absolute() else registry_file.parent / raw
    try:
        p = p.resolve()
    except OSError:
        return []
    if p.is_file():
        return [p] if p.name == "SKILL.md" else []
    if not p.is_dir():
        return []
    direct = p / "SKILL.md"
    if direct.is_file():
        return [direct]
    return sorted(p.glob("skills/*/SKILL.md"))


def _derive_skill(entry: dict, registry_file: Path) -> dict:
    """Read-only Skill metadata inventory; never imports/executes Skill scripts."""
    files = _skill_files(str(entry.get("path") or ""), registry_file)
    skills = []
    for md in files:
        meta, body, issues = parse_skill_md(md)
        name = meta.get("name") if isinstance(meta.get("name"), str) and meta["name"] else md.parent.name
        desc = meta.get("description") if isinstance(meta.get("description"), str) else ""
        if not desc:
            for line in body.splitlines():
                s = line.strip()
                if s and not s.startswith(("#", "-", "|", ">")):
                    desc = s[:200]
                    break
        skills.append({"name": name, "description": desc, "path": str(md), "metadata_issues": issues})
    return {"available": bool(files), "skill_count": len(skills), "skills": skills}


def _validate_record(rec: Any, registry_file: Path) -> list[dict]:
    issues: list[dict] = []
    if not isinstance(rec, dict):
        return [_issue("invalid_record", "integration 必须是对象")]
    rid = str(rec.get("id") or "")
    if not ID_RE.fullmatch(rid):
        issues.append(_issue("invalid_id", "id 必须匹配 ^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$"))
    for key in sorted(set(rec) - RECORD_KEYS):
        issues.append(_issue("unknown_field", f"{rid}: 不支持的顶层字段 {key}", id=rid))
    for key in ("id", "name", "kind", "source", "entry"):
        if key not in rec:
            issues.append(_issue("missing_field", f"{rid}: 缺少字段 {key}", id=rid))
    if "name" in rec and (not isinstance(rec.get("name"), str) or not rec["name"].strip()):
        issues.append(_issue("invalid_name", f"{rid}: name 必须是非空字符串", id=rid))
    if "description" in rec and not isinstance(rec.get("description"), str):
        issues.append(_issue("invalid_description", f"{rid}: description 必须是字符串", id=rid))
    kind = rec.get("kind")
    if kind not in ("mcp", "skill"):
        issues.append(_issue("invalid_kind", f"{rid}: kind 必须为 mcp 或 skill", id=rid))
    source = rec.get("source")
    if not isinstance(source, dict):
        if "source" in rec:
            issues.append(_issue("invalid_source", f"{rid}: source 必须是对象", id=rid))
    else:
        for key in sorted(set(source) - SOURCE_KEYS):
            issues.append(_issue("invalid_source", f"{rid}: source 不支持字段 {key}", id=rid))
        if source.get("origin", "external") != "external":
            issues.append(_issue("invalid_source", f"{rid}: source.origin 必须为 external", id=rid))
        if not isinstance(source.get("ref"), str) or not source["ref"].strip():
            issues.append(_issue("invalid_source", f"{rid}: source.ref 必须是非空来源标识", id=rid))
        for key in ("version", "registry", "url"):
            if key in source and (not isinstance(source[key], str)):
                issues.append(_issue("invalid_source", f"{rid}: source.{key} 必须是字符串", id=rid))
    entry = rec.get("entry")
    if not isinstance(entry, dict):
        if "entry" in rec:
            issues.append(_issue("invalid_entry", f"{rid}: entry 必须是对象", id=rid))
        return issues
    if kind == "mcp":
        for key in sorted(set(entry) - MCP_ENTRY_KEYS):
            issues.append(_issue("invalid_entry", f"{rid}: MCP entry 不支持字段 {key}", id=rid))
        if entry.get("transport") != "stdio":
            issues.append(_issue("invalid_entry", f"{rid}: MCP 入口 v1 仅登记 transport=stdio", id=rid))
        cmd = entry.get("command")
        if not isinstance(cmd, list) or not cmd or any(not isinstance(x, str) or not x for x in cmd):
            issues.append(_issue("invalid_entry", f"{rid}: MCP entry.command 必须是非空 argv 字符串数组", id=rid))
        if "cwd" in entry and not isinstance(entry["cwd"], str):
            issues.append(_issue("invalid_entry", f"{rid}: MCP entry.cwd 必须是字符串", id=rid))
        env = entry.get("env")
        if env is not None:
            if not isinstance(env, dict):
                issues.append(_issue("invalid_entry", f"{rid}: MCP entry.env 必须是对象", id=rid))
            else:
                for k, v in env.items():
                    if not isinstance(k, str) or not ENV_RE.fullmatch(k):
                        issues.append(_issue("invalid_entry", f"{rid}: MCP entry.env 非法变量名 {k!r}", id=rid))
                    if not isinstance(v, str):
                        issues.append(_issue("invalid_entry", f"{rid}: MCP entry.env.{k} 必须是字符串", id=rid))
    elif kind == "skill":
        for key in sorted(set(entry) - SKILL_ENTRY_KEYS):
            issues.append(_issue("invalid_entry", f"{rid}: Skill entry 不支持字段 {key}", id=rid))
        path = entry.get("path")
        if not isinstance(path, str) or not path.strip():
            issues.append(_issue("invalid_entry", f"{rid}: Skill entry.path 必须是非空路径", id=rid))
        elif not _skill_files(path, registry_file):
            issues.append(_issue("skill_path_invalid", f"{rid}: Skill 路径不存在或未发现 SKILL.md: {path}", id=rid, path=path))
    return issues


def load_registry(path: Path | None = None) -> tuple[dict, list[dict]]:
    p = Path(path) if path is not None else registry_path()
    if not p.is_file():
        return _empty(), []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _empty(), [_issue("registry_invalid", f"无法读取外部接入注册表 {p}: {e}", path=str(p))]
    if not isinstance(raw, dict):
        return _empty(), [_issue("registry_invalid", "注册表根必须是对象", path=str(p))]
    issues: list[dict] = []
    for key in sorted(set(raw) - TOP_KEYS):
        issues.append(_issue("registry_invalid", f"注册表不支持顶层字段 {key}", path=str(p)))
    if raw.get("schema_version") != SCHEMA_VERSION:
        issues.append(_issue("registry_invalid", "外部接入注册表 schema_version 必须为 1", path=str(p)))
    items = raw.get("integrations")
    if not isinstance(items, list):
        issues.append(_issue("registry_invalid", "integrations 必须是数组", path=str(p)))
        items = []
    seen: set[str] = set()
    for i, rec in enumerate(items):
        rec_issues = _validate_record(rec, p)
        rid = str(rec.get("id") or "") if isinstance(rec, dict) else ""
        if rid:
            if rid in seen:
                rec_issues.append(_issue("duplicate_id", f"外部接入 id 重复: {rid}", id=rid))
            seen.add(rid)
        issues.extend(rec_issues)
    return {"schema_version": SCHEMA_VERSION, "integrations": copy.deepcopy(items)}, issues


def _save_registry(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = {"schema_version": SCHEMA_VERSION,
               "integrations": sorted(data.get("integrations") or [], key=lambda r: str(r.get("id") or ""))}
    fd, tmp = tempfile.mkstemp(prefix=".external-integrations-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(ordered, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_integration(record: dict, *, force: bool = False, path: Path | None = None) -> tuple[dict | None, list[dict]]:
    p = Path(path) if path is not None else registry_path()
    data, issues = load_registry(p)
    if issues:
        return None, issues
    incoming = copy.deepcopy(record)
    incoming.setdefault("name", incoming.get("id", ""))
    incoming.setdefault("description", "")
    source = incoming.get("source")
    if isinstance(source, dict):
        source.setdefault("origin", "external")
    issues = _validate_record(incoming, p)
    if issues:
        return None, issues
    items = data["integrations"]
    idx = next((i for i, x in enumerate(items) if isinstance(x, dict) and x.get("id") == incoming["id"]), -1)
    if idx >= 0 and not force:
        return None, [_issue("already_registered", f"外部接入已登记: {incoming['id']}；使用 --force 更新入口", id=incoming["id"])]
    if idx >= 0:
        items[idx] = incoming
    else:
        items.append(incoming)
    _save_registry(data, p)
    return copy.deepcopy(incoming), []


def remove_integration(id: str, *, path: Path | None = None) -> tuple[dict | None, list[dict]]:
    p = Path(path) if path is not None else registry_path()
    if not ID_RE.fullmatch(id or ""):
        return None, [_issue("invalid_id", f"非法外部接入 id: {id!r}")]
    data, issues = load_registry(p)
    if issues:
        return None, issues
    for i, rec in enumerate(data["integrations"]):
        if isinstance(rec, dict) and rec.get("id") == id:
            removed = data["integrations"].pop(i)
            _save_registry(data, p)
            return removed, []
    return None, [_issue("not_registered", f"未登记外部接入: {id}", id=id)]


def _present(rec: dict, registry_file: Path) -> dict:
    out = copy.deepcopy(rec)
    out["registration"] = REGISTRATION
    out["mode"] = MODE
    if rec.get("kind") == "skill" and isinstance(rec.get("entry"), dict):
        out["inspection"] = _derive_skill(rec["entry"], registry_file)
    return out


def list_integrations(kind: str = "", *, path: Path | None = None) -> tuple[list[dict], list[dict]]:
    p = Path(path) if path is not None else registry_path()
    data, issues = load_registry(p)
    items = [_present(r, p) for r in data["integrations"] if isinstance(r, dict) and (not kind or r.get("kind") == kind)]
    return items, issues


def show_integration(id: str, *, path: Path | None = None) -> tuple[dict | None, list[dict]]:
    p = Path(path) if path is not None else registry_path()
    data, issues = load_registry(p)
    for rec in data["integrations"]:
        if isinstance(rec, dict) and rec.get("id") == id:
            return _present(rec, p), issues
    return None, issues or [_issue("not_registered", f"未登记外部接入: {id}", id=id)]


def validate_registry(*, path: Path | None = None) -> dict:
    p = Path(path) if path is not None else registry_path()
    data, issues = load_registry(p)
    items = [_present(r, p) for r in data["integrations"] if isinstance(r, dict)]
    return {"ok": not issues, "path": str(p), "count": len(items), "kinds": {k: sum(1 for r in items if r.get("kind") == k) for k in ("mcp", "skill")},
            "mode": MODE, "issues": issues}
