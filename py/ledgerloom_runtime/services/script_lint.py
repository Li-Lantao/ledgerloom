# -*- coding: utf-8 -*-
"""需求脚本静态体检：断链引用、裸会话、固定等待、ONE-OFF 标记。

动机：bf91f69 删掉 vrs_cabin_ops.new_session/login 后，7 个 run_*.py 静默坏了 8 天；
12-04 把 web_login 移进 adapters 后，两个页面脚本一跑就 ModuleNotFoundError。
这类问题不需要跑页面就能发现，应该在提交前拦住。
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from contracts import Result

LEVEL_ERROR = "error"
LEVEL_WARN = "warn"
LEVEL_INFO = "info"


def _top_level_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                names.add(a.asname or a.name.split(".")[0])
    return names


def _has_toplevel_exec(tree: ast.AST) -> bool:
    """模块顶层是否有“可执行语句”（排除导入/定义/常量赋值/__main__ 守卫）。"""
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef,
                             ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Assign):
            continue
        if isinstance(node, ast.If):
            # if __name__ == "__main__": 不算
            test = node.test
            if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
                    and test.left.id == "__name__"):
                continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # docstring / 注释
        return True
    return False


def _local_modules(path: Path) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for p in path.parent.glob("*.py"):
        if p == path:
            continue
        try:
            out[p.stem] = _top_level_names(ast.parse(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    return out


def lint_file(path: Path, *, max_waits: int = 0) -> list[dict]:
    findings: list[dict] = []
    src = path.read_text(encoding="utf-8", errors="ignore")
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [{"level": LEVEL_ERROR, "rule": "syntax", "line": e.lineno or 0,
                 "message": f"语法错误: {e.msg}"}]

    local = _local_modules(path)
    # 本地模块别名：import x as O / import x / from x import y
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                base = a.name.split(".")[0]
                if base in local:
                    aliases[a.asname or base] = base
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            mod = aliases.get(node.value.id)
            if mod and node.attr not in local[mod]:
                findings.append({"level": LEVEL_ERROR, "rule": "broken-ref",
                                 "line": getattr(node, "lineno", 0),
                                 "message": f"{node.value.id}.{node.attr} 在 {mod}.py 里不存在"
                                            f"（重构删了实现但调用方没跟）"})
            if mod and node.attr.startswith("_"):
                findings.append({"level": LEVEL_WARN, "rule": "private-ref",
                                 "line": getattr(node, "lineno", 0),
                                 "message": f"调用了 {mod} 的私有符号 {node.attr}"})

    # 固定等待（ONE-OFF 快照脚本只提示，不告警）
    oneoff = "ONE-OFF" in src
    waits = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "wait_for_timeout"]
    if len(waits) > max_waits:
        findings.append({"level": LEVEL_INFO if oneoff else LEVEL_WARN,
                         "rule": "fixed-wait", "line": waits[0].lineno,
                         "message": f"{len(waits)} 处 wait_for_timeout（上限 {max_waits}）"
                                    + ("（ONE-OFF 快照脚本，豁免）" if oneoff else
                                       "；改用 wait_for_selector/expect_response/轮询条件")})

    # 裸会话（自建 playwright，不走 pageops）
    if re.search(r"from\s+playwright\.sync_api\s+import\s+sync_playwright", src):
        findings.append({"level": LEVEL_INFO if oneoff else LEVEL_WARN,
                         "rule": "raw-playwright", "line": 1,
                         "message": "自建 sync_playwright 会话；可复用脚本应走 pageops.PageSession"
                                    + ("（已标 ONE-OFF）" if oneoff else "（未标 ONE-OFF）")})

    # 命名规范（需求侧四类后缀）
    fname = path.name
    is_lib_name = fname.endswith(LIB_SUFFIXES)
    is_cli_name = fname.endswith(CLI_SUFFIXES)
    is_oneoff_name = fname.startswith(ONEOFF_PREFIXES) or fname.endswith(ONEOFF_PARTS)
    has_main = '__main__' in src
    if is_lib_name and has_main:
        findings.append({"level": LEVEL_ERROR, "rule": "lib-with-main", "line": 1,
                         "message": f"{fname} 是需求库（_lib），不应有 __main__ CLI；"
                                    f"CLI 请放 *_ops.py 或直接用 ledgerloom_runtime 命令"})
    if is_cli_name and not has_main:
        findings.append({"level": LEVEL_WARN, "rule": "cli-without-main", "line": 1,
                         "message": f"{fname} 是 CLI 壳（_ops），但没有 __main__"})
    if is_oneoff_name and not oneoff:
        findings.append({"level": LEVEL_WARN, "rule": "oneoff-no-mark", "line": 1,
                         "message": f"{fname} 命名属于一次性脚本，应加 # ONE-OFF 标记"})
    is_library = not has_main and not _has_toplevel_exec(tree)
    if not (is_lib_name or is_cli_name or is_oneoff_name) and is_library:
        # 没有 __main__ 的就是库，应该叫 *_lib.py；入口脚本（有 __main__+argparse）不限名
        findings.append({"level": LEVEL_INFO, "rule": "lib-no-suffix", "line": 1,
                         "message": f"{fname} 没有 __main__（是库），建议改名 * _lib.py"})

    # 已迁移但未声明 attach
    if "PageSession(" in src and "--page-session" not in src and "attach(" not in src:
        findings.append({"level": LEVEL_INFO, "rule": "no-attach", "line": 1,
                         "message": "用 PageSession 但没提供 --page-session/attach，agent 无法接管"})
    return findings


CONFIG_SCHEMA = "urn:ledgerloom:requirement-config:v1"
CONFIG_KEYS = {"$schema", "schema_version", "purpose", "env", "paths", "defaults", "cases", "domain"}


def lint_config(path: Path) -> list[dict]:
    """需求配置体检：统一信封（$schema/schema_version/purpose + 标准分区）。"""
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return [{"level": LEVEL_ERROR, "rule": "config-json", "line": 1,
                 "message": f"JSON 解析失败: {e}"}]
    out = []
    if cfg.get("$schema") != CONFIG_SCHEMA:
        out.append({"level": LEVEL_ERROR, "rule": "config-schema", "line": 1,
                    "message": f"$schema 应为 {CONFIG_SCHEMA!r}"})
    if cfg.get("schema_version") != 1:
        out.append({"level": LEVEL_ERROR, "rule": "config-version", "line": 1,
                    "message": "schema_version 应为 1"})
    if not str(cfg.get("purpose") or "").strip():
        out.append({"level": LEVEL_ERROR, "rule": "config-purpose", "line": 1,
                    "message": "缺 purpose（这份配置给哪个脚本、解决什么问题）"})
    extra = set(cfg) - CONFIG_KEYS
    if extra:
        out.append({"level": LEVEL_ERROR, "rule": "config-keys", "line": 1,
                    "message": f"未知顶层键 {sorted(extra)}；只允许 {sorted(CONFIG_KEYS)}"})
    for k in ("env", "paths", "defaults", "domain"):
        if k in cfg and not isinstance(cfg[k], dict):
            out.append({"level": LEVEL_ERROR, "rule": "config-type", "line": 1,
                        "message": f"{k} 应为对象"})
    if "cases" in cfg and not isinstance(cfg["cases"], (list, dict)):
        out.append({"level": LEVEL_ERROR, "rule": "config-type", "line": 1,
                    "message": "cases 应为数组或对象"})
    return out


def run_configs(root: str, *, include_archive: bool = False) -> Result:
    base = Path(root).expanduser()
    if not base.is_dir():
        return Result.failed("lint.configs", error={"kind": "usage", "message": f"目录不存在: {root}"})
    files = [p for p in sorted(base.glob("**/config/*.json"))
             if include_archive or not any(x in p.parts for x in ARCHIVE_PARTS)]
    findings = []
    for p in files:
        for f in lint_config(p):
            findings.append({"path": str(p), **f})
    counts = {lvl: sum(1 for f in findings if f["level"] == lvl)
              for lvl in (LEVEL_ERROR, LEVEL_WARN, LEVEL_INFO)}
    data = {"root": str(base), "files": len(files), "summary": counts, "findings": findings}
    if counts[LEVEL_ERROR]:
        return Result.failed("lint.configs", data=data,
                             error={"kind": "lint", "message": f"{counts[LEVEL_ERROR]} 个错误"})
    return Result.completed("lint.configs", data=data)


ARCHIVE_PARTS = ("执行记录", "archive", "_审计")

# 需求侧四类后缀（2026-12-10 定稿）
LIB_SUFFIXES = ("_lib.py",)
CLI_SUFFIXES = ("_ops.py",)
ONEOFF_PREFIXES = ("run_",)
ONEOFF_PARTS = ("_probe.py",)  # *_shot.py 是可复用的留证脚本，不算一次性


def run(root: str, *, max_waits: int = 0, only: str = "",
        include_archive: bool = False) -> Result:
    base = Path(root).expanduser()
    if not base.is_dir():
        return Result.failed("lint.scripts", error={"kind": "usage", "message": f"目录不存在: {root}"})
    pattern = f"**/{only}" if only else "**/*.py"
    files = [p for p in sorted(base.glob(pattern))
             if "__pycache__" not in p.parts
             and (include_archive or not any(x in p.parts for x in ARCHIVE_PARTS))]
    findings = []
    for p in files:
        for f in lint_file(p, max_waits=max_waits):
            findings.append({"path": str(p), **f})
    counts = {lvl: sum(1 for f in findings if f["level"] == lvl)
              for lvl in (LEVEL_ERROR, LEVEL_WARN, LEVEL_INFO)}
    data = {"root": str(base), "files": len(files), "summary": counts,
            "archiveSkipped": not include_archive, "findings": findings}
    if counts[LEVEL_ERROR]:
        return Result.failed("lint.scripts", data=data,
                             error={"kind": "lint", "message": f"{counts[LEVEL_ERROR]} 个错误"})
    return Result.completed("lint.scripts", data=data,
                            warnings=[f"{counts[LEVEL_WARN]} 个警告"] if counts[LEVEL_WARN] else [])
