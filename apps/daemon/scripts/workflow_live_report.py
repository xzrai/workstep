"""Offline HTML rendering of live acceptance evidence; no external assets or scripts."""
from html import escape
import json
import copy
import os
from pathlib import Path
from urllib.parse import quote


TITLES = {
    "context_bootstrap": "首次运行与上下文", "native_followup": "原生会话续办",
    "provider_switch": "供应商切换", "engine_switch": "引擎切换",
    "reset_session": "显式重建会话", "context_changes": "上下文更新",
    "idempotent_resume": "重复请求去重", "reconnect_history": "断线恢复",
    "runtime_restart": "运行时重建", "live_message": "运行中追加消息",
    "stop_resume": "停止与续办", "manual_review": "人工审核返工",
    "parallel_join": "并行汇合", "frontend_replay": "生产前端消息回放",
    "gateway_workflow": "独立网关与远程权限", "webrtc_workflow": "真实 WebRTC 直连",
    "browser_recovery": "刷新、双客户端与历史重试", "model_window_switch": "不同上下文窗口切换",
    "cold_daemon_restart": "完整后台服务重启", "crash_recovery_tool": "工具执行中强杀恢复",
    "crash_recovery_generation": "模型生成中强杀恢复", "resource_cleanup": "任务结束与资源释放",
    "stateless_switch": "无状态引擎切换前提", "model_capability_prerequisites": "工具能力不兼容与恢复",
    "channel_review_trigger": "渠道审核触发（回环）",
    "stopped_step_completion": "停止后完成阶段与主任务收尾",
}
STATUS = {"passed": "通过", "failed": "失败", "blocked": "阻塞", "running": "运行中", "not_run": "未运行", "excluded": "本轮排除"}


