# -*- coding: utf-8 -*-
"""Minimal SemVer 2.0 comparison and range checks for Extension dependencies.

Supported range clauses (AND by whitespace/comma, OR by ``||``):
  exact "1.2.3" / "=1.2.3" / "==1.2.3", "!=1.2.3"
  ">=", "<=", ">", "<"
  caret "^1.2.3" (compatible major) / tilde "~1.2.3" (compatible minor)
  "*" or empty constraint (any valid version)
"""
from __future__ import annotations

import re
from typing import Iterable

_VER_RE = re.compile(
    r"^v?(?P<core>\d+\.\d+\.\d+)(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_CLAUSE_RE = re.compile(
    r"^(?P<op>>=|<=|==|!=|>|<|=|\^|~)?(?P<ver>v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$"
)


def parse_version(value: str) -> tuple[tuple[int, int, int], tuple[tuple[int, object], ...] | None]:
    if not isinstance(value, str):
        raise ValueError("version 必须是字符串")
    m = _VER_RE.match(value.strip())
    if not m:
        raise ValueError(f"非法 SemVer 版本: {value!r}")
    core = tuple(int(x) for x in m.group("core").split("."))
    pre = m.group("pre")
    if pre is None:
        return core, None
    parts = []
    for ident in pre.split("."):
        if not ident:
            raise ValueError(f"非法 SemVer 预发布标识: {value!r}")
        parts.append((0, int(ident)) if ident.isdigit() else (1, ident))
    return core, tuple(parts)


def compare_versions(a: str, b: str) -> int:
    ca, pa = parse_version(a)
    cb, pb = parse_version(b)
    if ca != cb:
        return -1 if ca < cb else 1
    if pa == pb:
        return 0
    if pa is None:
        return 1  # release > prerelease
    if pb is None:
        return -1
    for xa, xb in zip(pa, pb):
        if xa == xb:
            continue
        # numeric identifiers (0) always have lower precedence than alphanumeric (1)
        return -1 if xa < xb else 1
    if len(pa) == len(pb):
        return 0
    return -1 if len(pa) < len(pb) else 1


def _bump(core: tuple[int, int, int], which: str) -> str:
    major, minor, patch = core
    if which == "major":
        return f"{major + 1}.0.0"
    if which == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def _match_clause(version: str, clause: str) -> bool:
    clause = clause.strip()
    if clause in ("", "*"):
        return True
    m = _CLAUSE_RE.match(clause)
    if not m:
        raise ValueError(f"非法版本约束: {clause!r}")
    op = m.group("op") or "=="
    target = m.group("ver")
    c = compare_versions(version, target)
    if op in ("=", "=="):
        return c == 0
    if op == "!=":
        return c != 0
    if op == ">=":
        return c >= 0
    if op == "<=":
        return c <= 0
    if op == ">":
        return c > 0
    if op == "<":
        return c < 0
    if op in ("^", "~"):
        if c < 0:
            return False
        core, _ = parse_version(target)
        if op == "^":
            upper = _bump(core, "major" if core[0] > 0 else ("minor" if core[1] > 0 else "patch"))
        else:
            upper = _bump(core, "minor")
        return compare_versions(version, upper) < 0
    return False


def validate_constraint(constraint: str | None) -> None:
    if constraint is None or not str(constraint).strip() or str(constraint).strip() == "*":
        return
    for alternative in str(constraint).split("||"):
        clauses = [c for c in re.split(r"[\s,]+", alternative.strip()) if c]
        if not clauses:
            raise ValueError(f"非法版本约束: {constraint!r}")
        for clause in clauses:
            if not _CLAUSE_RE.match(clause) and clause not in ("*",):
                raise ValueError(f"非法版本约束: {constraint!r}")
            if clause != "*":
                parse_version(_CLAUSE_RE.match(clause).group("ver"))


def satisfies(version: str, constraint: str | None) -> bool:
    """Return whether version satisfies a SemVer range; invalid input raises ValueError."""
    parse_version(version)
    validate_constraint(constraint)
    if constraint is None or not str(constraint).strip() or str(constraint).strip() == "*":
        return True
    for alternative in str(constraint).split("||"):
        clauses = [c for c in re.split(r"[\s,]+", alternative.strip()) if c]
        if clauses and all(_match_clause(version, c) for c in clauses):
            return True
    return False
