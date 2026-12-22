# -*- coding: utf-8 -*-
"""调用落档：每次服务调用保存一份 JSON（请求 + 响应 + 通道 + 时间）。"""
import datetime
import io
import json
import os

DEFAULT_DIR = os.getenv("TEST_EVIDENCE_DIR", "/tmp/rq/calls")


def save_call(label, request, result, out_dir=""):
    """保存一次调用证据，返回文件路径。"""
    d = out_dir or DEFAULT_DIR
    os.makedirs(d, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in label)[:40]
    path = os.path.join(d, f"{ts}-{name}.json")
    payload = {"time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "label": label, "request": request, "result": result}
    io.open(path, "w", encoding="utf-8").write(json.dumps(payload, ensure_ascii=False, indent=1, default=str))
    return path