def render_report(report):
    def pretty(value):
        return escape(json.dumps(value, ensure_ascii=False, indent=2))

    rows = report.get("scenarios", [])
    counts = {key: sum(row.get("status") == key for row in rows) for key in STATUS}
    verdict = "本轮场景全部通过" if report.get("passed") else "本轮未通过／尚未结束"
    if rows and not report.get("not_run") and not counts["running"] and counts["blocked"] and not counts["failed"]:
        verdict = "执行已结束，仍有阻塞用例"
    if report.get("passed") and report.get("cases") and not report.get("in_scope_cases_passed"):
        verdict = "已执行操作通过，完整用例尚未全部验收"
    if report.get("environment", {}).get("blockers"):
        verdict = "验收存在环境阻断"
    full = "完整操作矩阵已通过" if report.get("full_suite_passed") else "完整操作矩阵未全部通过"
    cards = []
    for row in rows:
        name = row["name"]
        status = row.get("status", "not_run")
        evidence = row.get("evidence", {})
        task_id = evidence.get("task_id")
        history = row.get("history_path", f'history-{quote(str(task_id), safe="")}.json')
        link = f'<a href="{escape(history, quote=True)}">任务历史</a>' if task_id and history else ""
        screenshots = ''.join(f'<a href="{escape(str(path), quote=True)}">运行截图</a> '
                              for path in row.get("screenshots", []))
        detail = pretty(evidence) if not row.get("error") else escape(str(row["error"]))
        cards.append(f'<article><header><h2>{escape(TITLES.get(name, name))}</h2>'
                     f'<span class="{escape(status)}">{escape(STATUS.get(status, status))}</span></header>'
                     f'<p class="meta">{escape(name)} · {escape(str(row.get("elapsed_seconds", "—")))} 秒</p>'
                     f'<p>{link} {screenshots}</p><details><summary>查看断言证据</summary><pre>{detail}</pre></details></article>')
    cases = report.get("cases", [])
    case_counts = {status: sum(row["status"] == status for row in cases) for status in STATUS}
    matrix = ''.join(f'<tr><td>{escape(c["id"])}</td><td>{escape(c["category"])}</td>'
                     f'<td>{escape(c["title"])}</td><td>{escape(STATUS.get(c["status"], c["status"]))}</td>'
                     f'<td>{escape(c.get("reason", ""))}</td></tr>' for c in cases)
    gallery = []
    for row in rows:
        if row["name"] not in {"context_bootstrap", "provider_switch", "engine_switch", "browser_recovery", "webrtc_workflow"}:
            continue
        for path in row.get("screenshots", [])[:2]:
            safe_path = escape(str(path), quote=True)
            title = escape(TITLES.get(row["name"], row["name"]))
            gallery.append(f'<figure><a href="{safe_path}"><img src="{safe_path}" loading="lazy" alt="{title}实际运行截图"></a><figcaption>{title}</figcaption></figure>')
    sources = report.get("source_reports", [])
    source_section = ('<section class="overview"><h2>分批执行与补跑</h2><p>逐项采用输入批次中最后一份对应结果；原始失败及全部尝试保留如下。</p>'
        + ''.join(f'<p><a href="{escape(s["path"],quote=True)}">{escape(s["name"])}</a></p>' for s in sources)
        + '<details><summary>全部执行尝试（包含失败）</summary><pre>' + pretty(report.get("attempts", [])) + '</pre></details></section>') if sources else ''
    trace_links = '' if sources else '<a href="events.json">实时事件</a><a href="http.json">请求记录</a>'
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>WorkStep 流程引擎真实验收</title><style>
:root{--bg:#fff;--fg:#1d1d1f;--muted:#6e6e73;--surface:#f5f5f7;--border:#d2d2d7;--accent:#0071e3}
*{box-sizing:border-box}body{margin:0;background:var(--surface);color:var(--fg);font:14px/1.6 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}
main{max-width:1120px;margin:auto;padding:32px 24px}h1{font-size:24px;margin:8px 0}h2{font-size:16px;margin:0}p{margin:8px 0}
.meta{color:var(--muted);font-size:12px;overflow-wrap:anywhere}a{color:var(--accent);margin-right:16px}a:focus-visible,summary:focus-visible{outline:2px solid var(--accent)}
.overview,article,.matrix{background:var(--bg);border:1px solid var(--border);border-radius:12px;padding:16px;margin:16px 0}
header{display:flex;align-items:center;justify-content:space-between;gap:16px}.stats{display:flex;flex-wrap:wrap;gap:24px;margin:16px 0}.stats strong{font-size:24px;display:block}
.passed{color:#14743b}.failed{color:#b42318}.blocked,.running{color:#855100}.not_run{color:var(--muted)}
summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--surface);padding:16px;border-radius:8px;font:12px/1.6 ui-monospace,'SF Mono',Menlo,monospace}
.table-wrap{overflow:auto}table{border-collapse:collapse;width:100%;min-width:680px}th,td{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--border)}
.gallery{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}.gallery figure{margin:0;background:var(--bg);border:1px solid var(--border);border-radius:12px;padding:12px}.gallery img{width:100%;height:220px;object-fit:contain}.gallery a{margin:0}.gallery figcaption{color:var(--muted);font-size:12px}
@media(max-width:600px){main{padding:16px}header{align-items:flex-start}h1{font-size:20px}.stats{gap:16px}}@media print{details{display:block}main{max-width:none}.overview,article{break-inside:avoid}}
</style><main><p class="meta">WORKSTEP · REAL WORKFLOW ACCEPTANCE</p><h1>流程引擎真实验收</h1>''' + f'''
<section class="overview"><h2>{verdict}</h2><p>{full}；完整用例覆盖以逐项结果为准。</p>
<div class="stats"><div><strong>{case_counts['passed']}</strong>用例通过</div><div><strong>{case_counts['failed']}</strong>用例失败</div>
<div><strong>{case_counts['blocked']}</strong>用例阻塞</div><div><strong>{case_counts['not_run']}</strong>用例未运行</div><div><strong>{case_counts['excluded']}</strong>本轮排除</div></div>
<p class="meta">操作组：{counts['passed']} 通过 / {counts['failed']} 失败 / {counts['blocked']} 阻塞。用例总数：{len(cases)}。</p>
<p>真实引擎 · HTTP / WebSocket · 隔离项目与数据库</p>
<p>覆盖边界：企业微信实网卡片投递与回调不在本矩阵。渠道审核使用进程内回环。模型能力用例覆盖工具调用拒绝与恢复，图片能力另验。</p>
<p><a href="report.json">原始报告</a>{trace_links}</p>
<details><summary>运行环境</summary><pre>{pretty(report.get('environment', {}))}</pre></details></section>
''' + source_section + ('<section><h2>实际产品运行截图</h2><div class="gallery">' + ''.join(gallery) + '</div></section>' if gallery else '') + (f'<section class="matrix"><h2>逐项测试用例</h2><div class="table-wrap"><table><thead><tr><th>编号</th><th>场景</th><th>用例</th><th>结果</th><th>说明</th></tr></thead><tbody>{matrix}</tbody></table></div></section>' if cases else '') + ''.join(cards) + '''
<p class="meta">报告来自实际测试记录。未运行、阻塞及失败均不计为通过。报告截图与产品运行截图分别保存。</p></main></html>'''


def convert(path):
    path = Path(path)
    target = path.with_suffix(".html")
    report = json.loads(path.read_text(encoding="utf-8"))
    for row in report.get("scenarios", []):
        if task := row.get("evidence", {}).get("task_id"):
            if not (path.parent / f"history-{task}.json").exists():
                row["history_path"] = None
    target.write_text(render_report(report), encoding="utf-8")
    return target


def merge_reports(paths, output):
    """Merge ordered actual attempts without reattributing old case coverage."""
    from scripts.workflow_live_scenarios import scenarios
    from scripts.workflow_live_matrix import case_inventory
    output = Path(output).resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory must be new or empty")
    latest, attempts, sources, excluded = {}, [], [], None
    environments, blockers = [], []
    for path in paths:
        path = Path(path).resolve()
        data = json.loads(path.read_text())
        if data.get("mode") != "real_models":
            raise ValueError("Only original real-model reports may be merged")
        relative = lambda value: Path(os.path.relpath(value, output)).as_posix()
        sources.append({"name":path.parent.name,"path":relative(path.with_suffix(".html"))})
        environments.append({"source":relative(path),"environment":data.get("environment",{})})
        scope = set(data.get("excluded_cases",[]))
        if excluded is not None and excluded != scope:
            raise ValueError("All reports must have the same explicitly excluded cases")
        excluded = scope
        for original in data["scenarios"]:
            row = copy.deepcopy(original)
            row.setdefault("case_ids", [])
            row["source_report"] = relative(path)
            row["screenshots"] = [relative(path.parent / p) for p in row.get("screenshots",[])]
            if task := row.get("evidence",{}).get("task_id"):
                history = path.parent / f"history-{task}.json"
                row["history_path"] = relative(history) if history.exists() else None
            attempts.append(row)
            if row["name"] in scenarios:
                latest[row["name"]] = row
            elif row["name"] == "environment" and row["status"] != "passed":
                blockers.append(row)
    rows = list(latest.values())
    missing = [name for name in scenarios if name not in latest]
    passed = bool(rows) and not blockers and all(row["status"] == "passed" for row in rows)
    excluded = excluded or set()
    cases = case_inventory(rows, excluded)
    report = {"schema":1,"mode":"real_models_batches","scenarios":rows,"attempts":attempts,
        "source_reports":sources,"environment":{"batches":environments,"blockers":blockers},"planned":list(scenarios),
        "cases":cases,"excluded_cases":sorted(excluded),"not_run":missing,"passed":passed,
        "full_suite_passed":passed and not missing,
        "all_cases_passed":not blockers and all(c["status"]=="passed" for c in cases),
        "in_scope_cases_passed":not blockers and all(c["status"] in {"passed","excluded"} for c in cases)}
    output.mkdir(parents=True,exist_ok=True)
    (output / "report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
    (output / "report.html").write_text(render_report(report))
    return report


if __name__ == "__main__":
    import sys
    if sys.argv[1] == "--merge":
        merge_reports(sys.argv[3:],sys.argv[2])
        print(Path(sys.argv[2]) / "report.html")
    else:
        print(convert(sys.argv[1]))
