#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ledgerloom_runtime —— LedgerLoom 通用执行与治理 CLI。

核心只注册与具体企业平台无关的命令族；LedgerLoom Runtime Extension 通过 extension.json
治理清单 + 标准 MCP stdio Server 贡献工具与认证钩子（core 不 import 扩展代码）。
External Integration 仅登记社区 MCP/Skill 入口，不进入工具运行时。
本文件只做参数装配、准入与统一结果收口。
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from cli import browser as cli_browser  # noqa: E402
from cli import calls as cli_calls  # noqa: E402
from cli import catalog as cli_catalog  # noqa: E402
from cli import doc as cli_doc  # noqa: E402
from cli import endpoint as cli_endpoint  # noqa: E402
from cli import external as cli_external  # noqa: E402
from cli import fn as cli_fn  # noqa: E402
from cli import handoff as cli_handoff  # noqa: E402
from cli import help as cli_help  # noqa: E402
from cli import http as cli_http  # noqa: E402
from cli import lint as cli_lint  # noqa: E402
from cli import mysql_test as cli_mysql_test  # noqa: E402
from cli import page as cli_page  # noqa: E402
from cli import pool as cli_pool  # noqa: E402
from cli import resources as cli_resources  # noqa: E402
from cli import run as cli_run  # noqa: E402
from version import VERSION  # noqa: E402


