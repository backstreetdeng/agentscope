"""社媒口碑技能（抖音 / 小红书 / 微博）：把 MCP 的 export_model_comments_excel 包成页面可直接调用的接口。

口径红线（见 media-comment-monitor/docs/08_技能卡片_车型声量与评论报告.md）：

- 只有业务在页面上主动点击「开始生成」才发起调用；不做定时任务、不做预热、不做后台补采。
- 采集失败必须与「真的没有内容」区分：ok=false 时不得渲染成 0 条舆情。
- 结果必须带 coverage_note 与 caveats，禁止对外宣称「全量评论」。

传输层复用 integrations.market_mcp_plugins 里已注册的 social 插件（MCP HTTP 8765），
不另建连接池、不绕过 token 解析。
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

TOOL_NAME = "export_model_comments_excel"

TIME_RANGES = {"day": "近 24 小时", "week": "近 7 天", "month": "近 30 天"}
PLATFORMS = {"douyin", "xiaohongshu", "weibo", "both"}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

# 工具层错误码 -> (HTTP 状态, 给业务看的话术)。话术刻意区分「采不到」与「没有舆情」。
_ERROR_MAP: dict[str, tuple[int, str]] = {
    "provider_not_ready": (
        503,
        "数据源暂不可用（供应商自检未通过：Key/余额/网络）。这不代表该车型没有舆情，请稍后重试。",
    ),
    "all_search_failed": (
        502,
        "本轮检索全部失败（上游或网络异常），未生成报告。请稍后重试，不要当作「零舆情」使用。",
    ),
    "too_many_posts": (400, "深采作品数超出上限，请调低后重试。"),
    "budget_exceeded": (402, "本轮预计成本超出单次上限，请减少作品数或热评条数。"),
    "SkillInputError": (400, "参数不合法：时间范围只能是 day/week/month，或显式起止日期。"),
}


class SocialSkillError(Exception):
    """页面可直接展示的、带错误码的业务异常。"""

    def __init__(self, message: str, code: str = "social_skill_error", status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _clean_text(value: Any, field: str, *, limit: int = 40) -> str:
    text = str(value or "").strip()
    if not text:
        raise SocialSkillError(f"{field}不能为空", code="invalid_input")
    if len(text) > limit:
        raise SocialSkillError(f"{field}过长（上限 {limit} 字）", code="invalid_input")
    if _CONTROL_RE.search(text):
        raise SocialSkillError(f"{field}含非法字符", code="invalid_input")
    return text


def _parse_day(value: Any, field: str) -> date:
    text = str(value or "").strip()
    if not _DATE_RE.match(text):
        raise SocialSkillError(f"{field}格式应为 YYYY-MM-DD", code="invalid_input")
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise SocialSkillError(f"{field}不是有效日期", code="invalid_input") from exc


def normalize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """把页面表单收敛成工具入参；只暴露必要的两个交互项，其余按预设写死。"""
    if not isinstance(payload, dict):
        raise SocialSkillError("请求体必须是 JSON 对象", code="invalid_input")

    brand = _clean_text(payload.get("brand"), "品牌")
    model = _clean_text(payload.get("model"), "车型")

    time_range = str(payload.get("time_range") or "month").strip().lower()
    if time_range not in TIME_RANGES:
        raise SocialSkillError("时间范围只能是 day / week / month", code="invalid_input")

    start_raw = str(payload.get("start_date") or "").strip()
    end_raw = str(payload.get("end_date") or "").strip()
    if bool(start_raw) != bool(end_raw):
        raise SocialSkillError("自定义区间必须同时给出起止日期", code="invalid_input")
    if start_raw:
        start_day = _parse_day(start_raw, "起始日期")
        end_day = _parse_day(end_raw, "结束日期")
        if start_day > end_day:
            raise SocialSkillError("起始日期不能晚于结束日期", code="invalid_input")
        if end_day > date.today():
            raise SocialSkillError("结束日期不能晚于今天", code="invalid_input")

    platform = str(payload.get("platform") or "both").strip().lower()
    if platform not in PLATFORMS:
        raise SocialSkillError("平台只能是 douyin / xiaohongshu / weibo / both", code="invalid_input")

    try:
        top_posts = int(payload.get("top_posts") or 3)   # 2026-11-19 业务定版：默认 3 篇/平台先跑顺
        top_comments = int(payload.get("top_comments") or 30)
        max_queries = int(payload.get("max_queries") or 3)
    except (TypeError, ValueError) as exc:
        raise SocialSkillError("数值参数必须是整数", code="invalid_input") from exc
    if not 1 <= top_posts <= 20:
        raise SocialSkillError("深采作品数应在 1~20 之间", code="invalid_input")
    if not 1 <= top_comments <= 200:
        raise SocialSkillError("热评条数应在 1~200 之间", code="invalid_input")
    if not 1 <= max_queries <= 12:
        raise SocialSkillError("搜索词数量应在 1~12 之间", code="invalid_input")

    return {
        "brand": brand,
        "model": model,
        "platform": platform,
        "time_range": time_range,
        "top_posts": top_posts,
        "top_comments": top_comments,
        "max_queries": max_queries,
        "incremental": bool(payload.get("incremental", True)),
        "start_date": start_raw,
        "end_date": end_raw,
        "aliases": str(payload.get("aliases") or "").strip(),
    }


def _decode(result: Any) -> dict[str, Any]:
    """把 MCP 工具返回值收敛成 dict；兼容纯文本与结构化两种返回。"""
    is_error = bool(getattr(result, "isError", False))
    blocks = getattr(result, "content", None)
    if blocks is None and isinstance(result, (list, tuple)):
        blocks = result
    texts: list[str] = []
    for block in blocks or []:
        if isinstance(block, dict):
            text = block.get("text")
        else:
            text = getattr(block, "text", None)
        if text:
            texts.append(str(text))
    raw = "\n".join(texts).strip()
    if not raw and isinstance(result, str):
        raw = result.strip()
    if not raw:
        raise SocialSkillError("社媒服务返回空结果", code="empty_result", status=502)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        if is_error:
            raise SocialSkillError(f"社媒服务调用失败：{raw[:200]}", code="tool_failed", status=502) from exc
        raise SocialSkillError("社媒服务返回的不是 JSON", code="bad_payload", status=502) from exc
    if not isinstance(data, dict):
        raise SocialSkillError("社媒服务返回结构异常", code="bad_payload", status=502)
    if is_error and data.get("ok") is not False:
        data = {"ok": False, "error": "tool_failed", "message": str(data.get("message") or raw[:200])}
    return data


def _raise_for_tool_error(data: dict[str, Any]) -> None:
    if data.get("ok") is False:
        code = str(data.get("error") or "unknown_error")
        status, message = _ERROR_MAP.get(code, (502, str(data.get("message") or "社媒采集失败")))
        raise SocialSkillError(f"{message}" + ("" if code in _ERROR_MAP else f"（{code}）"), code=code, status=status)


def _social_plugin(config: dict[str, Any]):
    from .market_mcp_plugins import market_mcp_plugin_catalog

    plugins = [item for item in market_mcp_plugin_catalog(config) if item.plugin_id == "social"]
    if not plugins:
        raise SocialSkillError("社媒插件未注册（model_config 缺少 social 配置）", code="plugin_not_registered", status=500)
    plugin = plugins[0]
    if not plugin.enabled:
        raise SocialSkillError("社媒插件未启用", code="plugin_disabled", status=503)
    if not plugin.resolve_token():
        raise SocialSkillError(f"未配置 {plugin.token_env}", code="missing_token", status=500)
    return plugin


async def export_report(config: dict[str, Any], payload: dict[str, Any], *, timeout: float = 900.0,
                        progress_file: str = "") -> dict[str, Any]:
    """调用 MCP 生成 Excel 报告；返回已裁剪过的、页面可直接渲染的结果。"""
    args = normalize_payload(payload)
    plugin = _social_plugin(config)
    # 单轮采集实测：week 窗口约 100~170 秒；month/自定义区间 + 三平台 + 8 篇深采
    # 实测可达 330~400 秒（2026-11-19 小米澎程），任务制下超时放宽到 900 秒仅防僵死。
    # 与本次调用超时对齐，避免合法长任务被误判成连接失败。
    plugin = replace(plugin, timeout=timeout)

    async def _invoke() -> dict[str, Any]:
        client = plugin.build_client(plugin.resolve_token())
        tool = await client.get_tool(TOOL_NAME)
        return _decode(await tool(**args, progress_file=progress_file))

    try:
        data = await asyncio.wait_for(_invoke(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise SocialSkillError(
            f"采集超时（超过 {int(timeout)} 秒），未生成报告。请缩小时间范围或减少深采作品数后重试。",
            code="timeout",
            status=504,
        ) from exc
    except SocialSkillError:
        raise
    except BaseException as exc:  # MCP 传输层异常（连接失败 / 协议错误 / 客户端超时）
        detail = str(exc).strip() or exc.__class__.__name__
        if "timeout" in detail.lower() or "timed out" in detail.lower():
            raise SocialSkillError(
                f"采集超时（{int(timeout)} 秒内未返回），未生成报告。请缩小时间范围或减少深采作品数后重试。",
                code="timeout",
                status=504,
            ) from exc
        raise SocialSkillError(
            f"连接社媒服务失败：{detail}。请确认本地 8765 服务已启动。",
            code="transport_error",
            status=503,
        ) from exc

    _raise_for_tool_error(data)

    excel_path = str(data.get("excel_path") or "").strip()
    excel_name = str(data.get("excel_name") or "").strip()
    if not excel_path or not excel_name:
        raise SocialSkillError("社媒服务未返回报告文件", code="missing_report_file", status=502)

    summary = data.get("summary") or {}
    meta = data.get("meta") or {}
    return {
        "ok": True,
        "excel_path": excel_path,
        "excel_name": excel_name,
        "file_size_kb": data.get("file_size_kb"),
        "sheets": data.get("sheets") or [],
        "summary": summary,
        "meta": meta,
        "coverage_note": data.get("coverage_note") or "",
        "caveats": data.get("caveats") or [],
        "mock": bool(data.get("mock") or meta.get("mock")),
    }


def store_copy(excel_path: str, target_dir: Path) -> Path:
    """把报告复制到本站可下载目录，避免依赖另一工程的磁盘路径长期存在。"""
    source = Path(excel_path)
    if not source.is_file():
        raise SocialSkillError("报告文件不存在，可能已被清理", code="report_file_missing", status=502)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    if source.resolve() != target.resolve():
        target.write_bytes(source.read_bytes())
    return target


def resolve_report_file(target_dir: Path, name: str) -> Path:
    """只允许下载本站报告目录内的 .xlsx，阻断路径穿越。"""
    raw = str(name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        raise SocialSkillError("报告文件名不合法", code="invalid_input", status=400)
    if not raw.lower().endswith(".xlsx"):
        raise SocialSkillError("只支持下载 xlsx 报告", code="invalid_input", status=400)
    root = target_dir.resolve()
    candidate = (root / raw).resolve()
    if candidate.parent != root or not candidate.is_file():
        raise SocialSkillError("报告不存在或已被清理", code="report_not_found", status=404)
    return candidate


# ---------------- 任务制：创建任务 → 轮询状态 → 完成取报告 ----------------
# 2026-11-19：同步等待「5 分钟内必须返回」不专业也不可靠（实测月窗口三平台约 330~400 秒，
# 曾被 300 秒超时拦下）。改为：POST 立即返回 job_id，后台线程执行，页面按 job_id 轮询
# 阶段与进度（进度由 8765 采集侧写入 progress 文件，此处读取合并）。

import threading  # noqa: E402
import time as _time  # noqa: E402
import uuid  # noqa: E402

JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
JOB_TTL_S = 7200            # 任务结果保留 2 小时，过期清理（数据已入库，重跑走增量）
MCP_JOB_TIMEOUT_S = 900.0   # 后台任务僵死保护：15 分钟（正常最慢实测 <7 分钟）


def start_report_job(config: dict[str, Any], payload: dict[str, Any],
                     progress_dir: Path, on_done=None) -> dict[str, Any]:
    """创建采集任务：参数同步校验（非法直接 400），合法则起后台线程并立即返回 job_id。

    on_done(result)：后台任务结束后的回调（在后台线程内执行），用于把 Excel
    拷贝到 7860 的下载目录等收尾动作；回调异常不影响 job 状态。
    """
    args = normalize_payload(payload)          # 校验失败在此同步抛 SocialSkillError
    job_id = _time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    progress_dir.mkdir(parents=True, exist_ok=True)
    progress_file = str(progress_dir / f"{job_id}.json")
    job: dict[str, Any] = {
        "job_id": job_id, "state": "running", "stage": "queued",
        "detail": "任务已创建，正在连接数据底座", "done": 0, "total": 0,
        "created_at": _time.time(), "result": None, "error": None, "message": "",
    }
    with _JOBS_LOCK:
        _cleanup_expired_jobs_locked()
        JOBS[job_id] = job
    threading.Thread(target=_run_job, daemon=True,
                     args=(config, args, job, progress_file, on_done)).start()
    return {"job_id": job_id}


def _run_job(config: dict[str, Any], args: dict[str, Any], job: dict[str, Any],
             progress_file: str, on_done=None) -> None:
    try:
        result = asyncio.run(export_report(config, args, timeout=MCP_JOB_TIMEOUT_S,
                                           progress_file=progress_file))
        if result.get("ok") is False:
            job.update(state="error", error=str(result.get("error")),
                       message=str(result.get("message") or "采集失败"),
                       stage="error", detail=str(result.get("message") or "采集失败"))
        else:
            if on_done:
                try:
                    on_done(result)
                except Exception as exc:
                    # 收尾失败不影响任务结果，但要留下线索（download_path 缺失时能定位）
                    job["finalize_error"] = f"{type(exc).__name__}: {str(exc)[:150]}"
            job.update(state="done", result=result,
                       stage="done", detail="报告已生成")
    except SocialSkillError as exc:
        job.update(state="error", error=exc.code, message=str(exc),
                   stage="error", detail=str(exc))
    except BaseException as exc:               # 后台线程兜底：任何异常都要落到 job 上
        job.update(state="error", error="internal_error", message=str(exc)[:200],
                   stage="error", detail=str(exc)[:120])
    job["finished_at"] = _time.time()


def _cleanup_expired_jobs_locked() -> None:
    now = _time.time()
    for jid in [j for j, v in JOBS.items() if now - v.get("created_at", now) > JOB_TTL_S]:
        JOBS.pop(jid, None)


def get_report_job(job_id: str, progress_dir: Path) -> dict[str, Any]:
    """查询任务状态；running 时合并 8765 侧写的实时进度文件。"""
    with _JOBS_LOCK:
        job = JOBS.get(str(job_id or ""))
    if not job:
        raise SocialSkillError("任务不存在或已过期，请重新生成。", code="job_not_found", status=404)
    out = {k: job.get(k) for k in ("job_id", "state", "stage", "detail",
                                   "done", "total", "error", "message",
                                   "finalize_error")}
    if job["state"] == "running":
        try:
            with open(progress_dir / f"{job['job_id']}.json", encoding="utf-8") as f:
                p = json.load(f)
            if p.get("stage"):
                out["stage"] = p["stage"]
            if p.get("detail"):
                out["detail"] = p["detail"]
            out["done"] = int(p.get("done") or 0)
            out["total"] = int(p.get("total") or 0)
        except Exception:
            pass                                # 进度文件尚未写出时保持 queued 状态
    elif job["state"] == "done":
        out["result"] = job.get("result")
    return out
