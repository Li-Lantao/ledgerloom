# -*- coding: utf-8 -*-
"""受管脚本执行：环境注入 + 超时 + 证据 + 可复跑。

“受管”指每次运行都留一份能复跑的现场：
    argv / 脚本 sha256 / ledgerloom_runtime 版本 / 两个仓的 HEAD / stdout / stderr / 解析出的结果 JSON / 退出码 / 耗时

证据目录：
    --evidence-dir 指定优先；否则脚本在 projects/<批次>/<需求>/ 下时写 <需求>/var/runs/<stamp-脚本名>/，
    其余写 $LEDGERLOOM_RUNS_ROOT（默认 ~/.cache/ledgerloom/runs）/ <stamp-脚本名>/。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from contracts import Result
from version import VERSION

DEFAULT_TIMEOUT = 900
TAIL = 4000


def ledgerloom_runtime_root() -> Path:
    return Path(__file__).resolve().parents[1]


def runs_root() -> Path:
    return Path(os.getenv("LEDGERLOOM_RUNS_ROOT", "~/.cache/ledgerloom/runs")).expanduser()


def _stamp() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_head(path: Path) -> str:
    try:
        r = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=5)
        return (r.stdout or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _infer_req_dir(script: Path, ev: Path) -> Path | None:
    """定位需求目录：优先脚本所在的项目树，其次 evidence_dir 的 <需求>/var/runs/<run>。"""
    parts = script.resolve().parts
    if "projects" in parts:
        i = len(parts) - 1 - parts[::-1].index("projects")
        if len(parts) > i + 2:
            return Path(*parts[:i + 3])
    ev_parts = ev.resolve().parts
    for i in range(len(ev_parts) - 2):
        if ev_parts[i] == "var" and ev_parts[i + 1] == "runs":
            return Path(*ev_parts[:i])
    return None


def _run_context(script: Path, ev: Path) -> tuple[str, str]:
    """返回 (req_id, task)；优先 lg run 注入的 WS_*，其次需求 meta.json 与脚本名。"""
    req_id = os.getenv("WS_REQ_ID", "").strip()
    req_dir = _infer_req_dir(script, ev)
    if not req_id and req_dir is not None:
        try:
            meta = json.loads((req_dir / "meta.json").read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                req_id = str(meta.get("id") or "").strip()
        except Exception:  # noqa: BLE001
            req_id = ""
    task = os.getenv("WS_TASK", "").strip() or script.stem or "run.script"
    return req_id or "standalone", task


def _manifest_status(timed_out: bool, rc: int, parsed) -> str:
    if timed_out or rc != 0:
        return "failed"
    if isinstance(parsed, dict):
        st = str(parsed.get("status") or parsed.get("state") or "").lower()
        if st in ("failed", "blocked"):
            return "failed"
        if st == "partial":
            return "partial"
    return "success"


def _artifacts(ev: Path) -> list[dict]:
    out = []
    for name in sorted(("stdout.log", "stderr.log", "result.json")):
        p = ev / name
        if not p.is_file():
            continue
        data = p.read_bytes()
        out.append({"path": name, "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest()})
    return out


def infer_evidence_dir(script: Path) -> Path:
    """projects/<批次>/<需求>/测试物料/tools/x.py → <需求>/var/runs/<stamp-x>/。"""
    resolved = script.resolve()
    parts = resolved.parts
    if "projects" in parts:
        i = len(parts) - 1 - parts[::-1].index("projects")
        if len(parts) > i + 2:  # projects/<批次>/<需求>/...
            req = Path(*parts[:i + 3])
            return req / "var" / "runs" / f"{_stamp()}-{resolved.stem}"
    return runs_root() / f"{_stamp()}-{resolved.stem}"


def parse_result(stdout: str) -> dict | list | None:
    """取输出末尾的 JSON 结果：先按“结尾锚定”解析（支持 pretty-print），再退化为整行解析。"""
    text = (stdout or "").strip()
    if not text:
        return None
    dec = json.JSONDecoder()
    for i in range(len(text) - 1, -1, -1):
        if text[i] not in "{[":
            continue
        try:
            obj, end = dec.raw_decode(text[i:])
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, (dict, list)) and not text[i + end:].strip():
            return obj
    for line in reversed([ln.strip() for ln in text.splitlines() if ln.strip()]):
        if line[:1] in ("{", "["):
            try:
                return json.loads(line)
            except Exception:  # noqa: BLE001
                continue
    return None


def run(script: str, extra: list[str] | None = None, *, evidence_dir: str = "",
        timeout: int = DEFAULT_TIMEOUT, cwd: str = "", out: str = "") -> Result:
    extra = list(extra or [])
    path = Path(script).expanduser()
    if not path.is_file():
        return Result.failed("run.script", error={"kind": "usage", "message": f"脚本不存在: {script}"})

    # 禁止脚本套脚本：run 内部再调 run 没有正当理由，且会让索引与证据层层嵌套
    if os.getenv("LG_RUN_DEPTH"):
        return Result.failed("run.script", error={
            "kind": "nested_run",
            "message": "已在 ledgerloom_runtime run 内，禁止再调 ledgerloom_runtime run；把逻辑写进同一个脚本或直接调原子命令"})

    workdir = Path(cwd).expanduser() if cwd else path.resolve().parent
    ev = Path(evidence_dir).expanduser() if evidence_dir else infer_evidence_dir(path)
    started = time.time()
    env = dict(os.environ)
    root = ledgerloom_runtime_root()
    ev.mkdir(parents=True, exist_ok=True)
    env.update({
        "LEDGERLOOM_PY_LIB": str(root),
        "LG_RUN_DIR": str(ev),
        "LG_RUN_ID": ev.name,
        "LG_SCRIPT": path.name,
        "LG_RUN_DEPTH": str(int(os.getenv("LG_RUN_DEPTH", "0")) + 1),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.pathsep.join([str(root)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])),
    })

    cmd = [sys.executable, str(path)] + extra
    timed_out = False
    proc = subprocess.Popen(cmd, cwd=str(workdir), env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
        stdout, stderr = proc.communicate()
    elapsed = int((time.time() - started) * 1000)
    rc = proc.returncode
    effective_rc = 124 if timed_out else rc

    parsed = parse_result(stdout)
    (ev / "stdout.log").write_text(stdout or "", encoding="utf-8")
    (ev / "stderr.log").write_text(stderr or "", encoding="utf-8")
    if parsed is not None:
        (ev / "result.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=1) + "\n",
                                        encoding="utf-8")
    req_id, task = _run_context(path, ev)
    status = _manifest_status(timed_out, rc, parsed)
    started_at = _dt.datetime.fromtimestamp(started).astimezone()
    ended_at = _dt.datetime.fromtimestamp(started + elapsed / 1000.0).astimezone()
    cwd_head = _git_head(workdir)
    summary = parsed.get("summary") if isinstance(parsed, dict) and isinstance(parsed.get("summary"), str) else ""
    manifest = {
        # LedgerLoom manifest 契约 v1（lg project runs 直接读取）
        "schema_version": 1,
        "run_id": ev.name,
        "req_id": req_id,
        "task": task,
        "status": status,
        "started_at": started_at.isoformat(timespec="seconds"),
        "ended_at": ended_at.isoformat(timespec="seconds"),
        "duration_s": round(elapsed / 1000.0, 3),
        "exit_code": effective_rc,
        "command": "run.script",
        "cwd": str(workdir),
        "git_commit": cwd_head,
        "host": socket.gethostname(),
        "stdout": "stdout.log",
        "stderr": "stderr.log",
        "artifacts": _artifacts(ev),
        **({"summary": summary} if summary else {}),
        # ledgerloom_runtime 运行现场扩展字段（旧字段保留，兼容历史消费方）
        "schema": 1,
        "tool": {"name": "ledgerloom_runtime", "version": VERSION},
        "script": {"path": str(path.resolve()), "sha256": sha256_file(path),
                   "argv": cmd, "extra": extra, "cwd": str(workdir)},
        "repos": {"cwdHead": cwd_head, "ledgerloom_runtimeHead": _git_head(root)},
        "env": {"LEDGERLOOM_PY_LIB": str(root), "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": env.get("PYTHONPATH", "")},
        "python": sys.version.split()[0],
        "startedAt": int(started), "elapsedMs": elapsed,
        "exitCode": rc, "timedOut": timed_out,
        "resultFile": "result.json" if parsed is not None else "",
        "stdoutBytes": len(stdout or ""), "stderrBytes": len(stderr or ""),
    }
    (ev / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n",
                                      encoding="utf-8")

    data = {"script": str(path.resolve()), "sha256": manifest["script"]["sha256"],
            "argv": cmd, "cwd": str(workdir), "exitCode": rc, "elapsedMs": elapsed,
            "timedOut": timed_out, "evidence": str(ev), "result": parsed,
            "stdoutTail": (stdout or "")[-TAIL:], "stderrTail": (stderr or "")[-TAIL:]}
    if timed_out:
        return Result.failed("run.script", data=data, exit_override=124,
                             error={"kind": "timeout", "message": f"超过 {timeout}s 被终止"})
    if rc != 0:
        # 镜像脚本原退出码：包装器不该吃掉调用方关心的差异
        return Result.failed("run.script", data=data, exit_override=rc,
                             error={"kind": "exit", "message": f"脚本退出码 {rc}"})
    warnings = [] if parsed is not None else ["脚本没有输出可解析的 JSON 结果"]
    return Result.completed("run.script", data=data, warnings=warnings,
                            boundary="scripts/<需求封装>")


def python_env_hint() -> str:
    return f"python={sys.executable}"


def cleanup(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)