def build_parser():
    ap = argparse.ArgumentParser(prog="ledgerloom_runtime", description="LedgerLoom 通用执行与治理 CLI（扩展包可扩展）")
    ap.add_argument("--version", action="version", version=VERSION)
    top = ap.add_subparsers(dest="group", required=True)

    # endpoint（需求绑定的 URL/IP 注册表）
    ep = top.add_parser("endpoint", help="需求绑定端点：URL/IP 列表与解析（只读）")
    eps = ep.add_subparsers(dest="cmd", required=True)
    p = eps.add_parser("list", help="列出端点")
    p.add_argument("--file", required=True)
    p.add_argument("--system", default="")
    p.add_argument("--env", default="")
    p.add_argument("--status", default="")
    p = eps.add_parser("resolve", help="按 id 或 system/env 解析 active 端点")
    p.add_argument("--file", required=True)
    p.add_argument("--id", default="")
    p.add_argument("--system", default="")
    p.add_argument("--env", default="")
    p.add_argument("--status", default="active")

    # fn（页面功能契约：系统 → 页面 → 功能）
    fng = top.add_parser("fn", help="页面功能契约：list / show / run（统一返回粒度）")
    fns = fng.add_subparsers(dest="cmd", required=True)
    p = fns.add_parser("list", help="列出功能（可按 system/page/mode 过滤）")
    p.add_argument("--system", default="")
    p.add_argument("--page", default="")
    p.add_argument("--mode", choices=["ui", "api"], default="")
    p = fns.add_parser("matrix", help="页面/功能覆盖矩阵：ui/api/blocked/missing")
    p = fns.add_parser("show", help="查看功能契约：参数/步骤/字段/限额/风险")
    p.add_argument("id")
    p = fns.add_parser("run", help="执行功能；--select/--limit/--format 控制返回粒度")
    p.add_argument("id")
    p.add_argument("--param", action="append", default=[], help="k=v，可重复")
    p.add_argument("--select", default="", help="逗号分隔字段")
    p.add_argument("--limit", type=int, default=0, help="返回条数（0=不限制）")
    p.add_argument("--page-size", dest="page_size", type=int, default=0,
                   help="每页条数（0=用功能默认）")
    p.add_argument("--pages", type=int, default=1, help="取前 N 页（默认 1）")
    p.add_argument("--all-pages", dest="all_pages", action="store_true",
                   help="取到没有下一页为止，受 --max-pages 限制")
    p.add_argument("--max-pages", dest="max_pages", type=int, default=5,
                   help="自动翻页安全上限（默认 5）")
    p.add_argument("--format", choices=["json", "jsonl", "text"], default="json")
    p.add_argument("--with-meta", dest="with_meta", action="store_true")
    p.add_argument("--raw", action="store_true", help="附带页面原始 table/response")
    p.add_argument("--attach", default="", help="附着已有 page 会话名（保留页面状态）")
    p.add_argument("--endpoint", default="", help="需求端点 id")
    p.add_argument("--endpoint-file", dest="endpoint_file", default="", help="需求 endpoints.json")
    p.add_argument("--base-url", dest="base_url", default="", help="直接覆盖页面 base URL")
    p.add_argument("--env", default="", help="站点环境 profile 名（默认 prod）")
    p.add_argument("--snapshot-dir", dest="snapshot_dir", default="",
                   help="每页保存 screenshot/dom 的目录")
    p.add_argument("--yes", action="store_true", help="确认执行 limits.write=true 的写功能（默认 dry-run，不发送）")

    # pool（跨进程调度池：排队 / 并发上限 / 限速 / 审计）
    pp = top.add_parser("pool", help="调度池：排队、并发上限、限速、审计")
    ps = pp.add_subparsers(dest="cmd", required=True)
    p = ps.add_parser("serve", help="启动调度池（前台）")
    p.add_argument("--detach", action="store_true", help="后台启动（日志在 ~/.cache/ledgerloom/pool/serve.log）")
    ps.add_parser("status", help="队列/在飞/配额/累计")
    ps.add_parser("stop", help="停止调度池")
    p = ps.add_parser("run", help="把一条 ledgerloom_runtime 命令提交给池执行")
    p.add_argument("--timeout", type=float, default=300.0)
    p.add_argument("argv", nargs=argparse.REMAINDER, help="如: http get --url https://example.com")

    # help（读工具说明；正文来自 docs/*.md，工作流只给路径）
    hp2 = top.add_parser("help", help="按主题读工具说明（内容来自 docs/*.md）")
    hp2.add_argument("topic_path", nargs="*", help="主题；多段用空格，如 page query")
    hp2.add_argument("--search", default="", help="按关键词在说明里搜")
    hp2.add_argument("--plain", action="store_true", default=True, help="直接打印正文（默认）")
    hp2.add_argument("--out", default="")

    # doc（文档产物：邮件 HTML / eml / XMind；纯本地）
    dp = top.add_parser("doc", help="文档产物：邮件 HTML / eml / XMind（纯本地计算）")
    ds = dp.add_subparsers(dest="cmd", required=True)
    p = ds.add_parser("mail", help="spec JSON → 邮件富文本 HTML")
    p.add_argument("--spec", required=True)
    p.add_argument("-o", "--out-path", dest="out_path", required=True, help="产物路径")
    p.add_argument("--out", default="", help="命令信封写文件")
    p.add_argument("--embed-images", dest="embed_images", action="store_true")
    p.add_argument("--body-only", dest="body_only", action="store_true")
    p.add_argument("--allow-inconsistent", dest="allow_inconsistent", action="store_true")
    p = ds.add_parser("eml", help="spec JSON → .eml（或正文 HTML）")
    p.add_argument("--spec", default="")
    p.add_argument("-o", "--out-path", dest="out_path", required=True, help="产物路径")
    p.add_argument("--out", default="", help="命令信封写文件")
    p.add_argument("--html", action="store_true", help="输出正文 HTML")
    p.add_argument("--from-eml", dest="from_eml", default="", help="把已有 eml 转正文 HTML")
    p = ds.add_parser("xmind", help="CSV 用例 → XMind 8")
    p.add_argument("--csv", required=True)
    p.add_argument("-o", "--out-path", dest="out_path", default="", help="产物路径")
    p.add_argument("--out", default="", help="命令信封写文件")
    p.add_argument("--root-title", dest="root_title", default="+用例集")
    p.add_argument("--center", default="promise")
    p.add_argument("--check", action="store_true", help="只校验不写文件")
    p.add_argument("--verify", default="", help="复读已有 .xmind 校验")

    # calls（调用索引：谁在何时打了什么、哪里慢、哪条失败）
    cp = top.add_parser("calls", help="查询调用索引")
    cp.add_argument("--run", default="", help="按 runId 过滤（var/runs 目录名）")
    cp.add_argument("--day", default="", help="按天过滤（YYYY-MM-DD，仅全局缓存）")
    cp.add_argument("--class", dest="cls", default="", help="按调用类别过滤，如 http.read")
    cp.add_argument("--state", default="", help="按状态过滤：completed/failed/blocked")
    cp.add_argument("--slow", type=int, default=0, help="只看慢于 N ms 的调用")
    cp.add_argument("--limit", type=int, default=200)
    cp.add_argument("--summary", action="store_true", help="汇总（默认按 command，含 p50/p95）")
    cp.add_argument("--by", default="command", choices=["command", "channel", "group"],
                    help="--summary 的聚合维度")
    cp.add_argument("--rebuild", action="store_true", help="从 JSONL 重建 SQLite 索引")
    cp.add_argument("--prune", type=int, default=0, metavar="DAYS", help="清理 N 天前的索引")
    cp.add_argument("--rate", action="store_true", help="按 class 统计每分钟调用数与峰值")
    cp.add_argument("--out", default="")

    # resources（查看生效的并发/限流配置；纯本地）
    rp = top.add_parser("resources", help="查看并发/限流配置（资源容量 + 命令向量）")
    rp.add_argument("--command", nargs=argparse.REMAINDER,
                    help="解析某条命令的需求向量，如: --command http get --url https://example.com")
    rp.add_argument("--out", default="")

    # http（通用出网：GET/POST；可选认证扩展；并发按站点限制）
    hp = top.add_parser("http", help="通用 HTTP 调用（GET/POST，可选 AuthProvider）")
    hs = hp.add_subparsers(dest="cmd", required=True)
    p = hs.add_parser("download", help="原样下载二进制（OSS 预签名/Excel/图片）")
    p.add_argument("--url", required=True)
    p.add_argument("--out-path", dest="out_path", default="", help="保存路径")
    p.add_argument("--header", action="append", default=[], help="k: v，可重复")
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--out", default="")
    for name in ("get", "post"):
        p = hs.add_parser(name, help=f"发 {name.upper()} 请求")
        p.add_argument("--url", required=True)
        if name == "post":
            p.add_argument("--data", default="", help="表单体")
            p.add_argument("--json", dest="json_body", default="", help="JSON 体（内联）")
            p.add_argument("--json-file", dest="json_file", default="",
                           help="JSON 体从文件读（大报文避免 argv 长度限制）")
            p.add_argument("--yes", action="store_true", help="确认提交 POST（默认 dry-run，不发送）")
        p.add_argument("--header", action="append", default=[], help="k: v，可重复")
        p.add_argument("--site", default=os.environ.get("LEDGERLOOM_RUNTIME_HTTP_AUTH", ""), help="认证 profile id（需安装对应 AuthProvider；缺省不认证）")
        p.add_argument("--no-auth", dest="no_auth", action="store_true", help="不注入认证")
        p.add_argument("--timeout", type=float, default=30.0)
        p.add_argument("--save", default="", help="把响应体写入文件")
        p.add_argument("--session", default="", help="cookie 会话名（首次 GET 建会话，后续自动带）")
        p.add_argument("--out", default="")
        p.add_argument("--evidence-dir", default="")
        p.add_argument("--allow-partial", action="store_true")

    # lint（需求脚本静态体检：断链/裸会话/固定等待）
    lt = top.add_parser("lint", help="需求脚本静态体检：断链引用 / 裸会话 / 固定等待")
    lts = lt.add_subparsers(dest="target", required=True)
    p = lts.add_parser("scripts", help="扫一个目录下的 .py")
    p.add_argument("--root", required=True, help="扫描根目录（如 ~/LedgerLoom/projects）")
    p.add_argument("--max-waits", dest="max_waits", type=int, default=0,
                   help="单文件允许的 wait_for_timeout 数（默认 0）")
    p.add_argument("--only", default="", help="只扫匹配的文件名，如 page_*.py")
    p.add_argument("--include-archive", dest="include_archive", action="store_true",
                   help="连 执行记录/archive 下的历史脚本一起扫（默认跳过）")
    p = lts.add_parser("configs", help="扫需求 config/*.json 的统一信封")
    p.add_argument("--root", required=True, help="扫描根目录（如 ~/LedgerLoom/projects）")
    p.add_argument("--include-archive", dest="include_archive", action="store_true")

    # run（受管执行需求脚本：注入环境、留证据、可复跑）
    rn = top.add_parser("run", help="受管执行需求脚本：注入 LEDGERLOOM_PY_LIB/证据目录，落 manifest 与 stdout")
    rn.add_argument("script", help="脚本路径（通常 <需求>/tools/x.py）")
    rn.add_argument("extra", nargs=argparse.REMAINDER, help="透传给脚本的参数（放在脚本路径之后）")
    rn.add_argument("--evidence-dir", dest="evidence_dir", default="", help="证据目录（默认按需求目录推断）")
    rn.add_argument("--timeout", type=int, default=900, help="超时秒数（默认 900）")
    rn.add_argument("--cwd", default="", help="工作目录（默认脚本所在目录）")
    rn.add_argument("--out", default="", help="把结果信封另存为 JSON")

    # page（外部浏览器 attach + 原子动作；浏览器由 browser.host 持有）
    pg = top.add_parser("page", help="页面会话：外部 Chrome attach / 原子动作 / 接管出口")
    pgs = pg.add_subparsers(dest="cmd", required=True)
    p = pgs.add_parser("up", help="起一个可被多方 attach 的浏览器（已活则复用）")
    p.add_argument("--session", required=True)
    p.add_argument("--headed", action="store_true")
    p.add_argument("--ttl", type=int, default=1800, help="空闲回收秒数（默认 1800）")
    p.add_argument("--chrome", default="", help="Chrome 可执行文件路径")
    p.add_argument("--profile", default="", help="user-data-dir（默认会话目录下 profile/）")
    p.add_argument("--arg", action="append", default=[], help="额外 Chrome 参数，可重复")
    p.add_argument("--system", default="", help="按 page profile 的 browser.args 起浏览器（与脚本一致）")
    p.add_argument("--locale", default="", help="浏览器语言，如 zh-CN")
    p.add_argument("--timezone", default="", help="浏览器时区，如 Asia/Shanghai")
    p = pgs.add_parser("down", help="关掉该会话的浏览器")
    p.add_argument("--session", required=True)
    p = pgs.add_parser("status", help="会话状态（存活/空闲秒数/ttl）")
    p.add_argument("--session", required=True)
    pgs.add_parser("list", help="列出所有 page 会话")
    pgs.add_parser("reap", help="回收过期会话")
    p = pgs.add_parser("pin", help="临时保活（默认 4h），防被 TTL 回收")
    p.add_argument("--session", required=True); p.add_argument("--ttl", type=int, default=14400)
    p = pgs.add_parser("unpin", help="取消保活")
    p.add_argument("--session", required=True)
    p = pgs.add_parser("attach", help="打印 endpoint / pid / 可直接粘贴的 Playwright 片段")
    p.add_argument("--session", required=True); p.add_argument("--python", action="store_true")
    p = pgs.add_parser("handoff", help="打印接管片段（agent 接手同一个浏览器）")
    p.add_argument("--session", required=True)
    p = pgs.add_parser("presets", help="列页面的 schema / 候选值 / 预置组合")
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p = pgs.add_parser("open", help="打开目标页面（profile 或 --url 直达）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", default="raw", help="page profile 系统；给 --url 时可省略")
    p.add_argument("--page", default="raw", help="page profile 页面；给 --url 时可省略")
    p.add_argument("--url", default="", help="直接打开该 URL（不依赖 profile）")
    p.add_argument("--endpoint", default="", help="需求端点 id")
    p.add_argument("--endpoint-file", dest="endpoint_file", default="", help="需求 endpoints.json")
    p.add_argument("--base-url", dest="base_url", default="", help="直接覆盖页面 base URL")
    p.add_argument("--tab", type=int, default=None, help="tab 索引（默认最后一个）")
    p.add_argument("--tab-url", dest="tab_url", default="", help="按 URL 子串选 tab（跨进程更稳）")
    p.add_argument("--env", default="")
    p.add_argument("--param", action="append", default=[],
                   help="页面模板参数 k=v，可重复")
    p.add_argument("--preset", default="", help="用 profile 里的预置组合（可被 --param 覆盖）")
    p.add_argument("--new-tab", dest="new_tab", action="store_true", help="新开 tab 再打开（保留原页面）")
    p = pgs.add_parser("query", help="按 profile 填筛选并点查询，可等指定接口响应")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None, help="tab 索引（默认最后一个）")
    p.add_argument("--tab-url", dest="tab_url", default="", help="按 URL 子串选 tab（跨进程更稳）")
    p.add_argument("--env", default="")
    p.add_argument("--filter", action="append", default=[], help="筛选 k=v，可重复")
    p.add_argument("--wait-response", dest="wait_response", default="",
                   help="等 URL 含该子串的响应（默认用 profile 的 api 字段）")
    p.add_argument("--timeout", type=int, default=20000)
    p.add_argument("--wait-ms", dest="wait_ms", type=int, default=0,
                   help="不等响应时的固定等待（毫秒，仅临时兜底）")
    p.add_argument("--out", default="")
    p = pgs.add_parser("tabs", help="列出所有 tab（索引/url/标题）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--env", default="")
    p = pgs.add_parser("close-tab", help="关掉指定 tab（默认最后一个）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--env", default="")
    p.add_argument("--tab", type=int, default=None, help="要关的 tab 索引（默认最后一个）")
    p = pgs.add_parser("upload", help="给文件输入框设置文件")
    p.add_argument("--session", required=True)
    p.add_argument("--system", default="raw"); p.add_argument("--page", default="raw")
    p.add_argument("--env", default=""); p.add_argument("--tab", type=int, default=None)
    p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--selector", required=True); p.add_argument("--file", required=True)
    p = pgs.add_parser("state", help="页面快照：url/标题/tab/frame/可见输入/按钮/首屏文本")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--env", default=""); p.add_argument("--tab", type=int, default=None)
    p.add_argument("--tab-url", dest="tab_url", default="")
    p = pgs.add_parser("select", help="选择下拉（原生 select 或可搜索下拉）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--env", default=""); p.add_argument("--tab", type=int, default=None)
    p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--selector", required=True)
    p.add_argument("--label", default=""); p.add_argument("--value", default="")
    p = pgs.add_parser("press", help="按键（可选先聚焦某元素）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--env", default=""); p.add_argument("--tab", type=int, default=None)
    p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--keys", required=True); p.add_argument("--selector", default="")
    p = pgs.add_parser("hover", help="悬停元素（选择器或可见文本）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--env", default=""); p.add_argument("--tab", type=int, default=None)
    p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--selector", default=""); p.add_argument("--text", default="")
    p = pgs.add_parser("wait-element", help="等元素出现/可见/隐藏")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--env", default=""); p.add_argument("--tab", type=int, default=None)
    p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--selector", required=True)
    p.add_argument("--state", dest="state_name", default="visible",
                   choices=["attached", "detached", "visible", "hidden"])
    p.add_argument("--timeout", type=int, default=15000)
    p = pgs.add_parser("fill", help="填充筛选输入框（不点查询）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None, help="tab 索引（默认最后一个）")
    p.add_argument("--tab-url", dest="tab_url", default="", help="按 URL 子串选 tab（跨进程更稳）")
    p.add_argument("--env", default="")
    p.add_argument("--field", action="append", default=[], help="字段 k=v，可重复")
    p.add_argument("--selector", action="append", default=[], help="覆盖选择器 k=css，可重复")
    p.add_argument("--wait-response", dest="wait_response", default="")
    p.add_argument("--out", default="")
    p = pgs.add_parser("click", help="点击元素（选择器或可见文本），可同时等响应")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None, help="tab 索引（默认最后一个）")
    p.add_argument("--tab-url", dest="tab_url", default="", help="按 URL 子串选 tab（跨进程更稳）")
    p.add_argument("--env", default="")
    p.add_argument("--selector", default="", help="CSS 选择器")
    p.add_argument("--text", default="", help="可见文本（精确匹配）")
    p.add_argument("--wait-response", dest="wait_response", default="",
                   help="等 URL 含该子串的响应")
    p.add_argument("--timeout", type=int, default=20000)
    p.add_argument("--out", default="")
    p = pgs.add_parser("read-table", help="读当前页表格（表头/行/分页/输入框）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None, help="tab 索引（默认最后一个）")
    p.add_argument("--tab-url", dest="tab_url", default="", help="按 URL 子串选 tab（跨进程更稳）")
    p.add_argument("--env", default="")
    p.add_argument("--out", default=""); p.add_argument("--evidence-dir", dest="evidence_dir", default="")
    p.add_argument("--allow-partial", action="store_true", help="分页截断时也退 0")
    p = pgs.add_parser("read-page", help="按页码读当前页，保留分页状态")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None); p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--env", default="")
    p.add_argument("--page-no", dest="page_no", type=int, default=1)
    p.add_argument("--page-size", dest="page_size", type=int, default=0)
    p = pgs.add_parser("next-page", help="翻到下一页并返回分页状态")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None); p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--env", default="")
    p = pgs.add_parser("inspect", help="页面结构事实：表格表头/行数/控件/分页/可见文本")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None); p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--env", default="")
    p = pgs.add_parser("cdp", help="CDP 直连执行 JS / 截图（绕过页面全局污染）")
    p.add_argument("--url", required=True); p.add_argument("--js", default=""); p.add_argument("--js-file", default="")
    p.add_argument("--shot", default=""); p.add_argument("--wait", type=int, default=15000)
    p.add_argument("--settle", type=int, default=1000)
    p = pgs.add_parser("snapshot", help="页面保真快照：截图 + DOM + 结构摘要")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None); p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--env", default="")
    p.add_argument("--out-dir", dest="out_dir", required=True)
    p.add_argument("--full", action="store_true")
    p.add_argument("--no-dom", dest="no_dom", action="store_true")
    p.add_argument("--allow-partial", action="store_true", help="DOM 降级时也退 0")
    p = pgs.add_parser("eval", help="页面内执行 JS（原始出口，不做保真声明）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None, help="tab 索引（默认最后一个）")
    p.add_argument("--tab-url", dest="tab_url", default="", help="按 URL 子串选 tab（跨进程更稳）")
    p.add_argument("--env", default=""); p.add_argument("--js", required=True)
    p.add_argument("--frame", action="store_true", help="在页面 profile 指定的 iframe 内执行")
    p = pgs.add_parser("shot", help="截图")
    p.add_argument("--session", required=True)
    p.add_argument("--system", required=True); p.add_argument("--page", required=True)
    p.add_argument("--tab", type=int, default=None, help="tab 索引（默认最后一个）")
    p.add_argument("--tab-url", dest="tab_url", default="", help="按 URL 子串选 tab（跨进程更稳）")
    p.add_argument("--env", default="")
    p.add_argument("--out-path", dest="out_path", required=True)
    p.add_argument("--full", action="store_true")
    p.add_argument("--evidence-dir", dest="evidence_dir", default="")
    p = pgs.add_parser("capture", help="取证：按原文锚点截原始页面并输出几何/哈希元数据（不标注）")
    p.add_argument("--session", required=True)
    p.add_argument("--system", default="raw", help="page profile 系统（默认 raw）")
    p.add_argument("--page", default="raw", help="page profile 页面（默认 raw）")
    p.add_argument("--tab", type=int, default=None)
    p.add_argument("--tab-url", dest="tab_url", default="")
    p.add_argument("--env", default="")
    p.add_argument("--out-dir", dest="out_dir", required=True, help="证据输出目录")
    p.add_argument("--name", default="capture", help="证据名（文件名前缀，默认 capture）")
    p.add_argument("--targets", action="append", default=[],
                   help="JSON 对象 {id,text,clause?,occurrence?,padding?}；可重复")
    p.add_argument("--targets-file", dest="targets_file", default="", help="目标数组 JSON 文件")
    p.add_argument("--root-selector", dest="root_selector", default="", help="可选：正文根选择器（覆盖 profile）")
    p.add_argument("--scroll-container", dest="scroll_container", default="", help="可选：内部滚动容器（覆盖 profile）")
    p.add_argument("--ready-selector", dest="ready_selector", default="", help="可选：渲染就绪选择器（覆盖 profile）")
    p.add_argument("--warmup", action="store_true", help="可选：有界滚动预热懒加载（覆盖 profile）")
    p.add_argument("--timeout", type=int, default=30000, help="等待就绪的超时毫秒（默认 30000）")
    p = pgs.add_parser("annotate", help="离线标注：在 page.capture 的 raw 副本上画框/ASCII 标签")
    p.add_argument("--capture", required=True, help="page.capture 生成的 *-capture.json")
    p.add_argument("--annotations", required=True, help="标注计划 JSON {schema_version:1,items:[...]}")
    p.add_argument("--out-path", dest="out_path", required=True, help="标注 PNG 输出路径（不得覆盖 raw；不使用通用 JSON --out）")

    # mysql-test（MySQL 测试库只读直连；受保护密码，不内置业务坐标）
    mt = top.add_parser("mysql-test", help="MySQL 测试库只读直连（凭据走受保护文件/环境变量）")
    mts = mt.add_subparsers(dest="cmd", required=True)
    p = mts.add_parser("sql", help="执行只读 SELECT（只读事务/回滚/行数上限）")
    p.add_argument("--host", required=True); p.add_argument("--port", type=int, default=3306)
    p.add_argument("--user", required=True); p.add_argument("--db", required=True)
    p.add_argument("--password-file", dest="password_file", default="")
    p.add_argument("--sql", required=True); p.add_argument("--max-rows", dest="max_rows", type=int, default=1000)
    p.add_argument("--allow-partial", dest="allow_partial", action="store_true")

    # external（外部接入登记：社区 MCP Server / Skill；仅登记入口，不执行、不进工具 catalog）
    exg = top.add_parser("external", help="External Integration：登记社区 MCP/Skill 入口（仅登记，不执行）")
    exs = exg.add_subparsers(dest="cmd", required=True)
    exl = exs.add_parser("list", help="列出已登记外部接入（不启动 Server、不执行 Skill）")
    exl.add_argument("--kind", choices=["mcp", "skill"], default="")
    exs.add_parser("validate", help="校验外部接入注册表与 Skill 入口路径（只读）")
    exsh = exs.add_parser("show", help="查看一条外部接入登记")
    exsh.add_argument("id")
    exr = exs.add_parser("remove", help="移除一条外部接入登记（不删除社区源）")
    exr.add_argument("id")
    exa = exs.add_parser("add", help="登记一个社区 MCP Server 或 Skill 入口")
    exa.add_argument("kind", choices=["mcp", "skill"])
    exa.add_argument("id", help="外部接入 ID，如 community.metrics；不是 Extension ID")
    exa.add_argument("--name", default="")
    exa.add_argument("--description", default="")
    exa.add_argument("--source", required=True, help="外部来源 ref，如 npm:@scope/server@1.2.3 / git:https://... / local")
    exa.add_argument("--source-version", dest="source_version", default="")
    exa.add_argument("--registry", default="", help="外部来源类型，如 npm/pypi/git/local")
    exa.add_argument("--url", default="", help="来源 URL（可选）")
    exa.add_argument("--command-json", dest="command_json", default="", help="MCP stdio argv JSON 数组，推荐用法")
    exa.add_argument("--command", action="append", default=[], help="MCP argv 单个元素，可重复；含 - 开头的参数建议用 --command-json")
    exa.add_argument("--cwd", default="", help="MCP server 工作目录（仅登记）")
    exa.add_argument("--env", action="append", default=[], help="MCP env KEY=VALUE（仅登记；敏感值建议写 ${VAR} 引用）")
    exa.add_argument("--path", default="", help="Skill 目录或 SKILL.md 路径（支持单 Skill 或 skills/*/SKILL.md 包）")
    exa.add_argument("--force", action="store_true", help="更新同 id 的已登记入口")

    # catalog（归属组 / 命令族 / 子命令 / 叶子命令 / 标签注册表，只读）
    cg = top.add_parser("catalog", help="注册表：归属组/命令族/子命令/标签（只读）")
    cgs = cg.add_subparsers(dest="cmd", required=True)
    cgp = cgs.add_parser("groups", help="列出 spec 归属组")
    cgp.add_argument("--category", choices=["spec"], default="")
    cgl = cgs.add_parser("list", help="列出 spec 叶子命令；支持 preset/标签/关键词过滤")
    cgl.add_argument("--category", choices=["spec"], default="")
    cgl.add_argument("--group", dest="group_filter", default="",
                     help="spec 归属组过滤（ledgerloom-official-tools 或已启用扩展包 ID）")
    cgl.add_argument("--preset", choices=["true", "false"], default="")
    cgl.add_argument("--tag", action="append", default=[], help="k=v，可重复，如 risk=read")
    cgl.add_argument("--keyword", default="", help="按 ID/名称/摘要/标签关键词过滤")
    cgs.add_parser("show", help="查看 spec 叶子命令").add_argument("id")
    cgs.add_parser("validate", help="校验归属组 manifest、扩展加载、命令族归属与标签")
    cge = cgs.add_parser("export", help="导出 MCP 兼容工具描述（tools/list 形状）")
    cge.add_argument("--format", choices=["mcp"], default="mcp", help=argparse.SUPPRESS)

    from core import registry as _registry
    global CUSTOM_GROUP_HANDLERS
    CUSTOM_GROUP_HANDLERS = _registry.register_custom_groups(top)
    return ap


CUSTOM_GROUP_HANDLERS: dict[str, callable] = {}

DISPATCH = {
    ("mysql-test", "sql"): cli_mysql_test.run,
    ("catalog", "groups"): cli_catalog.run,
    ("catalog", "list"): cli_catalog.run, ("catalog", "show"): cli_catalog.run,
    ("catalog", "validate"): cli_catalog.run, ("catalog", "export"): cli_catalog.run,
    ("external", "list"): cli_external.run, ("external", "show"): cli_external.run,
    ("external", "add"): cli_external.run, ("external", "remove"): cli_external.run,
    ("external", "validate"): cli_external.run,
    ("fn", "list"): cli_fn.run, ("fn", "show"): cli_fn.run, ("fn", "run"): cli_fn.run,
    ("endpoint", "list"): cli_endpoint.run, ("endpoint", "resolve"): cli_endpoint.run,
    ("fn", "matrix"): cli_fn.run,
    ("page", "cdp"): cli_browser.run,
    ("run", None): cli_run.run,
    ("lint", "scripts"): cli_lint.run, ("lint", "configs"): cli_lint.run,
    ("http", "get"): cli_http.run, ("http", "post"): cli_http.run,
    ("http", "download"): cli_http.run,
    ("resources", None): cli_resources.run,
    ("calls", None): cli_calls.run,
    ("help", None): cli_help.run,
    ("doc", "mail"): cli_doc.run, ("doc", "eml"): cli_doc.run, ("doc", "xmind"): cli_doc.run,
    ("pool", "serve"): cli_pool.run, ("pool", "status"): cli_pool.run,
    ("pool", "stop"): cli_pool.run, ("pool", "run"): cli_pool.run,
    ("page", "up"): cli_page.run, ("page", "down"): cli_page.run,
    ("page", "status"): cli_page.run, ("page", "list"): cli_page.run,
    ("page", "reap"): cli_page.run, ("page", "pin"): cli_page.run,
    ("page", "unpin"): cli_page.run, ("page", "attach"): cli_page.run,
    ("page", "handoff"): cli_handoff.run,
    ("page", "presets"): cli_page.run, ("page", "open"): cli_page.run,
    ("page", "tabs"): cli_page.run, ("page", "close-tab"): cli_page.run,
    ("page", "upload"): cli_page.run, ("page", "state"): cli_page.run, ("page", "select"): cli_page.run,
    ("page", "press"): cli_page.run, ("page", "hover"): cli_page.run,
    ("page", "wait-element"): cli_page.run,
    ("page", "query"): cli_page.run, ("page", "fill"): cli_page.run,
    ("page", "click"): cli_page.run, ("page", "read-table"): cli_page.run,
    ("page", "read-page"): cli_page.run, ("page", "next-page"): cli_page.run,
    ("page", "inspect"): cli_page.run, ("page", "snapshot"): cli_page.run,
    ("page", "eval"): cli_page.run, ("page", "shot"): cli_page.run,
}


def _quota(resource_class: str):
    """配额窗口：满了先排队（对调用方无感），超时才抛 Busy。"""
    try:
        from core import governor
        if resource_class in ("local", ""):
            return 0, {}
        return governor.quota_acquire(resource_class)
    except Exception as e:  # noqa: BLE001
        from core.governor import Busy
        if isinstance(e, Busy):
            raise
        return 0, {}


def _record_call(argv: list[str], rc: int, elapsed_ms: int, queue_ms: int = 0,
                 quota_ms: int = 0, quota: dict | None = None, plan=None) -> None:
    """每次 CLI 调用写一条索引（不论调用方是终端、脚本还是 agent）。"""
    try:
        from core import calls, resources, telemetry
        group = argv[0] if argv else ""
        if group == "calls":
            return
        if plan is not None:
            cls, needs, cost = plan.resource_class, dict(plan.needs), plan.cost
        else:
            cls, needs = resources.lookup(argv)
            cost = resources.cost_for(argv)
        state = {0: "completed", 2: "failed", 3: "partial", 4: "unknown",
                 5: "failed", 6: "blocked"}.get(int(rc), "failed")
        err = ""
        if int(rc) != 0:
            from cli import common as _c
            err = _c.LAST_ERROR or ""
        from cli import common as _cg
        snap = telemetry.snapshot()
        rec = calls.record(argv=argv, cls=cls, needs=needs, elapsed_ms=elapsed_ms,
                           state=state, exit_code=int(rc), queue_ms=queue_ms,
                           quota_ms=quota_ms, quota=quota or {}, error=err,
                           command=_cg.LAST_COMMAND, group=_cg.LAST_GROUP,
                           channel=snap.get("channel", ""),
                           fallback=bool(snap.get("fallback")),
                           ext_calls=int(snap.get("ext_calls") or 0), cost=cost)
        telemetry.index(rec)
    except Exception:  # noqa: BLE001  索引绝不能影响命令本身
        pass


LIMIT_EXEMPT = {"run", "pool", "calls", "resources"}


def _acquire(argv: list[str], plan=None):
    """按命令或扩展 ExecutionPlan 的资源向量拿准入。"""
    try:
        from core import governor, resources
        if argv and argv[0] in LIMIT_EXEMPT:
            return None, 0
        if plan is not None:
            needs = {**dict(plan.needs), "worker": 1} if plan.needs else {}
        else:
            needs = resources.effective_needs(argv)
        if not needs:
            return None, 0
        lz = governor.acquire(needs)
        return lz, lz.waited_ms
    except Exception as e:  # noqa: BLE001
        from core.governor import Busy
        if isinstance(e, Busy):
            raise
        return None, 0


def main(argv=None):
    import time
    argv = sys.argv[1:] if argv is None else list(argv)
    if os.environ.get("LEDGERLOOM_PY_POOL") == "1" and argv and argv[0] != "pool":
        from core import pool as _pool
        rc = _pool.forward(argv)
        if rc is not None:
            return rc
        print("[pool] 未发现调度池，回退本地执行（ledgerloom_runtime pool serve --detach 可启动）",
              file=sys.stderr)
    t0 = time.time()
    from core import extensions as _extensions
    family = argv[0] if argv and not argv[0].startswith("-") else ""
    rec = _extensions.record_for_family(family)
    if rec is not None:
        sub = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else ""
        command_name = f"{family}.{sub}" if sub else family
        spec = rec.families().get(family) or {}
        cmd = next((c for c in (spec.get("commands") or []) if isinstance(c, dict) and c.get("name") == command_name), None)
        if cmd is None:
            if len(argv) > 1 and argv[1] in ("-h", "--help"):
                print(f"ledgerloom_runtime {family} <subcommand> --flag value ... 或 --args-json '{{...}}'")
                return 0
            print(f"未知子命令: {family} {sub}".rstrip(), file=sys.stderr)
            return 2
        tokens = argv[2:]
        if any(t in ("-h", "--help") for t in tokens):
            print(f"{cmd.get('summary') or command_name}\n用法: ledgerloom_runtime {family} {sub} [--flag value ... | --args-json '{{...}}']")
            return 0
        plan = rec.plan_command(command_name)
        try:
            from core.governor import Busy
            lz, waited_ms = _acquire(argv, plan)
            quota_wait, quota_info = _quota(plan.resource_class)
        except Busy as e:
            from cli import common
            from contracts import Result
            res = Result.blocked("ledgerloom_runtime", data={"waiting": e.waiting},
                                 error={"kind": "busy", "message": str(e)})
            common.emit(res, argparse.Namespace())
            _record_call(argv, res.exit_code, int((time.time() - t0) * 1000), e.waited_ms, plan=plan)
            return res.exit_code
        try:
            from core import mcp_runtime as _mcp
            result = _mcp.call_from_cli(rec, cmd.get("mcp_tool") or command_name, tokens)
            rc = int(result.exit_code)
            if result.stdout:
                sys.stdout.write(result.stdout)
                if not result.stdout.endswith("\n"):
                    sys.stdout.write("\n")
                sys.stdout.flush()
            if result.stderr:
                sys.stderr.write(result.stderr)
                if not result.stderr.endswith("\n"):
                    sys.stderr.write("\n")
                sys.stderr.flush()
            if rc != 0:
                try:
                    from cli import common as _c
                    _c.LAST_ERROR = (result.stderr or result.stdout or "MCP tool failed")[:500]
                except Exception:  # noqa: BLE001
                    pass
        except _mcp.CLIArgumentError as e:
            print(f"参数错误: {e}", file=sys.stderr)
            rc = 2
        except _mcp.MCPRuntimeError as e:
            print(f"扩展 {rec.id} MCP 调用失败 [{getattr(e, 'code', 'mcp_runtime_error')}]: {e}", file=sys.stderr)
            rc = 5
        except Exception as e:  # noqa: BLE001
            print(f"扩展 {rec.id} MCP 调用失败: {type(e).__name__}: {e}", file=sys.stderr)
            rc = 5
        finally:
            if lz is not None:
                lz.release()
        _record_call(argv, rc, int((time.time() - t0) * 1000), waited_ms,
                     quota_wait, quota_info, plan=plan)
        return rc
    # An explicitly named but disabled extension gets a clear error instead of argparse's generic invalid choice.
    disabled = next((r for r in _extensions.records() if family in r.families() and not r.enabled), None)
    if disabled is not None:
        print(f"扩展包 {disabled.id} 未启用或元数据无效；运行 ledgerloom_runtime catalog validate 查看原因",
              file=sys.stderr)
        return 2
    ap = build_parser()
    from core import registry as _registry
    CUSTOM_GROUP_HANDLERS.update(_registry.activate_custom_group(ap, argv))
    a = ap.parse_args(argv)
    sub = getattr(a, "cmd", None) or getattr(a, "target", None)
    fn = DISPATCH.get((a.group, sub)) or CUSTOM_GROUP_HANDLERS.get(a.group)
    if not fn:
        print(f"未知子命令: {a.group} {sub}", file=sys.stderr)
        return 2
    try:
        from core.governor import Busy
        lz, waited_ms = _acquire(argv)
        cls, _needs = __import__("core.resources", fromlist=["lookup"]).lookup(argv)
        quota_wait, quota_info = _quota(cls)
    except Busy as e:
        from cli import common
        from contracts import Result
        res = Result.blocked("ledgerloom_runtime", data={"waiting": e.waiting},
                             error={"kind": "busy", "message": str(e)})
        common.emit(res, a)
        _record_call(argv, res.exit_code, int((time.time() - t0) * 1000), e.waited_ms)
        return res.exit_code
    try:
        rc = fn(a) or 0
    finally:
        if lz is not None:
            lz.release()
    _record_call(argv, rc, int((time.time() - t0) * 1000), waited_ms,
                 quota_wait, quota_info)
    return rc


if __name__ == "__main__":
    sys.exit(main())
