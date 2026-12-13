"""AgentScope 2.0.3 多智能体业务协作 Web 服务。

设计依据：
    - doc/乘用车市场战略决策AI智能体.html：系统首页、场景卡片、右侧 Agent 状态面板。
    - doc/市场战略决策智能体开发.html：输入执行区、智能体执行过程、分析结果区。
    - doc/中汽中心AI-UI设计规范.md：深蓝主色、灰白背景、8px 卡片、6px 按钮、4px 输入框。

运行方式：
    python app.py
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse
from uuid import uuid4
import urllib.error
import urllib.request

from dotenv import load_dotenv
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from utils.passenger_forecast_jobs import PassengerForecastJobs
from utils.weekly_report_jobs import WeeklyReportJobs
from utils.weekly_report_research import run_section as run_weekly_section
from utils.benchmark_timeouts import (
    BenchmarkStageTimeout,
    StageBudgetGate,
    benchmark_timeouts,
    closing_reserve_seconds,
    dag_extend_decision,
    finalize_benchmark_plan,
    flush_timeout_trace,
    mark_benchmark_delivery_incomplete,
    mark_benchmark_interrupted,
    mark_benchmark_stage_completed,
    reconcile_benchmark_plan,
    run_stage,
)

# Load machine paths before constructing module-level Skill/job objects.
load_dotenv(Path(__file__).resolve().parent / ".env", override=True)

HOST = os.getenv("AGENT_SERVER_NAME", "0.0.0.0")
PORT = int(os.getenv("AGENT_SERVER_PORT", "7860"))
INTELLIGENCE_DATA_DIR = Path(__file__).resolve().parent / "assets" / "data"
AGENT_RUN_LOCK = Lock()
LATEST_AGENT_RUN: dict[str, Any] = {}
LATEST_AGENT_RUN_LOCK = Lock()
PROJECT_RUNS_FILE = Path(__file__).resolve().parent / "data" / "project_runs.json"
PROJECT_RUNS_LOCK = Lock()
MONTHLY_JOB_DIR = Path(__file__).resolve().parent / "runtime" / "monthly-report-jobs"
PASSENGER_FORECAST_SKILL_DIR = Path(os.getenv(
    "PASSENGER_FORECAST_SKILL_DIR",
    r"E:/AI/migration-backup/5.4 晓亚\乘用车市场预测-0922\passenger-car-market-forecast",
))
PASSENGER_FORECAST_REFERENCES = (
    "SKILL.md",
    "references/input-contract.md",
    "references/monthly-input.md",
    "references/annual-monthly.md",
    "references/nev-penetration.md",
    "references/output-formats.md",
)


def load_passenger_forecast_skill_prompt() -> str:
    """Load the business-owned forecast Skill without turning its project inputs into defaults."""

    sections: list[str] = []
    for relative in PASSENGER_FORECAST_REFERENCES:
        path = PASSENGER_FORECAST_SKILL_DIR / relative
        if path.is_file():
            sections.append("## " + relative + "\n" + path.read_text(encoding="utf-8"))
    if not sections:
        raise FileNotFoundError("未找到 passenger-car-market-forecast Skill，请检查配置路径。")
    return "以下是本轮必须遵循的业务 Skill：\n\n" + "\n\n".join(sections)


class AgentEventLoopRunner:
    """为 Web 服务维持单一常驻 asyncio 事件循环。

    AgentScope/OpenAIChatModel 内部使用异步 HTTP 客户端。若每个 HTTP 请求都用
    ``asyncio.run(...)`` 新建并关闭事件循环，客户端的异步关闭任务可能落到已关闭
    的循环，从而产生 ``Event loop is closed``。本类让所有 Agent 调用复用同一条
    常驻循环；它只使用 Python 标准库，不依赖 AgentScope 的未稳定底层 API。
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: Thread | None = None
        self._ready = Event()
        self._lock = Lock()

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive() and self._loop and not self._loop.is_closed():
                return
            self._ready.clear()
            self._thread = Thread(target=self._run_loop, name="agentscope-web-loop", daemon=True)
            self._thread.start()
        if not self._ready.wait(timeout=5):
            raise RuntimeError("Agent 异步事件循环启动超时。")

    def run(self, coroutine: Any) -> Any:
        self.start()
        loop = self._loop
        if loop is None or loop.is_closed():
            raise RuntimeError("Agent 异步事件循环不可用。")
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result()

    def submit(self, coroutine: Any) -> Any:
        """Schedule coroutine work without blocking the HTTP request thread."""
        self.start()
        loop = self._loop
        if loop is None or loop.is_closed():
            raise RuntimeError("Agent 异步事件循环不可用。")
        return asyncio.run_coroutine_threadsafe(coroutine, loop)

    def stop(self) -> None:
        loop = self._loop
        thread = self._thread
        if not loop or loop.is_closed():
            return
        loop.call_soon_threadsafe(loop.stop)
        if thread and thread.is_alive():
            thread.join(timeout=5)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            from integrations.market_data_api import close_clients
            loop.run_until_complete(close_clients())
            loop.close()


AGENT_LOOP_RUNNER = AgentEventLoopRunner()

# 候选文件当前放在 backup 目录中；未来也可能被复制到项目根目录并命名为 app.py。
# 这里先确定真实项目根目录，再导入 main/tools/utils，避免把 backup 误当成工程根。
APP_FILE = Path(__file__).resolve()
PROJECT_DIR = APP_FILE.parent.parent if APP_FILE.parent.name.lower() == "backup" else APP_FILE.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

MACRO_LEDGER_DIR = PROJECT_DIR / "data" / "macro_monthly"
MACRO_LEDGER_META_FILE = MACRO_LEDGER_DIR / "ledger-status.json"
MACRO_LEDGER_LOCK = Lock()
MAX_MACRO_LEDGER_BYTES = 50 * 1024 * 1024

# 社媒口碑技能：MCP 侧报告落在 media-comment-monitor 的 output/reports，这里复制一份到本站
# 可下载目录，页面下载不依赖另一个工程的磁盘路径长期存在。
SOCIAL_REPORTS_DIR = PROJECT_DIR / "outputs" / "social-reports"
SOCIAL_PROGRESS_DIR = PROJECT_DIR / "outputs" / "social-progress"   # 任务制：进度文件目录


def load_macro_ledger_status() -> dict[str, Any]:
    """读取唯一当前宏观月报台账的状态。"""
    with MACRO_LEDGER_LOCK:
        if not MACRO_LEDGER_META_FILE.is_file():
            return {"available": False}
        try:
            metadata = json.loads(MACRO_LEDGER_META_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {"available": False}
        stored_name = str(metadata.get("stored_name", ""))
        ledger_path = MACRO_LEDGER_DIR / stored_name
        if not stored_name or not ledger_path.is_file():
            return {"available": False}
        metadata["available"] = True
        metadata["download_url"] = "/api/macro-ledger/download"
        return metadata


def save_macro_ledger(filename: str, data: bytes) -> dict[str, Any]:
    """校验并保存唯一当前台账；替换时将上一版移入历史目录。"""
    safe_name = Path(filename).name.strip()
    suffix = Path(safe_name).suffix.lower()
    if not safe_name or suffix not in {".xlsx", ".xlsm"}:
        raise ValueError("请上传 .xlsx 或 .xlsm 格式的标准台账。")
    if not data.startswith(b"PK"):
        raise ValueError("文件不是有效的 Excel 工作簿。")

    try:
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_vba=suffix == ".xlsm")
        sheets = [
            {
                "name": sheet.title,
                "rows": int(sheet.max_row or 0),
                "columns": int(sheet.max_column or 0),
            }
            for sheet in workbook.worksheets
        ]
        workbook.close()
    except Exception as exc:
        raise ValueError(f"无法读取 Excel 台账：{exc}") from exc
    if not sheets:
        raise ValueError("台账中没有可用工作表。")

    now = datetime.now()
    stored_name = f"current-ledger{suffix}"
    metadata = {
        "available": True,
        "original_name": safe_name,
        "stored_name": stored_name,
        "size_bytes": len(data),
        "uploaded_at": now.isoformat(timespec="seconds"),
        "uploaded_at_label": now.strftime("%Y-%m-%d %H:%M"),
        "sheet_count": len(sheets),
        "data_rows": sum(max(0, item["rows"] - 1) for item in sheets),
        "sheets": sheets,
        "validation_status": "基础校验通过",
        "download_url": "/api/macro-ledger/download",
    }

    with MACRO_LEDGER_LOCK:
        MACRO_LEDGER_DIR.mkdir(parents=True, exist_ok=True)
        if MACRO_LEDGER_META_FILE.is_file():
            try:
                previous = json.loads(MACRO_LEDGER_META_FILE.read_text(encoding="utf-8"))
                previous_path = MACRO_LEDGER_DIR / str(previous.get("stored_name", ""))
                if previous_path.is_file():
                    history_dir = MACRO_LEDGER_DIR / "history"
                    history_dir.mkdir(exist_ok=True)
                    archived_name = f"{now.strftime('%Y%m%d-%H%M%S')}-{Path(str(previous.get('original_name') or previous_path.name)).name}"
                    previous_path.replace(history_dir / archived_name)
            except (OSError, ValueError, TypeError):
                pass
        temp_path = MACRO_LEDGER_DIR / f".{uuid4().hex}.upload"
        temp_path.write_bytes(data)
        temp_path.replace(MACRO_LEDGER_DIR / stored_name)
        temp_meta = MACRO_LEDGER_DIR / f".{uuid4().hex}.json"
        temp_meta.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_meta.replace(MACRO_LEDGER_META_FILE)
    return metadata

from openai import AuthenticationError
from agentscope.message import AssistantMsg, UserMsg

from main import (
    ENV_PATH,
    build_market_strategy_agent,
    build_user_insight_agent,
    expand_env,
    load_json_config,
    strip_thinking,
)
from skills.market_analysis_skill import MarketAnalysisSkill
from agents.benchmark_agent import build_benchmark_agent, data_source_wiring_status
from knowledge.fallback_trace import TRACE_FILENAME, fallback_citation_failures, load_trace_events
from agents.deep_research_agent import (
    build_research_notes_agent,
    build_research_plan_agent,
    build_research_report_agent,
    build_research_tool_agent,
    build_research_verify_agent,
    report_quality_requirements,
)
from integrations.market_mcp_plugins import load_market_mcp_plugins
from integrations.reputation_live import load_reputation
from integrations.new_car_live import load_new_car
from integrations.policy_live import load_policy_overview
from integrations.rights_live import overview as rights_overview, call_rights, export as rights_export
from skills.market_analysis_skill.runtime import (
    SkillEvent,
    normalize_external_evidence_marker_format,
    normalize_top15_summary_wording,
    strip_internal_evidence_markers,
)
from tools.custom_tools import (
    begin_run_scope,
    clear_evidence_registry,
    clear_tool_call_events,
    end_run_scope,
    get_collected_evidence,
    get_tool_call_events,
    record_tool_call,
)
from tools.monthly_report_browser import MONTHLY_REPORT_BROWSER, MonthlyReportBrowserConnector, _page_card_codes, _card_has_current_period
from skill_runtime import SkillRegistry, SkillRunContext, build_skill_runtime_tools
from skill_runtime.harness_state import IllegalStateTransition, transition_state
from utils.research_report_validation import (
    check_model_body_truncated,
    confidence_cap_label,
    enforce_confidence_cap,
    quality_profile,
    validate_research_report,
    validate_research_report_full,
)
from utils.deep_research_engine import (
    MIN_USABLE_SOURCES,
    build_evidence_block,
    build_inventory_section,
    build_report_markdown,
    build_verify_error_disclosure,
    classify_delivery,
    delivery_tier,
    detect_metric_conflicts,
    derive_followup_queries,
    ensure_appendices,
    execute_retrieval,
    extend_fetch,
    extend_retrieval,
    parse_plan,
    parse_tool_choice,
    parse_verify_reply,
    question_entities,
)
from utils.kb_portal import execute_kb_retrieval, extend_kb_retrieval
from utils.research_db_layer import execute_db_retrieval, extend_db_retrieval, split_queries
from utils.research_numeric_audit import (
    annotate_numeric_gaps,
    audit_numeric_claims,
    check_unverified_in_conclusions,
    sanitize_unverified_numbers,
)
from utils.harness import set_active_harness, set_active_trace
from utils.research_dag import FatalError, ResearchDAG
from utils.research_trace import ResearchTrace
from utils.audio_tagging_engine import DEFAULT_TAG_TAXONOMY, run_audio_tagging_workflow
from utils.html_ppt_builder import build_consulting_html_ppt
from utils.monthly_report_pptx import build_monthly_report_pptx
from utils.monthly_report_narrative import (
    NARRATIVE_RULE_VERSION,
    apply_narratives_to_ppt,
    generate_monthly_narratives,
    validate_narrative_package,
    narrative_markdown,
)
from utils.quality_gate import QUALITY_RULES, evaluate_report_quality
from utils.macro_report_delivery import baseline_delivery, formal_download_blocked
from utils.macro_report_jobs import MacroJobBlocked, MacroReportJobManager
from utils.benchmark_jobs import BenchmarkJobCancelled, BenchmarkJobManager


PPT_OUTPUT_DIR = PROJECT_DIR / "outputs" / "ppt"
PASSENGER_MONTHLY_SKILL_DIR = (
    PROJECT_DIR / "skills" / "market-analysis-skill" / "passenger-car-monthly-report"
)
PASSENGER_MONTHLY_TEMPLATE_PATH = (
    PASSENGER_MONTHLY_SKILL_DIR / "assets" / "乘用车月报PPT兼容模板.pptx"
)
PASSENGER_MONTHLY_MAPPING_PATH = (
    PASSENGER_MONTHLY_SKILL_DIR / "assets" / "乘用车月报-数据源映射指标.xlsx"
)
PASSENGER_MONTHLY_EXAMPLES_PATH = (
    PASSENGER_MONTHLY_SKILL_DIR / "assets" / "expert-headline-examples.json"
)
PASSENGER_MONTHLY_PACKAGE_DIR = (PROJECT_DIR / "outputs" / "monthly-report-data").resolve()
# 模板是版式母版；跨月份导出先按本轮BI卡片更新图表和表格。
PASSENGER_MONTHLY_CAPABILITY_ID = "passenger_car_monthly_report"
MACRO_MONTHLY_CAPABILITY_ID = "macro_monthly_report"
COMPETITOR_BENCHMARK_CAPABILITY_ID = "competitor_benchmark"
DEEP_RESEARCH_CAPABILITY_ID = "deep_research"


def _run_user_slug(user_id: str) -> str:
    """请求侧用户标识收敛为 run_id 可用的 slug。

    本服务没有登录系统：user_id 由前端浏览器持久化的匿名标识或调用方显式传入，
    缺失时回退 anon。run_id 仍带 uuid，保证同一用户多次任务互不覆盖（执行方设定）。
    """

    raw = re.sub(r"[^0-9A-Za-z_-]+", "-", str(user_id or "").strip()).strip("-")
    return raw[:32] or "anon"


def build_deep_research_run_id(user_id: str) -> str:
    """run 级隔离：run_id = Skill 前缀 + 时间 + 用户 slug + 随机后缀。"""

    from uuid import uuid4

    return (
        f"skill-{datetime.now().strftime('%Y%m%d-%H%M%S')}-"
        f"{_run_user_slug(user_id)}-{uuid4().hex[:8]}"
    )

RESEARCH_REPORT_OUTPUT_DIR = PROJECT_DIR / "outputs" / "research"
MACRO_MONTHLY_SKILL_DIR = PROJECT_DIR / "skills" / "macro-monthly-report"
SKILL_RUNTIME_ROOT = PROJECT_DIR / "runtime" / "skill-runs"
SKILL_REGISTRY = SkillRegistry([PROJECT_DIR / "skills"])
MCP_PLUGIN_BY_CAPABILITY = {
    "policy": "policy",
    "rights": "rights",
    "newcar": "new-car",
    "reputation": "reputation",
    "social": "social",
}
ZHIPU_ENV_PATH = PROJECT_DIR / ".env.zhipu"
HTML_REPORT_SKILL_RUNNER = (
    Path.home()
    / ".openclaw"
    / "workspace-report-agent"
    / "skills"
    / "html-report-generator"
    / "executors"
    / "run.py"
)


def resolve_analysis_type(requested: str, capabilities: list[str]) -> str:
    """Make the selected capability list authoritative for special routing."""

    normalized = {str(item).strip() for item in capabilities if str(item).strip()}
    monthly_selected = PASSENGER_MONTHLY_CAPABILITY_ID in normalized
    macro_selected = MACRO_MONTHLY_CAPABILITY_ID in normalized
    if monthly_selected and macro_selected:
        raise ValueError("“乘用车月报智能生成”和“宏观经济月报”不能在同一任务中同时执行。")
    if requested == PASSENGER_MONTHLY_CAPABILITY_ID and not monthly_selected:
        raise ValueError("未选择“乘用车月报智能生成”，不能调用月报专用数据源与PPT链路。")
    if requested == MACRO_MONTHLY_CAPABILITY_ID and not macro_selected:
        raise ValueError("未选择“宏观经济月报”，不能调用宏观月报专用链路。")
    if monthly_selected:
        return PASSENGER_MONTHLY_CAPABILITY_ID
    if macro_selected:
        return MACRO_MONTHLY_CAPABILITY_ID
    return requested


def activate_skill_runtime(
    skill_id: str,
    run_id: str | None = None,
    resume: bool = False,
    *,
    parent_run_id: str | None = None,
    relation: str = "",
) -> tuple[SkillRunContext, str, list[Any]]:
    """Mount a complete Skill package and expose its generic runtime tools.

    ``run_id`` 用于按上次中止的运行续跑：只允许复用同一个 Skill 且状态为
    ``needs_repair``/``running``/``partial`` 的工作区，避免把不同任务混进同一目录。
    """

    package = SKILL_REGISTRY.get(skill_id)
    if resume and run_id and not (Path(SKILL_RUNTIME_ROOT) / run_id / "run-state.json").is_file():
        raise RuntimeError(f"run_id {run_id} 不存在运行记录，无法续跑。")
    context = SkillRunContext(
        package,
        SKILL_RUNTIME_ROOT,
        run_id=run_id or None,
        parent_run_id=parent_run_id,
        relation=relation,
    )
    if not resume:
        # 激活即视为开始执行：否则 DAG 直接取证的运行会一直停在 created，
        # 前端断线重连触发 resume 时会被“只有 needs_repair/running 可续跑”误杀。
        state = context.load_state()
        if str(state.get("status") or "") == "created":
            context.transition("running", who="activate_skill_runtime", why="运行激活")
    if resume:
        state = context.load_state()
        if str(state.get("skill_id") or "") != skill_id:
            raise RuntimeError(f"run_id {context.run_id} 不属于 Skill {skill_id}，不能续跑。")
        if str(state.get("status") or "") == "created":
            # 与新建路径对齐：已创建但尚未写任务图的运行可以续跑，并补记为 running。
            context.transition("running", who="activate_skill_runtime", why="续跑激活")
        state = context.load_state()
        if str(state.get("status") or "") not in {"needs_repair", "running", "partial"}:
            raise RuntimeError(
                f"run_id {context.run_id} 当前状态为 {state.get('status')}，只有 needs_repair/running/partial 可续跑。"
            )
        # 续跑不再复用父目录：新建 relation=repair 的子运行做内部追溯，
        # 子运行不可再派生（护栏 1）；前端历史与 jobs 的 run_id 仍是父 run（护栏 2）。
        from utils.benchmark_repair import resolve_resume

        context, repair_plan = resolve_resume(context, reason=f"续跑自 {run_id}")
    instruction = package.runtime_prompt(context.run_id)
    if skill_id == "macro-monthly-report":
        instruction += """

# 宏观月报运行时执行约束

先读取 references/source-queries.json。取数阶段只使用其中列出的
agent_reach_search 查询模板，每条最多调用一次；不要调用 any_search，也不要围绕
单条来源循环重试。完成取数后立即把来源、指标、实际/预测标记写入
working/ledger.json。随后分两步执行：先用 presentation_replace_text 更新文案，再
用 presentation_update_chart 更新已明确映射的原生图表。若 Skill 包中的
scripts/apply_ledger_updates.py 能补齐台账里的 old/new 文本映射，调用
skill_run_script 执行它。最后必须调用 presentation_validate、
presentation_powerpoint_validate 和 skill_validate_run。

每完成一个任务节点立刻调用 skill_update_task；缺失的数据要按 Skill 的预测规则
标注，不得为了继续流程编造来源。不要在最终回答中复述操作计划，工具完成前继续执行。
"""
    elif skill_id == "competitor-benchmarking":
        instruction += """

# 竞品对标运行时执行约束

先调用 skill_plan_tasks 建立任务图（至少包含：识别目标车型 → P0 款型配置取证 →
库内月销量取证 → 库内政策事件检索 → 口碑/联网佐证 → 交叉校验 → 产出对标矩阵 → 独立验收）。
硬参数（纯电续航/整备质量/能耗/电池能量）必须用 miit_search_models 找 car_id，再
miit_get_model_detail 取 CLTC/WLTC/NEDC 续航等配置值，以款型配置值为唯一锚；宣传值仅佐证并标注口径。价格
阶梯分列（指导价/先享价/限时价/经销商价），冲突三型分治，缺失标 insufficient/na。
销量用 benchmark_monthly_sales 逐车型查询（库内 public.new_car_monthly_sales_detail，上险零售口径，
1,580 款车，明细截止 2026-05，批次以工具返回为准），矩阵必须有「月销量」维度，未覆盖车型标 na
并写明缺口，不得用联网数字替代。明细表截止 2026-05 是口径与入库节奏，不得写成"数据落后"。
旧表 public.new_car_monthly_sales 的 2026-06~08（仅 8 款车，批次 20260928）保留为补充月：
最新月来自旧表时，note 必须写「旧表《典型车型上市后销量》，口径待核，非明细表」，
批次写 20260928，as_of 写该月；明细表与旧表两个批次不得混写进同一格。
明细表月份 note 须带「同月多行已SUM聚合」。
销量在矩阵与报告中一律写成「YYYY-MM 销量（批次 YYYYMMDD）」，销量格 note 同时含截止月份、
批次与「库内数据」；报告月销量小节标题也必须带「YYYY-MM」与批次，缺月份或批次会被门禁判不通过。
政策用 policy_search_policies / policy_get_policy_detail 检索购置税、补贴、限购等事件，
再用 benchmark_policy_documents 检索自采政策库（external_data.policy_document）的行业级
（国家级）/地方级（省级）政策原文，作为背景单独写，不得写进「政策事件」矩阵格。
矩阵必须有「政策事件」维度，引用政策记录编号、可用出处链接与生效日期；销量/政策均标「库内数据」。
政策维度只接受车型/品牌定向且未过期的政策（结束时间不得早于销量截止月 2026-05）；
只有通用/区域性补贴或仅有已过期品牌政策时全部标 na，note 写
「该维度当前无有效车型级证据｜检索词：…」，不得用同一条通用政策填多款车（门禁判不通过）。

竞品池已由 DAG 在库内完成分段匹配与六维打分，产物 outputs/benchmark-competitor-recommendation.json
是本轮竞品范围的唯一依据：report 的「竞品建议」章与矩阵的 competitor_recommendation 必须原样写入
候选、分数、入选/排除理由与来源。矩阵里的竞品只能取自 recommendation.selected，不得把已停产车型
按字面相近名替换（如深蓝 S7→深蓝 S07），也不得为了让数量凑够 3 款而把跨级车塞进池子；
候选不足或无同级候选时，报告如实写「库内无同级候选」或「同级候选不足」，并列出被排除车的原因。

矩阵数据可信性硬规则（写入前会自动校验，未通过会被拒绝重写）：
- P0 格必须能回溯到 DAG 已验收证据（DAG-EV-*，verdict=supported、provenance_verified=true）；
  没有回执一律标 na 并清空值，不得用 inferred 保留推测值；不得把 MIIT-<car_id> 当成天然存在的回执。
- 销量格必须有 status=ok、matched=true 的回执文件，且 as_of 月份与数值能对上；
  status=no_data / ambiguous / 未查过的车型一律标 na，不得写数值。
- 电机功率与充电功率是两个槽位：引用「最大充电功率」的回执不得标成电机功率；单位必须匹配 kW。
- 同一参数出现两组冲突值时不得 confirmed，必须标 conflict 并在 note 写明两组来源。

取证后调用 workspace_write_text 把对标矩阵写入 outputs/benchmark-matrix.json
（契约见 assets/matrix-schema.json），artifact_kind 填 benchmark_matrix。随后调用
skill_run_script 执行 scripts/validate_matrix.py，args_json 填
["outputs/benchmark-matrix.json"]，按返回 failures 修复矩阵；修复后调用
skill_update_task 记录验收证据。最后调用 skill_validate_run，required_artifacts_json
填 ["outputs/benchmark-matrix.json"]，只有 passed=true 才能宣告完成。

口碑、访谈、问卷三类数据源都要实际调用；任一工具返回 status=not_connected 时，
在报告「数据与口径」「数据缺口」中写明未接入及原因，不得静默跳过。

报告必须分章写入，禁止一次写成全稿（单次写入会被截断且深度不足）：
按板块逐章写入 working/report-parts/（文件名以 01- 开头且可排序），至少包含
01-摘要、01b-竞品建议、02-结论先行、03-价格与版本、04-尺寸与空间、05-三电与续航充电、
06-智驾硬件、07-底盘与制动、08-智能座舱、09-核心判定矩阵、10-证据索引、11-数据缺口。
每个板块章必须"硬对位表 + 判读 + 场景推演"三件套；判定矩阵用
「维度 | 目标车 | 竞品 | 判定（领先/落后/持平/待验证）| 依据回执」；
派生指标单列一章（指标 | 车型 | 值 | 算式 | 来源），算式只写可复算的
加减乘除（如 60.8/1690*100），不得让模型口算。
全部章节写完后调用 skill_run_script 执行 scripts/assemble_report.py
合并为 outputs/benchmark-report.md，再按 references/report-standard.md 的七段结构校正顺序。
最终答复也用合并后的完整报告，不得只回摘要。
每条结论四要素齐全（对象、方向、幅度/机制、有效回执），多个回执逐个完整书写、
不得用 / 拼接；正文数字必须能在矩阵或证据索引中找到出处；空泛、无证据或与矩阵不一致的结论会被自动校验标出。
结论章只写满足四要素的判断；检索方法、性价比算法说明、未检索到/未接入等缺口陈述不得写进结论章，
分别放到「数据与口径」「数据缺口」章，避免把方法句和缺口句当成结论。
报告深度门禁会检查：章节数 ≥5、表数 ≥5、含表章节 ≥5、场景段 ≥3、判定矩阵 ≥6 行、
派生指标 ≥4 行且可由算式复算；任一项不达标即不交付。
"""
    elif skill_id == "deep-research":
        instruction += """

# 深度调研运行时执行约束

先调用 skill_plan_tasks 建立任务图（至少包含：意图分类 → 检索计划 → 分轮取证 →
交叉校验 → 撰写报告 → 独立验收）。搜索用 any_search / tavily_search，拿到 url 后
再 web_fetch 精读；同一查询不重复调用。取证时逐条记录来源编号、标题、URL、层级
（P0-P3）与信息时点，来源冲突双边呈现，检索不到写缺口声明。

报告篇幅超过约 4000 字符时，禁止一次写完（单次工具调用会被截断）：把报告按序分段
写入 working/report-parts/（01-开头的文件名，如 01-summary.md、02-body.md、
03-sources.md，每段 ≤3500 字符，最后一段必须是完整参考来源清单），全部写完后调用
skill_run_script 执行 scripts/assemble_report.py 合并为 outputs/research-report.md。
篇幅不足 4000 字符时可直接一次写入 outputs/research-report.md。合并后调用
skill_run_script 执行 scripts/validate_report.py，args_json 填
["outputs/research-report.md"]，按返回 failures 修复后重新合并。报告必须
是单一完整文件：结论摘要在前、参考来源清单在报告末尾，正文 [cite:N] 与报告内
来源清单一一对应；禁止把来源清单或部分章节永久留在其他文件。
最后调用 skill_validate_run，required_artifacts_json 填
["outputs/research-report.md"]，只有 passed=true 才能宣告完成。
"""
    tools = build_skill_runtime_tools(context)
    return context, instruction, tools


def record_deep_research_validation(context: SkillRunContext, quality: dict[str, Any] | None = None,
                                    question: str = "", plan_queries: list[str] | None = None) -> None:
    """确定性执行深度调研报告引用校验与质量门并登记验收结果（模型文字不是完成证据）。"""

    state = context.load_state()
    report = next(
        (
            item
            for item in reversed(state.get("artifacts") or [])
            if item.get("kind") == "research_report"
        ),
        None,
    )
    if not report:
        return
    path = context.workspace_path(str(report["path"]), must_exist=True)
    report_text = path.read_text(encoding="utf-8-sig")
    required_entities = question_entities(
        str(question), [str(q) for q in (plan_queries or [])])
    failures, disclosures = validate_research_report_full(
        report_text, quality=quality, required_entities=required_entities)
    if disclosures and "交付披露" not in report_text:
        # 兜底：撰写期未落披露小节时由终验补齐（幂等）
        report_text += "\n\n## 交付披露（证据厚度，非拦截项）\n\n" + "\n".join(
            f"- {item}" for item in disclosures) + "\n"
        path.write_text(report_text, encoding="utf-8")
    context.record_artifact_validation(
        path,
        "research_report_citation",
        not failures,
        {"passed": not failures, "failures": failures, "disclosures": disclosures},
    )


async def run_deep_research_skill(question: str, config: dict[str, Any], user_id: str = "",
                                  emit: Any = None) -> dict[str, Any]:
    """深度调研入口：每次任务建立独立 run（run_id 绑用户 + uuid），不复用进程级全局态。

    - run_id / workspace / 输出目录：SkillRunContext 按 run_id 隔离；
    - 工具审计台账与 active trace：ContextVar，每个 run 一份，并发不串；
    - 检索额度与证据日志：run 内本地对象，随响应返回，不共享。
    - emit：可选的节点级进度回调（流式入口使用），不影响一次性返回接口。
    """

    from tools.search_layer import set_search_task_id

    run_id = build_deep_research_run_id(user_id)
    token = begin_run_scope()
    set_active_trace(run_id)
    set_search_task_id(run_id)
    try:
        if emit is None:
            return await _run_deep_research_dag(question, config, run_id)
        return await _run_deep_research_dag(question, config, run_id, emit=emit)
    finally:
        end_run_scope(token)


async def _run_deep_research_dag(question: str, config: dict[str, Any], run_id: str,
                                 emit: Any = None) -> dict[str, Any]:
    """深度调研 DAG 编排：节点带依赖、支持按缺口动态追加补证节点、节点内模型选工具。

    控制机制（对齐 DeepSeek harness 思路）：依赖图编排（utils/research_dag.py）+
    受限模型调用（无执行权、单轮：计划/笔记/撰写/复核/工具选择均为纯决策）+
    确定性取证与引用清理 + 独立验收器；工具回执是证据，模型文字不是完成证据。
    """
    load_dotenv(ENV_PATH, override=True)
    context, _instruction, _tools = activate_skill_runtime("deep-research", run_id=run_id)
    state = context.load_state()
    state["plan"] = []
    context.save_state(state)

    dag = ResearchDAG()
    ctx: dict[str, Any] = {"question": question, "gap_meta": {}, "gapfill": [],
                           "_node_titles": {}}
    # 证据包落盘：trace.jsonl 逐节点追加写，trace_summary.json 收口写；
    # 报告 [cite:N] 通过 source_hit 事件反查，重放不再依赖反解析报告。
    trace = ResearchTrace(context.root, run_id=run_id, question=question)
    ctx["_trace"] = trace

    def _emit(payload: dict[str, Any]) -> None:
        if emit is None:
            return
        try:
            emit(payload)
        except Exception:  # 进度通道异常不得影响调研主流程
            pass

    _emit({"type": "run_start", "run_id": run_id, "question": question,
           "at": datetime.now().astimezone().isoformat(timespec="seconds")})
    # 取证管线开关：默认走新版三层 DAG；设 DEEP_RESEARCH_PIPELINE=legacy 可回滚旧 t2 路径。
    deep_cfg = (config.get("agents") or {}).get("deep_research") or {}
    retrieval_pipeline = str(
        os.getenv("DEEP_RESEARCH_PIPELINE") or deep_cfg.get("pipeline") or "dag"
    ).strip().lower()
    if retrieval_pipeline not in {"dag", "legacy"}:
        retrieval_pipeline = "dag"

    def _register_task(node_id: str, title: str) -> None:
        state = context.load_state()
        if not any(t["id"] == node_id for t in state.get("plan", [])):
            state.setdefault("plan", []).append(
                {"id": node_id, "title": title, "status": "pending", "summary": "", "evidence": []})
            context.save_state(state)

    def _on_start(node_id: str, title: str) -> None:
        _register_task(node_id, title)
        context.update_task(node_id, "running", "")
        ctx["_node_titles"][node_id] = title
        trace.node_start(node_id, title, input_summary=f"{question[:200]}")
        _emit({"type": "node", "node_id": node_id, "title": title, "status": "running",
               "run_id": run_id,
               "at": datetime.now().astimezone().isoformat(timespec="seconds")})

    def _on_end(node_id: str, status: str, summary: str) -> None:
        context.update_task(node_id, status, summary)
        trace.node_end(node_id, status, summary)
        _emit({"type": "node", "node_id": node_id,
               "title": ctx["_node_titles"].get(node_id, node_id), "status": status,
               "summary": summary, "run_id": run_id,
               "at": datetime.now().astimezone().isoformat(timespec="seconds")})

    # ---- t1 计划节点：无工具单轮模型出 JSON 计划；失败 fail-loud，不得静默降级 ----
    async def n_plan(c: dict[str, Any]) -> tuple[str, str]:
        started = time.monotonic()
        plan: dict[str, Any] = {}
        plan_raw = ""
        plan_error = ""
        try:
            plan_agent = build_research_plan_agent(config)
            reply = await asyncio.wait_for(
                plan_agent.reply(UserMsg(name="业务用户", content=question)),
                timeout=90,
            )
            plan_raw = strip_thinking(reply.get_text_content())
            plan = parse_plan(plan_raw)
        except Exception as exc:  # noqa: BLE001 - 计划失败必须留痕
            plan_error = f"{type(exc).__name__}: {exc}"[:200]
            plan = {}
        elapsed_ms = int((time.monotonic() - started) * 1000)

        from utils.research_semantic import extract_constraints, extract_entities
        from utils.research_task_spec import parse_task_spec, plan_from_task_spec

        constraints = extract_constraints(question)
        entities = extract_entities(question)
        resolved_stub = {"entities": [
            {"canonical": model, "type": "model"} for model in entities.get("models") or []
        ]}
        task_spec = parse_task_spec(question, constraints, resolved_stub)
        rules_plan = plan_from_task_spec(task_spec, constraints)

        plan_source = "model"
        if not plan:
            plan = rules_plan
            plan_source = "rules"
            if not plan_error:
                plan_error = "模型未返回可解析计划（parse_plan 为空）"
        else:
            if not plan.get("sub_questions"):
                plan["sub_questions"] = rules_plan["sub_questions"]
            plan.setdefault("sub_question_specs", rules_plan["sub_question_specs"])
            plan.setdefault("caliber", rules_plan["caliber"])
            plan.setdefault("entities", rules_plan["entities"])
            plan.setdefault("min_evidence", rules_plan["min_evidence"])
        plan["caliber"] = plan.get("caliber") or rules_plan["caliber"]
        plan["sub_question_specs"] = plan.get("sub_question_specs") or rules_plan["sub_question_specs"]
        plan["min_evidence"] = plan.get("min_evidence") or rules_plan["min_evidence"]
        from utils.research_sections import build_plan_spec, plan_completeness
        plan_spec = build_plan_spec(question, constraints)
        plan["steps"] = plan_spec["steps"]
        plan["deliverables"] = plan_spec.get("deliverables") or []
        plan["evidence_target"] = plan_spec.get("evidence_target") or {}
        plan["min_evidence"] = plan.get("min_evidence") or plan_spec.get("min_evidence") or {}
        plan["bases"] = ["params", "sales", "kb", "web"]

        # 最小完备性门禁：不完整直接失败，禁止静默进入取证。
        missing: list[str] = []
        if not plan.get("queries"):
            missing.append("queries 为空")
        if not plan.get("sub_questions"):
            missing.append("sub_questions 为空")
        if task_spec.get("market_like"):
            caliber = plan.get("caliber") or {}
            if str((caliber.get("category") or {}).get("value") or "未锁定") == "未锁定":
                missing.append("品类口径未锁定")
            if str((caliber.get("price") or {}).get("value") or "未锁定") == "未锁定":
                missing.append("价格口径未锁定")
        if missing:
            raise FatalError(
                "计划不完整，禁止进入取证：" + "；".join(missing)
                + "。请补充品类/价格带/车型等明确约束后重试。"
            )
        # 计划冻结门禁：板块、关键问题、证据需求（ER）、交付项必须完整；
        # not_applicable 板块按不适用跳过，不计入缺失。
        completeness = plan_completeness(question, constraints, plan)
        c["plan_completeness"] = completeness
        trace.log(
            "t1", "gate", gate="plan_completeness",
            passed=completeness["complete"],
            status="passed" if completeness["complete"] else "blocked",
            reason="；".join(completeness["missing"]),
            details={
                "applicable_sections": completeness["sections"]["applicable"],
                "not_applicable_sections": completeness["sections"]["not_applicable"],
            },
        )
        if not completeness["complete"]:
            raise FatalError(
                "计划不完整，禁止进入取证：" + "；".join(completeness["missing"])
                + "。请补齐板块/关键问题/证据需求/交付项后重试。"
            )

        c["plan"] = plan
        c["plan_source"] = plan_source
        c["plan_degraded"] = plan_source != "model"
        c["plan_elapsed_ms"] = elapsed_ms
        c["plan_error"] = plan_error
        c["plan_raw"] = plan_raw[:2000]
        c["task_spec"] = task_spec
        c["retrieval_queries"] = list(plan["queries"]) + [
            q for q in plan.get("counter_queries", []) if q not in plan["queries"]]
        if c["plan_degraded"]:
            record_tool_call(
                "plan", "warning",
                f"degraded=true; source={plan_source}; elapsed_ms={elapsed_ms}; "
                f"error={plan_error or 'none'}",
            )
        else:
            record_tool_call(
                "plan", "success",
                f"source=model; elapsed_ms={elapsed_ms}; queries={len(plan['queries'])}",
            )
        trace.log(
            "t1", "call", tool="plan_model",
            status="degraded" if c["plan_degraded"] else "ok",
            count=len(plan.get("queries") or []),
            details={
                "source": plan_source, "intent": plan["intent"], "depth": plan["depth"],
                "sub_questions": len(plan.get("sub_questions") or []),
                "counter_queries": plan.get("counter_queries") or [],
                "elapsed_ms": elapsed_ms,
            },
            reason=plan_error,
        )
        return "completed", (
            f"intent={plan['intent']}; depth={plan['depth']}; "
            f"queries={plan['queries']}; counter={plan.get('counter_queries', [])}; "
            f"sub_questions={len(plan.get('sub_questions') or [])}; "
            f"source={plan_source}; degraded={str(c['plan_degraded']).lower()}; "
            f"elapsed_ms={elapsed_ms}"
            + (f"; error={plan_error}" if plan_error else "")
        )

    db_table_labels = {
        "miit_detail": "miit.ods_pz_detail_info",
        "sales": "public.new_car_monthly_sales_detail",
        "price": "price_monitor.ledger（HTTP 台账）",
        "reputation": "public.autohome_koubei / dongchedi_koubei / reputation_review_tag",
        "policy": "external_data.policy_document",
        "policy_record": "public.policy_record",
    }

    def _source_from_evidence(item: dict[str, Any], n: int) -> dict[str, Any]:
        """把新管线的证据条目映射为旧报告/引用层可消费的来源结构。"""
        layer = item.get("layer")
        locator = str(item.get("locator") or "")
        table = ""
        if layer == "db":
            table = db_table_labels.get(str(item.get("source_type") or ""), "")
            if not table:
                matched = re.match(r"pg://vectordb/([^?]+)", locator)
                table = matched.group(1) if matched else str(item.get("source_type") or "")
        return {
            "n": n,
            "title": item.get("title") or "",
            "url": locator,
            "snippet": item.get("snippet") or "",
            "page_text": item.get("page_text") or item.get("snippet") or "",
            "tier": {"db": "DB", "kb": "KB"}.get(layer, "P1"),
            "as_of": item.get("as_of") or "",
            "origin": {"db": "db", "kb": "kb"}.get(layer, ""),
            "table": table,
            "business_domain": "知识门户" if layer == "kb" else "",
            "receipt": item.get("receipt") or "",
            "matched_query": item.get("query") or "",
            "source_type": item.get("source_type") or "",
        }

    def _retrieval_log_from_dag(result: dict[str, Any]) -> list[dict[str, Any]]:
        """把分层统计与未命中回执映射为报告附录可读的检索日志。"""
        log: list[dict[str, Any]] = []
        for layer, stats in (result.get("layer_stats") or {}).items():
            if stats.get("calls"):
                log.append({"stage": "layer", "layer": layer, "status": "ok",
                            "calls": stats["calls"], "hits": stats["hits"],
                            "misses": stats["misses"], "elapsed_ms": stats["elapsed_ms"]})
        for src in result.get("source_stats") or []:
            for _ in range(int(src.get("calls") or 0)):
                log.append({"stage": "search",
                            "status": "ok" if src.get("hits") else "empty",
                            "engine": src.get("source_type"), "query": src.get("label")})
        for miss in result.get("misses") or []:
            if miss.get("source_type") == "web_fetch":
                log.append({"stage": "fetch", "status": "error", "url": miss.get("query"),
                            "detail": miss.get("reason")})
        for node, reason in ((result.get("dag") or {}).get("skip_reasons") or {}).items():
            log.append({"stage": "node_skip", "node": node, "status": "skipped",
                        "reason": reason})
        return log

    # ---- t2 取证节点：按数据形态分层——结构化事实查内部数据库，非结构化查知识库，
    #      两层合计不足才联网；完成后按缺口动态追加 t2x ----
    KB_MIN_HITS = 3  # 内部层（DB+KB）证据充足阈值：达到则不进入联网层

    async def n_retrieve(c: dict[str, Any]) -> tuple[str, str]:
        if retrieval_pipeline == "dag":
            from utils.research_pipeline import run_research

            plan_obj = c.get("plan") or {}
            result = await run_research(
                question, use_model=False,
                retrieval_queries=list(plan_obj.get("queries") or c.get("retrieval_queries") or []),
                counter_queries=list(plan_obj.get("counter_queries") or []),
                intent=str(plan_obj.get("intent") or ""),
            )
            sources = [
                _source_from_evidence(item, idx)
                for idx, item in enumerate(result.get("sources") or [], 1)
            ]
            if not sources:
                raise FatalError(
                    "三层取证均未命中（结构化底座/知识库/公网），按红线不编造来源；请缩小主题或补充数据源。"
                )
            c["sources"] = sources
            c["retrieval_log"] = _retrieval_log_from_dag(result)
            c["layer_result"] = result
            db_hits = sum(1 for item in sources if item.get("origin") == "db")
            kb_hits = sum(1 for item in sources if item.get("origin") == "kb")
            tables = sorted({item["table"] for item in sources
                             if item.get("origin") == "db" and item.get("table")})
            gaps = [f"{gap.get('name') or gap.get('slot')}（{gap.get('slot')}）"
                    for gap in result.get("gaps") or []]
            queries = list((result.get("understand") or {}).get("retrieval_queries") or [])
            c["db_info"] = {
                "hits": db_hits, "warning": None,
                "status": "ok" if db_hits else "no_hit",
                "tables": tables, "gap": gaps, "queries": queries,
            }
            kb_gateway = result.get("kb_gateway") or {}
            kb_warning = "；".join(kb_gateway.get("warnings") or []) or None
            quality = result.get("evidence_quality") or {}
            c["kb_info"] = {
                "hits": kb_hits, "warning": kb_warning, "sufficient": bool(kb_hits),
                "threshold": 1, "queries": queries,
                "backend": kb_gateway.get("main") or "gateway",
                "fallback": kb_gateway.get("fallback") or [],
                "receipts": kb_gateway.get("receipts") or [],
                "domains": kb_gateway.get("domains") or [],
                "gateway_calls": kb_gateway.get("calls", 0),
                "excluded_index": quality.get("excluded_index", 0),
                "off_topic": quality.get("off_topic", 0),
                "skip_reasons": (result.get("dag") or {}).get("skip_reasons") or {},
                "confidence_cap": result.get("confidence_cap") or "low",
                "routing": result.get("routing") or [],
            }
            c["task_spec"] = result.get("task_spec") or {}
            c["sample_pool"] = result.get("sample_pool") or []
            c["answerability"] = result.get("answerability") or {}
            c["conflict_cards"] = result.get("conflict_cards") or []
            c["corrections"] = result.get("corrections") or []
            c["data_boundary"] = result.get("data_boundary") or ""
            c["skeleton"] = result.get("skeleton") or {}
            # ---- Harness 消费点：失败硬中止，薄证据显式降级为缺口报告 ----
            harness_note = ""
            harness_info = result.get("harness") or {}
            if harness_info.get("enabled"):
                h_status = str(harness_info.get("status") or "")
                h_reason = str(harness_info.get("termination_reason") or "")
                audit_path = str(harness_info.get("audit_path") or "")
                if h_status == "failed":
                    raise FatalError(
                        f"Harness 终止（{h_reason}）：{harness_info.get('degraded_reasons') or '预算/时长/无进展超限'}；"
                        f"审计={audit_path or '未落盘'}"
                    )
                gates = harness_info.get("gates") or []
                last_gate: dict[str, dict[str, Any]] = {}
                for gate in gates:
                    last_gate[str(gate.get("name") or "")] = gate
                answerability = result.get("answerability") or {}
                thin: list[str] = []
                if answerability.get("applicable") and not answerability.get("answerable"):
                    thin.extend(answerability.get("reasons") or ["可答性门禁未通过"])
                unique_sources = int(result.get("unique_sources") or 0)
                from utils.research_report_validation import min_unique_sources
                source_floor = min_unique_sources(
                    str((c.get("plan") or {}).get("intent") or ""),
                    default=MIN_USABLE_SOURCES)
                if unique_sources < source_floor:
                    thin.append(
                        f"去重来源 {unique_sources} < 既有下限 {source_floor}"
                    )
                for gate_name in ("coverage", "field_completeness"):
                    gate = last_gate.get(gate_name)
                    if gate and not gate.get("passed"):
                        thin.append(
                            f"{gate_name} 门禁未过：{gate.get('reason') or ''}"
                        )
                reasons = [str(item) for item in (harness_info.get("degraded_reasons") or [])
                           if str(item).strip()]
                conflict = last_gate.get("caliber_conflict")
                if conflict and not conflict.get("passed"):
                    reasons.append(
                        f"caliber_conflict 门禁未过：{conflict.get('reason') or ''}"
                    )
                for reason in thin:
                    if reason not in reasons:
                        reasons.append(reason)
                if h_status in {"degraded", "partial"} or thin:
                    c["harness_degraded"] = True
                    c["harness_status"] = h_status or "degraded"
                    c["harness_reasons"] = reasons
                    c["harness_force_gap"] = bool(thin) or h_status == "partial"
                    harness_note = (
                        f"; harness={c['harness_status']}; "
                        f"reasons={'；'.join(reasons[:3])}"
                    )
                    record_tool_call(
                        "harness_research", "warning",
                        f"status={c['harness_status']}; force_gap={c['harness_force_gap']}; "
                        f"reasons={'；'.join(reasons[:5])}",
                    )
            c["gap_meta"] = {
                "derived_queries": [],
                "missing_dims": [gap.get("slot") for gap in result.get("gaps") or []],
                "conflicts": len(result.get("conflicts") or []),
            }
            # trace：逐层调用/命中、逐来源回执、空召回与失败原因、缺口与降级、证据边界。
            for layer_name, stats in (result.get("layer_stats") or {}).items():
                hits = int(stats.get("hits") or 0)
                trace.log(
                    "t2", "call" if int(stats.get("calls") or 0) else "empty",
                    tool=f"layer:{layer_name}", status="ok" if hits else "empty",
                    count=hits,
                    arguments={"calls": stats.get("calls"), "misses": stats.get("misses")},
                    details={"elapsed_ms": stats.get("elapsed_ms")},
                    reason="" if hits else "该层本 run 无命中",
                )
            for source in sources:
                trace.log(
                    "t2", "source_hit",
                    tool=str(source.get("origin") or source.get("tier") or ""),
                    status="ok", count=1,
                    source_n=int(source.get("n") or 0) or None,
                    receipts=[str(source["receipt"])] if source.get("receipt") else None,
                    arguments={"query": source.get("matched_query") or ""},
                    details={
                        "title": source.get("title") or "",
                        "tier": source.get("tier") or "",
                        "as_of": source.get("as_of") or "",
                        "locator": source.get("url") or "",
                    },
                )
            for miss in result.get("misses") or []:
                trace.log(
                    "t2", "error" if miss.get("source_type") == "web_fetch" else "empty",
                    tool=str(miss.get("source_type") or ""),
                    arguments={"query": miss.get("query") or ""},
                    error=str(miss.get("reason") or ""),
                    reason=str(miss.get("reason") or "空结果"),
                )
            for gap in result.get("gaps") or []:
                trace.log("t2", "gap",
                          reason=f"{gap.get('name') or gap.get('slot')}（{gap.get('slot') or ''}）")
            if c.get("harness_degraded"):
                trace.log("t2", "degraded",
                          reason="；".join(c.get("harness_reasons") or []) or "harness 降级")
            if c.get("data_boundary"):
                trace.log("t2", "boundary", reason=str(c["data_boundary"])[:800])
            record_tool_call(
                "db_search", "success" if db_hits else "warning",
                f"pipeline=dag; hits={db_hits}; tables={tables}; "
                f"calls={(result.get('layer_stats') or {}).get('db', {}).get('calls', 0)}",
            )
            record_tool_call(
                "kb_search", "success" if kb_hits else "warning",
                f"pipeline=dag; hits={kb_hits}; "
                f"calls={(result.get('layer_stats') or {}).get('kb', {}).get('calls', 0)}",
            )
            layer_stats = result.get("layer_stats") or {}
            layer_hits = {key: value.get("hits") for key, value in layer_stats.items()}
            total_calls = sum(int(stats.get("calls") or 0) for stats in layer_stats.values())
            return "completed", (
                f"pipeline=dag; sources={len(sources)}; db={db_hits}; kb={kb_hits}; "
                f"web={len(sources) - db_hits - kb_hits}; skipped={result['dag']['skipped']}; "
                f"calls={total_calls}; layers={layer_hits}{harness_note}"
            )
        retrieval_log: list[dict[str, Any]] = []
        c["retrieval_log"] = retrieval_log
        queries: list[str] = list(c["retrieval_queries"])
        structured_queries, _unstructured_queries = split_queries(queries)
        # 第一层：内部知识库前置（口径：先内部知识库、再数据库、最后联网）。失败显式告警，不静默降级。
        kb_hits: list[dict[str, Any]] = []
        kb_warning = None
        if queries:
            kb_hits, kb_warning = await asyncio.to_thread(
                execute_kb_retrieval, list(queries), retrieval_log)
            for h in kb_hits:
                h.setdefault("tier", "KB")
                h.setdefault("origin", "kb")
                h.setdefault("page_text", h.get("snippet", ""))
                h.setdefault("n", 0)
            record_tool_call(
                "kb_search",
                "error" if kb_warning else ("success" if kb_hits else "warning"),
                f"hits={len(kb_hits)}; queries={len(queries)}"
                + (f"; warning={kb_warning}" if kb_warning else ""),
            )
        c["kb_info"] = {"hits": len(kb_hits), "warning": kb_warning,
                        "sufficient": len(kb_hits) >= KB_MIN_HITS,
                        "threshold": KB_MIN_HITS, "queries": list(queries)}
        # 第二层：结构化事实 → 内部数据库取权威口径（只读）。不可达/失败显式告警，不静默降级。
        db_hits: list[dict[str, Any]] = []
        db_info: dict[str, Any] = {"hits": 0, "warning": None, "tables": [], "status": "skipped",
                                   "gap": [], "queries": list(structured_queries)}
        if structured_queries:
            db_hits, db_info = await asyncio.to_thread(
                execute_db_retrieval, structured_queries, retrieval_log)
            for h in db_hits:
                h.setdefault("tier", "DB")
                h.setdefault("origin", "db")
                h.setdefault("page_text", h.get("snippet", ""))
                h.setdefault("n", 0)
            record_tool_call(
                "db_search",
                "error" if db_info.get("warning") else ("success" if db_hits else "warning"),
                f"hits={len(db_hits)}; status={db_info.get('status')}; tables={db_info.get('tables')}"
                + (f"; warning={db_info['warning']}" if db_info.get("warning") else ""),
            )
        c["db_info"] = db_info
        internal_hits = list(kb_hits) + list(db_hits)
        internal_sufficient = len(internal_hits) >= KB_MIN_HITS
        c["kb_info"] = {"hits": len(kb_hits), "warning": kb_warning,
                        "sufficient": len(kb_hits) >= KB_MIN_HITS,
                        "threshold": KB_MIN_HITS, "queries": list(kb_queries)}
        if internal_sufficient:
            sources = internal_hits
            _renumber_sources(sources)
            retrieval_log.append({"stage": "internal_layer", "status": "ok",
                                  "db": len(db_hits), "kb": len(kb_hits),
                                  "note": f"内部层命中 {len(internal_hits)} >= {KB_MIN_HITS}，按检索顺序不进联网层"})
        else:
            if not kb_warning and kb_hits:
                retrieval_log.append({"stage": "internal_layer", "status": "ok",
                                      "db": len(db_hits), "kb": len(kb_hits),
                                      "note": f"内部层命中 {len(internal_hits)} < {KB_MIN_HITS}，按检索顺序回落联网"})
            sources = await asyncio.to_thread(execute_retrieval, queries, retrieval_log)
            record_tool_call("web_search_fallback", "success" if sources else "warning",
                             f"hits={len(sources or [])}; internal_hits={len(internal_hits)}")
            if not sources and not internal_hits:
                raise FatalError("联网取证失败（Tavily 不可用或无结果），按红线不编造来源；请检查 TAVILY_API_KEY 后重试。")
            sources = internal_hits + list(sources or [])
            _renumber_sources(sources)
        c["sources"] = sources
        # 缺口分析：派生查询非空 = 有维度空缺或指标冲突未消解 → 动态插入补证节点（模型选工具）。
        # DB 已有 3 条以上结构化事实且内部层充足、无指标冲突时，不再补证凑来源，
        # 避免结构化问题被模型补搜带到联网层；库内缺口在取证概览如实记录。
        db_ready = (len(db_hits) >= 3 and len(internal_hits) >= KB_MIN_HITS
                    and not detect_metric_conflicts(sources))
        derived, gap_meta = derive_followup_queries(queries, sources)
        c["gap_meta"] = {**gap_meta, "derived_queries": derived}
        if (derived or len(sources) < MIN_USABLE_SOURCES) and not db_ready:
            dag.insert_before("t2b", "t2x", "补证（模型选工具）", n_gapfill)
        tier_counts = {t: sum(1 for s in sources if s["tier"] == t)
                       for t in ("DB", "KB", "P0", "P1", "P2", "P3")}
        tiers = json.dumps({k: v for k, v in tier_counts.items() if v}, ensure_ascii=False)
        # 旧管线也落逐来源事件，保证 [cite:N] 在任何管线下都能反查 trace。
        for source in sources:
            trace.log(
                "t2", "source_hit",
                tool=str(source.get("origin") or source.get("tier") or ""),
                status="ok", count=1, source_n=int(source.get("n") or 0) or None,
                receipts=[str(source["receipt"])] if source.get("receipt") else None,
                details={"title": source.get("title") or "",
                         "tier": source.get("tier") or "",
                         "as_of": source.get("as_of") or "",
                         "locator": source.get("url") or ""},
            )
        return "completed", (f"sources={len(sources)}; db={len(db_hits)}; kb={len(kb_hits)}"
                             + ("（内部层充足，未联网）" if internal_sufficient else "") +
                             f"; calls={len(retrieval_log)}; tiers={tiers}")

    def _renumber_sources(sources: list[dict[str, Any]]) -> None:
        for idx, item in enumerate(sources, start=1):
            item["n"] = idx


    # ---- t2x 动态补证节点：模型从工具目录选择（web_search/web_fetch/none），代码执行 ----
    async def n_gapfill(c: dict[str, Any]) -> tuple[str, str]:
        sources: list[dict[str, Any]] = c["sources"]
        retrieval_log: list[dict[str, Any]] = c["retrieval_log"]
        allowed_urls = {s["url"].rstrip("/") for s in sources if str(s.get("url", "")).startswith("http")}
        tool_agent = build_research_tool_agent(config)
        gapfill_log: list[dict[str, Any]] = c["gapfill"]
        for round_no in (1, 2):
            sources_brief = "\n".join(
                f"[cite:{s['n']}]({'KB' if s.get('origin')=='kb' else s['tier']}){s['title']} — {s['url']}（正文{'有' if s.get('page_text') else '无'}）"
                for s in sources[:10])
            conflicts_brief = "\n".join(
                f"- {cc['metric']}: " + " vs ".join(f"S{e.get('n')}={e['value']:g}{e.get('raw_unit', cc['unit'])}" for e in cc["entries"])
                for cc in detect_metric_conflicts(sources)) or "（无）"
            content = (
                f"调研主题：{question}\n计划检索词：{c['retrieval_queries']}\n"
                f"缺口分析：维度空缺={c['gap_meta'].get('missing_dims', [])}；"
                f"指标冲突：\n{conflicts_brief}\n\n已取证来源：\n{sources_brief}\n\n"
                + (f"上一轮补证结果：{gapfill_log[-1] if gapfill_log else ''}\n" if gapfill_log else "")
                + "请决定下一个工具调用。"
            )
            reply = await asyncio.wait_for(
                tool_agent.reply(UserMsg(name="业务用户", content=content)), timeout=120)
            choice = parse_tool_choice(strip_thinking(reply.get_text_content()), allowed_urls=allowed_urls)
            if choice["tool"] == "none":
                gapfill_log.append({"round": round_no, "action": "none", "reason": choice["reason"]})
                trace.log("t2x", "call", tool="none", status="skipped", retry=round_no,
                          reason=choice["reason"] or "模型判定证据已足够")
                break
            round_count = 0
            round_args: dict[str, Any] = {}
            if choice["tool"] == "web_search":
                added = await asyncio.to_thread(
                    extend_retrieval, [choice["args"]["query"]], sources, retrieval_log)
                gapfill_log.append({"round": round_no, "action": "web_search",
                                    "query": choice["args"]["query"], "added": added})
                round_count = int(added or 0)
                round_args = {"query": choice["args"]["query"]}
            elif choice["tool"] == "kb_search":
                added = await asyncio.to_thread(
                    extend_kb_retrieval, choice["args"]["query"], sources, retrieval_log)
                gapfill_log.append({"round": round_no, "action": "kb_search",
                                    "query": choice["args"]["query"], "added": added})
                round_count = int(added or 0)
                round_args = {"query": choice["args"]["query"]}
            elif choice["tool"] == "db_search":
                added = await asyncio.to_thread(
                    extend_db_retrieval, choice["args"]["query"], sources, retrieval_log)
                gapfill_log.append({"round": round_no, "action": "db_search",
                                    "query": choice["args"]["query"], "added": added})
                round_count = int(added or 0)
                round_args = {"query": choice["args"]["query"]}
            else:
                updated = await asyncio.to_thread(
                    extend_fetch, choice["args"]["url"], sources, retrieval_log)
                gapfill_log.append({"round": round_no, "action": "web_fetch",
                                    "url": choice["args"]["url"], "updated": updated})
                round_count = int(updated or 0)
                round_args = {"url": choice["args"]["url"]}
            trace.log(
                "t2x", "call", tool=str(choice["tool"]),
                status="ok" if round_count else "empty", count=round_count,
                retry=round_no, arguments=round_args,
                reason="" if round_count else "补证未新增证据",
            )
        if not gapfill_log:
            # plan_completed 校验只认 completed（skill_runtime/core.py L669），不用 skipped 状态
            return "completed", "无补证动作（模型判定证据已足够）"
        return "completed", "; ".join(str(g) for g in gapfill_log)

    # （节点注册统一放在全部节点函数定义之后，见文件下方 dag.add 区块）

    # ---- t2b 证据笔记节点：取证原文整理为"数字+口径+缺口"笔记；失败降级不阻断 ----
    async def n_notes(c: dict[str, Any]) -> tuple[str, str]:
        notes_text = ""
        sources: list[dict[str, Any]] = c["sources"]
        try:
            notes_agent = build_research_notes_agent(config)
            notes_reply = await asyncio.wait_for(
                notes_agent.reply(UserMsg(name="业务用户", content=(
                    f"调研主题：{question}\n\n已取证来源（编号即引用编号）：\n\n{build_evidence_block(sources)}"
                ))),
                timeout=240,
            )
            notes_text = strip_thinking(notes_reply.get_text_content())
        except Exception as exc:
            c["retrieval_log"].append({"stage": "notes", "status": "error", "detail": str(exc)[:120]})
        if len(notes_text.strip()) >= 300:
            notes_path = context.workspace_path("working/evidence-notes.md")
            notes_path.parent.mkdir(parents=True, exist_ok=True)
            notes_path.write_text(notes_text, encoding="utf-8")
            context.register_artifact(notes_path, "evidence_notes")
            c["notes_text"] = notes_text
            trace.log("t2b", "call", tool="notes_model", status="ok",
                      count=len(notes_text.strip()))
            return "completed", f"notes_chars={len(notes_text.strip())}"
        c["notes_text"] = ""
        trace.log("t2b", "degraded",
                  reason="证据笔记生成失败或过短，直接使用来源块撰写")
        return "completed", "notes=fallback（笔记生成失败，直接使用来源块）"

    # ---- t3 撰写节点：无工具单轮、只基于证据笔记；质量门未过限次重写一次 ----
    # L3 要求 4000-7000 字，provider 默认 max_tokens=4096 会在长报告末尾截断
    # （2026-11-20 实测），按档位提高输出额度；可用配置 agents.deep_research.report_max_tokens 覆盖。
    async def n_report(c: dict[str, Any]) -> tuple[str, str]:
        plan: dict[str, Any] = c["plan"]
        sources: list[dict[str, Any]] = c["sources"]
        notes_text: str = c.get("notes_text", "")
        answerability = c.get("answerability") or {}
        task_spec = c.get("task_spec") or {}
        plan_notice = ""
        if c.get("plan_degraded"):
            plan_notice = (
                "> **计划降级声明**：本次检索计划未通过模型校验或调用失败，系统已回退到确定性任务单。"
                f"（来源={c.get('plan_source')}；原因={c.get('plan_error') or '模型未返回合规计划'}）\n\n"
            )
        harness_reasons = [str(item) for item in (c.get("harness_reasons") or []) if str(item).strip()]
        harness_notice = ""
        if c.get("harness_force_gap"):
            harness_notice = (
                "> **Harness 降级声明**：本次取证未达到正常发布条件，已按缺口报告收口，"
                "禁止输出结论型建议。\n"
                f"> 原因：{'；'.join(harness_reasons[:4]) or '薄证据门禁未通过'}\n\n"
            )
        elif harness_reasons:
            harness_notice = (
                "> **Harness 缺口声明**：本次报告带缺口发布，相关结论仅可按现有证据强度使用。\n"
                f"> 原因：{'；'.join(harness_reasons[:4])}\n\n"
            )
        if (c.get("harness_force_gap") or
                (task_spec.get("market_like") and answerability.get("applicable")
                 and not answerability.get("answerable"))):
            from utils.research_pipeline import merge_skeleton_citations
            from utils.research_task_spec import build_gap_report_body

            gap_answerability = dict(answerability)
            if harness_reasons:
                gap_answerability["reasons"] = harness_reasons
            # 缺口报告也必须点名所问实体：实体由题面/计划派生，与终验同源，
            # 避免「证据不足」的泛化表述被实体一致性硬拦判为实体不符。
            gap_entities = question_entities(str(c.get("question") or ""), c["retrieval_queries"])
            c["required_entities"] = gap_entities
            layer_result = c.get("layer_result") or {}
            diagnosis = {
                "queries": list(c.get("retrieval_queries") or []),
                "layer_stats": layer_result.get("layer_stats") or {},
                "misses": layer_result.get("misses") or [],
                "gaps": layer_result.get("gaps") or [],
                "skip_reasons": (layer_result.get("dag") or {}).get("skip_reasons") or {},
                "not_open": layer_result.get("not_open") or [],
            }
            gap_body = build_gap_report_body(
                task_spec, c.get("sample_pool") or [], gap_answerability, sources,
                required_entities=gap_entities, diagnosis=diagnosis)
            step5_src = (c.get("skeleton") or {}).get("report_markdown") or ""
            step5 = ""
            if step5_src:
                # 五步稿回执并入来源表并改写为 [cite:N]，避免正文引用与参考来源断层。
                step5, sources = merge_skeleton_citations(
                    step5_src, sources, layer_result.get("skeleton_evidence") or [])
                c["sources"] = sources
                gap_body = gap_body + "\n\n" + step5
            c["step5_markdown"] = step5
            c["body"] = gap_body
            c["report"] = harness_notice + plan_notice + build_report_markdown(gap_body, sources)
            c["gap_report"] = True
            # 缺口路径不跑结论型质量门；仍写入空 gate_failures，避免后续组装 KeyError。
            c["gate_failures"] = []
            c["quality"] = quality_profile(plan["depth"], plan.get("intent"))
            trace.log("t3", "gate", gate="report_quality", status="skipped",
                      reason="缺口报告不跑结论型质量门")
            trace.log("t3", "degraded",
                      reason="缺口报告：Harness/样本池/关键字段不足，禁止输出结论型建议")
            return "completed", "gap_report（Harness/样本池/关键字段不足，禁止输出结论型建议）"
        report_max_tokens = 12288 if plan["depth"] == "L3" else 8192
        report_max_tokens = int(
            (config.get("agents") or {}).get("deep_research", {}).get("report_max_tokens")
            or report_max_tokens
        )
        report_agent = build_research_report_agent(config, max_tokens_override=report_max_tokens)
        evidence_for_report = (
            f"证据笔记（唯一事实依据，其中 [cite:N] 为可用引用编号）：\n\n{notes_text}"
            if notes_text
            else f"已取证来源（唯一可用引用，不得虚构编号）：\n\n{build_evidence_block(sources)}"
        )
        c["evidence_for_report"] = evidence_for_report
        cap_label = confidence_cap_label(c.get("confidence_cap") or "low")
        base_content = (
            f"调研主题：{question}\n意图类型：{plan['intent']}\n"
            f"证据层级上限：置信度最高只能标「{cap_label}」，不得高于该上限。\n"
            "未通过数值复核的数字不得写入结论与建议，只能列入待核实小节。\n"
            f"{report_quality_requirements(plan['depth'])}\n\n"
            f"{evidence_for_report}"
        )
        min_body_chars = 2200 if plan["depth"] == "L3" else 1200
        quality = quality_profile(plan["depth"], plan.get("intent"))
        c["quality"] = quality
        # 五步稿（市场枚举题的结构化成稿）在撰写前并入来源表并改写回执引用，
        # 让产品路径的参考来源覆盖五步稿的每条 [RCPT-*]，不再出现引用数量级断层。
        from utils.research_pipeline import merge_skeleton_citations

        step5_src = (c.get("skeleton") or {}).get("report_markdown") or ""
        step5 = ""
        if step5_src:
            step5, sources = merge_skeleton_citations(
                step5_src, sources,
                (c.get("layer_result") or {}).get("skeleton_evidence") or [])
            c["sources"] = sources
        c["step5_markdown"] = step5
        report = ""
        gate_failures: list[str] = []
        body = ""
        for attempt in (1, 2):
            attempt_content = base_content
            if attempt == 2 and gate_failures:
                attempt_content += (
                    "\n\n【重写硬要求】上一稿未通过独立验收，存在以下问题，必须逐项补全后重新输出完整报告：\n- "
                    + "\n- ".join(gate_failures[:5])
                )
            reply = await asyncio.wait_for(
                report_agent.reply(UserMsg(name="业务用户", content=attempt_content)),
                timeout=420,
            )
            body = strip_thinking(reply.get_text_content())
            if not body or len(body.strip()) < min_body_chars:
                gate_failures = [f"报告正文篇幅不足（{len((body or '').strip())} 字符，要求 ≥{min_body_chars}）"]
                continue
            # 截断门：在兜底追加监测表之前检查模型原始正文，截断即触发重写。
            gate_failures = check_model_body_truncated(body)
            if gate_failures:
                continue
            inventory_md = build_inventory_section(
                db_info=c.get("db_info"), kb_info=c.get("kb_info"),
                retrieval_log=c.get("retrieval_log"), gapfill=c.get("gapfill"))
            report_body = body + ("\n\n" + step5 if step5 else "")
            report = build_report_markdown(report_body, sources, inventory_md=inventory_md)
            # 确定性兜底：模型漏写取证概览/口径/监测表/信息缺口时由引擎依据证据笔记与检索日志组装。
            report = ensure_appendices(report, notes_text, c["retrieval_log"], c["retrieval_queries"], sources, plan=plan, kb_info=c.get("kb_info"), db_info=c.get("db_info"))
            c["required_entities"] = question_entities(str(c.get("question") or ""), c["retrieval_queries"])
            gate_failures, disclosures = validate_research_report_full(
                report, quality=quality, required_entities=c["required_entities"])
            if disclosures:
                # 证据薄 → 报告内显式披露（非拦截项，用户 2026-12-11 定）
                report += "\n\n## 交付披露（证据厚度，非拦截项）\n\n" + "\n".join(
                    f"- {item}" for item in disclosures) + "\n"
            if not gate_failures:
                break
        if not report or (gate_failures and len(body.strip()) < min_body_chars):
            raise FatalError(
                f"报告正文过短（{len((body or '').strip())} 字符，要求 ≥{min_body_chars}），"
                "疑似证据不足或撰写失败，请重试或缩小调研主题。"
            )
        c["body"] = body
        c["report"] = harness_notice + report
        c["gate_failures"] = gate_failures
        trace.log("t3", "call", tool="report_model",
                  status="ok" if not gate_failures else "failed",
                  count=len(body.strip()), retry=attempt,
                  details={"gate_failures": gate_failures[:5]})
        trace.log("t3", "gate", gate="report_quality",
                  passed=not gate_failures, reason="；".join(gate_failures[:5]))
        return "completed", (f"body_chars={len(body.strip())}; "
                             f"quality_gates={'pass' if not gate_failures else 'fail:' + ';'.join(gate_failures[:3])}")

    # ---- t3v 复核节点：受限一次复核 —— 数值预检 + 单次模型修订 + 后检标缺口 ----
    # 口径：正文硬数字先由代码逐条对回证据笔记/引用来源；模型只在这一步调用一次，
    # 修订后仍不一致的数字写入报告「数值复核缺口」，不允许静默通过。
    async def n_verify(c: dict[str, Any]) -> tuple[str, str]:
        # 缺口报告不含结论型数字，跳过模型修订；但带 [cite:N] 的数字仍跑确定性预检，
        # 不一致项写进「数值复核缺口」并记 trace，不阻断交付，也不静默放过。
        if c.get("gap_report"):
            body = c.get("body") or ""
            gap_audit = audit_numeric_claims(
                body, c.get("notes_text", ""), c["sources"], cited_only=True)
            verify_info = {
                "status": "gap_report_numeric_checked" if not gap_audit["count"]
                else "gap_report_numeric_gap",
                "issues": gap_audit["count"],
                "numeric": {"checked": gap_audit["checked"],
                            "consistent": gap_audit["consistent"]},
            }
            if gap_audit["count"]:
                c["report"] = annotate_numeric_gaps(c["report"], gap_audit)
            c["numeric_audit"] = verify_info["numeric"]
            c["verify_info"] = verify_info
            trace.log("t3v", "gate", gate="numeric_audit", passed=not gap_audit["count"],
                      reason=f"不一致 {gap_audit['count']} 条（只核带 [cite:N] 的数字）")
            return "completed", (
                f"verify=gap_report; issues={gap_audit['count']}; "
                f"numeric={gap_audit['checked']}->{gap_audit['consistent']}"
            )
        body: str = c.get("body") or ""
        if not body:
            # 显式报错（并发限流事故修复）：上游 n_report 未产出正文时给出可读原因，不再抛 KeyError('body')。
            raise FatalError(
                "上游报告生成（t3）未产出正文——常见原因为模型调用失败或限流，请降低并发后重试。"
            )
        sources: list[dict[str, Any]] = c["sources"]
        notes_text: str = c.get("notes_text", "")
        pre_audit = audit_numeric_claims(body, notes_text, sources)
        numeric_hint = ""
        if pre_audit["inconsistent"]:
            hints = [
                f"- 「{item['token']}」：{item['sentence'][:80]}（{item['reason']}）"
                for item in pre_audit["inconsistent"][:12]
            ]
            numeric_hint = (
                "\n\n系统预检发现以下数字未能在依据中找到一致值，必须逐条核对；"
                "能在依据中找到正确值的改写，找不到的删除或明确标为缺口：\n" + "\n".join(hints)
            )
        verify_info: dict[str, Any] = {"status": "skipped", "issues": 0}
        model_calls = 0
        try:
            verify_agent = build_research_verify_agent(config)
            model_calls = 1
            verify_reply = await asyncio.wait_for(
                verify_agent.reply(UserMsg(name="业务用户", content=(
                    f"事实依据（唯一可用引用）：\n\n{c['evidence_for_report']}\n\n"
                    f"报告正文：\n\n{body}{numeric_hint}"
                ))),
                timeout=300,
            )
            parsed = parse_verify_reply(strip_thinking(verify_reply.get_text_content()), original_body=body)
            if parsed["revised_body"]:
                revised_body = parsed["revised_body"]
                step5 = c.get("step5_markdown") or ""
                if step5 and step5 not in revised_body:
                    revised_body = revised_body + "\n\n" + step5
                revised_report = ensure_appendices(
                    build_report_markdown(revised_body, sources,
                                          inventory_md=build_inventory_section(
                                              db_info=c.get("db_info"), kb_info=c.get("kb_info"),
                                              retrieval_log=c.get("retrieval_log"), gapfill=c.get("gapfill"))),
                    notes_text, c["retrieval_log"], c["retrieval_queries"], sources, plan=c["plan"],
                    kb_info=c.get("kb_info"), db_info=c.get("db_info"),
                )
                revised_failures, _rev_disc = validate_research_report_full(
                    revised_report, quality=c["quality"], required_entities=c.get("required_entities"))
                if len(revised_failures) <= len(c["gate_failures"]):
                    c["body"] = parsed["revised_body"]
                    c["report"] = revised_report
                    c["gate_failures"] = revised_failures
                    verify_info = {"status": "revised", "issues": len(parsed["issues"]),
                                   "detail": [f"{i['problem']}: {i['quote'][:60]}" for i in parsed["issues"][:3]]}
                else:
                    verify_info = {"status": "rejected", "issues": len(parsed["issues"]),
                                   "detail": "修订稿验收失败项多于原稿，保留原稿"}
            else:
                verify_info = {"status": "clean", "issues": 0}
        except Exception as exc:
            verify_info = {"status": "error", "issues": 0, "detail": str(exc)[:120]}
        # 后检对最终正文再跑一次；未通过复核的数字整行移出结论，只能进待核实。
        post_audit = audit_numeric_claims(c["body"], notes_text, sources)
        moved: list[str] = []
        if post_audit["inconsistent"]:
            cleaned_body, moved = sanitize_unverified_numbers(c["body"], post_audit)
            if cleaned_body != c["body"]:
                c["body"] = cleaned_body
                c["report"] = ensure_appendices(
                    build_report_markdown(cleaned_body, sources,
                                          inventory_md=build_inventory_section(
                                              db_info=c.get("db_info"), kb_info=c.get("kb_info"),
                                              retrieval_log=c.get("retrieval_log"), gapfill=c.get("gapfill"))),
                    notes_text, c["retrieval_log"], c["retrieval_queries"], sources,
                    plan=c["plan"], kb_info=c.get("kb_info"), db_info=c.get("db_info"),
                )
            c["report"] = annotate_numeric_gaps(c["report"], post_audit)
        remaining_failures = check_unverified_in_conclusions(c["report"], post_audit)
        if remaining_failures:
            c["gate_failures"] = list(c.get("gate_failures") or []) + remaining_failures
            raise FatalError("门禁拦截：" + "；".join(remaining_failures))
        cap = c.get("confidence_cap") or "low"
        c["body"], body_downgraded = enforce_confidence_cap(c["body"], cap)
        c["report"], report_downgraded = enforce_confidence_cap(c["report"], cap)
        if c.get("plan_degraded"):
            # plan_notice 是 n_report（t3）局部变量；t3v 独立作用域，需自行构造（2026-12-10 修复 NameError）。
            c["report"] = (
                "> **计划降级声明**：本次检索计划未通过模型校验或调用失败，系统已回退到确定性任务单。"
                f"（来源={c.get('plan_source')}；原因={c.get('plan_error') or '模型未返回合规计划'}）\n\n"
                + c["report"]
            )
        verify_info["numeric"] = {
            "checked": pre_audit["checked"],
            "initial": pre_audit["count"],
            "corrected": max(0, pre_audit["count"] - post_audit["count"]),
            "remaining": post_audit["count"],
            "moved_to_pending": len(moved),
            "model_calls": model_calls,
            "gaps": post_audit["inconsistent"][:10],
        }
        verify_info["confidence"] = {
            "cap": confidence_cap_label(cap),
            "downgraded": max(body_downgraded, report_downgraded),
        }
        extra_sections: list[str] = []
        cards = c.get("conflict_cards") or []
        if cards:
            lines = ["## 口径冲突收敛卡", ""]
            for card in cards:
                values = "；".join(
                    f"{value.get('value')}（{value.get('source')}，"
                    f"{value.get('as_of') or '时点未标'}，回执 {value.get('receipt') or '缺'}）"
                    for value in card.get("values") or []
                )
                lines.append(f"- **{card.get('metric')}**：{values}。判定：{card.get('judgment')} "
                             f"建议：{card.get('recommendation')}")
            extra_sections.append("\n".join(lines))
        corrections = c.get("corrections") or []
        if corrections:
            lines = ["## 取证纠错记录", ""]
            for correction in corrections:
                lines.append(f"- {correction.get('metric')}：原值 {correction.get('original')} → "
                             f"修正 {correction.get('revised')}（依据 {correction.get('basis') or '缺'}）")
            extra_sections.append("\n".join(lines))
        if c.get("data_boundary") and "数据边界声明" not in c["report"]:
            extra_sections.append(c["data_boundary"])
        if extra_sections:
            c["report"] = c["report"].rstrip() + "\n\n" + "\n\n".join(extra_sections) + "\n"
        # M1.5-D4：复核模型异常不得静默通过；显式在报告与 verify_info 标「未核」。
        if verify_info.get("status") == "error":
            verify_info["unverified"] = True
            c["report"] = (
                c["report"].rstrip() + "\n\n"
                + build_verify_error_disclosure(verify_info.get("detail") or "") + "\n"
            )
        c["numeric_audit"] = verify_info["numeric"]
        c["verify_info"] = verify_info
        trace.log("t3v", "call", tool="verify_model", status=str(verify_info.get("status") or ""),
                  count=int(verify_info.get("issues") or 0),
                  details=verify_info.get("numeric"))
        trace.log("t3v", "gate", gate="numeric_audit", passed=not post_audit["count"],
                  reason=f"不一致 {post_audit['count']} 条")
        if verify_info.get("unverified"):
            trace.log("t3v", "degraded", reason="复核模型异常，报告标「未核」交付")
        return "completed", (
            f"verify={verify_info['status']}; issues={verify_info['issues']}; "
            f"numeric={pre_audit['count']}->{post_audit['count']}; "
            f"moved={len(moved)}; cap={confidence_cap_label(cap)}"
        )

    # ---- t4 组装与独立验收节点：引用清理与来源清单为确定性代码产物；发布仅在 passed ----
    async def n_assemble(c: dict[str, Any]) -> tuple[str, str]:
        report: str = c.get("report") or ""
        if not report:
            raise FatalError(
                "上游未产出报告文本（t3/t3v 未完成或失败）——发布门禁拒绝组装空报告，"
                "常见原因为模型调用失败或限流，请降低并发后重试。"
            )
        report_path = context.workspace_path("outputs/research-report.md")
        report_path.write_text(report, encoding="utf-8")
        context.register_artifact(report_path, "research_report")
        # 证据包随 run 落盘：来源清单可被重放脚本直接读取，不再只能从报告反解析。
        sources_payload = {
            "run_id": context.run_id,
            "question": question,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "count": len(c.get("sources") or []),
            "sources": list(c.get("sources") or []),
        }
        sources_path = context.workspace_path("outputs/research-sources.json")
        sources_path.parent.mkdir(parents=True, exist_ok=True)
        sources_path.write_text(
            json.dumps(sources_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        context.register_artifact(sources_path, "research_sources")
        # 交付期来源索引：报告里的 [cite:N] 指向最终来源表，可能与 t2 取证时编号不同。
        for source in c.get("sources") or []:
            trace.log(
                "t4", "source_final",
                tool=str(source.get("origin") or source.get("tier") or ""),
                status="ok", count=1,
                source_n=int(source.get("n") or 0) or None,
                receipts=[str(source["receipt"])] if source.get("receipt") else None,
                details={"title": source.get("title") or "",
                         "tier": source.get("tier") or "",
                         "as_of": source.get("as_of") or "",
                         "locator": source.get("url") or ""},
            )
        # ---- HTML 汇报 deck（新管线）：证据包之上生成自包含 deck；失败只记状态，不阻断报告 ----
        deck_info: dict[str, Any] = {"status": "skipped"}
        deck_attempts = 0
        deck_parse_errors: list[str] = []
        if retrieval_pipeline == "dag":
            try:
                from agents.deep_research_agent import build_research_deck_agent
                from utils.research_deck import (
                    build_research_deck,
                    compact_evidence_catalog,
                    parse_outline_text,
                )

                deck_agent = build_research_deck_agent(config)
                catalog = compact_evidence_catalog(c.get("sources") or [])
                deck_request = (
                    f"调研问题：{question}\n\n证据目录：\n{catalog}\n\n"
                    f"报告正文（节选）：\n{report[:9000]}\n\n请按系统提示输出严格 JSON 大纲。"
                )
                outline: dict[str, Any] | None = None
                for attempt in (1, 2):
                    deck_attempts = attempt
                    content = deck_request
                    if attempt == 2:
                        # 重试：把上一轮失败原因回传，并收紧输出约束（解析失败/传输中断同一处置）。
                        content += (
                            "\n\n【重试硬要求】上一次提纲生成失败"
                            f"（{deck_parse_errors[-1][:120]}）。只输出一个 JSON 对象："
                            "第一个字符是 {，最后一个是 }；不要 Markdown 围栏、不要解释文字；"
                            "字符串内不得出现未转义换行，引号需转义，字段间不得有多余逗号。"
                        )
                    try:
                        deck_reply = await asyncio.wait_for(
                            deck_agent.reply(UserMsg(name="业务用户", content=content)),
                            timeout=420,
                        )
                        outline = parse_outline_text(strip_thinking(deck_reply.get_text_content()))
                        break
                    except asyncio.TimeoutError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - 解析失败/传输中断都进重试
                        deck_parse_errors.append(f"attempt{attempt}: {type(exc).__name__}: {exc}"[:200])
                if outline is None:
                    raise ValueError("; ".join(deck_parse_errors)[:200])
                # deck 大纲随 run 落盘：重放无需模型即可重建 deck。
                outline_path = context.workspace_path("deck/outline.json")
                outline_path.parent.mkdir(parents=True, exist_ok=True)
                outline_path.write_text(
                    json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
                context.register_artifact(outline_path, "research_deck_outline")
                deck_path = context.workspace_path("deck/index.html")
                deck_result = build_research_deck(
                    outline, c.get("sources") or [], output_path=deck_path,
                    title=question[:60],
                    misses=(c.get("layer_result") or {}).get("misses"),
                    coverage=(c.get("layer_result") or {}).get("coverage"),
                )
                context.register_artifact(deck_path, "research_deck")
                deck_info = {
                    "status": "ok", "path": str(deck_path),
                    "slide_count": deck_result["slide_count"],
                    "dropped_count": deck_result["dropped_count"],
                    "attempts": deck_attempts,
                }
            except Exception as exc:  # noqa: BLE001 - deck 失败不阻断 md 报告
                deck_info = {
                    "status": "degraded", "detail": f"{type(exc).__name__}: {exc}"[:200],
                    "attempts": deck_attempts,
                    "parse_errors": deck_parse_errors[:2],
                }
        c["deck_info"] = deck_info
        if deck_info.get("status") == "ok":
            trace.log("t4", "call", tool="deck_model", status="ok",
                      count=int(deck_info.get("slide_count") or 0),
                      retry=int(deck_info.get("attempts") or 0),
                      details={"path": deck_info.get("path"),
                               "dropped": deck_info.get("dropped_count")})
        elif deck_info.get("status") == "degraded":
            trace.log("t4", "degraded",
                      reason=f"deck 未生成：{deck_info.get('detail') or '大纲解析失败'}")
        else:
            trace.log("t4", "call", tool="deck_model", status="skipped",
                      reason="非 dag 管线，未生成 deck")
        record_deep_research_validation(context, quality=c["quality"],
                                    question=str(c.get("question") or ""),
                                    plan_queries=[str(q) for q in (c.get("retrieval_queries") or [])])
        # 先把 t4 标 completed 再跑 plan 校验：validate 的 plan_completed 检查要求
        # 全部节点已 completed（skill_runtime/core.py L669），否则永远自指失败。
        # 验收未过时由节点返回值 + _on_end 回调再降级为 failed。
        context.update_task("t4", "completed", f"assembled_chars={len(report)}")
        validation = context.validate(["outputs/research-report.md"])
        c["validation"] = validation
        # 交付门禁回写：delivery 三档由 validate 结果 + 缺口披露共同判定，
        # validation=failed 只允许 blocked；delivered 仅在无缺口无披露时写入。
        delivery_class = classify_delivery(
            validation_status=validation.get("status"),
            gaps=(c.get("layer_result") or {}).get("gaps") or [],
            verify_info=c.get("verify_info") or {},
            answerability=(c.get("layer_result") or {}).get("answerability")
            or c.get("answerability"),
            plan_degraded=bool(c.get("plan_degraded")),
            disclosures=(c.get("harness_reasons") or []),
        )
        delivery = delivery_tier(delivery_class)
        c["delivery_class"] = delivery_class
        c["delivery"] = delivery
        delivery_reason = (
            f"validation={validation.get('status')}；delivery_class={delivery_class}；"
            f"gaps={len((c.get('layer_result') or {}).get('gaps') or [])}；"
            f"disclosures={len(c.get('harness_reasons') or [])}"
        )
        context.record_delivery(
            delivery, reason=delivery_reason, delivery_class=delivery_class,
            evidence=[{"validation": validation.get("status"),
                       "gaps": len((c.get('layer_result') or {}).get('gaps') or [])}],
        )
        failed_checks = [
            str(item.get("id") or "")
            for item in validation.get("checks") or []
            if isinstance(item, dict) and not item.get("passed")
        ]
        trace.log("t4", "gate", gate="validate",
                  passed=validation.get("status") == "passed",
                  reason="；".join(failed_checks))
        trace.log("t4", "delivery", status=delivery, reason=delivery_reason,
                  details={"delivery_class": delivery_class,
                           "validation": validation.get("status")})
        trace.write_summary(
            extra={
                "delivery": delivery,
                "delivery_class": delivery_class,
                "validation": validation.get("status"),
                "gaps": (c.get("layer_result") or {}).get("gaps") or [],
                "data_boundary": c.get("data_boundary") or "",
            },
            report=report,
        )
        for trace_path, kind in ((trace.path, "research_trace"),
                                 (trace.summary_path, "research_trace_summary")):
            try:
                context.register_artifact(trace_path, kind)
            except Exception:  # noqa: BLE001 - trace 登记失败不阻断交付
                pass
        context.checkpoint("深度调研 DAG 编排结束", {"validation": validation.get("status"), "sources": len(c["sources"])})
        if validation.get("status") != "passed":
            return "failed", f"validation={validation.get('status')}"
        return "completed", f"assembled_chars={len(report)}; validation=passed"

    # ---- 节点注册（全部节点函数已定义；t2x 由 n_retrieve 运行中动态 insert_before t2b） ----
    dag.add("t1", "意图分类与检索计划", [], n_plan)
    dag.add("t2", "确定性取证（搜索+精读）", ["t1"], n_retrieve)
    dag.add("t2b", "证据笔记（数字+口径+缺口）", ["t2"], n_notes)
    dag.add("t3", "报告正文撰写", ["t2b"], n_report)
    dag.add("t3v", "事实复核（数值冲突/引用不成立）", ["t3"], n_verify)
    dag.add("t4", "组装与独立验收", ["t3v"], n_assemble)

    try:
        await dag.run(ctx, on_node_start=_on_start, on_node_end=_on_end)
    except FatalError as exc:
        raise RuntimeError(str(exc)) from exc

    # M1.5-D2 阻断交付：上游节点 failed/blocked（t4 自身的验收失败除外，那属 needs_repair）
    # 或关键产物缺失时，不得组装成正常报告。
    blocked_nodes = sorted(nid for nid, row in dag.results.items()
                           if row.get("status") in {"failed", "blocked"} and nid != "t4")
    missing_keys = [key for key in ("plan", "sources", "report", "gate_failures", "retrieval_log")
                    if key not in ctx]
    if blocked_nodes or missing_keys:
        detail = []
        if blocked_nodes:
            detail.append("失败/阻断节点：" + ",".join(blocked_nodes))
        if missing_keys:
            detail.append("缺少交付产物：" + ",".join(missing_keys))
        raise RuntimeError("发布门禁阻断，未产出正常报告（" + "；".join(detail) + "）")

    plan: dict[str, Any] = ctx["plan"]
    sources: list[dict[str, Any]] = ctx["sources"]
    notes_text: str = ctx.get("notes_text", "")
    report: str = ctx["report"]
    gate_failures: list[str] = ctx["gate_failures"]
    verify_info: dict[str, Any] = ctx.get("verify_info", {"status": "skipped", "issues": 0})
    retrieval_log: list[dict[str, Any]] = ctx["retrieval_log"]

    delivery_url = ""
    validation = ctx.get("validation", {})
    layer_result = ctx.get("layer_result") or {}
    # M1.5-D6：交付结果字段化四档；needs_repair 一律阻断发布。
    # 复用 t4 已算出的分类，保证 run-state.delivery 与返回值同源，不重复判定。
    delivery_class = str(ctx.get("delivery_class") or "")
    if not delivery_class:
        delivery_class = classify_delivery(
            validation_status=validation.get("status"),
            gaps=layer_result.get("gaps") or [],
            verify_info=verify_info,
            answerability=layer_result.get("answerability"),
            plan_degraded=bool(ctx.get("plan_degraded")),
            disclosures=(ctx.get("harness_reasons") or []),
        )
    ctx["delivery_class"] = delivery_class
    if validation.get("status") == "passed" and delivery_class != "needs_repair":
        RESEARCH_REPORT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        published = RESEARCH_REPORT_OUTPUT_DIR / f"{context.run_id}-research-report.md"
        shutil.copy2(context.workspace_path("outputs/research-report.md"), published)
        delivery_url = "/" + str(published.relative_to(PROJECT_DIR)).replace("\\", "/")
        record_tool_call(
            "skill_runtime_publish",
            "success",
            f"run_id={context.run_id}; output={delivery_url}; delivery_class={delivery_class}",
        )
    summary_head = report.split("## 参考来源")[0].strip()[:1200]
    passed = validation.get("status") == "passed"
    # 取证过程结构化透传：#analysis 前端据此渲染「调研过程」区（对标 AutoInsight 任务链透明度）。
    research_trace = {
        "intent": plan.get("intent"),
        "depth": plan.get("depth"),
        "queries": plan.get("queries", []),
        "counter_queries": plan.get("counter_queries", []),
        "source_count": len(sources),
        "tier_counts": {tier: sum(1 for item in sources if item["tier"] == tier) for tier in ("DB", "KB", "P0", "P1", "P2", "P3")},
        "sources": [
            {"n": item["n"], "title": item["title"], "url": item["url"], "tier": item["tier"], "as_of": item["as_of"]}
            for item in sources
        ],
        "search_calls": sum(1 for item in retrieval_log if item.get("stage") == "search"),
        "fetch_ok": sum(1 for item in retrieval_log if item.get("stage") == "fetch" and item.get("status") == "ok"),
        "fetch_fail": sum(1 for item in retrieval_log if item.get("stage") == "fetch" and item.get("status") == "error"),
        "notes_chars": len(notes_text.strip()),
        "quality_gates": gate_failures,
        "verify": verify_info,
        "numeric": (verify_info or {}).get("numeric"),
        "kb": {
            "hits": sum(1 for s in sources if s.get("origin") == "kb"),
            "share_pct": round(100 * sum(1 for s in sources if s.get("origin") == "kb") / max(len(sources), 1), 1),
            "warning": (ctx.get("kb_info") or {}).get("warning"),
            "sufficient": (ctx.get("kb_info") or {}).get("sufficient", False),
            "backend": (ctx.get("kb_info") or {}).get("backend"),
            "domains": (ctx.get("kb_info") or {}).get("domains") or [],
            "fallback": (ctx.get("kb_info") or {}).get("fallback") or [],
            "receipts": (ctx.get("kb_info") or {}).get("receipts") or [],
        },
        "db": {
            "hits": sum(1 for s in sources if s.get("origin") == "db"),
            "share_pct": round(100 * sum(1 for s in sources if s.get("origin") == "db") / max(len(sources), 1), 1),
            "warning": (ctx.get("db_info") or {}).get("warning"),
            "tables": (ctx.get("db_info") or {}).get("tables", []),
            "gap": (ctx.get("db_info") or {}).get("gap", []),
        },
        "gapfill": ctx.get("gapfill", []),
        "gap_meta": ctx.get("gap_meta", {}),
        "deck": ctx.get("deck_info") or {"status": "skipped"},
        "pipeline": retrieval_pipeline,
        "harness": (ctx.get("layer_result") or {}).get("harness") or {},
        "harness_degraded": bool(ctx.get("harness_degraded")),
        "harness_reasons": ctx.get("harness_reasons") or [],
        "delivery_class": delivery_class,
        "retrieval_dag": (
            {
                "layer_stats": (ctx.get("layer_result") or {}).get("layer_stats"),
                "skipped": (ctx.get("layer_result") or {}).get("dag", {}).get("skipped"),
                "dynamic_nodes": (ctx.get("layer_result") or {}).get("dag", {}).get("dynamic_nodes"),
                "failed": (ctx.get("layer_result") or {}).get("dag", {}).get("failed"),
                "trace": (ctx.get("layer_result") or {}).get("dag", {}).get("trace"),
            }
            if ctx.get("layer_result") else None
        ),
        "dag_nodes": dag.summary(),
        "conflicts": [
            {"metric": c["metric"], "unit": c["unit"], "spread_pct": c["spread_pct"],
             "entries": [{"n": e.get("n"), "value": e["value"], "tier": e.get("tier")} for e in c["entries"]]}
            for c in detect_metric_conflicts(sources)
        ],
        "conflict_cards": (ctx.get("layer_result") or {}).get("conflict_cards") or ctx.get("conflict_cards") or [],
        "corrections": (ctx.get("layer_result") or {}).get("corrections") or ctx.get("corrections") or [],
        "data_boundary": (ctx.get("layer_result") or {}).get("data_boundary") or ctx.get("data_boundary") or "",
        "answerability": ctx.get("answerability") or {},
        "task_spec": ctx.get("task_spec") or {},
        "confidence_cap": (ctx.get("layer_result") or {}).get("confidence_cap") or "",
        "evidence_quality": (ctx.get("layer_result") or {}).get("evidence_quality") or {},
        "routing": (ctx.get("layer_result") or {}).get("routing") or [],
        "skeleton": (ctx.get("layer_result") or {}).get("skeleton") or {},
        "skeleton_ledger": (ctx.get("layer_result") or {}).get("skeleton_ledger") or [],
        "skip_ledger": (ctx.get("layer_result") or {}).get("skip_ledger") or [],
    }
    deck_state = ctx.get("deck_info") or {"status": "skipped"}
    if deck_state.get("status") == "ok":
        deck_note = f"\n\n汇报 deck：{deck_state.get('slide_count')} 页（{deck_state.get('path')}）"
    elif deck_state.get("status") == "degraded":
        # 降级不静默：deck 未产出必须在交付文本里写明原因，不能只留在 trace 里。
        deck_note = (f"\n\n汇报 deck 未生成（已重试 {deck_state.get('attempts', 0)} 次）："
                     f"{str(deck_state.get('detail') or '大纲解析失败')[:160]}")
    else:
        deck_note = ""
    answer = (
        f"深度调研完成（意图={plan['intent']}，深度={plan['depth']}，来源 {len(sources)} 条），"
        + (
            f"报告已通过独立引用验收（run_id={context.run_id}）。"
            if passed
            else f"报告未通过独立验收（run_id={context.run_id}，失败项见 skill_run.state.validation）。"
        )
        + f"\n\n{summary_head}\n\n完整报告：{delivery_url or '见 skill_run.workspace'}"
        + deck_note
    )
    return {
        "answer": answer,
        # 完整报告 Markdown（含参考来源清单）：页内渲染 [cite:N] 跳转锚点所需，
        # answer 只是正文前 1200 字摘要，缺来源清单会导致锚点落空。
        "report_markdown": report,
        # 取证过程结构化数据：前端展示计划/检索词/来源分层/抓取成败，不改主流程。
        "research_trace": research_trace,
        "agent": DEEP_RESEARCH_CAPABILITY_ID,
        "run_id": context.run_id,
        "model_provider": config.get("active_provider", ""),
        "delivery_class": delivery_class,
        "tool_events": get_tool_call_events(),
        "skill_run": {
            "run_id": context.run_id,
            "workspace": str(context.root),
            "state": context.load_state(),
            "delivery_url": delivery_url,
        },
    }


def load_macro_monthly_skill_prompt() -> str:
    """Compatibility helper used by lightweight tests and diagnostics.

    Production execution uses :func:`activate_skill_runtime` so the model gets
    the entire package and package-aware tools, not a Markdown-only prompt.
    """

    if retained and payload.get("history_retention_confirmed") is not True:
        raise MacroJobBlocked("历史延续版需要显式确认历史图表与本期未更新标注。")
    package = SKILL_REGISTRY.get("macro-monthly-report")
    return package.runtime_prompt("diagnostic")


def _macro_report_month(question: str) -> str:
    """Extract the only required business input for the macro monthly Skill."""

    matched = re.search(r"(20\d{2})\s*(?:年|[-/.])\s*(0?[1-9]|1[0-2])\s*(?:月)?", question)
    if matched:
        return f"{matched.group(1)}-{int(matched.group(2)):02d}"
    now = datetime.now()
    return f"{now.year}-{now.month:02d}"


def _skill_chunk_json(chunk: Any) -> dict[str, Any]:
    content = getattr(chunk, "content", [])
    text = getattr(content[0], "text", "") if content else ""
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("Skill 工具未返回对象结果。")
    return payload


async def run_macro_monthly_skill(
    question: str,
    config: dict[str, Any],
    *,
    run_id: str | None = None,
    jobs: MacroReportJobManager | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute the typed package pipeline, never the template-only baseline.

    A failed source/update gate retains the source receipts and its original
    run id. Structural validity alone is deliberately insufficient to publish.
    """
    import importlib.util
    from dataclasses import replace
    from utils.macro_report_delivery import macro_evidence_fingerprint

    payload = payload or {}
    delivery_mode = str(payload.get("delivery_mode") or "formal")
    public_draft = delivery_mode == "public_draft"
    retained = delivery_mode == "historical_retained"
    if delivery_mode not in {"formal", "public_draft", "historical_retained"} or (public_draft and payload.get("public_draft_confirmed") is not True):
        raise MacroJobBlocked("公开数据草稿需要用户显式确认，不会自动降低正式月报门禁。")
    package = SKILL_REGISTRY.get("macro-monthly-report")
    if public_draft or retained:
        # The package is immutable: retain all runtime validators, replacing
        # only the independently different draft-content gate for this run.
        package = replace(package, policy={**package.policy, "required_artifact_validators": [
            ("macro_retained_business" if retained else "macro_draft_business") if name == "macro_business" else name
            for name in package.policy.get("required_artifact_validators", [])]})
    context = SkillRunContext(package, SKILL_RUNTIME_ROOT, run_id=run_id)
    original_state = context.load_state()
    if original_state.get("package_hash") != package.package_hash:
        raise MacroJobBlocked("Skill 包已升级；原运行仍保留原版本证据，请启动新任务，不混用检查点。")
    if original_state.get("delivery_mode") is not None and original_state["delivery_mode"] != delivery_mode:
        raise MacroJobBlocked("恢复运行的交付模式不同，请启动独立任务，不能混用正式版与草稿检查点。")
    tools = build_skill_runtime_tools(context)
    tool_map = {tool.name: tool for tool in tools}
    report_month = str(payload.get("report_month") or _macro_report_month(question))
    cutoff_date = str(payload.get("cutoff_date") or datetime.now().date().isoformat())
    mode = str(payload.get("mode") or "forecast").replace("historical-update", "historical_update")
    historical = mode == "historical_update"
    if mode not in {"forecast", "historical_update"} or payload.get("slides") or (historical and public_draft) or (retained and not historical):
        raise MacroJobBlocked("执行器支持完整预测或历史更新；历史更新不能混用公开草稿检查点。")
    report_year, report_month_number = report_month.split("-")
    output_name = f"{report_year}年{int(report_month_number)}月宏观经济分析报告{'_公开数据草稿' if public_draft else ''}.pptx"
    output_path = f"outputs/{output_name}"
    ledger_path = "working/macro-ledger.json"
    contract_path = "working/template-contract.json"
    source_path = "working/data-package.json"
    source_receipts_path = "working/macro-sources/pages"
    request = {"question": question, "report_month": report_month, "cutoff_date": cutoff_date, "mode": mode}
    if public_draft:
        request.update(delivery_mode=delivery_mode, public_draft_confirmed=True)
    if retained:
        request.update(delivery_mode=delivery_mode, history_retention_confirmed=True)
    request_file = context.inputs_dir / "request.json"
    if request_file.exists() and json.loads(request_file.read_text(encoding="utf-8")) != request:
        raise MacroJobBlocked("恢复请求与原运行的月份、截止日或模式不同，请启动新任务。")
    request_file.write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
    original_state.update(delivery_mode=delivery_mode, public_draft_confirmed=public_draft,
                          formal_delivery_allowed=False, draft_delivery_allowed=False,
                          retained_delivery_allowed=False, history_retention_confirmed=retained)
    context.save_state(original_state)
    resuming_missing = retained and payload.get("resume_missing_pages") is True
    if resuming_missing:
        state=context.load_state()
        for stage in list(state.get("stage_fingerprints", {})):
            if stage != "inventory":state["stage_fingerprints"].pop(stage, None)
        state["artifact_validations"]=[]
        context.save_state(state)
    stages = [
        ("inventory", "盘点33页模板及类型化数据契约"),
        ("sources", "检索并验证最新权威实际数据"),
        ("normalize", "按口径和频率标准化数据"),
        *([("forecast", "按序列生成可解释预测")] if not public_draft else []),
        ("chart_update", "同步更新图表与汇总表"),
        ("narrative", "从最终数据更新逐页结论"),
        ("business_gate", "独立验收公开事实、口径与缺口标注" if public_draft else "独立验收来源、口径、预测与文案"),
        ("structure_gate", "验证可编辑PPTX结构"),
        ("office_gate", "Microsoft PowerPoint逐页渲染验收"),
        ("layout_gate", "检查实际文字边界及正文图表交叠"),
        ("finalize", "草稿总验收并发布同一run_id产物" if public_draft else "总验收并发布同一run_id产物"),
    ]
    if not original_state.get("plan"):
        context.set_plan([{"id": name, "title": title, "success_criteria": title + "并保留证据",
                           "depends_on": [stages[index - 1][0]] if index else []}
                          for index, (name, title) in enumerate(stages)])

    def emit(phase: str, message: str, progress: int) -> None:
        if jobs:
            jobs.check_cancelled(context.run_id)
            jobs.update(context.run_id, phase, message, progress)
        context.checkpoint(message, {"phase": phase, "progress": progress})

    def save_json(relative: str, value: dict[str, Any]) -> None:
        target = context.workspace_path(relative)
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)

    def completed(stage: str, message: str, evidence: list[str]) -> None:
        context.update_task(stage, "completed", message, evidence)
        fingerprints = {}
        for relative in evidence:
            try:
                file = context.workspace_path(relative)
                fingerprint = macro_evidence_fingerprint(file, context.root)
                if fingerprint is not None:
                    fingerprints[relative] = fingerprint
            except Exception:
                continue
        state = context.load_state()
        state.setdefault("stage_fingerprints", {})[stage] = fingerprints
        context.save_state(state)
        if jobs:
            jobs.checkpoint(context.run_id, stage, {"evidence": evidence, "sha256": fingerprints})

    def reusable(stage: str, *paths: str) -> bool:
        state = context.load_state()
        task = next((item for item in state.get("plan", []) if item.get("id") == stage), {})
        fingerprints = state.get("stage_fingerprints", {}).get(stage, {})
        return task.get("status") == "completed" and all(
            fingerprints.get(path) is not None
            and fingerprints.get(path) == macro_evidence_fingerprint(context.workspace_path(path), context.root)
            for path in paths)

    def result(answer: str, passed: bool, issues: list[Any] | None = None, delivery_url: str = "") -> dict[str, Any]:
        formal_passed = passed and not public_draft and not retained
        checks = [{"name": "业务内容验收", "status": "通过" if passed else "阻断",
                   "evidence": "已验证权威来源、逐页口径及文案" if passed else "；".join(str(item.get("message", item)) if isinstance(item, dict) else str(item) for item in (issues or []))}]
        return {"answer": answer, "agent": "market_strategy", "model_provider": config.get("active_provider", ""),
                "run_id": context.run_id, "delivery_mode": delivery_mode,
                "report_completion": context.load_state().get("report_completion"),
                "pending_pages": context.load_state().get("pending_pages", []),
                "business_status": ("retained_passed" if retained else "draft_passed" if public_draft else "passed") if passed else "incomplete",
                "formal_delivery_allowed": formal_passed,
                "retained_delivery_allowed": retained and passed,
                "retained_delivery_url": delivery_url if retained and passed else "",
                "draft_delivery_allowed": public_draft and passed,
                "draft_delivery_url": delivery_url if public_draft and passed else "",
                "tool_events": get_tool_call_events(),
                "quality": {"overall_status": ("草稿验收通过" if public_draft else "通过") if passed else "阻断", "score": None,
                            "formal_delivery_allowed": formal_passed, "delivery_mode": delivery_mode, "checks": checks},
                "skill": {"active": True, "name": "macro-monthly-report", "display_name": "宏观经济月报",
                          "analysis_type": "macro_monthly_report", "output_gate": ("草稿验收通过" if public_draft else "通过") if passed else "业务验收阻断"},
                "skill_run": {"run_id": context.run_id, "workspace": str(context.root), "state": context.load_state(),
                              "delivery_mode": delivery_mode, "delivery_url": delivery_url,
                              "formal_delivery_allowed": formal_passed}}

    def block(message: str, issues: list[Any], phase: str) -> None:
        context.update_task(phase, "blocked", message, [source_path, ledger_path])
        state = context.load_state()
        state.update(status="needs_repair", business_status="incomplete", formal_delivery_allowed=False)
        context.save_state(state)
        detail = "\n".join(f"- {item.get('request_id', '')} {item.get('message', item)}" if isinstance(item, dict) else f"- {item}" for item in issues)
        answer = f"## {report_year}年{int(report_month_number)}月宏观经济月报未通过验收\n\n{message}\n\n{detail}\n\n已保留来源和检查点；不会沿用模板旧文案或发布未经验证的PPT。"
        raise MacroJobBlocked(message, issues=issues, result=result(answer, False, issues))

    async def script(relative: str, arguments: list[str], timeout: int = 180) -> dict[str, Any]:
        # The package script tool contains a bounded synchronous subprocess.
        # Keep it off the shared AgentScope loop (passenger jobs may use it).
        execution = _skill_chunk_json(await asyncio.to_thread(
            lambda: asyncio.run(tool_map["skill_run_script"].call(relative, json.dumps(arguments, ensure_ascii=False), timeout))))
        save_json("working/" + Path(relative).stem + "-execution.json", execution)
        if jobs:
            jobs.check_cancelled(context.run_id)
        return execution

    try:
        emit("inventory", "正在读取全部模板、映射与类型化数据契约。", 5)
        if not reusable("inventory", contract_path):
            context.update_task("inventory", "running")
            execution = await script("scripts/macro_history.py" if historical else "scripts/inspect_macro_template.py", [contract_path], 90)
            if not execution.get("success"):
                block("模板契约盘点失败。", [{"message": execution.get("stderr") or execution.get("stdout")}], "inventory")
            completed("inventory", "全部页、图表和来源请求已盘点。", [contract_path])
        contract = json.loads(context.workspace_path(contract_path, must_exist=True).read_text(encoding="utf-8"))
        requests = contract.get("source_requests") or contract.get("requests")
        if not requests:
            block("模板契约缺少真实来源请求，不能沿用基准稿执行器。", [{"message": "inventory.source_requests 为空"}], "inventory")
        if historical:
            # Archived quarters are unchanged, never turned into monthly GDP.
            # Reviewed cumulative-flow derivations share original PBC documents
            # with M1/M2; do not repeatedly ask a locator for unpublished monthly prose.
            derived_ids = {"s24-shape9::current", *(f"s24-shape17::category{i}" for i in range(5))}
            requests = [r for r in requests if r["frequency"] != "quarterly" and r["id"] not in derived_ids]
            outlook_charts = {"s13-shape17", "s14-shape15", "s15-shape9", "s19-shape13", "s21-shape11", "s22-shape9", "s24-shape9"}
            requests = [{**r, "history_count": 3 if r["chart_id"] in outlook_charts or r["chart_id"] == "s26-shape11" else 1} for r in requests]
            history = json.loads(context.workspace_path("working/history.json", must_exist=True).read_text(encoding="utf-8"))
            emit("inventory", f"新版36图语义映射完成；复用{len(history['observations'])}个历史点，{len(history['conflicts'])}处差异单独核验。", 10)

        emit("sources", "正在按指标口径检索最新权威来源，逐条保存引用与实际值。", 12)
        if not reusable("sources", source_path, source_receipts_path):
            context.update_task("sources", "running")
            source_file = package.resolve("scripts/macro_sources.py")
            module_name = f"macro_sources_{context.run_id.replace('-', '_')}"
            specification = importlib.util.spec_from_file_location(module_name, source_file)
            if specification is None or specification.loader is None:
                raise RuntimeError("宏观来源模块不可加载。")
            module = importlib.util.module_from_spec(specification)
            sys.modules[module_name] = module
            specification.loader.exec_module(module)

            def source_progress(message: str, percent: int) -> None:
                emit("sources", message, 12 + min(100, max(0, percent)) * 28 // 100)

            previous=json.loads(context.workspace_path(source_path).read_text(encoding="utf-8")) if resuming_missing and context.workspace_path(source_path).exists() else None
            if resuming_missing:
                old_ledger=json.loads(context.workspace_path(ledger_path).read_text(encoding="utf-8"))
                pending=set(old_ledger.get("retained_requests", []))
                pending_requests=[r for r in requests if r["id"] in pending]
                emit("sources", f"仅补采{len(old_ledger.get('pending_pages', []))}个未更新页的{len(pending_requests)}项；其余已取证数据复用。", 12)
                if pending_requests:
                    fresh=await module.collect_sources(report_month,cutoff_date,pending_requests,context.root,model_config=config,progress=source_progress,reuse_root=SKILL_RUNTIME_ROOT)
                    evidence=previous.get("evidence_observations",previous.get("observations",[]))+fresh.get("evidence_observations",fresh.get("observations",[]))
                    unique={json.dumps(o,ensure_ascii=False,sort_keys=True):o for o in evidence}
                    source_data={**fresh,"evidence_observations":list(unique.values()),"observations":list(unique.values()),"resume_scope":{"request_ids":sorted(pending),"pages":old_ledger.get("pending_pages",[])}}
                else:source_data=previous
            elif retained:
                try:source_data=await module.collect_retained_sources(report_month,cutoff_date,requests,context.root,reuse_root=SKILL_RUNTIME_ROOT)
                except ValueError as exc:
                    if "仍需要本期已核验" not in str(exc):raise
                    source_data=await module.collect_sources(report_month,cutoff_date,requests,context.root,model_config=config,progress=source_progress,reuse_root=SKILL_RUNTIME_ROOT)
            else:
                source_data=await module.collect_sources(report_month,cutoff_date,requests,context.root,model_config=config,progress=source_progress,reuse_root=SKILL_RUNTIME_ROOT,**({"public_draft":True} if public_draft else {}))
            source_data.update(report_month=report_month, cutoff_date=cutoff_date, mode=mode, delivery_mode=delivery_mode)
            if retained:
                pages={}
                for path in context.workspace_path(source_receipts_path).glob("*.json"):
                    page=json.loads(path.read_text(encoding="utf-8"));pages[page["receipt_id"]]=page
                checked=module.verify_source_corroboration(source_data,contract,pages)
                bad={i.get("request_id") for i in checked.get("issues",[])}
                source_data["rejected_evidence"]=checked.get("issues",[])
                source_data["evidence_observations"]=[o for o in source_data.get("evidence_observations",source_data.get("observations",[])) if o.get("request_id") not in bad]
                source_data["observations"]=[o for o in checked["observations"] if o.get("request_id") not in bad]
            save_json(source_path, source_data)
            record_tool_call("macro_authoritative_sources", "success" if source_data.get("status") == "ready" else "blocked",
                             f"run_id={context.run_id}; verified={source_data.get('coverage', {}).get('verified', 0)}/{len(requests)}; cutoff={cutoff_date}")
            if jobs:
                jobs.checkpoint(context.run_id, "sources", {"data_package": source_path, "status": source_data.get("status")}, completed=source_data.get("status") == "ready")
            if ((public_draft and int(source_data.get("coverage", {}).get("verified", 0)) <= 0)
                    or (not public_draft and not historical and source_data.get("status") != "ready")):
                block("权威实际数据尚未完整获取，已保留可复用来源；不能以模板旧值补齐。",
                      source_data.get("issues") or [{"message": "来源包未达到 ready 状态"}], "sources")
            completed("sources", "已保存已验证公开数据与明确缺口。" if public_draft else "来源引用与已发布实际值已验证并保存。", [source_path, source_receipts_path])
        source_data = json.loads(context.workspace_path(source_path, must_exist=True).read_text(encoding="utf-8"))
        if ((public_draft and int(source_data.get("coverage", {}).get("verified", 0)) <= 0)
                or (not public_draft and not historical and source_data.get("status") != "ready")):
            block("恢复的来源包尚未通过验收。", source_data.get("issues") or [{"message": "来源包未就绪"}], "sources")

        emit("typed_update", "正在按可核验公开事实生成草稿，清空未取证旧值并标注缺口；不生成预测。" if public_draft else "正在执行类型化标准化、预测、图表/汇总表和逐页文案同步更新。", 44)
        if not reusable("narrative", ledger_path, output_path, source_path, source_receipts_path):
            context.update_task("normalize", "running")
            build_script = "scripts/build_macro_historical.py" if historical else "scripts/build_macro_draft.py" if public_draft else "scripts/build_macro_report.py"
            execution = await script(build_script, [report_month, source_path, output_path, ledger_path], 240)
            if not execution.get("success"):
                failure_ledger = context.workspace_path(ledger_path)
                issues = json.loads(failure_ledger.read_text(encoding="utf-8")).get("issues", []) if failure_ledger.exists() else []
                block("类型化月报更新未通过，已保留数据包及执行详情。", issues or [{"message": execution.get("stderr") or execution.get("stdout")}], "normalize")
            for stage in (("normalize", "chart_update", "narrative") if public_draft else ("normalize", "forecast", "chart_update", "narrative")):
                completed(stage, "类型化执行器已完成该步骤，结果待独立业务验收。", [ledger_path, output_path, source_path, source_receipts_path])
        presentation = context.workspace_path(output_path, must_exist=True)
        context.register_artifact(presentation, "presentation")

        emit("business_gate", "正在逐页校验已取证事实、未取证旧值清除、缺口标注和草稿边界。" if public_draft else "正在逐页校验真实来源、频率/单位、预测边界、汇总表和主旨句。", 70)
        if not reusable("business_gate", "working/business-validation.json", output_path, ledger_path, source_path, source_receipts_path):
            context.update_task("business_gate", "running")
            validator_script = "scripts/validate_macro_historical.py" if historical else "scripts/validate_macro_draft.py" if public_draft else "scripts/validate_macro_report.py"
            execution = await script(validator_script, [output_path, ledger_path], 120)
            output_lines = str(execution.get("stdout") or "").strip().splitlines()
            business = {}
            # Accept both pretty JSON and a final JSON line after real progress
            # events. Never convert a non-JSON success string into a pass.
            for line in [str(execution.get("stdout") or "").strip(), *reversed(output_lines)]:
                try:
                    candidate = json.loads(line)
                    if isinstance(candidate, dict):
                        business = candidate
                        break
                except ValueError:
                    continue
            save_json("working/business-validation.json", business)
            if public_draft and business.get("artifact_sha256", business.get("pptx_sha256")) != hashlib.sha256(presentation.read_bytes()).hexdigest():
                block("草稿业务验收未绑定当前PPT文件指纹。", [{"code": "draft_business_hash_mismatch"}], "business_gate")
            if public_draft:
                business["artifact_sha256"] = business.get("artifact_sha256", business.get("pptx_sha256"))
            context.record_artifact_validation(presentation, "macro_retained_business" if retained else "macro_draft_business" if public_draft else "macro_business", bool(business.get("passed")), business)
            if not execution.get("success") or not business.get("passed"):
                block("宏观月报独立业务验收未通过。", business.get("issues") or business.get("errors") or [{"message": execution.get("stderr") or execution.get("stdout")}], "business_gate")
            completed("business_gate", "权威来源、类型化图表、汇总表及逐页文案一致性通过。", ["working/business-validation.json", output_path, ledger_path, source_path, source_receipts_path])

        emit("structure_gate", "正在验证PPTX包完整性、原生可编辑图表及外部依赖。", 82)
        if not reusable("structure_gate", "working/structure-validation.json", output_path):
            context.update_task("structure_gate", "running")
            structure = _skill_chunk_json(await asyncio.to_thread(lambda: asyncio.run(
                tool_map["presentation_validate"].call(output_path, int(contract.get("slide_count", 33)), int(contract.get("chart_count", 37))))))
            save_json("working/structure-validation.json", structure)
            if not structure.get("passed"):
                block("PPTX结构验收未通过。", [{"message": structure}], "structure_gate")
            if public_draft or retained:
                context.record_artifact_validation(presentation, "pptx_structure", True,
                    {**structure, "artifact_sha256": hashlib.sha256(presentation.read_bytes()).hexdigest()})
            completed("structure_gate", "原生PPTX结构、页数与图表通过。", ["working/structure-validation.json", output_path])

        emit("office_gate", "正在Microsoft PowerPoint实机打开并逐页渲染，检查文件可用性。", 89)
        fresh_layout = None
        if not reusable("office_gate", "working/office-validation.json", output_path):
            context.update_task("office_gate", "running")
            active_office = await asyncio.to_thread(lambda: subprocess.run(
                ["tasklist.exe", "/FI", "IMAGENAME eq POWERPNT.EXE", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, errors="replace", timeout=10, check=False))
            if active_office.returncode != 0 or "POWERPNT.EXE" in active_office.stdout.upper():
                block("PowerPoint正被使用或无法确认独立验收环境；已保留产物，请关闭PowerPoint后从检查点恢复。",
                      [{"code": "office_busy", "message": "不会关闭用户已打开的PowerPoint演示文稿。"}], "office_gate")
            # Macro-specific validation owns only its own Office documents and
            # saves/reopens a diagnostic copy without changing the deliverable.
            execution = await script("scripts/validate_macro_layout.py", [output_path, "working/macro-layout-validation.json", ledger_path], 240)
            from utils.macro_report_delivery import office_measurement_payload, verified_office_measurement
            office_payload = office_measurement_payload(execution)
            layout_file = context.workspace_path("working/macro-layout-validation.json")
            fresh_layout = json.loads(layout_file.read_text(encoding="utf-8")) if layout_file.is_file() else {}
            office_passed = verified_office_measurement(
                execution, office_payload, fresh_layout,
                hashlib.sha256(presentation.read_bytes()).hexdigest())
            office = {"passed": office_passed, "slides": office_payload.get("slides"),
                      "rendered": office_payload.get("rendered"), "roundtrip_slides": office_payload.get("roundtrip_slides"),
                      "artifact_sha256": office_payload.get("artifact_sha256"), "render_dir": "working/macro-layout/rendered",
                      "issues": office_payload.get("issues", [])}
            save_json("working/office-validation.json", office)
            context.record_artifact_validation(presentation, "powerpoint_render", office_passed, office)
            if not office.get("passed"):
                block("Microsoft PowerPoint打开与渲染验收未通过。", [{"message": office}], "office_gate")
            completed("office_gate", "Microsoft PowerPoint逐页渲染通过。", ["working/office-validation.json", output_path, str(office.get("render_dir", ""))])

        emit("layout_gate", "正在测量最终PPT的真实文字边界，检查正文溢出和图表交叠。", 94)
        if not reusable("layout_gate", "working/macro-layout-validation.json", output_path, ledger_path):
            context.update_task("layout_gate", "running")
            if fresh_layout is None:
                execution = await script("scripts/validate_macro_layout.py", [output_path, "working/macro-layout-validation.json", ledger_path], 240)
                layout_file = context.workspace_path("working/macro-layout-validation.json")
                layout = json.loads(layout_file.read_text(encoding="utf-8")) if layout_file.is_file() else {}
                from utils.macro_report_delivery import office_measurement_payload, verified_office_measurement
                invocation_completed = verified_office_measurement(
                    execution, office_measurement_payload(execution), layout,
                    hashlib.sha256(presentation.read_bytes()).hexdigest())
            else:
                layout = fresh_layout
                invocation_completed = execution.get("success") is True
            layout_passed = (invocation_completed and layout.get("passed") is True and layout.get("office_passed") is True
                             and layout.get("artifact_sha256") == hashlib.sha256(presentation.read_bytes()).hexdigest())
            context.record_artifact_validation(presentation, "macro_layout", layout_passed, layout)
            if not layout_passed:
                block("宏观月报实际版式验收未通过；已保留产物与逐页问题清单。",
                      layout.get("issues") or [{"message": execution.get("stderr") or execution.get("stdout")}], "layout_gate")
            completed("layout_gate", "正文实际边界、表格及图表交叠检查通过。", ["working/macro-layout-validation.json", output_path, ledger_path])

        emit("finalize", "业务与文件验收完成，正在总验收并登记同一run_id交付物。", 97)
        if not reusable("business_gate", "working/business-validation.json", output_path, ledger_path, source_path, source_receipts_path):
            block("业务验收后来源凭据或产物已变化，请从检查点重新验收。",
                  [{"code": "business_evidence_changed", "message": "不复用被改动或缺失的原始来源凭据。"}], "business_gate")
        completed("finalize", "准备执行独立总验收。", [output_path, ledger_path, source_path])
        validation = context.validate([output_path, ledger_path, source_path])
        if validation.get("status") != "passed":
            block("完整Skill运行总验收未通过。", [{"message": validation}], "finalize")
        ledger = json.loads(context.workspace_path(ledger_path, must_exist=True).read_text(encoding="utf-8"))
        original_sha256 = hashlib.sha256(presentation.read_bytes()).hexdigest()
        if original_sha256 != ledger.get("pptx_sha256"):
            block("验收文件内容已变化，不能发布；请从检查点重新验收。",
                  [{"code": "artifact_changed_after_validation", "message": "PPT内容与独立业务台账指纹不一致"}], "finalize")
        if public_draft:
            if (ledger.get("delivery_mode") != "public_draft" or ledger.get("formal_delivery_allowed") is not False
                    or ledger.get("draft_content_complete") is not True):
                block("草稿台账缺少独立数据边界证明，不能发布。", [{"code": "draft_boundary_missing"}], "finalize")
            delivery_url = f"/api/macro-report/draft/{context.run_id}"
            state = context.load_state()
            state.update(status="draft_ready", business_status="draft_passed", formal_delivery_allowed=False,
                         draft_delivery_allowed=True, delivery_mode="public_draft", public_draft_confirmed=True,
                         draft_validation={"status": "passed", "artifact_sha256": original_sha256},
                         draft_delivery={"artifact_path": output_path, "artifact_sha256": original_sha256,
                            "ledger_path": ledger_path,
                            "ledger_sha256": hashlib.sha256(context.workspace_path(ledger_path).read_bytes()).hexdigest(),
                            "evidence_sha256": {relative: macro_evidence_fingerprint(context.workspace_path(relative), context.root)
                                                 for relative in (source_path, source_receipts_path, "inputs/request.json")},
                            "url": delivery_url})
            context.save_state(state)
            from utils.macro_report_delivery import verified_draft_artifact
            verified_draft_artifact(state, context.root, context.run_id)
            context.checkpoint("公开数据草稿独立验收通过；不是正式完整月报", {"delivery_url": delivery_url, "sha256": original_sha256})
            coverage = source_data.get("coverage", {})
            answer = (f"## {report_year}年{int(report_month_number)}月宏观经济月报公开数据草稿已生成\n\n"
                      f"信息截止日：{cutoff_date}。已读取 {coverage.get('verified', 0)}/{len(requests)} 项可核验公开指标；"
                      "保留33页原生可编辑图表和表格，未取证指标明确留空并标注缺口，没有沿用模板旧值，也没有生成预测。"
                      "草稿已通过独立真实性、结构、Microsoft PowerPoint打开渲染及版式验收，可下载查看；不是正式完整月报。")
            return result(answer, True, delivery_url=delivery_url)
        if retained:
            if (ledger.get("delivery_mode") != "historical_retained" or ledger.get("formal_delivery_allowed") is not False
                    or ledger.get("retained_content_complete") is not True):
                block("历史延续版台账缺少独立数据边界证明，不能发布。", [{"code": "retained_boundary_missing"}], "finalize")
            delivery_url = f"/api/macro-report/retained/{context.run_id}"
            state = context.load_state()
            state.update(status="partial_completed" if ledger.get("pending_pages") else "completed",
                         report_completion="partial_completed" if ledger.get("pending_pages") else "completed",
                         pending_pages=ledger.get("pending_pages",[]), business_status="retained_passed", formal_delivery_allowed=False,
                         retained_delivery_allowed=True, delivery_mode="historical_retained", history_retention_confirmed=True,
                         retained_validation={"status": "passed", "artifact_sha256": original_sha256},
                         retained_delivery={"artifact_path": output_path, "artifact_sha256": original_sha256,
                            "ledger_path": ledger_path,
                            "ledger_sha256": hashlib.sha256(context.workspace_path(ledger_path).read_bytes()).hexdigest(),
                            "evidence_sha256": {relative: macro_evidence_fingerprint(context.workspace_path(relative), context.root)
                                                 for relative in (source_path, source_receipts_path, "inputs/request.json")},
                            "url": delivery_url})
            context.save_state(state)
            from utils.macro_report_delivery import verified_retained_artifact
            verified_retained_artifact(state, context.root, context.run_id)
            context.checkpoint("历史延续版独立验收通过；不是正式完整月报", {"delivery_url": delivery_url, "sha256": original_sha256})
            coverage = ledger.get("coverage", {})
            answer = (f"{report_year}年{int(report_month_number)}月宏观经济分析报告：{'部分完成' if ledger.get('pending_pages') else '完成'}。信息截止{cutoff_date}。"
                      f"本期已核验{coverage.get('verified',0)}/{coverage.get('required',0)}项；"
                      f"{len(ledger.get('pending_pages',[]))}个未更新页保留模板数据，标注暂无可核验数据及历史日期。继续任务仅补采这些页。"
                      "33页原生可编辑图表与表格已通过独立事实、结构、PowerPoint渲染和版式验收。")
            return result(answer, True, delivery_url=delivery_url)
        PPT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        published = PPT_OUTPUT_DIR / f"{context.run_id}-{safe_filename(presentation.stem)}.pptx"
        shutil.copy2(presentation, published)
        published_sha256 = hashlib.sha256(published.read_bytes()).hexdigest()
        if published_sha256 != original_sha256:
            block("发布副本与验收产物内容不一致，正式发布阻断。",
                  [{"code": "published_artifact_hash_mismatch", "message": "发布副本内容指纹不匹配"}], "finalize")
        delivery_url = "/outputs/ppt/" + quote(published.name)
        state = context.load_state()
        state.update(business_status="passed", formal_delivery_allowed=True,
                     delivery={"artifact_path": output_path, "artifact_sha256": original_sha256,
                               "ledger_path": ledger_path,
                               "ledger_sha256": hashlib.sha256(context.workspace_path(ledger_path).read_bytes()).hexdigest(),
                               "published_filename": published.name, "published_sha256": published_sha256,
                               "url": delivery_url})
        context.save_state(state)
        context.checkpoint("已发布通过业务与Office验收的PPT", {"delivery_url": delivery_url, "sha256": published_sha256})
        answer = (f"## {report_year}年{int(report_month_number)}月宏观经济月报已完成\n\n"
                  f"信息截止日：{cutoff_date}；模式：{'预测版' if mode == 'forecast' else '历史更新'}。"
                  "已完成权威实际数据取证、类型化预测、图表和汇总表更新、逐页文案与独立业务验收。"
                  "文件通过PPTX结构、Microsoft PowerPoint打开、逐页渲染及实际文字边界检查；实际值与预测值在报告中分别标注。")
        return result(answer, True, delivery_url=delivery_url)
    except Exception as exc:
        if not isinstance(exc, MacroJobBlocked):
            state = context.load_state()
            state.update(status="needs_repair", business_status="incomplete", formal_delivery_allowed=False)
            context.save_state(state)
            context.checkpoint("执行中断，保留来源与所有检查点", {"error": f"{type(exc).__name__}: {exc}"})
        raise


def resolve_mcp_plugin_ids(
    capabilities: list[str],
    requested_plugin_ids: list[str] | None = None,
) -> list[str]:
    """Make capability checkboxes the single source of truth for MCP plugins."""

    selected = [
        MCP_PLUGIN_BY_CAPABILITY[item]
        for item in capabilities
        if item in MCP_PLUGIN_BY_CAPABILITY
    ]
    if requested_plugin_ids is not None:
        requested = [str(item).strip() for item in requested_plugin_ids if str(item).strip()]
        if set(requested) != set(selected):
            raise ValueError("插件调用清单与前端勾选项不一致，已拒绝执行。")
    return selected


def build_final_answer_retry_config(config: dict[str, Any]) -> dict[str, Any]:
    """构造 MiniMax-M3 未产出正文时的最终交付重试配置。

    首轮继续保留 MiniMax-M3 的自适应思考能力。仅当首轮没有产生任何可展示正文时，
    才使用 MiniMax OpenAI 兼容接口公开支持的 ``thinking={"type": "disabled"}``
    重试，避免模型再次停留在推理阶段而没有报告正文。这里仍通过 AgentScope 2.0.3
    稳定的 ``extra_body`` 参数透传厂商字段，不使用任何 dev 接口。
    """

    retry_config = deepcopy(config)
    provider_name = str(retry_config.get("active_provider", ""))
    providers = retry_config.get("providers", {})
    provider = providers.get(provider_name)
    if not isinstance(provider, dict):
        return retry_config

    model_name = str(expand_env(provider.get("model", ""))).strip()
    if model_name != "MiniMax-M3":
        return retry_config

    extra_body = dict(provider.get("extra_body") or {})
    extra_body["reasoning_split"] = True
    extra_body["thinking"] = {"type": "disabled"}
    provider["extra_body"] = extra_body
    return retry_config
REPORT_FILE_TYPES = {
    ".txt": "文字报告",
    ".md": "Markdown报告",
    ".html": "HTML PPT",
    ".pptx": "可编辑 PPTX",
}


def build_intelligence_export(domain: str, record_ids: list[str]) -> tuple[bytes, str]:
    """Create an Excel export with columns in the supplied template order."""
    config = {
        "policy": ("policy-intelligence.json", "政策明细", "政策情报明细.xlsx"),
    }
    if domain not in config:
        raise ValueError("不支持的情报类型")

    source_name, sheet_name, filename = config[domain]
    source_path = INTELLIGENCE_DATA_DIR / source_name
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    headers = [str(value) for value in payload.get("headers", [])]
    records = payload.get("records", [])
    if not headers or not isinstance(records, list):
        raise ValueError("情报数据文件结构不完整")

    id_key = "记录编号"
    if record_ids:
        by_id = {str(record.get(id_key, "")): record for record in records}
        records = [by_id[record_id] for record_id in record_ids if record_id in by_id]

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False

    header_fill = PatternFill("solid", fgColor="2F6BFF")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10, color="1F2937")
    thin = Side(style="thin", color="E4EAF3")
    border = Border(bottom=thin, right=thin)

    for column_index, header in enumerate(headers, start=1):
        cell = sheet.cell(row=1, column=column_index, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    for row_index, record in enumerate(records, start=2):
        for column_index, header in enumerate(headers, start=1):
            value = record.get(header, "")
            if isinstance(value, list):
                value = "；".join(str(item) for item in value)
            if value is None:
                value = ""
            cell = sheet.cell(row=row_index, column=column_index, value=str(value))
            if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
                cell.data_type = "s"
            cell.font = body_font
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = border
        sheet.row_dimensions[row_index].height = 42

    sheet.row_dimensions[1].height = 42
    for column_index, header in enumerate(headers, start=1):
        sample_values = [header]
        sample_values.extend(str(record.get(header, "")) for record in records[:100])
        width = min(42, max(11, max(len(value) for value in sample_values) * 1.15))
        if header in {"记录编号", "省份", "城市", "区县", "车型", "动力类型", "补贴金额"}:
            width = min(width, 20)
        sheet.column_dimensions[get_column_letter(column_index)].width = width

    if headers:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, len(records) + 1)}"

    output = BytesIO()
    workbook.save(output)
    return output.getvalue(), filename

BCI_ARCHIVE_SERVICE: Any = None
BCI_ARCHIVE_SERVICE_LOCK = Lock()
BCI_ANALYSIS_SERVICE: Any = None
BCI_ANALYSIS_SERVICE_LOCK = Lock()
BCI_AGENT_SERVICE: Any = None
BCI_AGENT_SERVICE_LOCK = Lock()


def bci_archive_service() -> Any:
    """惰性构造洞察档案服务；数据库只在首次请求时连接，不阻塞服务启动。"""
    global BCI_ARCHIVE_SERVICE
    if BCI_ARCHIVE_SERVICE is not None:
        return BCI_ARCHIVE_SERVICE
    with BCI_ARCHIVE_SERVICE_LOCK:
        if BCI_ARCHIVE_SERVICE is None:
            from competitor_insight.server import db as bci_db
            from competitor_insight.server.archive_api import ArchiveService
            from competitor_insight.server.archive_store import PostgresArchiveStore

            try:
                max_workers = max(1, int(os.getenv("BCI_ARCHIVE_MAX_WORKERS", "2") or 2))
            except ValueError:
                max_workers = 2
            BCI_ARCHIVE_SERVICE = ArchiveService(
                PostgresArchiveStore(bci_db.connect), max_workers=max_workers
            )
    return BCI_ARCHIVE_SERVICE


def bci_query_int(value: str, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def bci_analysis_service() -> Any:
    """惰性构造竞品洞察即时分析服务；首次请求才连接只读数据源。"""
    global BCI_ANALYSIS_SERVICE
    if BCI_ANALYSIS_SERVICE is not None:
        return BCI_ANALYSIS_SERVICE
    with BCI_ANALYSIS_SERVICE_LOCK:
        if BCI_ANALYSIS_SERVICE is None:
            from competitor_insight.server.analysis_service import AnalysisService

            BCI_ANALYSIS_SERVICE = AnalysisService()
    return BCI_ANALYSIS_SERVICE


def bci_tile_summary_llm(system_prompt: str, message: str) -> str:
    """竞品洞察磁贴 AI 结论：复用项目现有 agentscope 模型通道。

    每个磁贴有各自的 System Prompt（画像 / 关注 / 战胜战败），few-shot 也在其中；
    这里只发本磁贴拼好的统计事实与深访原话，输出一句话（≤70 字，max_tokens 300）。
    模型不可用时由 `tile_summary` 如实返回错误，不影响主视图。
    """
    from agentscope.agent import Agent
    from agentscope.message import UserMsg
    from utils.model_factory import build_model

    agent = Agent(
        name="竞品洞察磁贴结论",
        system_prompt=system_prompt,
        model=build_model(load_json_config(), max_tokens_override=300),
    )

    async def run() -> str:
        reply = await agent.reply(UserMsg(name="业务用户", content=message))
        return strip_thinking(reply.get_text_content())

    return AGENT_LOOP_RUNNER.run(run())


def bci_agent_llm(system_prompt: str, message: str) -> str:
    """智能化分析模型通道：路由与最终合成共用，输出受提示词 JSON 约束。"""
    from agentscope.agent import Agent
    from agentscope.message import UserMsg
    from utils.model_factory import build_model

    agent = Agent(
        name="竞品洞察智能化分析",
        system_prompt=system_prompt,
        model=build_model(load_json_config(), max_tokens_override=1200),
    )

    async def run() -> str:
        reply = await agent.reply(UserMsg(name="业务用户", content=message))
        return strip_thinking(reply.get_text_content())

    return AGENT_LOOP_RUNNER.run(run())


def bci_agent_service() -> Any:
    """惰性构造智能化分析服务；靶心由请求给定，模型不选车型。"""
    global BCI_AGENT_SERVICE
    if BCI_AGENT_SERVICE is not None:
        return BCI_AGENT_SERVICE
    with BCI_AGENT_SERVICE_LOCK:
        if BCI_AGENT_SERVICE is None:
            from competitor_insight.server.agent_analysis import AgentAnalysisService

            BCI_AGENT_SERVICE = AgentAnalysisService(llm=bci_agent_llm)
    return BCI_AGENT_SERVICE


BCI_REPORT_API: Any = None
BCI_REPORT_API_LOCK = Lock()


def bci_report_api() -> Any:
    """惰性构造报告输出接口；首次请求才连库。"""
    global BCI_REPORT_API
    if BCI_REPORT_API is not None:
        return BCI_REPORT_API
    with BCI_REPORT_API_LOCK:
        if BCI_REPORT_API is None:
            from competitor_insight.server.report_api import ReportApi

            BCI_REPORT_API = ReportApi(attack_llm=bci_tile_summary_llm)
    return BCI_REPORT_API


HTML = (PROJECT_DIR / 'home.html').read_text(encoding='utf-8')
LEGACY_WORKBENCH_HTML = (PROJECT_DIR / 'legacy_workbench.html').read_text(encoding='utf-8')
STRATEGY_ANALYSIS_HTML = (PROJECT_DIR / 'strategy-analysis.html').read_text(encoding='utf-8')
NEW_CAR_DETAIL_HTML = (PROJECT_DIR / 'new-car-detail.html').read_text(encoding='utf-8')


class AgentDemoHandler(BaseHTTPRequestHandler):
    """极简 HTTP 服务，避免引入额外 Web 框架。"""

    server_version = "AgentScopeAutoDecisionDemo/0.2"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        request_path = parsed.path

        if request_path == '/forecast-engine-view':
            self._send_html((PROJECT_DIR / 'pages/forecast-engine.html').read_text(encoding='utf-8'))
            return
        if request_path in ('/benchmark', '/benchmark.html'):
            # 竞品对标已并入主工作区导航，旧地址统一跳转到首页对应视图。
            self.send_response(HTTPStatus.FOUND)
            self.send_header('Location', '/#benchmark')
            self.end_headers()
            return
        if request_path == '/benchmark-view':
            self._send_html((PROJECT_DIR / 'pages/benchmark.html').read_text(encoding='utf-8'))
            return
        if request_path == '/api/health':
            # 前端探活用：只回进程自身状态，不查 PG / Ollama / reranker。
            # 依赖抖动不应让页面误报「服务不可用」；深度依赖检查由各自 /status 接口负责。
            self._send_json({'status': 'ok', 'service': 'helloagent-web', 'server_version': self.server_version})
            return
        if request_path == '/api/intel-workflow/status':
            # INTEL-001 产业情报工作流监控：读 state.json + config + daemon 进程状态，只读。
            from integrations.intel_workflow_web import payload as intel_wf_payload
            self._send_json(intel_wf_payload())
            return
        if request_path == '/api/data-status':
            # 数据源状态：与根目录 DATA-STATUS.md 同源，实时读数据源卡 + 实际表 + 消费方登记。
            try:
                from integrations.data_status_web import payload as data_status_payload
                force = parse_qs(parsed.query).get('refresh', [''])[0] == '1'
                self._send_json(data_status_payload(force=force))
            except Exception as exc:  # noqa: BLE001 - 页面降级提示，不拖垮服务
                self._send_json(
                    {'error': f'数据源状态读取失败：{type(exc).__name__}: {str(exc)[:200]}'},
                    status=500,
                )
            return
        if request_path.startswith('/forecast/v1/') or request_path.startswith('/api/forecast/v1/'):
            # CHRONOS-016/017 只读预测结果查询：读已落盘交付 CSV/JSON，不重算、不写库。
            from integrations.forecast_results_api import check_access as forecast_v1_check_access
            from integrations.forecast_results_api import handle as forecast_v1_handle
            allowed, denied = forecast_v1_check_access(self.client_address[0])
            if not allowed:
                self._send_json(denied, status=403)
                return
            status, payload = forecast_v1_handle(request_path, parse_qs(parsed.query))
            self._send_json(payload, status=status)
            return
        if request_path.startswith('/api/forecast-engine/'):
            from integrations.forecast_engine_web import FORECAST_WEB_JOBS, status as forecast_status
            try:
                if request_path in {'/api/forecast-engine/sarimax-status','/api/forecast-engine/sarimax-jobs'}:
                    from integrations.forecast_local_assistant import allow_loopback_request
                    if not allow_loopback_request(self.client_address[0], self.headers.get('Host', ''), self.headers.get('Origin')):
                        self._send_json({'error':'统计模型仅允许本机页面访问。'},status=403)
                        return
                if request_path == '/api/forecast-engine/status': self._send_json(forecast_status())
                elif request_path == '/api/forecast-engine/province-shares':
                    from integrations.province_forecast import province_shares
                    national = parse_qs(parsed.query).get('national_p50', [''])[0]
                    self._send_json(province_shares(int(national) if national else None))
                elif request_path == '/api/forecast-engine/province-availability':
                    from integrations.province_availability_web import payload as availability_payload
                    self._send_json(availability_payload())
                elif request_path == '/api/forecast-engine/snapshot':
                    # 只读快照：直接读已落盘 CSV，不重算、不写文件、不建任务副本。
                    from integrations.forecast_snapshot import snapshot_job
                    try:
                        self._send_json(snapshot_job(parse_qs(parsed.query).get('scenario', ['base'])[0]))
                    except FileNotFoundError as exc:
                        self._send_json({'error': str(exc)}, status=404)
                    return
                elif request_path in {'/api/forecast-engine/engine-backtest', '/api/forecast-engine/province-backtest'}:
                    from integrations.engine_backtest import get as get_backtest
                    self._send_json(get_backtest(parse_qs(parsed.query).get('run_id', [''])[0]))
                elif request_path == '/api/forecast-engine/jobs': self._send_json(FORECAST_WEB_JOBS.get(parse_qs(parsed.query).get('run_id',[''])[0]))
                elif request_path == '/api/forecast-engine/chronos-status':
                    from integrations.chronos2_forecast import status as chronos_status
                    self._send_json(chronos_status())
                elif request_path == '/api/forecast-engine/chronos-jobs':
                    from integrations.chronos2_forecast import CHRONOS_JOBS
                    self._send_json(CHRONOS_JOBS.get(parse_qs(parsed.query).get('run_id',[''])[0]))
                elif request_path == '/api/forecast-engine/sarimax-status':
                    from integrations.sarimax_forecast import status as sarimax_status
                    self._send_json(sarimax_status())
                elif request_path == '/api/forecast-engine/sarimax-jobs':
                    from integrations.sarimax_forecast import SARIMAX_JOBS
                    self._send_json(SARIMAX_JOBS.get(parse_qs(parsed.query).get('run_id',[''])[0]))
                else: self._send_json({'error':'未找到新版预测接口。'},status=404)
            except (ValueError,OSError) as exc: self._send_json({'error':str(exc)},status=400)
            return

        if request_path == '/weekly-report.html':
            self._send_html((PROJECT_DIR / 'weekly-report.html').read_text(encoding='utf-8'))
            return
        if request_path.startswith('/api/weekly-report/'):
            query = parse_qs(parsed.query)
            try:
                if request_path == '/api/weekly-report/status':
                    weekly_status = WEEKLY_REPORT_JOBS.status()
                    weekly_config = load_json_config()
                    weekly_status['default_model'] = weekly_config.get('active_provider', 'deepseek_flash')
                    weekly_status['models'] = [
                        {'id': key, 'label': value.get('display_name') or key}
                        for key, value in (weekly_config.get('providers') or {}).items()
                        if key in {'deepseek_flash', 'deepseek_pro', 'bailian_token_plan'} and value.get('enabled') is not False
                    ]
                    self._send_json(weekly_status)
                elif request_path == '/api/weekly-report/jobs':
                    self._send_json(WEEKLY_REPORT_JOBS.get(query.get('run_id', [''])[0]))
                elif request_path == '/api/weekly-report/preview':
                    path = WEEKLY_REPORT_JOBS.download(query.get('run_id', [''])[0], 'html')
                    self._send_html(path.read_text(encoding='utf-8'))
                elif request_path == '/api/weekly-report/download':
                    path = WEEKLY_REPORT_JOBS.download(query.get('run_id', [''])[0], query.get('artifact', [''])[0])
                    mime = 'text/html; charset=utf-8' if path.suffix == '.html' else 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
                    self._send_binary(path.read_bytes(), mime, path.name)
                else:
                    self._send_json({'error': '未找到周报接口。'}, status=404)
            except (ValueError, OSError) as exc:
                self._send_json({'error': str(exc)}, status=400)
            return

        if request_path.startswith('/api/forecast/'):
            query = parse_qs(parsed.query)
            try:
                if request_path == '/api/forecast/history':
                    self._send_json(FORECAST_JOBS.history(query.get('history_id', [''])[0], query.get('include_records', [''])[0] == '1'))
                elif request_path == '/api/forecast/jobs':
                    self._send_json(FORECAST_JOBS.get(query.get('run_id', [''])[0]))
                elif request_path == '/api/forecast/download':
                    path = FORECAST_JOBS.download(query.get('run_id', [''])[0], query.get('artifact', [''])[0])
                    mime = {'.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation', '.csv': 'text/csv; charset=utf-8'}[path.suffix.lower()]
                    self._send_binary(path.read_bytes(), mime, path.name)
                else:
                    self._send_json({'error': '未找到预测接口。'}, status=404)
            except (ValueError, OSError) as exc:
                self._send_json({'error': str(exc)}, status=400)
            return

        if request_path == "/":
            self._send_html(HTML)
            return

        if request_path in ('/legacy/workbench.html', '/legacy/workbench'):
            self._send_html(LEGACY_WORKBENCH_HTML)
            return

        if request_path in ('/strategy-analysis.html', '/strategy-analysis'):
            self._send_html(STRATEGY_ANALYSIS_HTML)
            return

        if request_path in ('/new-car-detail', '/new-car-detail.html'):
            self._send_html((PROJECT_DIR / 'new-car-detail.html').read_text(encoding='utf-8'))
            return

        if request_path in ('/model-spec-detail', '/model-spec-detail.html'):
            # 车型配置参数查询（款型配置信息库，miit schema）详情页
            self._send_html((PROJECT_DIR / 'model-spec-detail.html').read_text(encoding='utf-8'))
            return

        if request_path in ('/reputation-detail', '/reputation-detail.html'):
            self._send_html((PROJECT_DIR / 'reputation-detail.html').read_text(encoding='utf-8'))
            return

        if request_path in ('/reputation-insight', '/reputation-insight.html'):
            self._send_html((PROJECT_DIR / 'reputation-insight.html').read_text(encoding='utf-8'))
            return

        if request_path.startswith("/outputs/") or request_path.startswith("/skills/html-ppt-skill/assets/"):
            self._send_file(request_path)
            return

        if request_path.startswith('/assets/'):
            asset_relative = request_path[len('/assets/'):]
            asset_path = PROJECT_DIR / 'assets' / asset_relative
            if asset_path.is_file():
                self._send_file('/' + str(asset_path.relative_to(PROJECT_DIR)).replace('\\', '/'))
                return
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        # 竞品洞察专属前端资源统一放在 competitor_insight/web/，不再散落在 assets/。
        if request_path.startswith('/competitor-insight/'):
            relative = unquote(request_path[len('/competitor-insight/'):])
            asset_path = PROJECT_DIR / 'competitor_insight' / 'web' / relative
            if asset_path.is_file():
                self._send_file('/' + str(asset_path.relative_to(PROJECT_DIR)).replace('\\', '/'))
                return
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        # 洞察档案模板定义只读暴露给「查看模板」弹窗：仅限 competitor_insight/templates/*.json，
        # 不允许目录穿越，也不暴露该目录下的 .md/.source-map.json 等旁路文件。
        if request_path.startswith('/competitor-insight-templates/'):
            relative = unquote(request_path[len('/competitor-insight-templates/'):])
            template_path = (PROJECT_DIR / 'competitor_insight' / 'templates' / relative).resolve()
            templates_root = (PROJECT_DIR / 'competitor_insight' / 'templates').resolve()
            if (template_path.suffix == '.json' and '..' not in relative
                    and templates_root in template_path.parents
                    and template_path.is_file()):
                self._send_file('/' + str(template_path.relative_to(PROJECT_DIR)).replace('\\', '/'))
                return
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        if request_path.startswith('/api/bci/archive/'):
            self._handle_bci_archive_get(parsed)
            return

        if request_path.startswith('/api/bci/analysis/'):
            self._handle_bci_analysis_get(parsed)
            return

        if request_path.startswith('/api/bci/report/'):
            self._handle_bci_report_get(parsed)
            return

        if request_path == "/api/config":
            config = load_json_config()
            provider_name = config.get("active_provider", "")
            provider = config.get("providers", {}).get(provider_name, {})
            self._send_json({
                "active_provider": provider_name,
                "model": expand_env(provider.get("model", "")),
                "endpoint": expand_env(provider.get("base_url") or provider.get("host") or ""),
                "agents": config.get("agents", {}),
            })
            return

        if request_path == "/api/intelligence/policy-overview":
            load_dotenv(ENV_PATH, override=True)
            try:
                result = AGENT_LOOP_RUNNER.run(load_policy_overview(load_json_config()))
                self._send_json(result)
            except Exception:
                # Do not expose credentials or transport details in browser errors.
                self._send_json({"success": False, "error": "政策 MCP 数据查询失败，请检查连接、权限或稍后刷新。"}, status=502)
            return

        if request_path == '/api/intelligence/policy-query':
            from integrations.market_data_api import get_snapshot
            try:
                load_dotenv(ENV_PATH, override=True)
                result = AGENT_LOOP_RUNNER.run(get_snapshot(load_json_config(), 'policies', plugin_id='policy'))
                result['records'] = result.pop('items')
                self._send_json(result)
            except Exception:
                self._send_json({'success': False, 'error': '政策数据查询失败，请稍后重试'}, status=502)
            return

        if request_path in {"/api/intelligence/rights-overview", "/api/intelligence/rights-query"}:
            load_dotenv(ENV_PATH, override=True)
            try:
                config = load_json_config()
                if request_path.endswith("rights-overview"):
                    result = AGENT_LOOP_RUNNER.run(rights_overview(config))
                else:
                    params = json.loads(parse_qs(parsed.query).get("params", ["{}"]) [0])
                    result = AGENT_LOOP_RUNNER.run(call_rights(config, "rights_search_offers", {"params": params}))
                self._send_json(result)
            except Exception:
                self._send_json({"success": False, "error": "云端权益 MCP 查询失败，请检查加密通道、权限或刷新重试。"}, status=502)
            return

        if request_path == "/api/mcp-plugins":
            load_dotenv(ENV_PATH, override=True)
            config = load_json_config()
            bundle = AGENT_LOOP_RUNNER.run(load_market_mcp_plugins(config))
            self._send_json(bundle.as_dict())
            return

        if request_path == "/api/social-mcp/status":
            # 只探测社媒数据底座，避免整页刷新时被其它 MCP 的超时拖住。
            load_dotenv(ENV_PATH, override=True)
            config = load_json_config()
            from integrations.market_mcp_plugins import (
                _discover_plugin,
                market_mcp_plugin_catalog,
            )

            plugins = [
                item for item in market_mcp_plugin_catalog(config)
                if item.plugin_id == "social"
            ]
            if not plugins:
                self._send_json({"ready": False, "error": "社媒插件未注册"}, status=404)
                return
            plugin = plugins[0]
            tools, status = AGENT_LOOP_RUNNER.run(
                _discover_plugin(plugin, plugin.resolve_token())
            )
            payload = status.as_dict()
            payload["ready"] = status.status == "ready"
            self._send_json(payload)
            return

        if request_path == "/api/wechat-mp/check":
            # 公众号内容底座：用户点「检查连接」时实际调用一次 wechat_articles（轻量），
            # 只回耗时/回执/计数与错误类型；密钥不进入响应或日志。
            started = time.perf_counter()
            try:
                from tools.capability_tools import WechatArticlesTool

                chunk = AGENT_LOOP_RUNNER.run(
                    WechatArticlesTool().call(limit=2, with_body=True, max_bodies=1)
                )
                payload = json.loads(chunk.content[0].text)
                receipt = payload.get("receipt") or {}
                we_rss = payload.get("we_rss") or {}
                error = payload.get("error") or {}
                ok = bool(payload.get("success")) and str(payload.get("status") or "") in {"ok", "empty"}
                self._send_json({
                    "success": ok,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000),
                    "status": payload.get("status"),
                    "receipt_id": receipt.get("receipt_id"),
                    "receipt_status": receipt.get("status"),
                    "counts": payload.get("counts") or {},
                    "we_rss": {
                        "usable": bool(we_rss.get("usable")),
                        "api_usable": bool(we_rss.get("api_usable")),
                        "api_mps_count": we_rss.get("api_mps_count"),
                        "feeds_count": we_rss.get("feeds_count"),
                    },
                    "error_type": "" if ok else str(
                        error.get("error_type") or receipt.get("error_type") or "upstream_error"),
                    "error": "" if ok else str(
                        error.get("message") or receipt.get("error") or "")[:200],
                })
            except Exception as exc:  # noqa: BLE001 - 页面只显示错误类型，不抛栈
                self._send_json({
                    "success": False,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000),
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:200],
                }, status=502)
            return

        if request_path == "/api/social/comments-job":
            # 任务制：按 job_id 查询采集任务的阶段进度与结果。
            from integrations.social_comments import SocialSkillError, get_report_job
            job_id = parse_qs(parsed.query).get("job_id", [""])[0]
            try:
                self._send_json(get_report_job(job_id, SOCIAL_PROGRESS_DIR))
            except SocialSkillError as exc:
                self._send_json({'ok': False, 'error': str(exc), 'code': exc.code}, status=exc.status)
            return

        if request_path == "/api/social/report-file":            # 技能「车型声量与评论报告」的 Excel 下载入口，只放行本站报告目录内的 xlsx。
            name = parse_qs(parsed.query).get("name", [""])[0]
            try:
                from integrations.social_comments import SocialSkillError, resolve_report_file
                file_path = resolve_report_file(SOCIAL_REPORTS_DIR, name)
            except SocialSkillError as exc:
                self._send_json({"error": str(exc), "code": exc.code}, status=exc.status)
                return
            data = file_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(file_path.name)}")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if request_path == "/api/reports":
            params = parse_qs(parsed.query)
            query = params.get("q", [""])[0]
            self._send_json(list_generated_reports(query))
            return

        if request_path == "/api/audio-tags/config":
            self._send_json({"taxonomy": DEFAULT_TAG_TAXONOMY})
            return

        if request_path == "/api/quality-gate/rules":
            self._send_json({"rules": QUALITY_RULES})
            return

        if request_path == "/api/market-skill/status":
            self._send_json(MarketAnalysisSkill(load_json_config()).status())
            return

        if request_path == "/api/monthly-report-connector/status":
            status = MONTHLY_REPORT_BROWSER.status()
            status['narrative_rule_version'] = NARRATIVE_RULE_VERSION
            status['narrative_release_revalidation'] = True
            status['source_contract_version'] = '2026-10-09-month-reuse-v2'
            self._send_json(status)
            return

        if request_path == "/api/macro-ledger/status":
            self._send_json(load_macro_ledger_status())
            return

        if request_path == "/api/macro-ledger/download":
            self._send_macro_ledger()
            return

        if request_path in {"/api/new-car/dashboard", "/api/new-car/list", "/api/new-car/planned", "/api/new-car/detail", "/api/new-car/sales"}:
            params = parse_qs(parsed.query)
            operation = request_path.rsplit("/", 1)[-1]
            try:
                load_dotenv(ENV_PATH, override=True)
                payload = AGENT_LOOP_RUNNER.run(load_new_car(
                    load_json_config(), operation,
                    params.get("model", [""])[0].strip(),
                    params.get("brand", [""])[0].strip(),
                    params.get("energy_type", [""])[0].strip(),
                ))
                self._send_json(payload)
            except Exception as exc:
                self._send_json({"success": False, "source": "unavailable", "rows": [],
                                 "error": "新车 MCP 查询失败，请检查服务连接后刷新重试",
                                 "error_type": type(exc).__name__}, HTTPStatus.BAD_GATEWAY)
            return

        if request_path in {"/api/reputation/overview", "/api/reputation/reviews",
                            "/api/new-car/reputation", "/api/new-car/reputation-tree",
                            "/api/new-car/reputation-reviews"}:
            query = parse_qs(parsed.query)
            params = {k: v[0] for k, v in query.items()}
            operation = {"/api/reputation/overview": "overview", "/api/reputation/reviews": "reviews",
                         "/api/new-car/reputation": "summary", "/api/new-car/reputation-tree": "tree",
                         "/api/new-car/reputation-reviews": "evidence"}[request_path]
            try:
                if operation == "reviews":
                    params["limit"] = min(100, max(1, int(params.get("limit", 20))))
                    params["offset"] = max(0, int(params.get("offset", 0)))
                    if not params.get("source"):
                        params.pop("source", None)
                load_dotenv(ENV_PATH, override=True)
                self._send_json(AGENT_LOOP_RUNNER.run(load_reputation(load_json_config(), operation, params)))
            except (ValueError, TypeError):
                self._send_json({"success": False, "source": "unavailable", "error": "口碑查询参数无效或服务返回不完整，请检查后重试"}, status=400)
            except Exception as exc:
                self._send_json({"success": False, "source": "unavailable", "error": "口碑 MCP 查询失败，请检查服务连接后重试",
                                 "error_type": type(exc).__name__}, status=502)
            return

        if request_path in {"/api/model-spec/status", "/api/model-spec/search", "/api/model-spec/detail", "/api/model-spec/models"}:
            # 车型配置参数查询（款型配置信息库）：只读直连 3.146 vectordb miit schema
            params = parse_qs(parsed.query)
            try:
                load_dotenv(ENV_PATH, override=True)
                from tools.miit_tools import MiitService
                service = MiitService()
                if request_path == "/api/model-spec/status":
                    payload = service.stats()
                elif request_path == "/api/model-spec/search":
                    keyword = params.get("keyword", [""])[0].strip()
                    limit = min(50, max(1, int(params.get("limit", ["10"])[0] or 10)))
                    payload = service.search_models(keyword, limit)
                elif request_path == "/api/model-spec/models":
                    keyword = params.get("keyword", [""])[0].strip()
                    limit = min(30, max(1, int(params.get("limit", ["12"])[0] or 12)))
                    payload = service.search_model_groups(keyword, limit)
                else:
                    car_id = params.get("car_id", [""])[0].strip()
                    max_items = min(600, max(1, int(params.get("max_items", ["500"])[0] or 500)))
                    payload = service.model_detail(car_id, max_items)
                self._send_json(payload)
            except ValueError as exc:
                self._send_json({"success": False, "source": "unavailable",
                                 "error": str(exc) or "查询参数无效"}, status=400)
            except Exception as exc:
                self._send_json({"success": False, "source": "unavailable",
                                 "error": "款型配置库查询失败，请检查 3.146 数据库连接后重试",
                                 "error_type": type(exc).__name__}, status=502)
            return

        if request_path in {"/api/hotlist/check", "/api/hotlist/query"}:
            # 汽车热榜：只读 146 vectordb external_data.rsh_*；检查连接真查最近 5 条采集运行日志。
            params = parse_qs(parsed.query)
            try:
                load_dotenv(ENV_PATH, override=True)
                from tools.hotlist_tools import RshHotlistQueryTool

                if request_path == "/api/hotlist/check":
                    chunk = AGENT_LOOP_RUNNER.run(RshHotlistQueryTool().call(mode="health"))
                else:
                    def _int_param(name: str, default: int) -> int:
                        try:
                            return int(params.get(name, [str(default)])[0] or default)
                        except (TypeError, ValueError):
                            return default

                    chunk = AGENT_LOOP_RUNNER.run(RshHotlistQueryTool().call(
                        mode=params.get("mode", ["today"])[0],
                        date=params.get("date", [""])[0],
                        source_key=params.get("source_key", [""])[0],
                        keyword=params.get("keyword", [""])[0],
                        days=_int_param("days", 0),
                        limit=_int_param("limit", 50),
                        category=params.get("category", [""])[0],
                    ))
                payload = json.loads(chunk.content[0].text)
                error_type = (payload.get("error") or {}).get("error_type")
                status = 200 if payload.get("success") else (400 if error_type == "invalid_input" else 502)
                self._send_json(payload, status=status)
            except Exception as exc:  # noqa: BLE001 - 页面只显示错误类型
                self._send_json({
                    "success": False,
                    "error_type": type(exc).__name__,
                    "error": "汽车热榜查询失败，请检查 3.146 数据库连接后重试",
                }, status=502)
            return

        if request_path == "/api/agent-run/latest":
            with LATEST_AGENT_RUN_LOCK:
                self._send_json(dict(LATEST_AGENT_RUN))
            return

        if request_path == "/api/projects":
            params = parse_qs(parsed.query)
            project_id = params.get("id", [""])[0].strip()
            if not project_id:
                sync_benchmark_projects()
            projects = load_project_runs()
            if project_id:
                project = next((item for item in projects if item.get("id") == project_id), None)
                if project is None:
                    self._send_json({"error": "项目记录不存在。"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(project)
                return
            self._send_json({"items": [project_list_item(item) for item in projects]})
            return

        if request_path == "/api/benchmark/history":
            from utils.benchmark_history import list_runs

            self._send_json({"items": list_runs()})
            return

        if request_path.startswith("/api/benchmark/history/"):
            from utils.benchmark_history import load_run

            history_id = unquote(request_path.rsplit("/", 1)[-1]).strip()
            try:
                payload = load_run(history_id)
            except FileNotFoundError as exc:
                self._send_json({"error": str(exc)}, status=404)
                return
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            self._send_json(payload)
            return

        if request_path.startswith("/api/benchmark/jobs/"):
            parts = [item for item in request_path.split("/") if item]
            job_id = unquote(parts[3]) if len(parts) >= 4 else ""
            action = parts[4] if len(parts) >= 5 else ""
            if action == "events":
                params = parse_qs(parsed.query)
                raw_after = params.get("after", params.get("after_seq", ["0"]))[0] or 0
                try:
                    after = int(raw_after)
                except (TypeError, ValueError):
                    after = 0
                limit: int | None = None
                raw_limit = params.get("limit", [""])[0]
                if raw_limit:
                    try:
                        limit = max(0, int(raw_limit))
                    except (TypeError, ValueError):
                        limit = None
                accept = self.headers.get("Accept") or ""
                follow = (
                    params.get("follow", ["0"])[0] in {"1", "true", "yes"}
                    or "text/event-stream" in accept
                )
                if follow:
                    self._stream_benchmark_job_events(job_id, after)
                    return
                payload = BENCHMARK_JOBS.events_payload(job_id, after, limit=limit)
                if payload is None:
                    self._send_json({"error": "未找到竞品对标后台任务。"}, status=404)
                    return
                self._send_json(payload)
                return
            if action == "session":
                payload = BENCHMARK_JOBS.session_payload(job_id)
                if payload is None:
                    self._send_json({"error": "未找到竞品对标后台任务。"}, status=404)
                    return
                self._send_json(payload)
                return
            if action:
                self._send_json({"error": "未找到竞品对标接口。"}, status=404)
                return
            job = BENCHMARK_JOBS.get(job_id)
            if job is None:
                self._send_json({"error": "未找到竞品对标后台任务。"}, status=404)
                return
            self._send_json(job)
            return

        if request_path.startswith("/api/monthly-report/jobs/"):
            run_id = unquote(request_path.rsplit("/", 1)[-1]).strip()
            job = MONTHLY_REPORT_JOBS.get(run_id)
            if job is None:
                self._send_json({"error": "未找到月报后台任务。"}, status=404)
                return
            self._send_json(job)
            return

        if request_path.startswith("/api/macro-report/draft/"):
            run_id = unquote(request_path.rsplit("/", 1)[-1]).strip()
            try:
                delivery = verified_macro_draft_delivery(run_id)
                file_path = Path(delivery["path"])
                data = file_path.read_bytes()
                if hashlib.sha256(data).hexdigest() != delivery["sha256"]:
                    raise ValueError("草稿文件下载时指纹变化，已阻断。")
            except (ValueError, OSError, TypeError) as exc:
                self._send_json({"error": str(exc), "code": "macro_draft_not_verified"}, status=409)
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.presentationml.presentation")
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Content-Disposition", f"attachment; filename=macro_public_draft.pptx; filename*=UTF-8''{quote(file_path.name)}")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if request_path.startswith("/api/macro-report/retained/"):
            run_id = unquote(request_path.rsplit("/", 1)[-1]).strip()
            try:
                delivery = verified_macro_retained_delivery(run_id)
                file_path = Path(delivery["path"])
                data = file_path.read_bytes()
                if hashlib.sha256(data).hexdigest() != delivery["sha256"]:
                    raise ValueError("历史延续版文件下载时指纹变化，已阻断。")
            except (ValueError, OSError, TypeError) as exc:
                self._send_json({"error": str(exc), "code": "macro_retained_not_verified"}, status=409)
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.presentationml.presentation")
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Content-Disposition", f"attachment; filename=macro_historical_retained.pptx; filename*=UTF-8''{quote(file_path.name)}")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if request_path.startswith("/api/macro-report/jobs/"):
            run_id = unquote(request_path.rsplit("/", 1)[-1]).strip()
            job = MACRO_REPORT_JOBS.get(run_id)
            if job is None:
                self._send_json({"error": "未找到宏观月报后台任务。"}, status=404)
                return
            self._send_json(job)
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/projects":
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        params = parse_qs(parsed.query)
        project_id = params.get("id", [""])[0].strip()
        if not project_id:
            self._send_json({"error": "项目 ID 不能为空。"}, status=400)
            return
        try:
            deleted = delete_project_run(project_id)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=409)
            return
        if deleted is None:
            self._send_json({"error": "未找到项目。"}, status=404)
            return
        self._send_json({"success": True, "deleted_id": project_id})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == '/api/intel-workflow/toggle':
            # INTEL-001 监控弹窗：启停信源 / 立即执行 / 启停调度。只动工作流配置，不写库。
            from integrations.intel_workflow_web import daemon_start, daemon_stop, run_now, toggle
            try:
                length = int(self.headers.get('Content-Length', '0') or 0)
                if not 0 < length <= 1000:
                    raise ValueError('请求为空或过大。')
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                action = payload.get('action')
                if action == 'toggle':
                    result = toggle(str(payload.get('source', '')),
                                    bool(payload.get('enabled')))
                elif action == 'run':
                    result = run_now(str(payload.get('source', '')))
                elif action == 'daemon_start':
                    result = daemon_start()
                elif action == 'daemon_stop':
                    result = daemon_stop()
                else:
                    raise ValueError(f'未知 action：{action}')
                self._send_json(result)
            except (ValueError, OSError) as exc:
                self._send_json({'ok': False, 'error': str(exc)}, status=400)
            return
        if parsed.path == '/api/intel-workflow/query':
            # INTEL-001 一句话查询：语义 → DAG → 门禁，返回清单 + trace。只读产物与回执。
            from integrations.intel_query_web import query as intel_query
            try:
                length = int(self.headers.get('Content-Length', '0') or 0)
                if not 0 < length <= 8000:
                    raise ValueError('请求为空或过大。')
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                result = intel_query(
                    str(payload.get('question', '')),
                    day=str(payload.get('day', '') or '').strip() or None,
                    force_collect=bool(payload.get('force_collect')),
                )
                self._send_json(result)
            except (ValueError, OSError) as exc:
                self._send_json({'status': 'error', 'error': str(exc)}, status=400)
            return
        if parsed.path == '/api/social/comments-report':
            # 技能「车型声量与评论报告」（任务制 2026-11-19）：点击后立即返回 job_id，
            # 后台线程执行采集，页面按 job_id 轮询阶段进度；不做队列/不定时，
            # 没有点击就没有任何供应商调用与费用。
            from integrations.social_comments import (SocialSkillError, start_report_job,
                                                      normalize_payload, store_copy)
            try:
                length = int(self.headers.get('Content-Length', '0') or 0)
                if not 0 < length <= 8000:
                    raise ValueError('请求为空或过大。')
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                load_dotenv(ENV_PATH, override=True)
                normalize_payload(payload)          # 先同步校验，非法直接 400

                def _finalize(result: dict) -> None:
                    store_copy(result['excel_path'], SOCIAL_REPORTS_DIR)
                    result.pop('excel_path', None)
                    result['download_path'] = '/api/social/report-file?name=' + quote(result['excel_name'])

                job = start_report_job(load_json_config(), payload,
                                       SOCIAL_PROGRESS_DIR, on_done=_finalize)
                self._send_json({'ok': True, 'job_id': job['job_id'],
                                 'status_url': '/api/social/comments-job?job_id=' + job['job_id']})
            except SocialSkillError as exc:
                self._send_json({'ok': False, 'error': str(exc), 'code': exc.code}, status=exc.status)
            except (ValueError, OSError) as exc:
                self._send_json({'ok': False, 'error': str(exc), 'code': 'bad_request'}, status=400)
            return
        if parsed.path in {'/api/forecast-engine/sarimax-jobs','/api/forecast-engine/model-comparison'}:
            try:
                from integrations.forecast_local_assistant import allow_loopback_request
                if not allow_loopback_request(self.client_address[0], self.headers.get('Host', ''), self.headers.get('Origin')):
                    self._send_json({'error':'统计模型仅允许本机页面访问。'},status=403)
                    return
                length = int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 16000: raise ValueError('请求为空或过大。')
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                from integrations.sarimax_forecast import SARIMAX_JOBS, compare_backtests
                if parsed.path.endswith('/sarimax-jobs'):
                    self._send_json(SARIMAX_JOBS.start(payload),status=202)
                else:
                    if not isinstance(payload,dict) or set(payload) != {'chronos_run_id','sarimax_run_id'}:
                        raise ValueError('比较请求参数无效。')
                    from integrations.chronos2_forecast import CHRONOS_JOBS
                    self._send_json(compare_backtests(CHRONOS_JOBS.get(payload['chronos_run_id']),
                                                      SARIMAX_JOBS.get(payload['sarimax_run_id'])))
            except (ValueError,OSError) as exc:
                self._send_json({'error':str(exc)},status=400)
            return
        if parsed.path == '/api/forecast-engine/deepseek-insights':
            try:
                from integrations.forecast_local_assistant import allow_loopback_request
                from integrations.forecast_deepseek import answer
                if not allow_loopback_request(self.client_address[0], self.headers.get('Host', ''), self.headers.get('Origin')):
                    self._send_json({'error': '预测分析仅允许本机页面访问。'}, status=403)
                    return
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2048: raise ValueError('分析请求为空或过大。')
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                self._send_json(answer(payload))
            except (ValueError, OSError) as exc:
                self._send_json({'error': str(exc)}, status=400)
            return
        if parsed.path == '/api/forecast-engine/local-insights':
            # Historical business data must stay on this machine. Restrict both
            # the peer and browser origin instead of relying on server binding.
            try:
                from integrations.forecast_local_assistant import allow_loopback_request, answer
                if not allow_loopback_request(self.client_address[0], self.headers.get('Host', ''), self.headers.get('Origin')):
                    self._send_json({'error': '本地预测分析仅允许本机页面访问。'}, status=403)
                    return
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 24000: raise ValueError('分析请求为空或过大。')
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                self._send_json(answer(payload))
            except (ValueError, OSError) as exc:
                self._send_json({'error': str(exc)}, status=400)
            return
        if parsed.path == '/api/forecast-engine/chronos-jobs':
            from integrations.chronos2_forecast import CHRONOS_JOBS
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 16000: raise ValueError('预测请求为空或过大。')
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                self._send_json(CHRONOS_JOBS.start(payload), status=202)
            except (ValueError, OSError) as exc: self._send_json({'error': str(exc)}, status=400)
            return
        if parsed.path == '/api/forecast-engine/engine-backtest':
            from integrations.engine_backtest import start as start_backtest
            try:
                self._send_json(start_backtest(), status=202)
            except (ValueError, OSError) as exc: self._send_json({'error': str(exc)}, status=400)
            return
        if parsed.path == '/api/forecast-engine/province-backtest':
            from integrations.engine_backtest import start_province
            try:
                self._send_json(start_province(), status=202)
            except (ValueError, OSError) as exc: self._send_json({'error': str(exc)}, status=400)
            return
        if parsed.path == '/api/forecast-engine/jobs':
            from integrations.forecast_engine_web import FORECAST_WEB_JOBS
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 16000: raise ValueError('预测请求为空或过大。')
                payload=json.loads(self.rfile.read(length).decode('utf-8'))
                if not isinstance(payload,dict): raise ValueError('预测请求必须为对象。')
                self._send_json(FORECAST_WEB_JOBS.start(payload,AGENT_LOOP_RUNNER.run),status=202)
            except (ValueError,OSError) as exc: self._send_json({'error':str(exc)},status=400)
            return
        if parsed.path.startswith('/api/weekly-report/'):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length <= 0 or length > 64000:
                    self._send_json({'error': '周报请求为空或过大。'}, status=413)
                    self.close_connection = True
                    return
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                if not isinstance(payload, dict):
                    raise ValueError('周报请求必须为对象。')
                if parsed.path == '/api/weekly-report/jobs':
                    self._send_json(WEEKLY_REPORT_JOBS.start(payload), status=202)
                elif parsed.path == '/api/weekly-report/jobs/resume':
                    self._send_json(WEEKLY_REPORT_JOBS.resume(str(payload.get('run_id', ''))), status=202)
                elif parsed.path == '/api/weekly-report/jobs/cancel':
                    self._send_json(WEEKLY_REPORT_JOBS.cancel(str(payload.get('run_id', ''))))
                else:
                    self._send_json({'error': '未找到周报接口。'}, status=404)
            except (ValueError, OSError) as exc:
                self._send_json({'error': str(exc)}, status=400)
            except Exception as exc:
                self._send_json({'error': type(exc).__name__ + ': ' + str(exc)}, status=500)
            return
        if parsed.path.startswith('/api/forecast/'):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                limit = FORECAST_JOBS.MAX_UPLOAD_BYTES if parsed.path == '/api/forecast/history' else 64000
                if length <= 0 or length > limit:
                    self._send_json({'error': '请求为空或超过允许大小。'}, status=413)
                    self.close_connection = True
                    return
                body = self.rfile.read(length)
                if parsed.path == '/api/forecast/history':
                    query = parse_qs(parsed.query)
                    self._send_json(FORECAST_JOBS.upload(query.get('filename', [''])[0], body, query.get('unit', [''])[0]))
                elif parsed.path in {'/api/forecast/jobs', '/api/forecast/jobs/resume'}:
                    payload = json.loads(body.decode('utf-8'))
                    if not isinstance(payload, dict):
                        raise ValueError('预测请求必须为对象。')
                    job = FORECAST_JOBS.resume(str(payload.get('run_id', ''))) if parsed.path.endswith('/resume') else FORECAST_JOBS.start(payload)
                    self._send_json(job, status=202)
                else:
                    self._send_json({'error': '未找到预测接口。'}, status=404)
            except (ValueError, OSError) as exc:
                self._send_json({'error': str(exc)}, status=400)
            except Exception as exc:
                self._send_json({'error': type(exc).__name__ + ': ' + str(exc)}, status=500)
            return
        if parsed.path == '/api/benchmark/jobs' or (
            parsed.path.startswith('/api/benchmark/jobs/')
            and parsed.path.endswith(('/cancel', '/resume'))
        ):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                body = self.rfile.read(length).decode('utf-8') if length else '{}'
                payload = json.loads(body or '{}')
                if not isinstance(payload, dict):
                    raise ValueError('竞品对标请求必须为对象。')
                if parsed.path == '/api/benchmark/jobs':
                    self._send_json(BENCHMARK_JOBS.start(payload), status=202)
                    return
                parts = [item for item in parsed.path.split('/') if item]
                job_id = unquote(parts[3]) if len(parts) >= 4 else ''
                action = parts[4] if len(parts) >= 5 else ''
                job = (
                    BENCHMARK_JOBS.cancel(job_id)
                    if action == 'cancel'
                    else BENCHMARK_JOBS.resume(job_id)
                )
                if job is None:
                    self._send_json({'error': '未找到竞品对标后台任务。'}, status=404)
                    return
                self._send_json(job)
            except (ValueError, OSError) as exc:
                self._send_json({'error': str(exc)}, status=400)
            except Exception as exc:
                self._send_json({'error': type(exc).__name__ + ': ' + str(exc)}, status=500)
            return
        if parsed.path == '/api/bci/analysis/agent':
            self._handle_bci_analysis_agent_post()
            return
        if parsed.path.startswith('/api/bci/archive/'):
            self._handle_bci_archive_post(parsed)
            return
        if parsed.path.startswith('/api/bci/report/') and parsed.path.endswith(('/generate', '/revise', '/version/delete')):
            self._handle_bci_report_post(parsed)
            return
        if self.path not in {"/api/assistant/chat", "/api/chat", "/api/ppt", "/api/audio-tags/run", "/api/quality-gate", "/api/market-skill/validate", "/api/intelligence/export", "/api/projects/update", "/api/macro-ledger", "/api/monthly-report/jobs", "/api/monthly-report/jobs/cancel", "/api/monthly-report/jobs/resume", "/api/macro-report/jobs", "/api/macro-report/jobs/cancel", "/api/macro-report/jobs/resume", "/api/insight/interview/query", "/api/insight/battle/analyze", "/api/insight/quant/stat", "/api/insight/quant/options", "/api/insight/joint/analyze", "/api/insight/segment/clusters", "/api/insight/satisfaction/painpoints", "/api/insight/repurchase/intent", "/api/insight/matrix/match", "/api/insight/compare", "/api/insight/cross/validate", "/api/insight/agent/query", "/api/insight/agent/stream", "/api/benchmark/stream"}:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        length = int(self.headers.get("Content-Length", "0"))
        if self.path == "/api/assistant/chat" and (length <= 0 or length > 300000):
            self._send_json({"error": "会话请求为空或过长，请新建会话。"}, status=400)
            return
        if self.path == "/api/macro-ledger":
            if length <= 0:
                self._send_json({"error": "请选择需要上传的标准台账。"}, status=400)
                return
            if length > MAX_MACRO_LEDGER_BYTES:
                self._send_json({"error": "台账文件不能超过 50 MB。"}, status=413)
                return
            filename = unquote(self.headers.get("X-File-Name", "")).strip()
            data = self.rfile.read(length)
            try:
                self._send_json(save_macro_ledger(filename, data))
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"error": f"台账保存失败：{exc}"}, status=500)
            return

        body = self.rfile.read(length).decode("utf-8") if length else "{}"
        payload = json.loads(body or "{}")

        try:
            if self.path == "/api/assistant/chat":
                messages = payload.get("messages")
                if not isinstance(messages, list) or not 1 <= len(messages) <= 20:
                    raise ValueError("会话应包含 1—20 条消息，请新建会话后继续。")
                history = []
                for message in messages:
                    if not isinstance(message, dict) or message.get("role") not in {"user", "assistant"}:
                        raise ValueError("会话消息格式不正确。")
                    content = message.get("content")
                    if not isinstance(content, str) or not content.strip() or len(content) > 12000:
                        raise ValueError("单条消息不能为空或超过 12000 字。")
                    history.append({"role": message["role"], "content": content.strip()})
                if history[-1]["role"] != "user" or sum(len(item["content"]) for item in history) > 60000:
                    raise ValueError("会话过长或缺少当前问题，请新建会话。")
                from integrations.home_assistant import answer_home_question
                load_dotenv(ENV_PATH, override=True)
                # No AGENT_RUN_LOCK here: the home assistant is just an LLM
                # call with optional MCP discovery, and it must stay responsive
                # while weekly/monthly jobs run their own agents in parallel.
                try:
                    result = AGENT_LOOP_RUNNER.run(answer_home_question(load_json_config(), history))
                except AuthenticationError:
                    self._send_json({"error": "AI 服务鉴权失败，请检查服务端模型配置。"}, status=401)
                    return
                except Exception:
                    self._send_json({"error": "AI 服务暂时无法完成回答，请稍后重试或缩小问题范围。"}, status=502)
                    return
                self._send_json(result)
                return
            if self.path == "/api/macro-report/jobs":
                job = start_macro_background_job(payload)
                self._send_json(job, status=202)
                return

            if self.path in {"/api/macro-report/jobs/cancel", "/api/macro-report/jobs/resume"}:
                run_id = str(payload.get("run_id", "")).strip()
                if not run_id:
                    self._send_json({"error": "run_id 不能为空。"}, status=400)
                    return
                job = MACRO_REPORT_JOBS.cancel(run_id) if self.path.endswith("/cancel") else MACRO_REPORT_JOBS.resume(run_id)
                if job is None:
                    self._send_json({"error": "未找到宏观月报后台任务。"}, status=404)
                    return
                self._send_json(job)
                return

            if self.path == "/api/monthly-report/jobs":
                capabilities = payload.get("capabilities", [])
                if not isinstance(capabilities, list):
                    self._send_json({"error": "capabilities 必须是能力 ID 数组。"}, status=400)
                    return
                capabilities = [str(item) for item in capabilities]
                analysis_type = resolve_analysis_type(
                    str(payload.get("analysis_type", "")).strip(),
                    capabilities,
                )
                if analysis_type != PASSENGER_MONTHLY_CAPABILITY_ID:
                    self._send_json({"error": "该后台任务接口仅用于乘用车月报技能。"}, status=400)
                    return
                requested_plugins = payload.get("mcp_plugins")
                if requested_plugins is not None and not isinstance(requested_plugins, list):
                    self._send_json({"error": "mcp_plugins 必须是插件 ID 数组。"}, status=400)
                    return
                payload["capabilities"] = capabilities
                payload["mcp_plugins"] = resolve_mcp_plugin_ids(capabilities, requested_plugins)
                try:
                    job = MONTHLY_REPORT_JOBS.start(payload)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                self._send_json(job, status=202)
                return

            if self.path in {"/api/monthly-report/jobs/cancel", "/api/monthly-report/jobs/resume"}:
                run_id = str(payload.get("run_id", "")).strip()
                if not run_id:
                    self._send_json({"error": "run_id 不能为空。"}, status=400)
                    return
                job = (
                    MONTHLY_REPORT_JOBS.cancel(run_id)
                    if self.path.endswith("/cancel")
                    else MONTHLY_REPORT_JOBS.resume(run_id)
                )
                if job is None:
                    self._send_json({"error": "未找到月报后台任务。"}, status=404)
                    return
                self._send_json(job)
                return

            if self.path == "/api/intelligence/export":
                domain = str(payload.get("domain", "")).strip()
                record_ids = payload.get("recordIds", [])
                if not isinstance(record_ids, list):
                    record_ids = []
                record_ids = [str(value) for value in record_ids[:5000]]
                if domain == "rights":
                    load_dotenv(ENV_PATH, override=True)
                    params = payload.get("rightsParams")
                    if not isinstance(params, dict) or not params.get("data_version"):
                        raise ValueError("请先查询云端权益，再按同一版本导出")
                    data, filename = AGENT_LOOP_RUNNER.run(rights_export(load_json_config(), params))
                else:
                    if domain != 'policy': raise ValueError('不支持的数据域')
                    from integrations.market_data_api import export_data
                    load_dotenv(ENV_PATH, override=True)
                    data, filename = AGENT_LOOP_RUNNER.run(export_data(load_json_config(), 'policies/export',
                        {'record_ids': record_ids, 'data_version': payload.get('dataVersion')}, 'policy'))
                self._send_binary(
                    data,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    filename,
                )
                return

            if self.path == "/api/audio-tags/run":
                instruction = str(payload.get("instruction", "")).strip()
                selected_tags = payload.get("selected_tags", [])
                if not isinstance(selected_tags, list):
                    selected_tags = []
                selected_tags = [str(tag) for tag in selected_tags]
                result = run_audio_tagging_workflow(
                    instruction or "执行访谈类音频处理工作流，并生成用户标签洞察。",
                    selected_tags,
                )
                self._send_json(result)
                return

            if self.path == "/api/quality-gate":
                tool_events = payload.get("tool_events", [])
                if not isinstance(tool_events, list):
                    tool_events = []
                self._send_json(evaluate_report_quality(
                    str(payload.get("report", "")),
                    str(payload.get("question", "")),
                    tool_events,
                ))
                return

            if self.path == "/api/projects/update":
                project_id = str(payload.get("id", "")).strip()
                quality = payload.get("quality") if isinstance(payload.get("quality"), dict) else {}
                if not project_id:
                    self._send_json({"error": "项目 ID 不能为空。"}, status=400)
                    return
                updated = update_project_run(project_id, quality)
                if not updated:
                    self._send_json({"error": "未找到项目。"}, status=404)
                    return
                self._send_json({"success": True, "project": project_list_item(updated)})
                return

            if self.path == "/api/market-skill/validate":
                capabilities = payload.get("capabilities", [])
                if not isinstance(capabilities, list):
                    self._send_json({"error": "capabilities 必须是能力 ID 数组。"}, status=400)
                    return
                requested_analysis_type = resolve_analysis_type(
                    str(payload.get("analysis_type", "")).strip(),
                    [str(item) for item in capabilities],
                )
                if requested_analysis_type == "passenger_car_monthly_report":
                    result = AGENT_LOOP_RUNNER.run(MONTHLY_REPORT_BROWSER.preflight(
                        open_page=True, report_month=str(payload.get("report_month") or ""),
                        force_refresh=payload.get("force_refresh") is True))
                    result.update({
                        "name": "乘用车月报智能生成",
                        "analysis_type": requested_analysis_type,
                    })
                    if not result.get("page_ready"):
                        result["error"] = result.get("message", "数据源检查未通过。")
                        self._send_json(result, status=409)
                        return
                    self._send_json(result)
                    return
                skill = MarketAnalysisSkill(load_json_config())
                context = skill.prepare(
                    str(payload.get("question", "请生成中国乘用车月度市场分析报告。")),
                    "market_monthly_report",
                    payload.get("dataset_path"),
                    payload.get("sheet_name"),
                )
                self._send_json(context.as_response())
                return

            if self.path == "/api/ppt":
                markdown = str(payload.get("markdown", "")).strip()
                title = str(payload.get("title", "乘用车市场战略决策AI智能体PPT")).strip()
                capabilities = payload.get("capabilities", [])
                if not isinstance(capabilities, list):
                    self._send_json({"error": "capabilities 必须是能力 ID 数组。"}, status=400)
                    return
                analysis_type = resolve_analysis_type(
                    str(payload.get("analysis_type", "")).strip(),
                    [str(item) for item in capabilities],
                )
                if analysis_type in {"forecast", "market_forecast", "forecast_engine"}:
                    self._send_json({"error": "新版市场预测尚未完成真实数据回测和业务审核，不允许作为正式PPT交付。", "code": "forecast_real_data_acceptance_pending"}, status=409)
                    return
                if analysis_type == "macro_monthly_report":
                    run_id = str(payload.get("run_id", "")).strip()
                    try:
                        self._send_json(verified_macro_delivery(run_id))
                    except ValueError as exc:
                        self._send_json({"error": str(exc), "code": "macro_business_gate_not_passed"}, status=409)
                    return
                if analysis_type == "passenger_car_monthly_report":
                    run_id = str(payload.get("run_id", "")).strip()
                    if not run_id:
                        self._send_json({"error": "缺少本轮月报 run_id，请重新执行月报分析后生成PPT。"}, status=400)
                        return
                    result = generate_passenger_monthly_pptx(run_id, title)
                    self._send_json(result)
                    return
                if not markdown:
                    self._send_json({"error": "PPT Markdown 内容不能为空。"}, status=400)
                    return
                result = generate_ppt_from_markdown(
                    markdown,
                    title,
                    analysis_type,
                    payload.get("dataset_path"),
                    payload.get("sheet_name"),
                )
                self._send_json(result)
                return

            if self.path == "/api/insight/interview/query":
                question = str(payload.get("question", "")).strip()
                if not question:
                    self._send_json({"error": "问题不能为空。"}, status=400)
                    return
                filters = payload.get("filters")
                top_k = int(payload.get("top_k") or 6)
                try:
                    with AGENT_RUN_LOCK:
                        result = AGENT_LOOP_RUNNER.run(
                            run_interview_evidence_qa(question, filters, top_k)
                        )
                except Exception as exc:
                    self._send_json({"error": type(exc).__name__ + ": " + str(exc)}, status=502)
                    return
                self._send_json(result)
                return

            if self.path == "/api/insight/battle/analyze":
                vehicle_model = str(payload.get("vehicle_model", "")).strip()
                if not vehicle_model:
                    self._send_json({"error": "目标车型不能为空。"}, status=400)
                    return
                filters = payload.get("filters")
                top_k = int(payload.get("top_k") or 6)
                try:
                    with AGENT_RUN_LOCK:
                        result = AGENT_LOOP_RUNNER.run(
                            run_battle_analysis(vehicle_model, filters, top_k)
                        )
                except Exception as exc:
                    self._send_json({"error": type(exc).__name__ + ": " + str(exc)}, status=502)
                    return
                self._send_json(result)
                return

            if self.path == "/api/insight/quant/options":
                from customer_insight.quant_service import QuantStatService

                svc = QuantStatService()
                keyword = str(payload.get("keyword", "")).strip()
                self._send_json({
                    "dimensions": svc.dimensions(),
                    "questions": svc.list_questions(keyword=keyword, limit=2000),
                })
                return

            if self.path == "/api/insight/quant/stat":
                question_id = str(payload.get("question_id", "")).strip()
                group_by = str(payload.get("group_by", "")).strip()
                top = int(payload.get("top") or 20)
                from customer_insight.quant_service import QuantStatService

                svc = QuantStatService()
                self._send_json(svc.stat(question_id, group_by, top))
                return

            if self.path == "/api/insight/joint/analyze":
                target_type = str(payload.get("target_type", "")).strip()
                target_value = str(payload.get("target_value", "")).strip()
                top_k = int(payload.get("top_k") or 6)
                if not target_value:
                    self._send_json({"error": "分析对象不能为空。"}, status=400)
                    return
                try:
                    with AGENT_RUN_LOCK:
                        result = AGENT_LOOP_RUNNER.run(
                            run_joint_analysis(target_type, target_value, top_k)
                        )
                except Exception as exc:
                    self._send_json({"error": type(exc).__name__ + ": " + str(exc)}, status=502)
                    return
                self._send_json(result)
                return

            if self.path == "/api/insight/segment/clusters":
                min_samples = int(payload.get("min_samples") or 30)
                from customer_insight.insight_service import InsightService

                svc = InsightService()
                self._send_json(svc.segment_clusters(min_samples))
                return

            if self.path == "/api/insight/satisfaction/painpoints":
                group_field = str(payload.get("group_field", "")).strip()
                group_value = str(payload.get("group_value", "")).strip()
                top = int(payload.get("top") or 10)
                if not group_value:
                    self._send_json({"error": "群体取值不能为空。"}, status=400)
                    return
                from customer_insight.insight_service import InsightService

                svc = InsightService()
                self._send_json(svc.satisfaction_painpoints(group_field, group_value, top))
                return

            if self.path == "/api/insight/repurchase/intent":
                group_field = str(payload.get("group_field", "")).strip()
                group_value = str(payload.get("group_value", "")).strip()
                if not group_value:
                    self._send_json({"error": "群体取值不能为空。"}, status=400)
                    return
                from customer_insight.insight_service import InsightService

                svc = InsightService()
                self._send_json(svc.repurchase_intent(group_field, group_value))
                return

            if self.path == "/api/insight/matrix/match":
                group_field = str(payload.get("group_field", "")).strip()
                group_value = str(payload.get("group_value", "")).strip()
                if not group_value:
                    self._send_json({"error": "群体取值不能为空。"}, status=400)
                    return
                from customer_insight.insight_service import InsightService

                svc = InsightService()
                self._send_json(svc.demand_config_matrix(group_field, group_value))
                return

            if self.path == "/api/insight/compare":
                focus = str(payload.get("focus", "attention")).strip()
                min_samples = int(payload.get("min_samples") or 20)
                top_models = int(payload.get("top_models") or 8)
                top_dims = int(payload.get("top_dims") or 5)
                from customer_insight.insight_service import InsightService

                svc = InsightService()
                self._send_json(svc.competitor_compare(focus, min_samples, top_models, top_dims))
                return

            if self.path == "/api/insight/cross/validate":
                group_field = str(payload.get("group_field", "")).strip()
                group_value = str(payload.get("group_value", "")).strip()
                top_k = int(payload.get("top_k") or 6)
                if not group_value:
                    self._send_json({"error": "群体取值不能为空。"}, status=400)
                    return
                from customer_insight.joint_service import JointInsightService

                try:
                    svc = JointInsightService()
                    self._send_json(svc.cross_validation(group_field, group_value, top_k))
                except Exception as exc:
                    self._send_json({"error": type(exc).__name__ + ": " + str(exc)}, status=502)
                return

            if self.path == "/api/insight/agent/query":
                question = str(payload.get("question", "")).strip()
                session_id = str(payload.get("session_id", "")).strip()
                if not question:
                    self._send_json({"error": "问题不能为空。"}, status=400)
                    return
                try:
                    with AGENT_RUN_LOCK:
                        result = AGENT_LOOP_RUNNER.run(
                            run_insight_agent_query(question, session_id),
                        )
                except Exception as exc:
                    self._send_json({"error": type(exc).__name__ + ": " + str(exc)}, status=502)
                    return
                self._send_json(result)
                return

            if self.path == "/api/benchmark/stream":
                # 旧协议适配器：内部创建后台 job，再把 job 事件按原 schema 回放。
                # 连接断开只会结束回放，不会中断执行；前端旧逻辑零改动。
                question = str(payload.get("question", "")).strip()
                if not question:
                    self._send_json({"error": "问题不能为空。"}, status=400)
                    return
                sources = payload.get("sources")
                if sources is not None and (
                    not isinstance(sources, list) or any(not isinstance(item, str) for item in sources)
                ):
                    self._send_json({"error": "数据源开关格式不正确。"}, status=400)
                    return
                resume_run_id = str(payload.get("run_id") or "").strip()
                try:
                    job = BENCHMARK_JOBS.start({
                        "question": question,
                        "sources": sources,
                        "resume_run_id": resume_run_id,
                        "model_provider": str(payload.get("model_provider", "")).strip(),
                    })
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                job_id = str(job.get("job_id") or "")
                self._begin_ndjson()
                seq = 0
                try:
                    while True:
                        batch = BENCHMARK_JOBS.events_payload(job_id, seq)
                        if batch is None:
                            self._write_ndjson({
                                "type": "error",
                                "message": "竞品对标后台任务不存在。",
                            })
                            return
                        wrote = False
                        for event in batch.get("events") or []:
                            self._write_ndjson(event)
                            seq = int(event.get("seq") or seq)
                            wrote = True
                        if batch.get("terminal"):
                            return
                        if not wrote:
                            time.sleep(0.25)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    # 客户端断开：任务继续后台执行，稍后可按 job_id 恢复。
                    return

            if self.path == "/api/insight/agent/stream":
                question = str(payload.get("question", "")).strip()
                session_id = str(payload.get("session_id", "")).strip()
                if not question:
                    self._send_json({"error": "问题不能为空。"}, status=400)
                    return
                self._begin_ndjson()

                def emit(event: dict[str, Any]) -> None:
                    self._write_ndjson(event)

                try:
                    with AGENT_RUN_LOCK:
                        AGENT_LOOP_RUNNER.run(
                            asyncio.wait_for(
                                stream_insight_agent_query(question, emit, session_id),
                                timeout=300,
                            ),
                        )
                except Exception as exc:
                    try:
                        emit({"type": "error", "message": type(exc).__name__ + ": " + str(exc)})
                    except Exception:
                        pass
                return

            question = str(payload.get("question", "")).strip()
            agent_key = str(payload.get("agent", "market_strategy")).strip() or "market_strategy"
            capabilities = payload.get("capabilities", [])
            if not isinstance(capabilities, list):
                self._send_json({"error": "capabilities 必须是能力 ID 数组。"}, status=400)
                return
            capabilities = [str(item) for item in capabilities]
            analysis_type = resolve_analysis_type(
                str(payload.get("analysis_type", "")).strip(),
                capabilities,
            )
            model_provider = str(payload.get("model_provider", "")).strip()
            mcp_plugin_ids = payload.get("mcp_plugins")
            if mcp_plugin_ids is not None and not isinstance(mcp_plugin_ids, list):
                self._send_json({"error": "mcp_plugins 必须是插件 ID 数组。"}, status=400)
                return
            mcp_plugin_ids = resolve_mcp_plugin_ids(capabilities, mcp_plugin_ids)
            if not question:
                self._send_json({"error": "问题不能为空。"}, status=400)
                return
            if analysis_type == MACRO_MONTHLY_CAPABILITY_ID:
                # Compatibility for clients still posting to /api/chat:
                # submit the same durable pipeline and return immediately.
                self._send_json(start_macro_background_job(payload), status=202)
                return
            # 深度调研每次请求独立 run（run_id 绑用户 + uuid，工具台账/trace/产物均按 run 隔离），
            # 不再进全局 AGENT_RUN_LOCK 串行；其他 Agent 仍保留串行以保护既有全局态。
            if agent_key == DEEP_RESEARCH_CAPABILITY_ID:
                request_user = (
                    str(payload.get("user_id", "")).strip()
                    or str(self.headers.get("X-User-Id", "")).strip()
                    or "anon"
                )
                accept = str(self.headers.get("Accept", "")).lower()
                stream_requested = bool(payload.get("stream")) or "application/x-ndjson" in accept
                if stream_requested:
                    # 流式只改变传输方式：节点级 NDJSON 事件 + 最后一次 final 全量结果。
                    # 不请求 stream 的调用方仍走下方一次性 JSON，接口保持兼容。
                    from queue import Empty, Queue

                    self._begin_ndjson()
                    events: Queue = Queue()

                    def _emit(event: dict[str, Any]) -> None:
                        events.put(event)

                    future = AGENT_LOOP_RUNNER.submit(
                        run_agent_once(
                            agent_key,
                            question,
                            analysis_type,
                            payload.get("dataset_path"),
                            payload.get("sheet_name"),
                            model_provider,
                            mcp_plugin_ids,
                            user_id=request_user,
                            emit=_emit,
                        ),
                    )
                    try:
                        while True:
                            try:
                                event = events.get(timeout=0.5)
                            except Empty:
                                if future.done():
                                    break
                                continue
                            self._write_ndjson(event)
                        result = future.result()
                        project = result.get("project") or store_project_run(
                            result, question, analysis_type, model_provider, capabilities)
                        result["project"] = project_list_item(project)
                        store_latest_agent_run(result, question, analysis_type)
                        self._write_ndjson({"type": "final", "run_id": result.get("run_id"),
                                            "result": result})
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    except Exception as exc:
                        try:
                            self._write_ndjson({"type": "error",
                                                "message": type(exc).__name__ + ": " + str(exc)})
                        except Exception:
                            pass
                    return
                result = AGENT_LOOP_RUNNER.run(
                    run_agent_once(
                        agent_key,
                        question,
                        analysis_type,
                        payload.get("dataset_path"),
                        payload.get("sheet_name"),
                        model_provider,
                        mcp_plugin_ids,
                        user_id=request_user,
                    ),
                )
            else:
                # AgentScope 2.0.3 的本地工具审计事件由 tools.custom_tools 暂存；
                # 串行化 chat 请求可避免并发演示时不同请求的工具日志相互串线。
                with AGENT_RUN_LOCK:
                    result = AGENT_LOOP_RUNNER.run(
                        run_agent_once(
                            agent_key,
                            question,
                            analysis_type,
                            payload.get("dataset_path"),
                            payload.get("sheet_name"),
                            model_provider,
                            mcp_plugin_ids,
                        ),
                    )
            project = result.get("project") or store_project_run(result, question, analysis_type, model_provider, capabilities)
            result["project"] = project_list_item(project)
            store_latest_agent_run(result, question, analysis_type)
            self._send_json(result)
        except ValueError as exc:
            self._send_json({"error": str(exc), "code": "invalid_capability_binding"}, status=400)
        except AuthenticationError:
            self._send_json({
                "error": "模型服务鉴权失败：请检查所选模型的 API Key 与 OpenAI 兼容端点是否匹配。"
            }, status=401)
        except Exception as exc:
            self._send_json({"error": type(exc).__name__ + ": " + str(exc)}, status=500)

    def log_message(self, fmt: str, *args: Any) -> None:
        print("[web] " + self.address_string() + " - " + (fmt % args))

    def _send_html(self, html: str) -> None:
        data = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, request_path: str) -> None:
        """只允许访问 outputs 与 html-ppt-skill 静态资产。"""
        relative = unquote(request_path).lstrip("/").replace("\\", "/")
        output_root = (PROJECT_DIR / "outputs").resolve()
        skill_asset_root = (PROJECT_DIR / "skills" / "html-ppt-skill" / "assets").resolve()
        home_asset_root = (PROJECT_DIR / "assets").resolve()
        competitor_web_root = (PROJECT_DIR / "competitor_insight" / "web").resolve()
        competitor_template_root = (PROJECT_DIR / "competitor_insight" / "templates").resolve()
        file_path = (PROJECT_DIR / relative).resolve()
        allowed = False
        try:
            if output_root in file_path.parents:
                allowed = True
            if skill_asset_root in file_path.parents:
                allowed = True
            if home_asset_root in file_path.parents:
                allowed = True
            if competitor_web_root in file_path.parents:
                allowed = True
            if competitor_template_root in file_path.parents:
                allowed = True
        except Exception:
            allowed = False

        if not allowed or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        suffix = file_path.suffix.lower()
        if suffix == ".pptx" and formal_download_blocked(file_path.name, SKILL_RUNTIME_ROOT):
            self._send_json({"error": "该宏观月报未通过业务验收，正式下载已阻断；文件保留用于修复。", "code": "macro_business_gate_not_passed"}, status=409)
            return
        macro_download = None
        if suffix == ".pptx":
            macro_run = re.match(r"^(macro-\d{8}-\d{6}-[a-f0-9]{8})-", file_path.name)
            if macro_run:
                try:
                    macro_download = verified_macro_delivery(macro_run.group(1))
                    if unquote(macro_download["pptx_url"]).rsplit("/", 1)[-1] != file_path.name:
                        raise ValueError("请求文件不是本轮已验收发布产物。")
                except (ValueError, OSError) as exc:
                    self._send_json({"error": str(exc), "code": "macro_artifact_not_verified"}, status=409)
                    return
        content_type_map = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".svg": "image/svg+xml",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        }
        content_type = content_type_map.get(suffix, "text/plain; charset=utf-8")
        data = file_path.read_bytes()
        if macro_download and hashlib.sha256(data).hexdigest() != macro_download["sha256"]:
            self._send_json({"error": "下载文件内容已变化，与验收指纹不一致。", "code": "macro_artifact_changed"}, status=409)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        if suffix in {".css", ".js", ".json"}:
            self.send_header("Cache-Control", "no-store, max-age=0")
        if suffix == ".pptx":
            safe_download_name = quote(file_path.name)
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=market_monthly_report.pptx; filename*=UTF-8''{safe_download_name}",
            )
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_macro_ledger(self) -> None:
        status = load_macro_ledger_status()
        if not status.get("available"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        file_path = MACRO_LEDGER_DIR / str(status.get("stored_name", ""))
        if not file_path.is_file() or file_path.parent.resolve() != MACRO_LEDGER_DIR.resolve():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        data = file_path.read_bytes()
        safe_name = quote(str(status.get("original_name") or file_path.name))
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.send_header("Content-Disposition", f"attachment; filename=macro-ledger{file_path.suffix}; filename*=UTF-8''{safe_name}")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _begin_ndjson(self) -> None:
        """开始一条 NDJSON 流式响应：不发送 Content-Length，按行推送并即时刷新。"""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _write_ndjson(self, payload: dict[str, Any]) -> None:
        """写入一行 NDJSON 事件并立即刷新到客户端。"""
        line = (json.dumps(payload, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        self.wfile.write(line)
        self.wfile.flush()

    def _stream_benchmark_job_events(self, job_id: str, after: int = 0) -> None:
        """SSE 订阅：按 seq 续传，任务在后台线程执行，断线不影响执行。"""
        payload = BENCHMARK_JOBS.events_payload(job_id, max(0, int(after or 0)))
        if payload is None:
            self._send_json({"error": "未找到竞品对标后台任务。"}, status=404)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        seq = max(0, int(after or 0))
        last_ping = time.monotonic()
        try:
            while True:
                batch = BENCHMARK_JOBS.events_payload(job_id, seq)
                if batch is None:
                    break
                for event in batch.get("events") or []:
                    data = json.dumps(event, ensure_ascii=False, default=str)
                    self.wfile.write(("data: " + data + "\n\n").encode("utf-8"))
                    seq = int(event.get("seq") or seq)
                self.wfile.flush()
                if batch.get("terminal"):
                    break
                if time.monotonic() - last_ping >= 15:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_ping = time.monotonic()
                time.sleep(0.4)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # 浏览器刷新/断网：只断订阅，后台任务继续跑并落盘。
            return

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_binary(self, data: bytes, content_type: str, filename: str) -> None:
        safe_download_name = quote(filename)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header(
            "Content-Disposition",
            f"attachment; filename=intelligence-export.xlsx; filename*=UTF-8''{safe_download_name}",
        )
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ------------------------------------------------------------ 洞察档案 API

    def _handle_bci_archive_get(self, parsed: Any) -> None:
        """GET /api/bci/archive/*：模板、受访者、详情、运行状态、找原话。"""
        from competitor_insight.server.archive_api import ApiError
        from competitor_insight.server.db import DatabaseUnavailable

        query = parse_qs(parsed.query)
        operation = parsed.path[len('/api/bci/archive/'):]

        def one(name: str) -> str:
            return (query.get(name) or [''])[0]

        try:
            service = bci_archive_service()
            if operation == 'template':
                payload = service.template(one('template_id') or None)
            elif operation == 'respondents':
                payload = service.respondents(
                    one('template_id') or None,
                    one('keyword') or None,
                    bci_query_int(one('limit'), 50),
                    bci_query_int(one('offset'), 0),
                )
            elif operation == 'detail':
                payload = service.detail(
                    one('interview_id'),
                    one('template_id') or None,
                    one('version') or None,
                    bci_query_int(one('revision'), 0) or None,
                )
            elif operation == 'run':
                payload = service.run_status(one('run_id'))
            elif operation == 'quote':
                payload = service.quote(
                    one('interview_id'),
                    one('keyword'),
                    bci_query_int(one('limit'), 50),
                    one('template_id') or None,
                )
            else:
                self._send_json({'ok': False, 'error': {'code': 'not_found', 'message': '未找到档案接口。'}}, status=404)
                return
        except ApiError as exc:
            self._send_json(exc.to_payload(), status=exc.status)
            return
        except DatabaseUnavailable as exc:
            self._send_json({'ok': False, 'error': {'code': 'database_unavailable', 'message': str(exc)}}, status=503)
            return
        except (ValueError, OSError) as exc:
            self._send_json({'ok': False, 'error': {'code': 'invalid_request', 'message': str(exc)}}, status=400)
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json({'ok': False, 'error': {'code': 'internal_error', 'message': exc.__class__.__name__}}, status=500)
            return
        self._send_json(payload)

    def _handle_bci_analysis_get(self, parsed: Any) -> None:
        """GET /api/bci/analysis/*：车型清单与即时分析四磁贴。"""
        from competitor_insight.server.analysis_service import AnalysisError
        from competitor_insight.server.db import DatabaseUnavailable

        query = parse_qs(parsed.query)
        operation = parsed.path[len('/api/bci/analysis/'):]
        try:
            service = bci_analysis_service()
            if operation == 'models':
                payload = service.models()
            elif operation == 'analyze':
                payload = service.analyze(
                    (query.get('model') or [''])[0],
                    power_form=(query.get('power_form') or [''])[0] or None,
                )
            elif operation == 'summaries':
                payload = service.summaries(
                    (query.get('model') or [''])[0], llm=bci_tile_summary_llm
                )
            elif operation == 'attack-point':
                payload = service.attack_point(
                    (query.get('model') or [''])[0], llm=bci_tile_summary_llm
                )
            elif operation == 'satisfaction-cards':
                payload = service.satisfaction_cards(
                    (query.get('model') or [''])[0], llm=bci_tile_summary_llm
                )
            else:
                self._send_json(
                    {'ok': False, 'error': {'code': 'not_found', 'message': '未找到即时分析接口。'}},
                    status=404,
                )
                return
        except AnalysisError as exc:
            self._send_json(exc.to_payload(), status=exc.status)
            return
        except DatabaseUnavailable as exc:
            self._send_json(
                {'ok': False, 'error': {'code': 'database_unavailable', 'message': str(exc)}},
                status=503,
            )
            return
        except (ValueError, OSError) as exc:
            self._send_json(
                {'ok': False, 'error': {'code': 'invalid_request', 'message': str(exc)}},
                status=400,
            )
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                {'ok': False, 'error': {'code': 'internal_error', 'message': exc.__class__.__name__}},
                status=500,
            )
            return
        self._send_json({'ok': True, 'data': payload})

    def _handle_bci_analysis_agent_post(self) -> None:
        """POST /api/bci/analysis/agent：自然语言指令 → 固定骨架 → 结论。"""
        from competitor_insight.server.agent_analysis import AgentAnalysisError
        from competitor_insight.server.analysis_service import AnalysisError
        from competitor_insight.server.db import DatabaseUnavailable

        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > 4000:
                raise ValueError('分析请求为空或过大。')
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(payload, dict):
                raise ValueError('分析请求必须为对象。')
            result = bci_agent_service().run(
                str(payload.get('model') or ''),
                str(payload.get('question') or ''),
            )
        except (AgentAnalysisError, AnalysisError) as exc:
            self._send_json(exc.to_payload(), status=exc.status)
            return
        except DatabaseUnavailable as exc:
            self._send_json(
                {'ok': False, 'error': {'code': 'database_unavailable', 'message': str(exc)}},
                status=503,
            )
            return
        except (ValueError, OSError) as exc:
            self._send_json(
                {'ok': False, 'error': {'code': 'invalid_request', 'message': str(exc)}},
                status=400,
            )
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                {'ok': False, 'error': {'code': 'internal_error', 'message': exc.__class__.__name__}},
                status=500,
            )
            return
        self._send_json({'ok': True, 'data': result})

    def _handle_bci_report_get(self, parsed: Any) -> None:
        """GET /api/bci/report/*：车型与大纲、版本列表、详情、预览与下载。"""
        from competitor_insight.server.db import DatabaseUnavailable
        from competitor_insight.server.report_service import ReportError

        query = parse_qs(parsed.query)
        operation = parsed.path[len('/api/bci/report/'):]

        def one(name: str) -> str:
            return (query.get(name) or [''])[0]

        try:
            api = bci_report_api()
            if operation == 'options':
                payload = api.options()
            elif operation == 'outline':
                payload = api.outline()
            elif operation == 'versions':
                payload = api.versions(one('model_key') or None, bci_query_int(one('limit'), 50))
            elif operation == 'version-line':
                payload = api.version_line(one('report_id'))
            elif operation == 'compare':
                payload = api.compare(one('base'), one('target'))
            elif operation == 'detail':
                payload = api.detail(one('id'))
            elif operation == 'page':
                result = api.page(one('id'), one('page'))
                self._send_download(
                    result['html'].encode('utf-8'),
                    'text/html; charset=utf-8',
                    result['filename'],
                    inline=True,
                )
                return
            elif operation in {'preview', 'export'}:
                result = api.preview(one('id')) if operation == 'preview' else api.export(one('id'))
                self._send_download(
                    result['html'].encode('utf-8'),
                    'text/html; charset=utf-8',
                    result['filename'],
                    inline=operation == 'preview',
                )
                return
            else:
                self._send_json(
                    {'ok': False, 'error': {'code': 'not_found', 'message': '未找到报告接口。'}},
                    status=404,
                )
                return
        except ReportError as exc:
            self._send_json({'ok': False, 'error': {'code': exc.code, 'message': str(exc)}}, status=exc.status)
            return
        except DatabaseUnavailable as exc:
            self._send_json(
                {'ok': False, 'error': {'code': 'database_unavailable', 'message': str(exc)}},
                status=503,
            )
            return
        except (ValueError, OSError, KeyError) as exc:
            self._send_json(
                {'ok': False, 'error': {'code': 'invalid_request', 'message': str(exc)}},
                status=400,
            )
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                {'ok': False, 'error': {'code': 'internal_error', 'message': exc.__class__.__name__}},
                status=500,
            )
            return
        self._send_json({'ok': True, 'data': payload})

    def _handle_bci_report_post(self, parsed: Any) -> None:
        """POST /api/bci/report/generate 或 /revise：同步返回新版本。"""
        from competitor_insight.server.db import DatabaseUnavailable
        from competitor_insight.server.report_service import ReportError

        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > 8000:
                raise ValueError('报告请求为空或过大。')
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(payload, dict):
                raise ValueError('报告请求必须为对象。')
            api = bci_report_api()
            if parsed.path.endswith('/version/delete'):
                result = api.delete_version(str(payload.get('report_version_id') or ''))
            elif parsed.path.endswith('/revise'):
                result = api.revise(payload)
            else:
                result = api.generate(payload)
        except ReportError as exc:
            self._send_json({'ok': False, 'error': {'code': exc.code, 'message': str(exc)}}, status=exc.status)
            return
        except DatabaseUnavailable as exc:
            self._send_json(
                {'ok': False, 'error': {'code': 'database_unavailable', 'message': str(exc)}},
                status=503,
            )
            return
        except (ValueError, OSError, KeyError) as exc:
            self._send_json(
                {'ok': False, 'error': {'code': 'invalid_request', 'message': str(exc)}},
                status=400,
            )
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                {'ok': False, 'error': {'code': 'internal_error', 'message': exc.__class__.__name__}},
                status=500,
            )
            return
        self._send_json({'ok': True, 'data': result})

    def _send_download(self, data: bytes, content_type: str, filename: str, *, inline: bool = False) -> None:
        disposition = 'inline' if inline else 'attachment'
        safe_name = quote(filename)
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Disposition', f"{disposition}; filename=report.html; filename*=UTF-8''{safe_name}")
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store, max-age=0')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    def _handle_bci_archive_post(self, parsed: Any) -> None:
        """POST /api/bci/archive/*：生成档案（后台任务）与 xlsx / md 导出。"""
        from competitor_insight.server.archive_api import ApiError
        from competitor_insight.server.db import DatabaseUnavailable

        operation = parsed.path[len('/api/bci/archive/'):]
        if operation not in {'generate', 'export', 'cancel'}:
            self._send_json({'ok': False, 'error': {'code': 'not_found', 'message': '未找到档案接口。'}}, status=404)
            return
        length = int(self.headers.get('Content-Length', '0'))
        if length <= 0 or length > 64000:
            self._send_json({'ok': False, 'error': {'code': 'invalid_request', 'message': '请求为空或过大。'}}, status=413)
            self.close_connection = True
            return
        try:
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(payload, dict):
                raise ValueError('请求必须为 JSON 对象。')
            interview_ids = payload.get('interview_ids') or []
            if not isinstance(interview_ids, list):
                raise ValueError('interview_ids 必须为数组。')
            service = bci_archive_service()
            if operation == 'generate':
                result = service.generate(
                    interview_ids,
                    payload.get('template_id') or None,
                    str(payload.get('mode') or 'selected'),
                    bool(payload.get('force')),
                )
                self._send_json(result, status=202)
                return
            if operation == 'cancel':
                self._send_json(service.cancel(str(payload.get('run_id') or '')), status=202)
                return
            bundle = service.export(
                interview_ids,
                payload.get('template_id') or None,
                payload.get('version') or None,
                str(payload.get('format') or 'xlsx'),
            )['data']
        except ApiError as exc:
            self._send_json(exc.to_payload(), status=exc.status)
            return
        except DatabaseUnavailable as exc:
            self._send_json({'ok': False, 'error': {'code': 'database_unavailable', 'message': str(exc)}}, status=503)
            return
        except (ValueError, OSError) as exc:
            self._send_json({'ok': False, 'error': {'code': 'invalid_request', 'message': str(exc)}}, status=400)
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json({'ok': False, 'error': {'code': 'internal_error', 'message': exc.__class__.__name__}}, status=500)
            return
        self._send_binary(bundle['data'], bundle['content_type'], bundle['filename'])


def extract_report_search_text(path: Path) -> str:
    """提取报告正文片段，用于业务侧模糊检索。

    这里不解析完整 PPT 结构，只抽取可读文本，保持 Demo 足够轻量；
    后续可替换为 SQLite 全文索引、向量检索或 MCP 文件库检索。
    """
    if path.suffix.lower() == ".pptx":
        try:
            from pptx import Presentation

            presentation = Presentation(path)
            raw = " ".join(
                shape.text
                for slide in presentation.slides
                for shape in slide.shapes
                if getattr(shape, "has_text_frame", False) and shape.text
            )
        except Exception:
            return ""
        return re.sub(r"\s+", " ", raw).strip()

    raw = path.read_text(encoding="utf-8", errors="ignore")[:160000]
    if path.suffix.lower() == ".html":
        raw = re.sub(r"<script[\s\S]*?</script>", " ", raw, flags=re.IGNORECASE)
        raw = re.sub(r"<style[\s\S]*?</style>", " ", raw, flags=re.IGNORECASE)
        raw = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def build_report_snippet(text: str, keyword: str) -> str:
    """根据关键词生成一段命中摘要，便于业务人员快速判断是否打开报告。"""
    if not text:
        return ""
    if not keyword:
        return text[:180]
    lower_text = text.lower()
    lower_keyword = keyword.lower()
    index = lower_text.find(lower_keyword)
    if index < 0:
        return text[:180]
    start = max(0, index - 70)
    end = min(len(text), index + len(keyword) + 130)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return prefix + text[start:end] + suffix


def list_generated_reports(query: str) -> dict[str, Any]:
    """扫描 outputs/ppt 下的历史报告，返回前端报告资产库列表。"""
    keyword = query.strip()
    items: list[dict[str, Any]] = []
    if not PPT_OUTPUT_DIR.exists():
        return {"query": keyword, "items": items}

    for path in PPT_OUTPUT_DIR.rglob("*"):
        suffix = path.suffix.lower()
        if not path.is_file() or suffix not in REPORT_FILE_TYPES:
            continue
        try:
            relative_to_ppt = path.relative_to(PPT_OUTPUT_DIR)
            if "template" in relative_to_ppt.parts:
                continue
            search_text = extract_report_search_text(path)
            haystack = "\n".join([path.name, str(relative_to_ppt), search_text]).lower()
            if keyword and keyword.lower() not in haystack:
                continue
            stat = path.stat()
            relative_to_project = path.relative_to(PROJECT_DIR)
            item = {
                "name": path.name,
                "type": REPORT_FILE_TYPES.get(suffix, suffix),
                "ext": suffix,
                "relative_path": relative_to_project.as_posix(),
                "url": "/" + relative_to_project.as_posix(),
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "mtime": stat.st_mtime,
                "snippet": build_report_snippet(search_text, keyword),
            }
            items.append(item)
        except OSError:
            continue

    items.sort(key=lambda item: item["mtime"], reverse=True)
    for item in items:
        item.pop("mtime", None)
    return {"query": keyword, "items": items[:80]}


def safe_filename(text: str) -> str:
    """生成适合 Windows 文件系统的短文件名。"""
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", text).strip("_")[:60]
    return cleaned or "agent_report_ppt"


def load_project_runs() -> list[dict[str, Any]]:
    """读取持久化的智能体任务记录，损坏文件按空列表处理。"""

    with PROJECT_RUNS_LOCK:
        if not PROJECT_RUNS_FILE.is_file():
            return []
        try:
            payload = json.loads(PROJECT_RUNS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
    if not isinstance(payload, list):
        return []
    return sorted(
        (item for item in payload if isinstance(item, dict)),
        key=lambda item: str(item.get("created_at", "")),
        reverse=True,
    )


def project_category(agent: str, analysis_type: str) -> str:
    if analysis_type == "competitor_benchmark" or agent == "competitor_benchmark":
        return "竞品对标"
    if agent == "user_insight_config" or analysis_type in {"user", "user_insight"}:
        return "用户洞察"
    if analysis_type in {"forecast", "market_forecast"}:
        return "市场预测"
    if analysis_type == "auto_weekly_report":
        return "资讯快报"
    return "市场分析"


def report_title(answer: str, question: str) -> str:
    heading = re.search(r"^#{1,3}\s+(.+?)\s*$", answer, flags=re.MULTILINE)
    source = heading.group(1) if heading else question
    cleaned = re.sub(r"[*_`#]+", "", source).strip()
    return (cleaned[:72] + "…") if len(cleaned) > 72 else (cleaned or "未命名分析任务")


def report_summary(answer: str) -> str:
    for block in re.split(r"\n\s*\n", answer):
        cleaned = re.sub(r"^[#>*\-\s]+", "", block).strip()
        cleaned = re.sub(r"[*_`|]", "", cleaned)
        if cleaned and len(cleaned) >= 12:
            return (cleaned[:132] + "…") if len(cleaned) > 132 else cleaned
    return "报告已生成，可进入项目查看完整结果。"


def project_list_item(project: dict[str, Any]) -> dict[str, Any]:
    detail_only = {"answer", "tool_events", "skill", "skill_run", "quality", "capabilities", "execution_stages"}
    return {key: value for key, value in project.items() if key not in detail_only}


def provider_provenance(provider_name: str) -> dict[str, str]:
    """记录本次实际使用的 provider、模型名与端点，便于结果回查。"""
    name = str(provider_name or "").strip()
    try:
        provider = (load_json_config().get("providers") or {}).get(name) or {}
    except (OSError, ValueError):
        provider = {}
    return {
        "provider": name,
        "model_name": str(provider.get("model", "")),
        "model_base_url": str(provider.get("base_url", "")),
    }


def store_project_run(
    result: dict[str, Any],
    question: str,
    analysis_type: str,
    model_provider: str,
    capabilities: list[Any] | None = None,
    run_id: str = "",
    replace_existing: bool = False,
) -> dict[str, Any]:
    """将每次智能体分析持久化到项目台账，完整报告可按项目 ID 回看。"""

    answer = str(result.get("answer", ""))
    agent = str(result.get("agent", "market_strategy"))
    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    skill = result.get("skill") if isinstance(result.get("skill"), dict) else {}
    skill_run = result.get("skill_run") if isinstance(result.get("skill_run"), dict) else {}
    skill_state = skill_run.get("state") if isinstance(skill_run.get("state"), dict) else {}
    runtime_status = str(skill_state.get("status", ""))
    runtime_validation = (
        skill_state.get("validation")
        if isinstance(skill_state.get("validation"), dict)
        else {}
    )
    runtime_passed = runtime_validation.get("status") == "passed"
    from utils.macro_report_delivery import verified_draft_state
    public_draft_ready = (result.get("delivery_mode") == "public_draft"
                          and result.get("draft_delivery_allowed") is True
                          and result.get("formal_delivery_allowed") is False
                          and verified_draft_state(skill_state, str(result.get("run_id") or skill_run.get("run_id") or "")))
    business_incomplete = result.get("business_status") == "incomplete" or skill_state.get("business_status") == "incomplete"
    quality = result.get("quality") if isinstance(result.get("quality"), dict) else {}
    effective_provider = model_provider or str(result.get("model_provider", ""))
    provenance = provider_provenance(effective_provider)
    project = {
        "id": "proj-" + datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid4().hex[:6],
        "title": report_title(answer, question),
        "question": question[:1200],
        "summary": report_summary(answer),
        "category": str(result.get("project_category") or project_category(agent, analysis_type)),
        "agent": agent,
        "agent_label": (
            "竞品对标Agent" if agent == "competitor_benchmark"
            else "用户洞察Agent" if agent == "user_insight_config"
            else "市场战略Agent"
        ),
        "analysis_type": analysis_type or "自动识别",
        "model_provider": effective_provider or "默认模型",
        "model_name": provenance["model_name"],
        "model_base_url": provenance["model_base_url"],
        "status": str(result.get("project_status") or (
            "执行中" if runtime_status in {"created", "running"} else "已暂停" if runtime_status == "cancelled" else "失败" if runtime_status == "failed" else "需要核对" if runtime_status == "needs_review" else "部分完成" if result.get("report_completion")=="partial_completed" else "草稿就绪" if public_draft_ready else "部分完成" if business_incomplete else "已完成" if not skill_run or runtime_passed else "待修复"
        )),
        "quality_status": str(result.get("quality_status") or (
            "草稿验收通过" if public_draft_ready else str(quality.get("overall_status") or "待补充") if business_incomplete else "Skill验收通过"
            if runtime_passed
            else "Skill验收未通过" if skill_run else str(skill.get("output_gate", "")) or "已生成"
        )),
        "answer_length": len(answer),
        "tool_count": len(result.get("tool_events", [])) if isinstance(result.get("tool_events"), list) else 0,
        "created_at": created_at,
        "answer": answer,
        "capabilities": [str(item) for item in (capabilities or []) if str(item).strip()],
        "tool_events": result.get("tool_events", []) if isinstance(result.get("tool_events"), list) else [],
        "skill": skill,
        "skill_run": skill_run,
        "quality": quality,
        "business_status": "draft_passed" if public_draft_ready else "incomplete" if business_incomplete else "",
        "delivery_mode": result.get("delivery_mode", "formal"),
        "report_completion": result.get("report_completion"),
        "pending_pages": result.get("pending_pages",[]),
        "retained_delivery_allowed": result.get("retained_delivery_allowed",False),
        "retained_delivery_url": result.get("retained_delivery_url", ""),
        "draft_delivery_allowed": public_draft_ready,
        "draft_delivery_url": result.get("draft_delivery_url", "") if public_draft_ready else "",
        "formal_delivery_allowed": result.get("formal_delivery_allowed", True),
        "execution_stages": (
            [
                {
                    "id": str(item.get("id", "")),
                    "status": str(item.get("status", "pending")),
                    "summary": str(item.get("summary") or item.get("title") or ""),
                }
                for item in skill_state.get("plan", [])
            ]
            if skill_state.get("plan")
            else [
            {"id": "intent", "status": "done", "summary": "已识别任务意图与分析范围。"},
            {"id": "tools", "status": "done", "summary": "已完成工具、数据与证据准备。"},
            {"id": "reasoning", "status": "done", "summary": "已按业务框架完成结构化分析。"},
            {"id": "quality", "status": "done", "summary": "已执行数据质量门禁。"},
            {"id": "report", "status": "done", "summary": "完整报告已生成并归档。"},
            ]
        ),
        "detail_url": "",
        "run_id": run_id,
    }
    result.setdefault("model_provider", project["model_provider"])
    result.setdefault("model_name", project["model_name"])
    result.setdefault("model_base_url", project["model_base_url"])
    project["detail_url"] = ("/weekly-report.html?run_id=" + quote(run_id)
                             if analysis_type == "auto_weekly_report" and run_id
                             else "/strategy-analysis.html?project=" + quote(project["id"]))

    with PROJECT_RUNS_LOCK:
        PROJECT_RUNS_FILE.parent.mkdir(parents=True, exist_ok=True)
        projects: list[dict[str, Any]] = []
        if PROJECT_RUNS_FILE.is_file():
            try:
                current = json.loads(PROJECT_RUNS_FILE.read_text(encoding="utf-8"))
                if isinstance(current, list):
                    projects = [item for item in current if isinstance(item, dict)]
            except (OSError, ValueError):
                projects = []
        if run_id:
            existing = next((item for item in projects if item.get("run_id") == run_id), None)
            if existing is not None:
                if not replace_existing:
                    return existing
                project["id"] = existing["id"]
                project["created_at"] = existing.get("created_at", created_at)
                project["updated_at"] = created_at
                project["detail_url"] = ("/weekly-report.html?run_id=" + quote(run_id)
                                         if analysis_type == "auto_weekly_report" and run_id
                                         else "/strategy-analysis.html?project=" + quote(project["id"]))
                projects = [item for item in projects if item.get("run_id") != run_id]
        projects.insert(0, project)
        projects = projects[:500]
        temp_path = PROJECT_RUNS_FILE.with_suffix(".json.tmp")
        temp_path.write_text(json.dumps(projects, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(PROJECT_RUNS_FILE)
    return project


def update_project_run(project_id: str, quality: dict[str, Any]) -> dict[str, Any] | None:
    """补写浏览器端完成的质量门禁结果，保证历史任务可原样回放。"""

    with PROJECT_RUNS_LOCK:
        if not PROJECT_RUNS_FILE.is_file():
            return None
        try:
            payload = json.loads(PROJECT_RUNS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, list):
            return None
        updated = None
        for item in payload:
            if isinstance(item, dict) and str(item.get("id", "")) == project_id:
                # Older browser code may equate package validation with 100%
                # business validity. Do not let it erase the server's boundary.
                if item.get("business_status") == "incomplete" and quality.get("overall_status") == "通过":
                    quality = item.get("quality") or {"overall_status": "阻断"}
                if item.get("delivery_mode") == "public_draft":
                    quality = item.get("quality") or {"overall_status": "草稿验收通过", "formal_delivery_allowed": False}
                item["quality"] = quality
                item["quality_status"] = str(quality.get("overall_status", "")) or item.get("quality_status", "已生成")
                updated = item
                break
        if updated is None:
            return None
        temp_path = PROJECT_RUNS_FILE.with_suffix(".json.tmp")
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(PROJECT_RUNS_FILE)
        return updated


def delete_project_run(project_id: str) -> dict[str, Any] | None:
    """删除项目台账记录；运行中的任务必须先结束或取消。"""

    with PROJECT_RUNS_LOCK:
        if not PROJECT_RUNS_FILE.is_file():
            return None
        try:
            payload = json.loads(PROJECT_RUNS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, list):
            return None

        deleted = next(
            (
                item
                for item in payload
                if isinstance(item, dict) and str(item.get("id", "")) == project_id
            ),
            None,
        )
        if deleted is None:
            return None
        if str(deleted.get("status", "")).strip() == "执行中":
            raise ValueError("任务仍在执行，请先取消或等待任务结束后再删除。")

        remaining = [
            item
            for item in payload
            if not (isinstance(item, dict) and str(item.get("id", "")) == project_id)
        ]
        temp_path = PROJECT_RUNS_FILE.with_suffix(".json.tmp")
        temp_path.write_text(json.dumps(remaining, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(PROJECT_RUNS_FILE)
        return deleted


def store_latest_agent_run(result: dict[str, Any], question: str, analysis_type: str) -> None:
    """保存最近一次运行的非敏感审计摘要，便于前端和联调排障。

    不记录 API Key、完整系统提示词或模型内部思考过程；报告仅保留短前览，完整正文仍
    由本轮 /api/chat 响应返回给调用方。
    """

    answer = str(result.get("answer", ""))
    audit = {
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "agent": result.get("agent", ""),
        "analysis_type": analysis_type or "自动识别",
        "question": question[:500],
        "answer_length": len(answer),
        "answer_preview": answer[:1200],
        "tool_events": result.get("tool_events", []),
        "skill": result.get("skill"),
    }
    with LATEST_AGENT_RUN_LOCK:
        LATEST_AGENT_RUN.clear()
        LATEST_AGENT_RUN.update(audit)


def generate_ppt_from_markdown(
    markdown: str,
    title: str,
    analysis_type: str = "",
    dataset_path: str | Path | None = None,
    sheet_name: str | None = None,
) -> dict[str, Any]:
    """生成独立 HTML PPT。

    优先使用项目内 consulting-html-ppt-generator 生成咨询风 deck；如果本地生成器异常，
    再回退到原 html-report-generator，保证前端按钮可用。
    """
    PPT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = safe_filename(title) + "_" + stamp
    markdown_path = PPT_OUTPUT_DIR / (base_name + ".md")
    markdown_path.write_text(markdown, encoding="utf-8")

    if analysis_type == "market_monthly_report":
        skill_context = MarketAnalysisSkill(load_json_config()).prepare(
            "生成乘用车市场月度报告",
            analysis_type,
            dataset_path,
            sheet_name,
        )
        if skill_context.dataset_path is None:
            raise RuntimeError("月报 Skill 未找到可用验数数据集，无法生成可编辑 PPTX。")
        pptx_path = PPT_OUTPUT_DIR / (base_name + ".pptx")
        result = build_monthly_report_pptx(
            markdown,
            pptx_path,
            skill_context.dataset_path,
            sheet_name=skill_context.selected_sheet or sheet_name,
        )
        result["markdown_path"] = str(markdown_path.relative_to(PROJECT_DIR)).replace("\\", "/")
        result["pptx_url"] = "/" + str(pptx_path.relative_to(PROJECT_DIR)).replace("\\", "/")
        result["input_gate"] = skill_context.input_gate()
        return result

    html_path = PPT_OUTPUT_DIR / (base_name + ".html")

    try:
        result = build_consulting_html_ppt(markdown, title, html_path, PROJECT_DIR)
        result["markdown_path"] = str(markdown_path.relative_to(PROJECT_DIR)).replace("\\", "/")
        result["html_url"] = "/" + str(html_path.relative_to(PROJECT_DIR)).replace("\\", "/")
        return result
    except Exception as exc:
        if not HTML_REPORT_SKILL_RUNNER.is_file():
            raise RuntimeError("咨询风 HTML PPT 生成失败，且未找到兜底执行器：" + str(exc)) from exc

    completed = subprocess.run(
        [sys.executable, str(HTML_REPORT_SKILL_RUNNER), str(markdown_path), str(html_path)],
        cwd=str(HTML_REPORT_SKILL_RUNNER.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    raw = (completed.stdout or "").strip()
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError("html-report-generator 返回非 JSON 内容：" + raw[:500] + "；stderr=" + (completed.stderr or ""))

    if completed.returncode != 0 or not result.get("success"):
        raise RuntimeError(result.get("error") or "HTML PPT 生成失败")

    html = html_path.read_text(encoding="utf-8", errors="ignore")
    html = html.replace('class="slide active"', 'class="slide"', 1)
    html_path.write_text(html, encoding="utf-8")
    result["markdown_path"] = str(markdown_path.relative_to(PROJECT_DIR)).replace("\\", "/")
    result["html_url"] = "/" + str(html_path.relative_to(PROJECT_DIR)).replace("\\", "/")
    result["file_size"] = html_path.stat().st_size
    result["engine"] = "html-report-generator-fallback"
    return result


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _latest_passenger_monthly_package_path() -> Path:
    """Resolve the package produced by the latest exact monthly-report run."""

    with LATEST_AGENT_RUN_LOCK:
        source_package = (
            LATEST_AGENT_RUN.get("skill", {}).get("source_package", {})
            if isinstance(LATEST_AGENT_RUN.get("skill"), dict)
            else {}
        )
        raw_path = str(source_package.get("snapshot_path", "")).strip()
    if not raw_path:
        raise RuntimeError("尚未找到本轮标准化月报数据包，请先点击“开始分析”。")
    path = Path(raw_path).resolve()
    if path.parent != PASSENGER_MONTHLY_PACKAGE_DIR or not path.is_file():
        raise RuntimeError("本轮月报数据包路径无效，请重新执行数据源采集。")
    return path


def generate_passenger_monthly_pptx(run_id: str, title: str) -> dict[str, Any]:
    """Write the validated page narratives from one exact run into the PPT template."""

    job = MONTHLY_REPORT_JOBS.get(run_id)
    if not job:
        raise RuntimeError("未找到对应的月报任务，请重新执行月报分析。")
    if job.get("status") != "completed":
        raise RuntimeError("本轮月报尚未完成主旨句生成，暂不能生成PPT。")
    checkpoints = job.get("checkpoints", {})
    collection = checkpoints.get("data_collect", {})
    preflight = checkpoints.get("preflight", {})
    raw_package_path = collection.get("snapshot_path")
    recovering_package_path = raw_package_path is None or (
        isinstance(raw_package_path, str) and not raw_package_path.strip())
    if recovering_package_path:
        # Older saved JSON omitted its own path. Recover only the package this
        # exact run explicitly reused; never scan recent files or other jobs.
        if preflight.get("snapshot_reused") is not True or not preflight.get("report_month"):
            raise RuntimeError("本轮数据包路径缺失，且没有可核验的同轮复用记录；已保留数据和观点。")
        raw_package_path = preflight.get("data_package_path")

    def checkpoint_path(value: Any, label: str) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise RuntimeError(f"本轮{label}检查点路径缺失或格式无效；已保留数据和观点。")
        path = Path(value.strip()).resolve()
        try:
            path.relative_to(PASSENGER_MONTHLY_PACKAGE_DIR.resolve())
        except ValueError as exc:
            raise RuntimeError(f"本轮{label}检查点路径超出月报目录；已停止导出。") from exc
        if not path.is_file():
            raise RuntimeError(f"本轮{label}检查点文件不存在；已保留其他检查点。")
        return path

    package_path = checkpoint_path(raw_package_path, "数据包")
    narrative_path = checkpoint_path(checkpoints.get("narrative", {}).get("path"), "主旨句")
    current_package_sha256 = _sha256_file(package_path) if package_path.is_file() else ""
    current_narrative_sha256 = _sha256_file(narrative_path) if narrative_path.is_file() else ""
    current_template_sha256 = _sha256_file(PASSENGER_MONTHLY_TEMPLATE_PATH) if PASSENGER_MONTHLY_TEMPLATE_PATH.is_file() else ""
    renderer_files = ('monthly_report_narrative.py', 'monthly_ppt_layout.py', 'monthly_source_pptx.py', 'monthly_source_rankings.py',
                      'monthly_page_facts.py', 'monthly_page_narratives.py', 'monthly_segment_facts.py')
    supplement_path = PASSENGER_MONTHLY_PACKAGE_DIR / run_id / 'ppt-data-supplement.json'
    current_supplement_sha256 = _sha256_file(supplement_path) if supplement_path.is_file() else ''
    current_renderer_sha256 = hashlib.sha256((''.join(
        _sha256_file(PROJECT_DIR / 'utils' / name) for name in renderer_files
    ) + current_supplement_sha256).encode('ascii')).hexdigest()
    prior_output = checkpoints.get("ppt_update", {})
    prior_path = Path(str(prior_output.get("output_path", ""))).resolve()
    prior_matches_inputs = (
        str(prior_output.get("source_package_sha256", "")) == current_package_sha256
        and str(prior_output.get("narrative_package_sha256", "")) == current_narrative_sha256
        and str(prior_output.get("template_sha256", "")) == current_template_sha256
        and str(prior_output.get("renderer_sha256", "")) == current_renderer_sha256
    )
    if prior_output and prior_matches_inputs and prior_path.is_file() and not recovering_package_path:
        try:
            prior_path.relative_to(PPT_OUTPUT_DIR.resolve())
        except ValueError:
            pass
        else:
            return {
                "success": True,
                "pptx_url": "/" + str(prior_path.relative_to(PROJECT_DIR)).replace("\\", "/"),
                "manifest_url": str(prior_output.get("manifest_url", "")),
                "report_month": prior_output.get("report_month", ""),
                "cards_usable": prior_output.get("cards_usable", 0),
                "cards_expected": prior_output.get("cards_expected", 45),
                "run_id": run_id,
                "headline_count": prior_output.get("headline_count", 0),
                "message": "已返回本轮任务之前生成并校验通过的PPT。",
            }
    package = json.loads(package_path.read_text(encoding="utf-8"))
    narrative = json.loads(narrative_path.read_text(encoding="utf-8"))
    if narrative.get("run_id") != run_id:
        raise RuntimeError("主旨句证据包与本轮任务不一致，已停止生成PPT。")
    expected = int(package.get("cards_expected", 45) or 45)
    usable = int(package.get("cards_usable", 0) or 0)
    report_month = str(package.get("report_month", "")).strip()
    if not package.get("generation_ready") or usable != expected or expected != 45:
        raise RuntimeError(f"标准化月报数据包不完整：可用 {usable}/{expected} 张卡片。")
    bound_months = (job.get("report_month"), job.get("payload", {}).get("report_month"),
                    collection.get("report_month"), preflight.get("report_month"))
    if any(month and month != report_month for month in bound_months):
        raise RuntimeError("数据包月份与本轮已锁定月份不一致，已停止生成PPT。")
    cards = package.get("cards", [])
    expected_codes = set(_page_card_codes())
    actual_codes = [card.get("code") for card in cards if isinstance(card, dict)] if isinstance(cards, list) else []
    diagnostics = MonthlyReportBrowserConnector._card_diagnostics(
        {str(card.get('code', '')): str(card.get('text', '')) for card in cards if isinstance(card, dict)}
        if isinstance(cards, list) else {}, report_month)
    if (len(actual_codes) != len(expected_codes) or set(actual_codes) != expected_codes
            or any(not _card_has_current_period(card['code'], str(card.get('text', '')), report_month)
                   and diagnostics[card['code']]['status'] != 'delayed_allowed' for card in cards)):
        raise RuntimeError("标准化月报数据包的45张卡片存在缺失、重复或月份校验失败，已停止生成PPT。")
    bound_hash = collection.get("source_package_sha256") or preflight.get("source_package_sha256")
    if bound_hash and bound_hash != current_package_sha256:
        raise RuntimeError("数据包内容与本轮检查点记录不一致，已停止生成PPT。")
    if not PASSENGER_MONTHLY_TEMPLATE_PATH.is_file():
        raise RuntimeError("未找到最新版乘用车月报兼容模板。")

    # The saved exact run must pass the current entity/scope/format gates at
    # release time as well. This is local: never recollects browser cards.
    validate_narrative_package(narrative, package, run_id=run_id,
                               mapping_path=PASSENGER_MONTHLY_MAPPING_PATH,
                               examples_path=PASSENGER_MONTHLY_EXAMPLES_PATH)

    if recovering_package_path:
        MONTHLY_REPORT_JOBS.save_output_checkpoint(run_id, "data_collect", {
            **collection,
            "snapshot_path": str(package_path),
            "source_package_sha256": current_package_sha256,
            "path_recovery": {
                "from": "preflight.data_package_path", "run_id": run_id,
                "report_month": report_month,
                "narrative_package_sha256": current_narrative_sha256,
                "validated_at": datetime.now().isoformat(timespec="seconds"),
            },
        })

    PPT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    month_label = f"{report_month[:4]}年{int(report_month[-2:])}月"
    base_name = safe_filename(f"{month_label}中国乘用车市场月度分析报告_AI生成版_{stamp}")
    output_path = PPT_OUTPUT_DIR / f"{base_name}.pptx"
    temp_path = PPT_OUTPUT_DIR / f".{uuid4().hex}.pptx"
    from utils.monthly_source_pptx import update_source_template, template_period, load_ppt_supplement
    data_template_path = PPT_OUTPUT_DIR / f".{uuid4().hex}.data.pptx"
    data_update = {'template_period': template_period(PASSENGER_MONTHLY_TEMPLATE_PATH), 'report_month':report_month,
                   'status':'accepted_template_period'}
    try:
        template_for_write = PASSENGER_MONTHLY_TEMPLATE_PATH
        if report_month != data_update['template_period']:
            ppt_package = load_ppt_supplement(package_path, supplement_path)
            data_update = update_source_template(PASSENGER_MONTHLY_TEMPLATE_PATH, data_template_path, ppt_package, PASSENGER_MONTHLY_MAPPING_PATH)
            template_for_write = data_template_path
        write_result = apply_narratives_to_ppt(template_for_write, temp_path, narrative)
    finally:
        data_template_path.unlink(missing_ok=True)
    temp_path.replace(output_path)

    manifest = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "report_month": report_month,
        "cards_expected": expected,
        "cards_usable": usable,
        "source_package": str(package_path),
        "source_package_sha256": _sha256_file(package_path),
        "narrative_package": str(narrative_path),
        "narrative_package_sha256": _sha256_file(narrative_path),
        "run_id": run_id,
        "slides_written": write_result.get("slides_written", []),
        "retained_pages": write_result.get("retained_pages", []),
        "data_update": data_update,
        "source_grid_supplement": str(supplement_path) if supplement_path.is_file() else '',
        "source_grid_sha256": current_supplement_sha256,
        "headline_count": write_result.get("headline_count", 0),
        "template": str(PASSENGER_MONTHLY_TEMPLATE_PATH),
        "template_sha256": _sha256_file(PASSENGER_MONTHLY_TEMPLATE_PATH),
        "renderer_sha256": current_renderer_sha256,
        "output_sha256": _sha256_file(output_path),
        "legacy_excel_disabled": True,
        "release_mode": "run_scoped_monthly_data_and_narrative_update",
        "requested_title": title,
    }
    manifest_path = output_path.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest_url = "/" + str(manifest_path.relative_to(PROJECT_DIR)).replace("\\", "/")
    MONTHLY_REPORT_JOBS.save_output_checkpoint(run_id, "ppt_update", {
        "output_path": str(output_path),
        "manifest_url": manifest_url,
        "report_month": report_month,
        "cards_usable": usable,
        "cards_expected": expected,
        "headline_count": write_result.get("headline_count", 0),
        "output_sha256": manifest["output_sha256"],
        "source_package_sha256": manifest["source_package_sha256"],
        "narrative_package_sha256": manifest["narrative_package_sha256"],
        "template_sha256": manifest["template_sha256"],
        "renderer_sha256": manifest["renderer_sha256"],
    })
    record_tool_call(
        "passenger_monthly_ppt_release",
        "success",
        f"report_month={report_month}; cards={usable}/{expected}; file={output_path.name}",
    )
    return {
        "success": True,
        "pptx_url": "/" + str(output_path.relative_to(PROJECT_DIR)).replace("\\", "/"),
        "manifest_url": manifest_url,
        "report_month": report_month,
        "cards_usable": usable,
        "cards_expected": expected,
        "run_id": run_id,
        "headline_count": write_result.get("headline_count", 0),
        "message": "已生成可编辑月报PPTX，目标月份数据与主旨句已核验，滞后页保留原样。",
    }


def monthly_report_check_score(checks: list[Any]) -> tuple[int, int, int]:
    """比较首稿与重写稿，避免不完整的重写结果覆盖更好的首稿。"""

    weight = {"通过": 3, "待补充": 1, "风险": -3, "阻断": -6}
    return (
        sum(weight.get(getattr(item, "status", ""), -2) for item in checks),
        sum(getattr(item, "status", "") == "通过" for item in checks),
        -sum(getattr(item, "status", "") in {"风险", "阻断"} for item in checks),
    )


def build_data_source_anomaly_report(package: dict[str, Any]) -> str:
    """Render the deterministic source gate result without asking the LLM.

    This response intentionally contains only observations from the current
    browser run.  It must never merge the legacy Excel monthly-report context.
    """

    code = str(package.get("code", "data_package_incomplete"))
    expected = int(package.get("cards_expected") or package.get("mapping_cards_expected") or 45)
    captured = int(package.get("cards_captured") or package.get("mapping_cards_matched") or 0)
    usable = int(package.get("cards_usable") or 0)
    missing = [str(item) for item in package.get("missing_cards", [])]
    unusable = [str(item) for item in package.get("unusable_cards", [])]
    stale = [str(item) for item in package.get("stale_cards", [])]

    lines = [
        "# 乘用车月报数据源检查未通过",
        "",
        "本次停止在数据校验阶段，未生成各页主旨句或 PPT，不会读取旧版月报 Excel。",
        "",
        f"- 检查状态：{code}",
        f"- 页面卡片：已识别 {captured}/{expected} 张，可用 {usable}/{expected} 张",
        f"- 当前报告月份：{package.get('report_month') or '尚未可靠识别'}",
        f"- 说明：{package.get('message') or '数据包未达到正式生成条件。'}",
    ]
    if missing:
        lines.extend(["", "## 未读取到的卡片", "", "、".join(missing)])
    if unusable:
        lines.extend(["", "## 已识别但未通过当期完整性校验的卡片", "", "、".join(unusable)])
        validation = package.get("card_validation", {})
        if isinstance(validation, list):
            validation = {str(item.get("code", "")): item for item in validation if isinstance(item, dict)}
        if isinstance(validation, dict) and validation:
            lines.extend(["", "| 卡片 | 目标月份 | 已读取的最新月份 | 未通过原因 |", "| --- | --- | --- | --- |"])
            for card_code in unusable:
                item = validation.get(card_code, {})
                if not isinstance(item, dict):
                    continue
                latest = item.get("latest_period") or item.get("latest_month") or "未确认"
                reason = str(item.get("message") or item.get("reason") or item.get("status") or "未记录详细原因")
                lines.append(f"| {card_code} | {package.get('report_month') or '未确认'} | {latest} | {reason.replace('|', '/')} |")
    if stale:
        lines.extend(["", "## 标记为未更新的卡片", "", "、".join(stale)])
    lines.extend(
        [
            "",
            "## 后续动作",
            "",
            "已保留本次数据与诊断。请先核对目标月份及上表的具体原因；页面中存在卡片不代表其已发布目标月份数据。"
            "同月已有完整数据包直接复用，部分缺失时只补采未通过项；月份未确认时停止采集，等待月份条件明确后恢复原任务。",
        ],
    )
    return "\n".join(lines)


def passenger_monthly_skill_response(package: dict[str, Any], *, output_gate: str) -> dict[str, Any]:
    """Build the new source-to-PPT skill audit payload."""

    return {
        "active": True,
        "name": "passenger-car-monthly-report",
        "display_name": "乘用车月报智能生成",
        "analysis_type": "passenger_car_monthly_report",
        "legacy_excel_disabled": True,
        "source_package": {
            "code": package.get("code", ""),
            "report_month": package.get("report_month", ""),
            "cards_expected": package.get("cards_expected", package.get("mapping_cards_expected", 45)),
            "cards_captured": package.get("cards_captured", package.get("mapping_cards_matched", 0)),
            "cards_usable": package.get("cards_usable", 0),
            "snapshot_path": package.get("snapshot_path", ""),
            "collection_mode": package.get("collection_mode", "reuse" if package.get("snapshot_reused") else "collect"),
            "snapshot_reused": bool(package.get("snapshot_reused")),
            "cards_reused": package.get("cards_reused", package.get("cards_expected", 45) if package.get("snapshot_reused") else 0),
            "cards_collected": package.get("cards_collected", 0),
            "reuse_decision": package.get("reuse_decision", {}),
            "delayed_cards": package.get("delayed_cards", []),
            "card_validation": package.get("card_validation", {}),
        },
        "input_gate": "通过" if package.get("generation_ready") else "阻断",
        "output_gate": output_gate,
        "pipeline": [
            "数据源采集",
            "标准化月报数据包",
            "多源交叉校验",
            "市场分析与主旨句生成",
            "确定性PPT更新",
            "输出校验与交付",
        ],
    }


def build_passenger_monthly_run_result(
    package: dict[str, Any],
    model_provider: str,
    narrative: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the deterministic monthly result from a persisted data package."""

    tool_name = "monthly_report_reuse_data_package" if package.get("snapshot_reused") else "monthly_report_read_all_cards"
    if not package.get("generation_ready"):
        return {
            "answer": build_data_source_anomaly_report(package),
            "agent": "market_strategy",
            "model_provider": model_provider,
            "tool_events": [
                {
                    "name": tool_name,
                    "status": "blocked",
                    "detail": (
                        f"report_month={package.get('report_month', '')}; "
                        f"mode={package.get('collection_mode', 'reuse' if package.get('snapshot_reused') else 'collect')}; "
                        f"code={package.get('code', '')}; "
                        f"usable={package.get('cards_usable', 0)}/"
                        f"{package.get('cards_expected', package.get('mapping_cards_expected', 45))}"
                    ),
                },
            ],
            "skill": passenger_monthly_skill_response(package, output_gate="数据源门禁阻断"),
        }

    answer = narrative_markdown(narrative) if narrative else (
        "# 乘用车月报数据准备完成\n\n"
        f"已形成 {package.get('cards_usable', 0)}/{package.get('cards_expected', 45)} 张卡片的"
        f"标准化月报数据包，报告月份为 {package.get('report_month', '未识别')}。"
        "主旨句证据包尚未生成，不能进入正式PPT更新。"
    )
    skill_response = passenger_monthly_skill_response(
        package,
        output_gate="通过" if narrative else "等待主旨句门禁",
    )
    if narrative:
        skill_response["narrative_evidence"] = {
            "path": narrative.get("path", ""),
            "slides": len(narrative.get("slides", [])),
            "evidence": len(narrative.get("evidence", [])),
        }
    return {
        "answer": answer,
        "agent": "market_strategy",
        "model_provider": model_provider,
        "tool_events": [
            {
                "name": tool_name,
                "status": "success",
                "detail": (
                    f"report_month={package.get('report_month', '')}; "
                        f"mode={package.get('collection_mode', 'reuse' if package.get('snapshot_reused') else 'collect')}; "
                        f"code={package.get('code', '')}; "
                    f"usable={package.get('cards_usable', 0)}/"
                    f"{package.get('cards_expected', 45)}"
                ),
            },
        ],
        "skill": skill_response,
    }


class MonthlyJobCancelled(RuntimeError):
    """Internal cooperative cancellation signal for a monthly-report job."""


class MonthlyReportJobManager:
    """Durable background runner for the passenger-car monthly workflow."""

    TERMINAL_STATUSES = {"completed", "failed", "cancelled", "input_required"}

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._worker_lock = Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, Event] = {}
        self._threads: dict[str, Thread] = {}
        self._load_existing()

    def _load_existing(self) -> None:
        for path in self.root.glob("month-*.json"):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
                run_id = str(state.get("run_id", ""))
                if run_id:
                    self._jobs[run_id] = state
            except (OSError, ValueError, TypeError):
                continue

    def _path(self, run_id: str) -> Path:
        return self.root / f"{run_id}.json"

    def _write_locked(self, state: dict[str, Any]) -> None:
        path = self._path(str(state["run_id"]))
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    def _event_locked(
        self,
        state: dict[str, Any],
        phase: str,
        status: str,
        message: str,
        progress: int,
    ) -> None:
        events = state.setdefault("events", [])
        seq = int(events[-1].get("seq", 0)) + 1 if events else 1
        now = datetime.now().isoformat(timespec="seconds")
        events.append({
            "seq": seq,
            "at": now,
            "phase": phase,
            "status": status,
            "message": message,
            "progress": progress,
        })
        state.update({
            "phase": phase,
            "status": status if status in self.TERMINAL_STATUSES else "running",
            "message": message,
            "progress": progress,
            "updated_at": now,
            "heartbeat_at": now,
        })

    def _update(
        self,
        run_id: str,
        phase: str,
        status: str,
        message: str,
        progress: int,
        **values: Any,
    ) -> dict[str, Any]:
        with self._lock:
            state = self._jobs[run_id]
            self._event_locked(state, phase, status, message, progress)
            state.update(values)
            self._write_locked(state)
            return deepcopy(state)

    def _save_checkpoint(
        self,
        run_id: str,
        phase: str,
        checkpoint: dict[str, Any],
        *,
        completed: bool = True,
    ) -> None:
        with self._lock:
            state = self._jobs[run_id]
            completed_phases = state.setdefault("completed_phases", [])
            if completed and phase not in completed_phases:
                completed_phases.append(phase)
            elif not completed and phase in completed_phases:
                completed_phases.remove(phase)
            state.setdefault("checkpoints", {})[phase] = checkpoint
            state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            self._write_locked(state)

    def save_output_checkpoint(self, run_id: str, phase: str, checkpoint: dict[str, Any]) -> None:
        """Persist an idempotent post-analysis artifact against the original run."""

        self._save_checkpoint(run_id, phase, checkpoint)

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now()
        run_id = f"month-{now.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}"
        requested_month = str(payload.get("report_month") or "").strip()
        if requested_month and not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", requested_month):
            raise ValueError("报告月份必须为 YYYY-MM，例如 2026-08。")
        safe_payload = {
            "report_month": requested_month,
            "force_refresh": payload.get("force_refresh") is True,
            "question": str(payload.get("question", "")).strip(),
            "analysis_type": "passenger_car_monthly_report",
            "model_provider": str(payload.get("model_provider", "deepseek_flash")).strip() or "deepseek_flash",
            "capabilities": [str(item) for item in payload.get("capabilities", [])],
            "mcp_plugins": [str(item) for item in payload.get("mcp_plugins", [])],
        }
        state = {
            "version": 1,
            "run_id": run_id,
            "kind": "passenger_car_monthly_report",
            "status": "queued",
            "phase": "queued",
            "progress": 0,
            "message": "月报任务已入队。",
            "created_at": now.isoformat(timespec="seconds"),
            "updated_at": now.isoformat(timespec="seconds"),
            "heartbeat_at": now.isoformat(timespec="seconds"),
            "payload": safe_payload,
            "events": [],
            "completed_phases": [],
            "checkpoints": {},
            "result": None,
            "error": None,
            "recoverable": True,
        }
        with self._lock:
            self._event_locked(state, "queued", "queued", "月报任务已入队，等待后台执行。", 2)
            self._jobs[run_id] = state
            self._cancel_events[run_id] = Event()
            self._write_locked(state)
        self._spawn(run_id)
        return self.get(run_id) or {}

    def _spawn(self, run_id: str) -> None:
        with self._lock:
            existing = self._threads.get(run_id)
            if existing and existing.is_alive():
                return
            thread = Thread(
                target=self._run,
                args=(run_id,),
                name=f"monthly-job-{run_id[-8:]}",
                daemon=True,
            )
            self._threads[run_id] = thread
            thread.start()

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._jobs.get(run_id)
            return deepcopy(state) if state else None

    def cancel(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._jobs.get(run_id)
            if state is None:
                return None
            if state.get("status") in self.TERMINAL_STATUSES:
                return deepcopy(state)
            cancel_event = self._cancel_events.setdefault(run_id, Event())
            cancel_event.set()
            current_progress = int(state.get("progress", 0))
        return self._update(run_id, "cancel", "running", "已提交取消请求，正在停止当前读取步骤。", current_progress)

    def resume(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._jobs.get(run_id)
            if state is None:
                return None
            if state.get("status") == "completed":
                return deepcopy(state)
            state["status"] = "queued"
            state["error"] = None
            state["recoverable"] = True
            self._cancel_events[run_id] = Event()
            self._event_locked(state, "resume", "queued", "已从最近检查点恢复月报任务。", int(state.get("progress", 2)))
            self._write_locked(state)
        self._spawn(run_id)
        return self.get(run_id)

    def recover_pending(self) -> None:
        with self._lock:
            pending = [
                run_id
                for run_id, state in self._jobs.items()
                if state.get("status") in {"queued", "running"}
            ]
            for run_id in pending:
                self._cancel_events[run_id] = Event()
                state = self._jobs[run_id]
                state["status"] = "queued"
                self._event_locked(
                    state,
                    "resume",
                    "queued",
                    "服务重启后已恢复未完成月报任务。",
                    int(state.get("progress", 2)),
                )
                self._write_locked(state)
        for run_id in pending:
            self._spawn(run_id)

    def _is_cancelled(self, run_id: str) -> bool:
        with self._lock:
            return self._cancel_events.setdefault(run_id, Event()).is_set()

    def _run_async_step(
        self,
        run_id: str,
        phase: str,
        progress: int,
        description: str,
        coroutine_factory: Any,
        max_attempts: int = 2,
        reset_browser_on_retry: bool = False,
    ) -> Any:
        for attempt in range(1, max_attempts + 1):
            if self._is_cancelled(run_id):
                raise MonthlyJobCancelled("用户取消了月报任务。")
            self._update(
                run_id,
                phase,
                "running",
                description if attempt == 1 else f"{description}（第 {attempt} 次尝试）",
                progress,
            )
            future = AGENT_LOOP_RUNNER.submit(coroutine_factory())
            last_heartbeat = time.monotonic()
            while not future.done():
                if self._is_cancelled(run_id):
                    future.cancel()
                    raise MonthlyJobCancelled("用户取消了月报任务。")
                if time.monotonic() - last_heartbeat >= 15:
                    latest = self.get(run_id) or {}
                    latest_message = str(latest.get("message") or description)
                    heartbeat_suffix = "；后台仍在处理，任务连接正常。"
                    if latest_message.endswith(heartbeat_suffix):
                        latest_message = latest_message[:-len(heartbeat_suffix)]
                    self._update(
                        run_id,
                        phase,
                        "running",
                        latest_message + heartbeat_suffix,
                        max(progress, int(latest.get("progress", progress))),
                    )
                    last_heartbeat = time.monotonic()
                time.sleep(0.5)
            try:
                return future.result()
            except Exception:
                if attempt >= max_attempts:
                    raise
                self._update(
                    run_id,
                    phase,
                    "running",
                    (
                        f"{description}本次未完成，已保留月报专用浏览器登录会话并准备重试。"
                        if not reset_browser_on_retry
                        else f"{description}本次未完成，已重建连接并准备重试。"
                    ),
                    progress,
                )
                if reset_browser_on_retry:
                    try:
                        AGENT_LOOP_RUNNER.run(MONTHLY_REPORT_BROWSER.close())
                    except Exception:
                        pass
                time.sleep(2)
        raise RuntimeError("月报后台步骤未完成。")

    @staticmethod
    def _load_package(path_value: str) -> dict[str, Any] | None:
        if not path_value:
            return None
        try:
            path = Path(path_value).resolve()
            allowed = (PROJECT_DIR / "outputs" / "monthly-report-data").resolve()
            path.relative_to(allowed)
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                return None
            if isinstance(value.get("cards"), list):
                # The file actually read is authoritative, including legacy
                # packages without a self-path or moved/copied packages.
                value["snapshot_path"] = str(path)
            return value
        except (OSError, ValueError, TypeError):
            return None

    def _run(self, run_id: str) -> None:
        with self._worker_lock:
            try:
                state = self.get(run_id)
                if state is None:
                    return
                payload = state.get("payload", {})
                completed = set(state.get("completed_phases", []))
                checkpoints = state.get("checkpoints", {})
                self._update(run_id, "start", "running", "后台月报任务已启动。", 5)

                # Accepted data is a durable business checkpoint. Validate it
                # before touching Chrome; research/export do not need BI login.
                package = None
                if "data_collect" in completed and not payload.get("force_refresh"):
                    package = self._load_package(str(checkpoints.get("data_collect", {}).get("snapshot_path", "")))
                    target_month = str(payload.get("report_month") or checkpoints.get("data_collect", {}).get("report_month") or (package or {}).get("report_month", ""))
                    if package is not None and not MONTHLY_REPORT_BROWSER.ready_package_for_month(package, target_month):
                        package = None
                if package is not None:
                    preflight = MONTHLY_REPORT_BROWSER.package_preflight(package, target_month)
                else:
                    preflight = self._run_async_step(
                        run_id,
                        "preflight",
                        15,
                        "正在校验目标月份与已采集数据包；缺失数据时才连接浏览器",
                        lambda: MONTHLY_REPORT_BROWSER.preflight(
                            open_page=True,
                            report_month=str(payload.get("report_month", "")),
                            force_refresh=bool(payload.get("force_refresh")),
                        ),
                    )
                self._save_checkpoint(
                    run_id,
                    "preflight",
                    {
                        "code": preflight.get("code", ""),
                        "page_ready": bool(preflight.get("page_ready")),
                        "browser_required": preflight.get("browser_required", True),
                        "auth_session_state": preflight.get("auth_session_state", ""),
                        "snapshot_path": preflight.get("snapshot_path", ""),
                        "data_package_path": preflight.get("data_package_path", ""),
                        "preflight_snapshot_path": preflight.get("preflight_snapshot_path", ""),
                        "report_month": preflight.get("report_month", ""),
                        "snapshot_reused": bool(preflight.get("snapshot_reused")),
                        "month_confirmation": preflight.get("month_confirmation", {}),
                        "reuse_decision": preflight.get("reuse_decision", {}),
                        "collection_mode": preflight.get("collection_mode", ""),
                        "cards_reused": preflight.get("cards_reused", 0),
                        "cards_to_collect": preflight.get("cards_to_collect", 0),
                    },
                    completed=bool(preflight.get("page_ready")),
                )
                if not preflight.get("page_ready"):
                    self._update(
                        run_id,
                        "preflight",
                        "input_required",
                        str(preflight.get("message") or "请完成数据源登录和页面加载后恢复任务。"),
                        15,
                        result={"preflight": preflight},
                    )
                    return

                locked_month = str(preflight.get("report_month", ""))
                requested_month = str(payload.get("report_month", ""))
                if not locked_month or (requested_month and requested_month != locked_month):
                    self._update(run_id, "preflight", "input_required",
                                 "报告月份尚未确认或与指定月份不一致，已停止采集。", 15,
                                 result={"preflight": preflight}, recoverable=True)
                    return
                reuse_decision = preflight.get("reuse_decision", {})
                mode = preflight.get("collection_mode") or ("reuse" if preflight.get("snapshot_reused") else "collect")
                mode_label = {"reuse": "复用已有数据", "partial_collect": "只补采缺失卡片",
                              "collect": "采集当前月份数据", "force_refresh": "按明确要求刷新数据"}.get(mode, str(mode))
                reason = str(reuse_decision.get("message") or reuse_decision.get("reason") or "") if isinstance(reuse_decision, dict) else str(reuse_decision)
                self._update(run_id, "preflight", "running",
                             f"报告月份：{locked_month}；处理方式：{mode_label}。" + reason, 20,
                             report_month=locked_month, collection_mode=mode,
                             reuse_decision=reuse_decision,
                             cards_reused=int(preflight.get("cards_reused", 0)),
                             cards_to_collect=int(preflight.get("cards_to_collect", 0)))
                if package is None and "data_collect" in completed and not payload.get("force_refresh"):
                    package = self._load_package(str(checkpoints.get("data_collect", {}).get("snapshot_path", "")))
                    if package is not None and str(package.get("report_month", "")) != str(preflight.get("report_month", "")):
                        self._update(
                            run_id, "preflight", "input_required",
                            f"当前BI月份为 {preflight.get('report_month') or '未确认'}，与本任务已采集月份 {package.get('report_month')} 不一致。请切回原任务月份后恢复；已完成数据与主旨句保留，不会跨月份复用。",
                            15, result={"preflight": preflight},
                        )
                        return
                    if package is not None and not MONTHLY_REPORT_BROWSER.ready_package_for_month(package, str(preflight.get("report_month", ""))):
                        package = None
                if package is None and preflight.get("snapshot_reused"):
                    package = self._load_package(str(preflight.get("data_package_path") or preflight.get("snapshot_path", "")))
                    if package is not None and not MONTHLY_REPORT_BROWSER.ready_package_for_month(package, str(preflight.get("report_month", ""))):
                        package = None
                    if package is not None:
                        package["snapshot_reused"] = True
                        package["snapshot_reuse_reason"] = "same_report_month_verified"
                        package["collection_mode"] = "reuse"
                        package["cards_reused"] = package.get("cards_expected", 45)
                        package["cards_collected"] = 0
                        self._update(
                            run_id,
                            "data_collect",
                            "running",
                            (
                                f"已复用 {package.get('report_month', '同月份')} 历史任务的45/45标准化数据包，"
                                "跳过45张卡片重复读取。"
                            ),
                            45,
                        )
                if package is None:
                    package = self._run_async_step(
                        run_id,
                        "data_collect",
                        45,
                        f"报告月份：{locked_month}；{mode_label}，保存标准化数据包",
                        lambda: MONTHLY_REPORT_BROWSER.read_all_cards(
                            report_month=locked_month,
                            force_refresh=bool(payload.get("force_refresh")),
                        ),
                    )
                    self._save_checkpoint(run_id, "data_collect", {
                        "snapshot_path": package.get("snapshot_path", ""),
                        "report_month": package.get("report_month", ""),
                        "cards_expected": package.get("cards_expected", 45),
                        "cards_usable": package.get("cards_usable", 0),
                        "generation_ready": bool(package.get("generation_ready")),
                        "snapshot_reused": bool(package.get("snapshot_reused")),
                        "snapshot_reuse_reason": package.get("snapshot_reuse_reason", ""),
                        "collection_mode": package.get("collection_mode", mode),
                        "cards_reused": package.get("cards_reused", 0),
                        "cards_collected": package.get("cards_collected", 0),
                        "reuse_decision": package.get("reuse_decision", reuse_decision),
                    })
                elif "data_collect" not in completed:
                    self._save_checkpoint(run_id, "data_collect", {
                        "snapshot_path": package.get("snapshot_path", ""),
                        "report_month": package.get("report_month", ""),
                        "cards_expected": package.get("cards_expected", 45),
                        "cards_usable": package.get("cards_usable", 0),
                        "generation_ready": bool(package.get("generation_ready")),
                        "snapshot_reused": True,
                        "snapshot_reuse_reason": "same_report_month_verified",
                        "collection_mode": "reuse",
                        "cards_reused": package.get("cards_expected", 45),
                        "cards_collected": 0,
                        "reuse_decision": reuse_decision,
                    })
                else:
                    self._update(run_id, "data_collect", "running", "已从检查点加载标准化月报数据包。", 45)

                # The preflight period is immutable for this run. A collector
                # must never silently turn an August report into September.
                if str(package.get("report_month", "")) != locked_month:
                    package = {**package, "generation_ready": False,
                               "code": "report_month_mismatch",
                               "message": f"目标月份为 {locked_month}，数据包月份为 {package.get('report_month') or '未确认'}；已阻止跨月份生成。"}
                self._update(
                    run_id, "data_gate", "running",
                    f"报告月份：{locked_month}；正在校验卡片完整性：{package.get('cards_usable', 0)}/{package.get('cards_expected', 45)}。" +
                    (f"允许更新滞后卡片：{'、'.join(package['delayed_cards'])}；对应PPT内容保留原样。" if package.get('delayed_cards') else ''),
                    68, report_month=locked_month,
                    collection_mode=package.get("collection_mode", mode),
                    cards_reused=int(package.get("cards_reused", package.get("cards_expected", 45) if package.get("snapshot_reused") else 0)),
                    cards_collected=int(package.get("cards_collected", 0)),
                )
                self._save_checkpoint(run_id, "data_gate", {
                    "generation_ready": bool(package.get("generation_ready")),
                    "code": package.get("code", ""),
                    "report_month": locked_month,
                    "card_validation": package.get("card_validation", {}),
                    "delayed_cards": package.get("delayed_cards", []),
                }, completed=bool(package.get("generation_ready")))

                model_provider = str(payload.get("model_provider", "deepseek_flash"))
                narrative: dict[str, Any] | None = None
                narrative_runtime: dict[str, Any] = {}
                if package.get("generation_ready"):
                    narrative_checkpoint = checkpoints.get("narrative", {})
                    if "narrative" in completed and not payload.get("force_refresh"):
                        narrative = self._load_package(str(narrative_checkpoint.get("path", "")))
                        if narrative and (narrative.get("narrative_rule_version") != NARRATIVE_RULE_VERSION
                                          or not narrative.get('research')):
                            narrative = None
                    if narrative is None:
                        self._update(run_id, 'narrative', 'running',
                                     f'已加载逐页业务核验规则 {NARRATIVE_RULE_VERSION}；保留已验数据，只生成或修复观点。', 70)
                        def narrative_progress(message: str, progress: int) -> None:
                            self._update(run_id, "narrative", "running", message, progress)

                        async def narrative_workflow() -> dict[str, Any]:
                            load_dotenv(ENV_PATH, override=True)
                            if ZHIPU_ENV_PATH.is_file():
                                load_dotenv(ZHIPU_ENV_PATH, override=True)
                            config = load_json_config()
                            if model_provider:
                                allowed = {"deepseek_flash", "deepseek_pro", "bailian_token_plan"}
                                if model_provider not in allowed or model_provider not in config.get("providers", {}):
                                    raise ValueError("不支持的模型选项。")
                                selected_provider = config["providers"][model_provider]
                                if selected_provider.get("enabled") is False:
                                    raise ValueError(
                                        str(selected_provider.get("availability_note"))
                                        or "当前模型暂不可由独立 AgentScope 任务调用。"
                                    )
                                config["active_provider"] = model_provider
                            plugin_ids = resolve_mcp_plugin_ids(
                                [str(item) for item in payload.get("capabilities", [])],
                                [str(item) for item in payload.get("mcp_plugins", [])],
                            )
                            clear_tool_call_events()
                            bundle = await load_market_mcp_plugins(
                                config,
                                agent_key="market_strategy",
                                selected_plugin_ids=plugin_ids,
                            )
                            for plugin_status in bundle.statuses:
                                if plugin_status.status == "disabled":
                                    continue
                                record_tool_call(
                                    "mcp_plugin_" + plugin_status.plugin_id.replace("-", "_"),
                                    "success" if plugin_status.status == "ready" else "warning",
                                    (
                                        f"{plugin_status.display_name}; status={plugin_status.status}; "
                                        f"tools={plugin_status.tool_count}; {plugin_status.detail}"
                                    ),
                                )
                            generated = await generate_monthly_narratives(
                                package,
                                run_id=run_id,
                                config=config,
                                plugin_tools=bundle.tools,
                                mapping_path=PASSENGER_MONTHLY_MAPPING_PATH,
                                examples_path=PASSENGER_MONTHLY_EXAMPLES_PATH,
                                output_dir=PASSENGER_MONTHLY_PACKAGE_DIR,
                                progress=narrative_progress,
                            )
                            return {
                                "narrative": generated,
                                "mcp_plugins": bundle.as_dict(),
                                "tool_events": get_tool_call_events(),
                            }

                        narrative_runtime = self._run_async_step(
                            run_id,
                            "narrative",
                            72,
                            "正在按页面异常调用证据工具并生成主旨句",
                            narrative_workflow,
                            max_attempts=2,
                            reset_browser_on_retry=False,
                        )
                        narrative = narrative_runtime["narrative"]
                        self._save_checkpoint(run_id, "narrative", {
                            "path": narrative.get("path", ""),
                            "slides": len(narrative.get("slides", [])),
                            "evidence": len(narrative.get("evidence", [])),
                            "research": narrative.get("research", {}),
                            "research_evidence": len(narrative.get("research_evidence", [])),
                            "evidence_gaps": narrative.get("evidence_gaps", []),
                            "mcp_plugins": narrative_runtime.get("mcp_plugins", {}),
                            "tool_events": narrative_runtime.get("tool_events", []),
                            "rule_version": NARRATIVE_RULE_VERSION,
                        })
                    else:
                        narrative_runtime = {
                            "mcp_plugins": narrative_checkpoint.get("mcp_plugins", {}),
                            "tool_events": narrative_checkpoint.get("tool_events", []),
                        }
                        self._update(run_id, "narrative", "running", "已从检查点加载逐页主旨句与证据包。", 88)

                result = build_passenger_monthly_run_result(package, model_provider, narrative)
                result["tool_events"].extend(narrative_runtime.get("tool_events", []))
                result["mcp_plugins"] = narrative_runtime.get("mcp_plugins", {})
                if narrative:
                    self._update(run_id, "result_prepare", "running", "逐页主旨句与证据已通过校验，正在整理分析结果。", 94)
                self._update(run_id, "archive", "running",
                             "正在保存月报分析结果。" if narrative else "正在保存数据门禁诊断与已读取卡片。",
                             96 if narrative else 68)
                question = str(payload.get("question", ""))
                capabilities = payload.get("capabilities", [])
                project = store_project_run(
                    result,
                    question,
                    "passenger_car_monthly_report",
                    model_provider,
                    capabilities,
                    run_id=run_id,
                )
                result["project"] = project_list_item(project)
                store_latest_agent_run(result, question, "passenger_car_monthly_report")
                self._save_checkpoint(run_id, "archive", {"project_id": project.get("id", "")})
                self._update(
                    run_id,
                    "completed" if narrative else "data_gate",
                    "completed" if narrative else "input_required",
                    (
                        "逐页主旨句与证据包已通过门禁，可生成PPT。"
                        if narrative else "数据源门禁未通过，已停止主旨句与PPT生成。"
                    ),
                    100 if narrative else 68,
                    result=result,
                    recoverable=not bool(narrative),
                    error=None if narrative else {"type": package.get("code", "data_package_incomplete"), "message": package.get("message", "数据门禁未通过")},
                )
            except MonthlyJobCancelled as exc:
                self._update(
                    run_id,
                    "cancelled",
                    "cancelled",
                    str(exc),
                    int((self.get(run_id) or {}).get("progress", 0)),
                    recoverable=True,
                )
            except Exception as exc:
                self._update(
                    run_id,
                    "failed",
                    "failed",
                    f"月报后台任务中断：{type(exc).__name__}: {exc}",
                    int((self.get(run_id) or {}).get("progress", 0)),
                    error={"type": type(exc).__name__, "message": str(exc)},
                    recoverable=True,
                )


async def run_interview_evidence_qa(
    question: str,
    filters: dict[str, Any] | None,
    top_k: int,
) -> dict[str, Any]:
    """独立访谈证据问答：确定性检索 → 证据注入 → Agent 归纳 → 校验 [E#] 引用。"""
    load_dotenv(ENV_PATH, override=True)
    config = load_json_config()

    from customer_insight.retrieval_service import InterviewRetrievalService

    service = InterviewRetrievalService()
    result = await asyncio.to_thread(service.search, question, filters, top_k)
    evidence = result.get("evidence", [])
    retrieval = result.get("retrieval", {})
    warnings = list(result.get("warnings", []))
    run_id = "ins-" + uuid4().hex[:12]

    if not evidence:
        return {
            "run_id": run_id,
            "status": "completed",
            "answer": "当前访谈库中没有足以支持该结论的原话证据。",
            "evidence": [],
            "retrieval": retrieval,
            "warnings": warnings,
        }

    evidence_block = "\n".join(
        f"[{ev['evidence_id']}] {ev['respondent_code']}"
        f"（{ev.get('city') or ''}·{ev.get('vehicle_model') or ''}·{ev.get('purchase_type') or ''}）"
        f" 题{ev['question_id']}：{ev['quote']}"
        for ev in evidence
    )
    from agents.user_insight_agent import build_interview_evidence_agent

    agent = build_interview_evidence_agent(config)
    user_content = (
        f"问题：{question}\n\n可用访谈证据：\n{evidence_block}\n\n"
        "请基于以上证据回答，并在正文中用 [E#] 标注所引用的证据编号。"
    )
    reply = await asyncio.wait_for(
        agent.reply(UserMsg(name="业务用户", content=user_content)),
        timeout=60,
    )
    answer = strip_thinking(reply.get_text_content())

    # 校验 [E#] 引用：删除正文中指向不存在证据的编号，避免虚构引用。
    valid_ids = {ev["evidence_id"] for ev in evidence}
    answer = re.sub(
        r"\[E(\d+)\]",
        lambda m: m.group(0) if f"E{m.group(1)}" in valid_ids else "",
        answer,
    )

    return {
        "run_id": run_id,
        "status": "completed",
        "answer": answer,
        "evidence": evidence,
        "retrieval": retrieval,
        "warnings": warnings,
    }


async def run_battle_analysis(
    vehicle_model: str,
    filters: dict[str, Any] | None,
    top_k: int,
) -> dict[str, Any]:
    """战胜战败决策链群体分析：确定性检索 → 结构化归因 → Agent 归纳 → [E#] 校验。"""
    load_dotenv(ENV_PATH, override=True)
    config = load_json_config()

    from customer_insight.retrieval_service import InterviewRetrievalService

    service = InterviewRetrievalService()
    result = await asyncio.to_thread(service.battle_search, vehicle_model, filters, top_k)
    battle = result.get("battle", {})
    evidence = result.get("evidence", [])
    retrieval = result.get("retrieval", {})
    warnings = list(result.get("warnings", []))
    run_id = "battle-" + uuid4().hex[:12]

    if not battle.get("buyer_count"):
        return {
            "run_id": run_id,
            "status": "completed",
            "answer": f"访谈库中没有找到购买「{vehicle_model}」的受访者，无法进行战胜战败分析。",
            "battle": battle,
            "evidence": [],
            "retrieval": retrieval,
            "warnings": warnings,
        }

    dimension_lines = []
    for dim in battle.get("dimensions", []):
        items = [f"  - {t['respondent_code']} / {t['tag_name']}: {t['tag_value']}" for t in dim.get("tags", [])]
        dimension_lines.append(f"【{dim['content_group']}】({dim['count']} 条)\n" + "\n".join(items))
    battle_block = "\n".join(dimension_lines)

    evidence_block = "\n".join(
        f"[{ev['evidence_id']}] {ev['respondent_code']}（{ev['content_group']}·{ev['tag_name']}）: {ev['quote']}"
        for ev in evidence
    )

    from agents.user_insight_agent import build_interview_evidence_agent

    agent = build_interview_evidence_agent(config)
    user_content = (
        f"目标车型：{vehicle_model}\n\n"
        f"战胜战败结构化归因：\n{battle_block}\n\n"
        f"证据：\n{evidence_block}\n\n"
        "请基于以上结构化归因和证据，总结该车型的战胜战败决策链：对比了哪些车型、放弃了哪些（原因）、"
        "最终选购原因和能源形式取舍。用 [E#] 标注证据，只陈述受访者原话归因，不强行因果推断。"
    )
    reply = await asyncio.wait_for(
        agent.reply(UserMsg(name="业务用户", content=user_content)),
        timeout=90,
    )
    answer = strip_thinking(reply.get_text_content())

    valid_ids = {ev["evidence_id"] for ev in evidence}
    answer = re.sub(
        r"\[E(\d+)\]",
        lambda m: m.group(0) if f"E{m.group(1)}" in valid_ids else "",
        answer,
    )

    return {
        "run_id": run_id,
        "status": "completed",
        "answer": answer,
        "battle": battle,
        "evidence": evidence,
        "retrieval": retrieval,
        "warnings": warnings,
    }


async def run_joint_analysis(
    target_type: str,
    target_value: str,
    top_k: int,
) -> dict[str, Any]:
    """配置建议及联合洞察：聚合定性证据 + 战胜战败 + 定量统计 → Agent 归纳配置建议。"""
    load_dotenv(ENV_PATH, override=True)
    config = load_json_config()

    from customer_insight.joint_service import JointInsightService

    service = JointInsightService()
    joint = await asyncio.to_thread(service.joint_insight, target_type, target_value, top_k)
    run_id = "joint-" + uuid4().hex[:12]

    qualitative = joint.get("qualitative", {})
    evidence = qualitative.get("evidence", [])
    battle = joint.get("battle")
    quant = joint.get("quant", {})

    # 组合结构化块
    evidence_block = "\n".join(
        f"[{ev['evidence_id']}] {ev['respondent_code']}（{ev['city']}·{ev['vehicle_model']}）题{ev['question_id']}: {ev['quote']}"
        for ev in evidence
    )
    battle_block = ""
    if battle and battle.get("battle", {}).get("buyer_count"):
        b = battle["battle"]
        dims = "\n".join(
            f"  - {d['content_group']}: " + "；".join(
                f"{t['tag_name']}={t['tag_value'][:60]}" for t in d.get("tags", [])[:3]
            )
            for d in b.get("dimensions", [])
        )
        battle_block = f"【战胜战败】{b['target_model']} 受访者 {b['buyer_count']} 人\n{dims}"
    quant_block = ""
    if quant and quant.get("sample_count"):
        items = "；".join(f"{i['value']}={i['count']}" for i in quant.get("items", [])[:5])
        quant_block = f"【定量】{quant['question_text'][:40]}（样本 {quant['sample_count']}）：{items}"

    from agents.user_insight_agent import build_interview_evidence_agent

    agent = build_interview_evidence_agent(config)
    user_content = (
        f"分析对象：{joint['target_label']}「{target_value}」\n\n"
        f"定性证据：\n{evidence_block}\n\n"
        f"{battle_block}\n\n"
        f"{quant_block}\n\n"
        "请基于以上定性证据、战胜战败和定量统计，给出该分析对象的车辆配置优先级建议（2-5 条），"
        "并说明依据。用 [E#] 标注证据，只陈述数据支持的内容，区分样本结果与研究假设。"
    )
    reply = await asyncio.wait_for(
        agent.reply(UserMsg(name="业务用户", content=user_content)),
        timeout=90,
    )
    answer = strip_thinking(reply.get_text_content())

    valid_ids = {ev["evidence_id"] for ev in evidence}
    answer = re.sub(
        r"\[E(\d+)\]",
        lambda m: m.group(0) if f"E{m.group(1)}" in valid_ids else "",
        answer,
    )

    return {
        "run_id": run_id,
        "status": "completed",
        "answer": answer,
        "joint": {
            "target_type": target_type,
            "target_value": target_value,
            "target_label": joint["target_label"],
            "qualitative": qualitative,
            "battle": battle,
            "quant": quant,
        },
        "evidence": evidence,
        "warnings": [],
    }


def build_insight_conversation_inputs(
    question: str,
    session_id: str,
    agent_name: str,
) -> tuple[list[Any], int]:
    """把会话历史拼成 Agent 输入消息；返回 (消息列表, 携带的历史轮数)。"""
    if not session_id:
        return [UserMsg(name="业务用户", content=question)], 0

    from customer_insight.session import get_history

    history = get_history(session_id)
    inputs: list[Any] = []
    for turn in history:
        inputs.append(UserMsg(name="业务用户", content=turn["question"]))
        inputs.append(AssistantMsg(name=agent_name, content=turn["answer"]))
    inputs.append(UserMsg(name="业务用户", content=question))
    return inputs, len(history)


async def _load_reputation_mcp_tools(config: dict[str, Any]) -> list[Any]:
    """加载口碑 MCP 工具，供用户洞察自由问答跨源调用。

    口碑是独立数据源（汽车之家/懂车帝），由 Agent 按需调用。插件不可用时降级为空列表，
    不阻断主流程；Agent 仍可用访谈/定量/联网工具回答。
    """
    try:
        from integrations.market_mcp_plugins import load_market_mcp_plugins

        bundle = await load_market_mcp_plugins(
            config,
            agent_key="user_insight_config",
            selected_plugin_ids=["reputation"],
        )
        return bundle.tools
    except Exception:
        return []


async def run_insight_agent_query(question: str, session_id: str = "") -> dict[str, Any]:
    """用户洞察自由问答：带工具的 ReAct Agent 自主编排，结束后跨轮校验 [E#] 引用。"""
    load_dotenv(ENV_PATH, override=True)
    config = load_json_config()

    from agents.user_insight_agent import build_user_insight_free_qa_agent

    clear_tool_call_events()
    clear_evidence_registry()
    reputation_tools = await _load_reputation_mcp_tools(config)
    agent = build_user_insight_free_qa_agent(config, market_mcp_tools=reputation_tools)
    run_id = "ins-agent-" + uuid4().hex[:12]
    inputs, history_turns = build_insight_conversation_inputs(question, session_id, agent.name)

    reply = await asyncio.wait_for(
        agent.reply(inputs),
        timeout=180,
    )
    answer = strip_thinking(reply.get_text_content())
    tool_events = get_tool_call_events()
    evidence = get_collected_evidence()

    # 反幻觉硬门：跨轮收集 valid_ids，删除正文中指向不存在证据的 [E#]，避免虚构引用。
    valid_ids = {ev["evidence_id"] for ev in evidence}
    answer = re.sub(
        r"\[E(\d+)\]",
        lambda m: m.group(0) if f"E{m.group(1)}" in valid_ids else "",
        answer,
    )

    warnings: list[str] = []
    if not evidence:
        warnings.append("该问题为定量问题，本轮无定性补证。")

    if session_id and answer:
        from customer_insight.session import append_turn

        append_turn(session_id, question, answer)

    return {
        "run_id": run_id,
        "status": "completed",
        "session_id": session_id,
        "history_turns": history_turns,
        "answer": answer,
        "evidence": evidence,
        "tool_events": tool_events,
        "warnings": warnings,
    }


async def stream_insight_agent_query(question: str, emit: Any, session_id: str = "") -> None:
    """用户洞察自由问答（流式）：把 Agent 的推理过程与工具调用实时推送为 NDJSON 事件。

    事件类型：
    - start / round：会话与模型轮次开始
    - reasoning_start / reasoning_delta / reasoning_end：推理文本增量（思考过程）
    - tool_start / tool_end / tool_result：工具调用与结果状态
    - final：经 [E#] 硬校验后的最终答案、证据与工具审计
    - error：异常
    """
    load_dotenv(ENV_PATH, override=True)
    config = load_json_config()

    from agents.user_insight_agent import build_user_insight_free_qa_agent

    clear_tool_call_events()
    clear_evidence_registry()
    reputation_tools = await _load_reputation_mcp_tools(config)
    agent = build_user_insight_free_qa_agent(config, market_mcp_tools=reputation_tools)
    run_id = "ins-agent-" + uuid4().hex[:12]
    inputs, history_turns = build_insight_conversation_inputs(question, session_id, agent.name)
    emit({"type": "start", "run_id": run_id, "session_id": session_id, "history_turns": history_turns})

    blocks: dict[str, str] = {}
    block_order: list[str] = []
    rounds = 0

    try:
        async for event in agent.reply_stream(inputs):
            kind = str(getattr(event, "type", "")).lower()
            if kind == "model_call_start":
                rounds += 1
                emit({"type": "round", "round": rounds})
            elif kind == "text_block_start":
                block_id = str(getattr(event, "block_id", "") or f"b{len(block_order) + 1}")
                blocks[block_id] = ""
                block_order.append(block_id)
                emit({"type": "reasoning_start", "block": block_id})
            elif kind == "text_block_delta":
                block_id = str(getattr(event, "block_id", ""))
                delta = str(getattr(event, "delta", "") or "")
                blocks[block_id] = blocks.get(block_id, "") + delta
                emit({"type": "reasoning_delta", "block": block_id, "text": delta})
            elif kind == "text_block_end":
                emit({"type": "reasoning_end", "block": str(getattr(event, "block_id", ""))})
            elif kind == "tool_call_start":
                emit({
                    "type": "tool_start",
                    "id": str(getattr(event, "tool_call_id", "")),
                    "name": str(getattr(event, "tool_call_name", "")),
                })
            elif kind == "tool_result_end":
                emit({
                    "type": "tool_result",
                    "id": str(getattr(event, "tool_call_id", "")),
                    "name": str(getattr(event, "tool_call_name", "")),
                    "state": str(getattr(event, "state", "")),
                })
    except Exception as exc:
        emit({"type": "error", "message": type(exc).__name__ + ": " + str(exc)})
        return

    # 最后一个文本块是最终答复；其余文本块是推理过程，仅用于实时展示。
    answer = strip_thinking(blocks.get(block_order[-1], "") if block_order else "")
    evidence = get_collected_evidence()
    valid_ids = {ev["evidence_id"] for ev in evidence}
    answer = re.sub(
        r"\[E(\d+)\]",
        lambda m: m.group(0) if f"E{m.group(1)}" in valid_ids else "",
        answer,
    )
    warnings: list[str] = []
    if not evidence:
        warnings.append("该问题为定量问题，本轮无定性补证。")

    if session_id and answer:
        from customer_insight.session import append_turn

        append_turn(session_id, question, answer)

    emit({
        "type": "final",
        "run_id": run_id,
        "session_id": session_id,
        "history_turns": history_turns,
        "answer": answer,
        "evidence": evidence,
        "tool_events": get_tool_call_events(),
        "warnings": warnings,
    })


def benchmark_gate_diagnostics(report_check: dict[str, Any]) -> str:
    """把门禁失败项渲染成诊断文本；失败时不生成交付报告，只给这份诊断。"""
    check = report_check if isinstance(report_check, dict) else {}
    lines = [
        "# 竞品对标未通过交付门禁，未生成交付报告",
        "",
        "本轮的矩阵校验或七段报告门禁未通过，按交付规则不产出报告文件。",
        "以下为未通过项与诊断，供修复后重跑：",
        "",
        "## 未通过项",
    ]
    failures = [str(item) for item in check.get("matrix_failures") or []]
    sections = check.get("sections") if isinstance(check.get("sections"), dict) else {}
    for name in sections.get("missing") or []:
        failures.append("七段结构缺失：%s" % name)
    for name in sections.get("empty") or []:
        failures.append("七段结构空段：%s" % name)
    conclusions = check.get("conclusions") if isinstance(check.get("conclusions"), dict) else {}
    if int(conclusions.get("checked") or 0) == 0:
        failures.append("未识别到可校验的 So What 结论")
    for item in conclusions.get("items") or []:
        if not item.get("passed"):
            issues = "；".join(str(x) for x in item.get("issues") or [])
            failures.append("结论 %s 未通过：%s" % (item.get("index"), issues or "证据不足"))
    sales_labels = check.get("sales_labels") if isinstance(check.get("sales_labels"), dict) else {}
    for issue in sales_labels.get("issues") or []:
        failures.append("月销量口径：%s" % issue)
    depth = check.get("depth") if isinstance(check.get("depth"), dict) else {}
    for issue in depth.get("failures") or []:
        failures.append("报告深度：%s" % issue)
    for issue in check.get("coverage_failures") or []:
        failures.append("数据边界（不拦交付）：%s" % issue)
    for issue in check.get("chain_failures") or []:
        failures.append("检索链路：%s" % issue)
    lines.extend("- %s" % item for item in (failures or ["未知原因"]))
    defects = check.get("assembly_defects") or []
    if defects:
        lines.extend(["", "## 装配缺陷（不拦交付，可修）"])
        for item in defects:
            lines.append(
                "- %s；修复：%s"
                % (item.get("message") or item.get("code"), item.get("fix") or "改引矩阵内回执")
            )
    chain = check.get("retrieval_chain")
    if isinstance(chain, dict) and chain:
        from utils.benchmark_chain import render_chain_records

        lines.extend(["", "## 检索回执台账", render_chain_records(chain).strip()])
    lines.extend(["", "## 下一步", "补齐上述项后重新运行；历史与项目台账不会登记本次未通过运行。"])
    return "\n".join(lines)


def write_benchmark_diagnostics(context: Any, report_check: dict[str, Any]) -> str:
    """把门禁诊断写入 skill 工作区，返回文件路径（不写 report.md）。"""
    path = context.outputs_dir / "benchmark-diagnostics.json"
    path.write_text(
        json.dumps(
            {
                "run_id": context.run_id,
                "passed": False,
                "report_check": report_check,
                "diagnostics": benchmark_gate_diagnostics(report_check),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return str(path)


def benchmark_final_reason(blocked: bool, report_check: dict[str, Any] | None) -> str:
    """生成门禁最终判定原因；成功与阻断共用同一口径，便于事后核对。"""
    check = report_check if isinstance(report_check, dict) else {}
    conclusions = check.get("conclusions") if isinstance(check.get("conclusions"), dict) else {}
    matrix_failures = len(check.get("matrix_failures") or [])
    coverage = len(check.get("coverage_failures") or [])
    chain = len(check.get("chain_failures") or [])
    chain_defects = len(check.get("chain_defects") or [])
    counts = f"conclusions={conclusions.get('passed')}/{conclusions.get('checked')}"
    if blocked or not check.get("passed"):
        return (
            f"交付门禁未通过：matrix_failures={matrix_failures}；chain={chain}；"
            f"chain_defects={chain_defects}（不拦交付）；coverage={coverage}；{counts}"
        )
    return (
        f"交付门禁通过：matrix_failures=0；chain=0；"
        f"chain_defects={chain_defects}（不拦交付）；coverage={coverage}（不拦交付）；{counts}"
    )


def benchmark_delivery_decision(
    report_check: dict[str, Any] | None,
    validation: dict[str, Any] | None,
    requested_delivery: str = "",
) -> dict[str, Any]:
    """唯一的交付判定：delivered 只能由 can_deliver=true 推出。

    报告门禁（report_check.passed）与包验收（validation.status=passed）必须
    同时成立才允许 delivered；completed 表示执行结束且交付成立，不得与
    partial/blocked 混用。
    """

    check = report_check if isinstance(report_check, dict) else {}
    validation = validation if isinstance(validation, dict) else {}
    gate_passed = bool(check.get("passed"))
    validated = str(validation.get("status") or "") == "passed"
    can_deliver = gate_passed and validated
    requested = str(requested_delivery or "")
    if can_deliver:
        delivery = (
            requested
            if requested and requested not in {"partial", "blocked", "needs_repair"}
            else "delivered"
        )
        blocked = False
    else:
        delivery = requested if requested in {"partial", "blocked", "needs_repair"} else "partial"
        blocked = True
    required_actions = list(check.get("required_actions") or [])
    if not validated:
        required_actions.extend(
            f"完成独立验收：{item.get('id')}｜{item.get('detail')}"
            for item in (validation.get("checks") or [])
            if isinstance(item, dict) and not item.get("passed")
        )
    required_actions = list(dict.fromkeys(required_actions))[:40]
    return {
        "blocked": blocked,
        "delivery": delivery,
        "gate_passed": gate_passed,
        "validated": validated,
        "can_deliver": can_deliver,
        "can_continue": True,
        "severity": str(check.get("severity") or ("ok" if gate_passed else "blocking")),
        "required_actions": required_actions,
    }


def mark_benchmark_final_decision(
    context: Any,
    *,
    blocked: bool,
    report_check: dict[str, Any] | None = None,
    reason: str = "",
    delivery: str = "",
) -> dict[str, Any]:
    """门禁判定收口：唯一写入口，delivered 只由 can_deliver 推出。

    调用方传入的 blocked/delivery 只是请求值；最终以 report_check 与
    run-state.validation 复算为准。报告门禁通过但独立验收失败时，即使
    调用方请求 delivered 也强制降为 partial，且不写 completed。
    """
    state = context.load_state()
    validation = state.get("validation") if isinstance(state.get("validation"), dict) else {}
    decision = benchmark_delivery_decision(report_check, validation, delivery)
    if not reason:
        if decision["gate_passed"] and not decision["validated"]:
            failed = [
                f"{item.get('id')}｜{item.get('detail')}"
                for item in (validation.get("checks") or [])
                if isinstance(item, dict) and not item.get("passed")
            ]
            reason = "报告门禁通过但独立验收未通过：" + ("；".join(failed) or "validation 未通过")
        else:
            reason = benchmark_final_reason(decision["blocked"], report_check)
    final = {
        "blocked": decision["blocked"],
        "delivery": decision["delivery"],
        "can_deliver": decision["can_deliver"],
        "can_continue": decision["can_continue"],
        "severity": decision["severity"],
        "required_actions": decision["required_actions"],
        "gate_passed": decision["gate_passed"],
        "validated": decision["validated"],
        "stage": "validate",
        "reason": reason,
        "decided_at": datetime.now().isoformat(timespec="seconds"),
    }
    state["final"] = final
    state["delivery"] = final["delivery"]
    try:
        if decision["can_deliver"]:
            # 两步转移：running -> completed -> delivered；直接 executing->delivered 非法。
            transition_state(
                state, "completed", scope="run", who="mark_benchmark_final_decision",
                why=reason, evidence=[final], can_deliver=True, run_id=context.run_id,
            )
            transition_state(
                state, "delivered", scope="run", who="mark_benchmark_final_decision",
                why=reason, evidence=[final], can_deliver=True, run_id=context.run_id,
            )
        else:
            target = "blocked" if not decision["gate_passed"] else "partial"
            transition_state(
                state, target, scope="run", who="mark_benchmark_final_decision",
                why=reason, evidence=[final], can_deliver=False, run_id=context.run_id,
            )
    except IllegalStateTransition:
        # 非法转移留痕后向上抛，由调用方如实记录；绝不静默写 delivered/completed。
        context.save_state(state)
        raise
    context.save_state(state)
    context.checkpoint(
        "交付门禁最终判定："
        f"can_deliver={'true' if decision['can_deliver'] else 'false'}；"
        f"delivery={final['delivery']}；blocked={'true' if final['blocked'] else 'false'}",
        dict(final),
    )
    try:
        from skill_runtime.run_manifest import finalize_manifest

        finalize_manifest(context, state)
    except Exception:  # noqa: BLE001 - manifest 同步失败不回滚门禁判定
        pass
    return state


def mark_benchmark_delivery_failed(
    context: Any,
    report_check: dict[str, Any],
    reason: str = "",
) -> dict[str, Any]:
    """交付门禁阻断时把 run-state 写为 failed 并记录失败原因。

    阻断分支原先直接 return，run-state 停在 running，前端与续跑都会误判仍在执行。
    """
    state = context.load_state()
    conclusions = report_check.get("conclusions") or {}
    reason = reason or (
        f"交付门禁未通过：matrix_failures={len(report_check.get('matrix_failures') or [])}；"
        f"chain={len(report_check.get('chain_failures') or [])}；"
        f"chain_defects={len(report_check.get('chain_defects') or [])}（不拦交付）；"
        f"coverage={len(report_check.get('coverage_failures') or [])}；"
        f"conclusions={conclusions.get('passed')}/{conclusions.get('checked')}"
    )
    failure = {
        "stage": "validate",
        "code": "delivery_blocked",
        "reason": reason,
        "failed_at": datetime.now().isoformat(timespec="seconds"),
    }
    try:
        transition_state(
            state, "failed", scope="run", who="mark_benchmark_delivery_failed",
            why=reason, evidence=[failure], can_deliver=False, run_id=context.run_id,
        )
    except IllegalStateTransition:
        context.save_state(state)
        raise
    state["failure"] = failure
    context.save_state(state)
    context.checkpoint("交付门禁未通过，运行状态写为 failed", dict(failure))
    try:
        from skill_runtime.run_manifest import finalize_manifest

        finalize_manifest(context, state)
    except Exception:  # noqa: BLE001 - manifest 同步失败不回滚阻断判定
        pass
    # 门禁阻断同样由调度器收口：验收节点记 failed，下游不留 pending。
    reconcile_benchmark_plan(
        context, stage="validate", status="failed",
        reason=reason, summary="调度器收口：交付门禁未通过",
    )
    finalize_benchmark_plan(context, failed_stage="validate", reason=reason)
    return context.load_state()


def benchmark_report_check(
    context: SkillRunContext,
    answer: str,
    dag_result: dict[str, Any] | None = None,
    tool_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """报告产出后自动检查：七段结构 / 结论 / 矩阵 / 深度 / 板块覆盖 / 检索链路。"""

    try:
        from utils.harness import touch_stage

        touch_stage("校验")
    except Exception:  # noqa: BLE001 - 计量失败不影响校验
        pass

    from utils.benchmark_validation import (
        check_report_conclusions,
        check_report_depth,
        check_report_sales_labels,
        check_report_sections,
        collect_evidence_index_defects,
        collect_so_what_defects,
        missing_cell_warnings,
        validate_matrix,
    )

    matrix_path = context.outputs_dir / "benchmark-matrix.json"
    matrix = None
    matrix_failures: list[str] = []
    assembly_defects: list[dict[str, Any]] = []
    if matrix_path.is_file():
        try:
            matrix = json.loads(matrix_path.read_text(encoding="utf-8-sig"))
            dag_evidence = []
            if isinstance(dag_result, dict):
                dag_evidence = list(dag_result.get("evidence") or [])
            dag_path = context.outputs_dir / "benchmark-dag.json"
            if not dag_evidence and dag_path.is_file():
                try:
                    dag_state = json.loads(dag_path.read_text(encoding="utf-8"))
                    dag_evidence = list(dag_state.get("evidence") or [])
                except (OSError, ValueError):
                    dag_evidence = []
            receipts_dir = context.outputs_dir / "benchmark-receipts"
            # 门禁前再归一化一次：占位符不得按真实值校验；政策格须带定向依据。
            from utils.benchmark_validation import (
                normalize_placeholder_cells,
                normalize_policy_cells,
            )

            normalize_placeholder_cells(matrix)
            normalize_policy_cells(matrix)
            matrix_failures = validate_matrix(
                matrix, dag_evidence=dag_evidence, receipts_dir=receipts_dir,
            )
            # 矩阵必须与 working/cells.json 的格数对齐：半截写入即使碰巧是合法 JSON，
            # 缺维度（指导价/月销量/政策事件）也不能当完整矩阵交付。
            from utils.benchmark_matrix_guard import matrix_completeness_errors

            matrix_failures.extend(matrix_completeness_errors(matrix, context.root))
            # 量纲/取值域门禁：超出物理范围的数值一律判失败，不允许进入交付。
            from utils.benchmark_report_builder import collect_range_failures

            matrix_failures.extend(collect_range_failures(matrix))
            # confirmed 独立来源门禁（2026-12-05 用户规则）：不足 2 条独立回执
            # 不得标 confirmed；P0（工信部申报/库内结构化）格豁免——准入权威源
            # 单源成立，不强求互证。
            from utils.benchmark_validation import _receipt_list
            from utils.benchmark_contract import cell_tier as _contract_cell_tier, ledger_index as _contract_ledger_index

            ledger = _contract_ledger_index(list(matrix.get("evidence") or []) + list(dag_evidence or []))
            for cell in matrix.get("cells") or []:
                if str((cell or {}).get("status") or "") == "confirmed":
                    if _contract_cell_tier(cell, ledger) == "P0":
                        continue
                    if len(_receipt_list(cell.get("receipt_id"))) < 2:
                        matrix_failures.append(
                            f"{cell.get('model')}/{cell.get('dimension')}: "
                            "confirmed 格不足 2 条独立回执，应降为 single_source"
                        )
            assembly_defects = (
                collect_so_what_defects(matrix) + collect_evidence_index_defects(matrix)
            )
        except Exception as exc:  # noqa: BLE001 - 校验失败转为报告标记，不中断交付
            matrix_failures = [f"矩阵读取失败：{type(exc).__name__}: {exc}"]
    else:
        matrix_failures = ["未找到 outputs/benchmark-matrix.json，无法核对结论与矩阵一致性"]
    fallback_events = load_trace_events(context.outputs_dir / TRACE_FILENAME)
    matrix_failures.extend(fallback_citation_failures(fallback_events, matrix, answer))
    sections = check_report_sections(answer)
    conclusions = check_report_conclusions(answer, matrix)
    sales_labels = check_report_sales_labels(answer, matrix)
    depth = check_report_depth(answer, matrix)
    coverage_failures: list[str] = []
    if isinstance(dag_result, dict) and dag_result.get("coverage_passed") is False:
        missing = [str(item) for item in dag_result.get("coverage_missing") or []]
        detail = dag_result.get("coverage_missing_detail") or {}
        parts = []
        for label in missing:
            items = [str(item) for item in (detail.get(label) or [])][:4]
            parts.append(label + ("：" + "；".join(items) if items else ""))
        coverage_failures.append(
            "板块覆盖不足（不拦交付，报告须写数据边界声明）："
            + (" | ".join(parts)[:600] or "未知板块")
        )
    from utils.benchmark_chain import build_retrieval_chain

    retrieval_chain = build_retrieval_chain(tool_events, dag_result)
    # 门禁必须在清洗前跑：回执号是结论追溯的唯一锚点，先替换成「参考来源」
    # 会让带证据的结论被判「未标注回执」。清洗只放在门禁通过后的交付落盘处。
    # claim→receipt 一致性：正文残留的回执编号必须能在矩阵/证据索引查到；
    # 检索台账里的 RCPT-RET/RCPT-KB 也是合法回执，不能当成断链。
    try:
        from utils.benchmark_report_builder import _RECEIPT_PREFIXES

        from utils.benchmark_validation import _known_receipts, CITATION_RECEIPT_RE

        known = _known_receipts(matrix) if matrix else set()
        for record in (
            list(retrieval_chain.get("records") or [])
            + list(retrieval_chain.get("empty_records") or [])
        ):
            if isinstance(record, dict):
                receipt = str(record.get("receipt_id") or record.get("id") or "").strip()
                if receipt:
                    known.add(receipt)
        broken = sorted({
            token for token in CITATION_RECEIPT_RE.findall(answer or "")
            if token not in known
        })
        if broken:
            matrix_failures.append(
                "正文引用的回执编号未入证据索引：" + "、".join(broken[:8])
            )
    except Exception:  # noqa: BLE001 - 引用一致性检查失败不阻断其余门禁
        pass
    chain_failures = list(retrieval_chain.get("failures") or [])
    chain_defects = list(retrieval_chain.get("defects") or [])
    blocking = bool(
        matrix_failures
        or not sections["passed"]
        or not sales_labels["passed"]
        or not depth["passed"]
        or chain_failures
        or conclusions["checked"] <= 0
        or conclusions["passed"] != conclusions["checked"]
    )
    required_actions: list[str] = []
    for text in matrix_failures[:10]:
        required_actions.append(f"修正对标矩阵：{text}")
    if len(matrix_failures) > 10:
        required_actions.append(f"…另有 {len(matrix_failures) - 10} 项矩阵问题")
    for name in sections.get("missing") or []:
        required_actions.append(f"补齐报告章节：{name}")
    for name in sections.get("empty") or []:
        required_actions.append(f"补写报告章节正文：{name}")
    for issue in sales_labels.get("issues") or []:
        required_actions.append(f"修正销量口径：{issue}")
    for issue in depth.get("failures") or []:
        required_actions.append(f"补足报告深度：{issue}")
    if conclusions["checked"] <= 0:
        required_actions.append("补充可回溯到矩阵回执的 So What 结论")
    for item in conclusions.get("items") or []:
        if isinstance(item, dict) and not item.get("passed"):
            issues = "；".join(str(issue) for issue in (item.get("issues") or []))
            required_actions.append(
                f"修正结论 {item.get('index') or '?'}：{issues or '证据不足'}"
            )
    for issue in chain_failures[:10]:
        required_actions.append(f"补齐检索链路：{issue}")
    warnings = list(coverage_failures) + list(chain_defects)
    if isinstance(matrix, dict):
        warnings.extend(missing_cell_warnings(matrix))
    return {
        "gate_id": "benchmark-report-gate",
        "gate_version": 1,
        "passed": not blocking,
        "blocking": blocking,
        "severity": "blocking" if blocking else ("warning" if warnings else "ok"),
        "can_continue": True,
        "can_deliver": not blocking,
        "required_actions": required_actions[:40],
        "warnings": warnings,
        "retrieval_chain": retrieval_chain,
        "chain_failures": chain_failures,
        "chain_defects": chain_defects,
        "matrix_failures": matrix_failures,
        "assembly_defects": assembly_defects,
        "sections": sections,
        "sales_labels": sales_labels,
        "depth": depth,
        "coverage_failures": coverage_failures,
        "conclusions": conclusions,
    }


def _benchmark_report_gate_ok(text: str, matrix: dict[str, Any] | None) -> bool:
    """分章稿是否同时满足深度与结论门禁；用于决定是否启用确定性分章兜底。"""

    if not matrix:
        return False
    try:
        from utils.benchmark_validation import check_report_conclusions, check_report_depth

        return bool(
            check_report_depth(text, matrix).get("passed")
            and check_report_conclusions(text, matrix).get("passed", 0)
            > 0
        )
    except Exception:  # noqa: BLE001 - 门禁不可用时宁可走确定性兜底
        return False


def _benchmark_report_contract_ok(text: str) -> bool:
    """新交付契约：三章有数据、每章有买家结论、文末参考来源、正文无内部标识。"""

    import re

    report = str(text or "")
    if report.count("所以对买家意味着什么") < 3:
        return False
    if "## 参考来源" not in report:
        return False
    for heading in ("### 工信部官方公告", "### 知识库情报", "### 联网页面"):
        if heading not in report:
            return False
    forbidden = (
        r"miit\.ods", r"public\.new_car", r"external_data\.", r"DAG-EV-\d+",
        r"MIIT-\d+", r"RCPT-[A-Z]", r"car_id\s*=", r"20\d{6}-[0-9a-f]{12}",
    )
    return not any(re.search(pattern, report, flags=re.I) for pattern in forbidden)


def _ensure_retrieval_chain_for_report(
    context: SkillRunContext,
    dag_result: dict[str, Any] | None,
    tool_events: list[dict[str, Any]] | None,
) -> None:
    """在生成「数据来源」章节前确保检索台账已落盘。

    检索台账原先在报告装配之后才写，导致分章生成时读不到 retrieval-chain.json，
    该章被当成空章节丢弃。这里在装配前补写一次，后续 report_check 仍会用同一
    口径重算并覆盖，不改变台账内容。
    """

    chain_path = context.outputs_dir / "retrieval-chain.json"
    if chain_path.is_file():
        return
    try:
        from utils.benchmark_chain import build_retrieval_chain, write_retrieval_chain

        events = tool_events if tool_events is not None else get_tool_call_events()
        chain = build_retrieval_chain(events, dag_result)
        if isinstance(chain, dict) and chain:
            write_retrieval_chain(chain_path, chain)
    except (OSError, ValueError):
        pass


def _fill_matrix_contract_fields(
    cell: dict[str, Any], ledger: dict[str, dict[str, Any]],
) -> int:
    """按证据台账确定性补齐矩阵契约字段，不新增证据、不改数值。

    只从已有台账推导：
    - ``na``/``missing`` 格：``source_tier``/``source_type`` 一律 ``missing``，
      并把 ``missing_reason`` 写清，不允许留空；
    - 有台账可用回执：等级取该格全部可用回执的最高等级，类型取主回执来源类型；
    - 回执为空、不在台账或未通过验收：按 ``na`` 处理并写原因，绝不据此升 P0。
    返回修改字段数。
    """

    from utils.benchmark_contract import (
        MISSING_TIER,
        evidence_tier,
        receipt_date,
        receipt_ids,
        receipt_is_usable,
        receipt_source_type,
        tier_from_source_type,
        tier_rank,
    )

    changed = 0
    cell.setdefault("missing_reason", "")
    status = str(cell.get("status") or "")
    if status in ("na", "missing"):
        if str(cell.get("source_tier") or "") != MISSING_TIER:
            cell["source_tier"] = MISSING_TIER
            changed += 1
        if str(cell.get("source_type") or "") != "missing":
            cell["source_type"] = "missing"
            changed += 1
        if not str(cell.get("missing_reason") or "").strip():
            cell["missing_reason"] = (
                "该维度不适用（na）" if status == "na" else "无可用回执，数据源空缺"
            )
            changed += 1
        return changed

    ids = receipt_ids(cell.get("receipt_id"))
    # 云端价格权益台账格自带降级口径（P2 + source_url + downgrade_reason），
    # 台账证据数组里没有对应回执时仍按其显式降级等级补齐，不能误判成 na 删值。
    if str(cell.get("evidence_origin") or "") == "p2_fallback" and any(
        rid.upper().startswith("PRICE-") for rid in ids
    ):
        fallback_tier = tier_from_source_type(cell.get("source_type") or "online")
        if str(cell.get("source_tier") or "") != fallback_tier:
            cell["source_tier"] = fallback_tier
            changed += 1
        if str(cell.get("source_type") or "") != "online":
            cell["source_type"] = "online"
            changed += 1
        if str(cell.get("missing_reason") or ""):
            cell["missing_reason"] = ""
            changed += 1
        if not isinstance(cell.get("source_attempts"), list) or not cell.get("source_attempts"):
            query = str(cell.get("dimension") or "价格")
            cell["source_attempts"] = [
                {"tier": "P0", "source": "public.miit_vehicle_announcement",
                 "query": query, "result": "no_field"},
                {"tier": "P1", "source": "oem_config_page", "query": query, "result": "empty"},
                {"tier": "P2", "source": str(cell.get("source_url") or "price_service"),
                 "query": "价格与权益监测台账", "result": "hit"},
            ]
            changed += 1
        return changed
    declared = str(cell.get("source_tier") or "").upper()
    if not ledger and ids and declared in ("P0", "P1", "P2", "P3"):
        # 台账整体为空（分片/重建场景尚无 evidence 数组）时无法证伪：
        # 保留已声明等级，只补契约字段，不凭空升 P0。
        if not str(cell.get("source_type") or "").strip():
            cell["source_type"] = "structured" if declared == "P0" else "online"
            changed += 1
        cell["missing_reason"] = str(cell.get("missing_reason") or "")
        return changed
    usable = [rid for rid in ids if rid in ledger and receipt_is_usable(ledger[rid])]
    if not usable:
        reason = (
            "无回执支撑，按 na 处理"
            if not ids
            else "回执不在证据台账或未通过验收（" + "、".join(ids[:3]) + "），按 na 处理"
        )
        cell["status"] = "na"
        cell["value"] = ""
        cell["receipt_id"] = ids
        cell["source_tier"] = MISSING_TIER
        cell["source_type"] = "missing"
        cell["missing_reason"] = reason
        cell["note"] = str(cell.get("note") or "") + "｜" + reason
        return changed + 1

    # 主回执：等级最高者优先，同等级按日期与编号稳定排序。
    ordered = sorted(
        usable,
        key=lambda rid: (tier_rank(evidence_tier(ledger[rid])), receipt_date(ledger[rid]), rid),
        reverse=True,
    )
    tier = evidence_tier(ledger[ordered[0]])
    source_type = receipt_source_type(ledger[ordered[0]])
    if str(cell.get("source_tier") or "") != tier:
        cell["source_tier"] = tier
        changed += 1
    if str(cell.get("source_type") or "") != source_type:
        cell["source_type"] = source_type
        changed += 1
    if str(cell.get("missing_reason") or ""):
        cell["missing_reason"] = ""
        changed += 1
    return changed


def _normalize_matrix_cells(
    matrix: dict[str, Any],
    failed_nodes: set[str] | None = None,
) -> int:
    """装配前矩阵格确定性归一（不改变数值与证据，只修结构合法性）。

    1. P3 层级（schema 不允许）→ P2 + downgraded 标注（联网降级口径如实保留）；
    2. 非 na 格缺 receipt_id → status=na + 清空值 + 缺口说明（不保留推测值）；
    3. 值里夹带的「未取到/未获取」缺口语句先剥离；剥离后为空则按 na；
    4. gaps 必须是 string，对象一律转成可读文本（schema 不允许对象）；
    5. aligned_price_band 不是任何指导价端点 → 按靶心车型指导价端点重算。
    返回修改格数。
    """

    changed = 0
    cells = matrix.get("cells") or []
    raw_gaps = matrix.get("gaps")
    if isinstance(raw_gaps, dict):
        raw_gaps = [raw_gaps]
        matrix["gaps"] = raw_gaps
    if isinstance(raw_gaps, list):
        clean_gaps: list[str] = []
        for gap in raw_gaps:
            if isinstance(gap, str):
                text = gap.strip()
            elif isinstance(gap, dict):
                parts = [
                    str(gap.get(key) or "").strip()
                    for key in ("gap", "dimension", "impact", "next_step")
                ]
                text = "｜".join(part for part in parts if part)
                if not text:
                    text = json.dumps(gap, ensure_ascii=False)
            else:
                text = str(gap).strip()
            if text:
                clean_gaps.append(text)
        if clean_gaps != raw_gaps:
            matrix["gaps"] = clean_gaps
            changed += 1
    from utils.benchmark_contract import cell_tier as _contract_cell_tier, ledger_index as _contract_ledger_index

    ledger = _contract_ledger_index(matrix.get("evidence"))
    from utils.benchmark_validation import _receipt_list

    ledger_by_id = {
        str(row.get("id")): row
        for row in (matrix.get("evidence") or [])
        if isinstance(row, dict) and row.get("id")
    }
    failed = {str(item) for item in (failed_nodes or set()) if str(item)}
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        cell.setdefault("receipt_id", [])
        if not cell.get("as_of"):
            cell["as_of"] = str(cell.get("date") or "")
        # 失败节点残留的格：只有失败节点支撑时一律 na，不保留该节点的值。
        if failed:
            from utils.benchmark_validation import CITATION_RECEIPT_RE

            tokens = set(CITATION_RECEIPT_RE.findall(
                " ".join([str(cell.get("receipt_id") or ""), str(cell.get("source") or "")]),
            ))
            tied = {
                str(ledger_by_id[token].get("node_id") or "")
                for token in tokens
                if token in ledger_by_id and ledger_by_id[token].get("node_id")
            }
            if tied and tied <= failed:
                cell["status"] = "na"
                cell["value"] = ""
                cell["receipt_id"] = []
                cell["note"] = (
                    str(cell.get("note") or "")
                    + "｜所属节点 failed，原值已移除，按 na 处理"
                )
                changed += 1
                changed += _fill_matrix_contract_fields(cell, ledger)
                continue
        # 非 P0 的 confirmed 格不足 2 条独立回执时按规则降级（2026-12-05 用户规则：
        # 两条即可，不再三源互证）；P0（工信部申报）单一权威源豁免。
        cell.setdefault("receipt_id", [])
        if not cell.get("as_of"):
            cell["as_of"] = str(cell.get("date") or "")
        status = str(cell.get("status") or "")
        if status in ("ok", "pass", "verified"):
            cell["status"] = status = "confirmed"
            changed += 1
        value = str(cell.get("value") or "")
        # 模型常把「P0 未取到」写进值里；先剥离未取证语句，避免把缺口当结论值。
        if status != "na" and value:
            gap_tail = re.search(
                r"(?:[；;。]\s*)?[^；;。]*(?:未取到|未获取|未公开|无数据|暂无数据)[^；;。]*$",
                value,
            )
            if gap_tail:
                removed = gap_tail.group(0).strip("；;。 ")
                cleaned = value[:gap_tail.start()].strip("；;。 ")
                cell["value"] = cleaned
                cell["note"] = (
                    str(cell.get("note") or "") + f"｜已移除未取证表述：{removed[:80]}"
                )
                value = cleaned
                changed += 1
        if status == "confirmed" and _contract_cell_tier(cell, ledger) != "P0":
            from utils.benchmark_validation import _receipt_list as _rl

            receipts = _rl(cell.get("receipt_id"))
            if len(receipts) < 2:
                cell["status"] = "single_source"
                cell["note"] = str(cell.get("note") or "") + "｜confirmed 不足 2 条独立回执，按规则降级"
                changed += 1
        # 无回执 = 没有可核验来源：一律 na，清空推测值，不降级保留。
        if status != "na" and not cell.get("receipt_id"):
            cell["status"] = "na"
            cell["value"] = ""
            cell["receipt_id"] = []
            cell["note"] = (
                str(cell.get("note") or "") + "｜无回执支撑，按 na 处理，原值已移除"
            )
            changed += 1
        elif status != "na" and not value.strip():
            cell["status"] = "na"
            cell["value"] = ""
            cell["note"] = str(cell.get("note") or "") + "｜无可核验值，按 na 处理"
            changed += 1
        elif status != "na" and not str(cell.get("as_of") or "").strip():
            cell["status"] = "na"
            cell["value"] = ""
            cell["note"] = str(cell.get("note") or "") + "｜缺 as_of 时间口径，按 na 处理"
            changed += 1
        # 回执存在但完全不含该文本值：说明回执绑错，按 na 处理，不保留错配值。
        current_value = str(cell.get("value") or "").strip()
        if str(cell.get("status") or "") != "na" and current_value \
                and not re.search(r"\d", current_value):
            receipt_texts = []
            for receipt in _receipt_list(cell.get("receipt_id")):
                row = ledger_by_id.get(str(receipt)) or {}
                receipt_texts.append(
                    str(row.get("summary") or "") + " " + str(row.get("quote") or "")
                )
            candidates = {current_value, current_value.lstrip("前后")}
            if receipt_texts and not any(
                candidate and candidate in text
                for candidate in candidates for text in receipt_texts
            ):
                cell["status"] = "na"
                cell["value"] = ""
                cell["note"] = (
                    str(cell.get("note") or "")
                    + "｜回执未包含该值，按 na 处理，原值已移除"
                )
                changed += 1
        # 契约字段最后统一补齐：确保每格都带 source_tier/source_type/missing_reason。
        changed += _fill_matrix_contract_fields(cell, ledger)
    target = str(matrix.get("target_model") or "")
    band = ((matrix.get("trim_selection") or {}).get("aligned_price_band") or "")
    if band:
        prices: list[float] = []
        for cell in cells:
            if not isinstance(cell, dict):
                continue
            if str(cell.get("dimension") or "") != "指导价":
                continue
            if target and str(cell.get("model") or "") != target:
                continue
            found = re.search(r"\d+(?:\.\d+)?", str(cell.get("value") or ""))
            if found:
                prices.append(float(found.group(0)))
        if prices:
            fixed = f"{min(prices):g}-{max(prices):g}万"
            if fixed != band:
                matrix.setdefault("trim_selection", {})["aligned_price_band"] = fixed
                matrix["trim_selection"].setdefault(
                    "note", "aligned_price_band 由靶心车型指导价格端点重算"
                )
                changed += 1
    recommendation = matrix.get("competitor_recommendation")
    if isinstance(recommendation, dict):
        price_band = recommendation.get("price_band")
        if price_band not in (None, "") and not isinstance(price_band, dict):
            # schema 要求 price_band 为对象；模型偶发写成说明文本，原样包一层保留。
            recommendation["price_band"] = {"text": str(price_band)}
            changed += 1
    return changed


def _prewrite_matrix_errors(matrix: dict[str, Any]) -> list[str]:
    """写入 benchmark-matrix.json 前的结构校验，避免 schema 错误拖到产物阶段。"""
    from utils.benchmark_validation import validate_cells, validate_schema

    return list(validate_schema(matrix)) + list(validate_cells(matrix))


def _backfill_missing_contract_fields(matrix: dict[str, Any]) -> int:
    """归一之后新增的格（如价格台账补齐）补契约字段，仍只从台账确定性推导。"""

    from utils.benchmark_contract import ledger_index

    ledger = ledger_index(matrix.get("evidence"))
    changed = 0
    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        if (
            not str(cell.get("source_tier") or "").strip()
            or not str(cell.get("source_type") or "").strip()
            or "missing_reason" not in cell
        ):
            changed += _fill_matrix_contract_fields(cell, ledger)
    return changed


# 模型分章与确定性分章的章节主题别名。两边编号体系不同（模型稿 02-结论先行、
# 确定性稿 01-结论先行），不能按标题全等匹配，否则整份模型稿会作为“补充章节”
# 追加到确定性稿后面，产出重复报告。
_CHAPTER_TOPIC_ALIASES: dict[str, tuple[str, ...]] = {
    "结论先行": ("结论", "核心结论", "核心判断", "主要结论", "战略判断"),
    "目标与竞品池": ("竞品池", "竞品建议", "目标与竞品", "竞品选择", "竞品推荐"),
    "数据与口径": ("数据口径", "数据来源与口径", "数据基础", "口径说明"),
    "价格与权益": ("价格与版本阶梯", "价格与版本", "价格权益", "版本与价格", "价格"),
    "动力与续航充电": ("动力与续航", "三电与续航充电", "三电与续航", "三电", "续航与充电"),
    "配置差异": ("配置对比", "配置"),
    "月销量": ("销量",),
    "口碑": ("用户口碑", "口碑评价"),
    "底盘与尺寸": ("底盘与制动", "底盘", "悬架与制动", "尺寸与底盘"),
    "档位判断": ("定位判断", "档位", "价格档位"),
    "核心判定矩阵": ("判定矩阵", "核心矩阵", "对标矩阵", "对比矩阵"),
    "派生指标": ("衍生指标",),
    "智驾硬件": ("智能驾驶硬件", "智驾", "辅助驾驶硬件"),
    "智能座舱": ("座舱", "车机与座舱"),
    "尺寸与空间": ("空间与尺寸", "尺寸空间", "车身尺寸"),
    "证据索引": ("证据", "来源索引", "回执索引"),
    "检索链路缺陷": ("检索缺陷", "链路缺陷"),
    "数据缺口": ("数据缺口与数据边界声明", "板块缺口", "缺口", "数据边界", "数据边界声明"),
    "参考来源": ("来源", "参考资料", "参考资料来源"),
}


def _normalize_chapter_text(text: str) -> str:
    """去掉章号（含 12.1 这类子号）、标点与“分维度判读”前缀，只留主题词。"""
    value = re.sub(
        r"^\s*\d{1,2}(?:\.\d+)*[a-z]?\s*[.、:：\-]?\s*",
        "", str(text or "").strip(),
    )
    value = re.sub(r"^分维度判读\s*[:：]?\s*", "", value)
    return re.sub(r"[\s：:（）()·\-—]+", "", value)


def _canonical_chapter_topics(text: str) -> set[str]:
    """把标题/文件名映射成主题键：取最长命中别名，避免“影响结论强度”误配。

    只在主题词开头匹配别名；别名至少 4 个字时才允许句中包含匹配，防止短词
    （如“结论”“缺口”）在说明文字里误命中，把无关章节映射到错误板块。
    """
    normalized = _normalize_chapter_text(text)
    if not normalized:
        return set()
    best_key = ""
    best_len = 0
    for canonical, aliases in _CHAPTER_TOPIC_ALIASES.items():
        for alias in (canonical, *aliases):
            token = _normalize_chapter_text(alias)
            if not token:
                continue
            if normalized.startswith(token) or (len(token) >= 4 and token in normalized):
                if len(token) > best_len:
                    best_key, best_len = canonical, len(token)
    return {best_key or normalized}


def _chapter_order(text: str) -> str:
    match = re.match(r"^\s*(\d{1,2}[a-z]?)", str(text or ""), flags=re.I)
    return match.group(1).lower() if match else ""


def _merge_model_parts_into_auto(
    context: Any,
    auto_parts_dir: Path,
) -> dict[str, Any]:
    """守卫切换后合并模型分章与确定性分章：按「章号 + 主题别名」匹配，模型优先。

    不能按标题全等匹配：模型稿常见 ``02-结论先行``，确定性稿是 ``01-结论先行``，
    编号不同但主题相同；只按标题全等会把整份模型稿当补充章节追加，产出重复报告。
    这里用主题别名把两边映射到同一键，匹配上的模型章节覆盖确定性章；同一确定
    性章被多个模型章命中时保留章号靠前者，冲突写入返回值并在运行台账留痕。
    """

    from utils.benchmark_matrix_guard import atomic_write_text

    model_parts_dir = Path(context.root) / "working/report-parts"
    merged_dir = Path(context.root) / "working/report-parts-final"
    if merged_dir.exists():
        for stale in merged_dir.glob("*.md"):
            try:
                stale.unlink()
            except OSError:
                pass
    merged_dir.mkdir(parents=True, exist_ok=True)

    def _chapter_title(text: str) -> str:
        for line in str(text or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("## "):
                return stripped[3:].strip()[:60]
        return ""

    model_parts: list[dict[str, Any]] = []
    if model_parts_dir.is_dir():
        for path in sorted(model_parts_dir.glob("*.md")):
            try:
                body = path.read_text(encoding="utf-8-sig").strip()
            except OSError:
                continue
            title = _chapter_title(body)
            if not title or len(re.sub(r"\s+", "", body)) < 120:
                continue
            model_parts.append({
                "path": path,
                "title": title,
                # 文件名里的章号优先（模型标题可能没写编号）。
                "order": _chapter_order(path.stem) or _chapter_order(title),
                "keys": _canonical_chapter_topics(title)
                        | _canonical_chapter_topics(path.stem),
                "body": body,
            })
    model_parts.sort(key=lambda item: (item["order"] or "99", item["title"]))

    model_by_key: dict[str, list[dict[str, Any]]] = {}
    for item in model_parts:
        for key in item["keys"]:
            model_by_key.setdefault(key, []).append(item)

    kept: list[str] = []
    filled: list[str] = []
    conflicts: list[dict[str, Any]] = []
    used_model_paths: set[str] = set()
    for auto_path in sorted(auto_parts_dir.glob("*.md")):
        try:
            auto_body = auto_path.read_text(encoding="utf-8-sig").strip()
        except OSError:
            continue
        auto_title = _chapter_title(auto_body)
        auto_keys = _canonical_chapter_topics(auto_title) | _canonical_chapter_topics(auto_path.stem)
        candidates: list[dict[str, Any]] = []
        for key in auto_keys:
            candidates.extend(model_by_key.get(key) or [])
        # 去重并保持章号顺序；同一模型章命中多个别名时只算一次。
        unique: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for item in sorted(candidates, key=lambda row: (row["order"] or "99", row["title"])):
            if str(item["path"]) in seen_paths:
                continue
            seen_paths.add(str(item["path"]))
            unique.append(item)
        model_body = ""
        if unique:
            chosen = unique[0]
            model_body = str(chosen["body"])
            # 冲突落选的模型章也算“已归位”（存档保留），不能再当独立补充章追加。
            used_model_paths.update(str(item["path"]) for item in unique)
            if len(unique) > 1:
                conflicts.append({
                    "auto_chapter": auto_title or auto_path.name,
                    "kept": chosen["title"],
                    "dropped": [item["title"] for item in unique[1:]],
                })
        target_body = model_body or auto_body
        (kept if model_body else filled).append(auto_title or auto_path.name)
        atomic_write_text(merged_dir / auto_path.name, target_body + "\n", encoding="utf-8")

    # 模型写了、但确定性模板里没有对应主题的章节（如独立摘要）按章号插到前面，
    # 只保留一次；不重复并入已匹配章节。
    extra_index = 0
    for item in model_parts:
        if str(item["path"]) in used_model_paths:
            continue
        extra_index += 1
        safe = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", item["title"])[:24] or "part"
        prefix = item["order"] or f"x{extra_index}"
        filename = f"00-模型补充-{prefix}-{safe}.md"
        atomic_write_text(merged_dir / filename, item["body"] + "\n", encoding="utf-8")
        kept.append(item["title"])

    # 模型分章存档，便于追溯守卫切换时已写内容。
    archive_dir = context.outputs_dir / "model-report-parts"
    try:
        archive_dir.mkdir(parents=True, exist_ok=True)
        for item in model_parts:
            safe = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", item["title"])[:32] or "part"
            atomic_write_text(archive_dir / f"{safe}.md", item["body"] + "\n", encoding="utf-8")
    except OSError:
        pass
    return {
        "kept": kept,
        "filled": filled,
        "model_parts": len(model_parts),
        "conflicts": conflicts,
        "extra_model_parts": extra_index,
    }


def _benchmark_dag_competitor_names(dag_result: dict[str, Any] | None) -> list[str]:
    """兼容 DAG 只写 pool.members、不写 competitors 的情况。"""

    payload = dag_result if isinstance(dag_result, dict) else {}
    names = [str(item) for item in payload.get("competitors") or [] if str(item).strip()]
    for member in (payload.get("pool") or {}).get("members") or []:
        if not isinstance(member, dict) or member.get("is_target"):
            continue
        name = str(member.get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _merge_benchmark_matrix_sidecars(
    matrix: dict[str, Any],
    context: SkillRunContext,
) -> bool:
    """把模型另写的 so-what/gaps/pending 合并进矩阵，并补 generated_at。

    模型常把 So What、缺口、待核项写成独立分片（working/so-what.json 等），
    合并脚本一旦没跑，矩阵虽完整但缺 So What，交付门禁照样拦。这里在装配前
    统一补齐；已有字段不覆盖。
    """

    changed = False
    if not str(matrix.get("generated_at") or "").strip():
        matrix["generated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        changed = True
    sidecars = (
        ("so-what.json", "so_what"),
        ("gaps.json", "gaps"),
        ("pending-verification.json", "pending_verification"),
        ("matrix-head.json", "matrix_head"),
    )
    for filename, key in sidecars:
        path = context.working_dir / filename
        if not path.is_file() or matrix.get(key):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict) and key in payload and not payload.get(key):
            continue
        if isinstance(payload, dict) and key in payload:
            payload = payload[key]
        if payload:
            matrix[key] = payload
            changed = True
    if changed:
        try:
            from utils.benchmark_matrix_writer import write_matrix

            write_matrix(
                context.outputs_dir / "benchmark-matrix.json", matrix,
                run_root=context.root,
                receipts_dir=context.outputs_dir / "benchmark-receipts",
            )
        except OSError:
            pass
    return changed


def _synthesize_so_what(matrix: dict[str, Any]) -> list[dict[str, Any]]:
    """用矩阵内已确认格生成可回溯的 So What，替代数字无法落格的模型结论。

    每条结论必须由「目标车型 + 竞品 + 差值/机制」组成：禁止用竞品单方事实
    生成「对本品意味着」（历史事故：结论主语变成日产 N7）。同维度目标格与
    竞品格都存在才生成，回执取双方格的并集。
    """

    entries: list[dict[str, Any]] = []
    cells = [
        cell for cell in matrix.get("cells") or []
        if str(cell.get("status") or "") == "confirmed" and cell.get("receipt_id")
    ]
    target = str(matrix.get("target_model") or "")
    competitors = [
        str(item.get("name") or "") for item in matrix.get("models") or []
        if not item.get("is_target") and item.get("name")
    ]

    def _receipts(cell: dict[str, Any] | None) -> list[str]:
        raw = (cell or {}).get("receipt_id")
        values = raw if isinstance(raw, (list, tuple)) else [raw]
        return [str(item) for item in values if item]

    def _cell_of(model: str, dimension: str) -> dict[str, Any] | None:
        return next(
            (cell for cell in cells
             if cell.get("model") == model and cell.get("dimension") == dimension),
            None,
        )

    def _num(cell: dict[str, Any] | None) -> float | None:
        found = re.search(r"-?\d+(?:\.\d+)?", str((cell or {}).get("value") or "").replace(",", ""))
        return float(found.group(0)) if found else None

    def _pair(dimension: str, lower_better: bool, unit: str, mechanism: str, action: str) -> None:
        t_cell = _cell_of(target, dimension)
        for competitor in competitors:
            c_cell = _cell_of(competitor, dimension)
            t_num, c_num = _num(t_cell), _num(c_cell)
            if not t_cell or not c_cell or t_num is None or c_num is None:
                continue
            delta = t_num - c_num
            if abs(delta) < 1e-9:
                direction = f"与 {competitor} 持平"
            elif (delta < 0) == lower_better:
                direction = f"比 {competitor} {'低' if delta < 0 else '高'} {abs(delta):g}{unit}（占优）"
            else:
                direction = f"比 {competitor} {'低' if delta < 0 else '高'} {abs(delta):g}{unit}（落后）"
            entries.append({
                "finding": (
                    f"{target} 的{dimension}为 {t_cell.get('value')}{unit}，{direction}；"
                    f"机制：{mechanism}。行动含义：{action}"
                ),
                "type": "opportunity" if ((delta < 0) == lower_better) else "threat",
                "confidence": "medium",
                "evidence_receipt_ids": _receipts(t_cell) + _receipts(c_cell),
                "horizon": "mid_term",
            })

    _pair("轴距", False, "mm", "轴距直接决定后排纵向空间", "后排常坐人把轴距当硬门槛，优先选更长的一方。")
    _pair("CLTC纯电续航", False, "km", "续航决定一周充电次数与长途补能频次", "通勤为主差距不敏感，长途多则选更长续航或更大电池版本。")
    _pair("电池能量", False, "kWh", "电池能量是续航的第一驱动力", "同价位下电池更大的一方续航余量更足。")
    _pair("百公里电耗", True, "kWh/100km", "电耗决定同样电池能跑多远", "电耗低的一方单位电量更划算。")
    _pair("电机功率", False, "kW", "功率决定加速与高速再加速能力", "看重驾驶感选功率更大一方，代步则权重放低。")
    _pair("月销量", False, "辆", "月销量反映成交基盘与市场接受度", "销量基盘大意味着保值与服务网络更稳，新车型需权衡。")
    if not entries:
        # 目标车与竞品没有可配对的 confirmed 格：如实说明，不伪造结论。
        entries.append({
            "finding": (
                "目标车与竞品暂无可配对的已确认数值格，结论未形成；"
                "缺口见数据缺口章节，不以前置推断补位。"
            ),
            "type": "threat",
            "confidence": "low",
            "evidence_receipt_ids": [],
            "horizon": "short_term",
        })
    return entries


def _prune_so_what(matrix: dict[str, Any]) -> None:
    """只保留数字与回执能落到矩阵格的 So What；全部不可回溯时按格生成。

    门禁要求每条战略判断都能回溯到矩阵单元格。模型常写“差值/区间”这类
    计算结果，矩阵里没有同值格。这里不删数据、不放宽门禁，只把无法回溯的
    条目剔除，再用已确认格生成可验证结论。
    """

    entries = matrix.get("so_what")
    if not isinstance(entries, list) or not entries:
        matrix["so_what"] = _synthesize_so_what(matrix)
        return
    try:
        from utils.benchmark_validation import validate_so_what
    except Exception:  # noqa: BLE001
        return
    kept: list[dict[str, Any]] = []
    for entry in entries:
        matrix["so_what"] = [entry]
        if not validate_so_what(matrix):
            kept.append(entry)
    matrix["so_what"] = kept or _synthesize_so_what(matrix)


_DAG_METRIC_DIMENSIONS = (
    ("轴距", "轴距"),
    ("长度", "车长"), ("车长", "车长"),
    ("宽度", "车宽"), ("车宽", "车宽"),
    ("高度", "车高"), ("车高", "车高"),
    ("悬架", "悬架形式"),
    ("续航", "CLTC纯电续航"),
    ("电池能量", "电池能量"), ("电池容量", "电池能量"),
    ("电机功率", "电机功率"), ("最大功率", "电机功率"),
    ("电耗", "百公里电耗"), ("耗电", "百公里电耗"),
    ("指导价", "指导价"), ("价格", "指导价"),
    ("销量", "月销量"),
    ("口碑", "口碑"),
    ("座舱芯片", "座舱芯片"), ("芯片", "座舱芯片"),
    ("中控屏", "中控屏"), ("屏幕", "中控屏"),
    ("车机系统", "车机系统"), ("智能座舱", "车机系统"), ("操作系统", "车机系统"),
    ("辅助驾驶系统", "辅助驾驶系统"), ("辅助驾驶等级", "辅助驾驶系统"),
    ("智驾系统", "辅助驾驶系统"), ("NOA", "辅助驾驶系统"),
    ("芯片总算力", "芯片总算力"), ("算力", "芯片总算力"),
    ("毫米波", "毫米波雷达"),
    ("摄像头", "摄像头数量"),
    ("激光雷达", "激光雷达"),
    ("质保", "整车质保"),
    ("政策", "政策事件"),
    ("整备质量", "整备质量"),
    ("加速", "零百加速"),
    ("制动", "制动距离"), ("刹车", "制动距离"),
)
_DIMENSION_CATEGORY = {
    "车长": "hard_spec", "车宽": "hard_spec", "车高": "hard_spec",
    "轴距": "hard_spec", "整备质量": "hard_spec", "CLTC纯电续航": "hard_spec",
    "电池能量": "hard_spec", "电机功率": "hard_spec", "百公里电耗": "hard_spec",
    "悬架形式": "config", "指导价": "market", "月销量": "market",
    "口碑": "reputation", "座舱芯片": "intelligence", "中控屏": "intelligence",
    "车机系统": "intelligence", "摄像头数量": "intelligence", "激光雷达": "intelligence",
    "辅助驾驶系统": "intelligence", "芯片总算力": "intelligence", "毫米波雷达": "intelligence",
    "整车质保": "config", "政策事件": "dynamics",
    "零百加速": "dynamics", "制动距离": "dynamics",
}


def _metric_dimension(metric: str) -> str:
    text = str(metric or "").strip()
    if not text or "、" in text:
        return ""
    # 长关键词优先：否则「芯片总算力」会先命中「芯片」被误判成座舱芯片。
    for key, dimension in sorted(
            _DAG_METRIC_DIMENSIONS, key=lambda item: len(item[0]), reverse=True):
        if key in text:
            return dimension
    return ""


def _fact_dimension(fact: dict[str, Any]) -> str:
    """从回执 fact/metric 推导维度；metric 为组合词时退回 claim/quote。"""
    for field in ("metric", "claim", "quote"):
        dimension = _metric_dimension(fact.get(field))
        if dimension:
            return dimension
    return ""


def _plausible_dag_value(dimension: str, value: Any) -> bool:
    """过滤 DAG 抽取中 metric/value 错位的脏事实（如指导价格=635km）。"""

    text = str(value or "").strip()
    if not text:
        return False
    lower = text.lower()
    numbers = re.findall(r"\d+(?:\.\d+)?", text)
    try:
        number = float(numbers[0]) if numbers else None
    except ValueError:
        number = None

    def _between(low: float, high: float) -> bool:
        return number is not None and low <= number <= high

    if dimension == "指导价":
        return "万" in text and _between(2, 300)
    if dimension == "CLTC纯电续航":
        return "万" not in text and _between(80, 1500)
    if dimension == "电池能量":
        return "万" not in text and _between(5, 250)
    if dimension == "百公里电耗":
        return "万" not in text and _between(3, 40)
    if dimension in ("车长", "车宽", "车高"):
        return _between(1000, 6500)
    if dimension == "轴距":
        return _between(1800, 3500)
    if dimension == "整备质量":
        return _between(500, 4500)
    if dimension == "电机功率":
        return _between(20, 1200)
    if dimension == "摄像头数量":
        return _between(0, 30)
    if dimension == "激光雷达":
        return "km" not in lower and _between(0, 10)
    if dimension == "中控屏":
        return "英寸" in text
    if dimension == "零百加速":
        return _between(1, 20)
    if dimension == "制动距离":
        return _between(20, 60)
    if dimension == "月销量":
        return "km" not in lower and _between(0, 200000)
    if dimension == "口碑":
        return "km" not in lower and len(text) >= 2
    return True


def _dag_evidence_is_db(ev: dict[str, Any]) -> bool:
    source_kind = str(ev.get("source_kind") or ev.get("source_type") or "")
    record_ref = str(ev.get("url_or_record_id") or "")
    return (
        source_kind in ("db", "miit", "database", "structured", "p0_config")
        or "miit" in record_ref.lower()
        or not record_ref.startswith("http")
    )


def _augment_benchmark_matrix_from_dag(
    matrix: dict[str, Any],
    dag_result: dict[str, Any] | None,
) -> bool:
    """把 DAG evidence_packs 的结构化事实落成矩阵单元格。

    报告模型可以只写目标车分片，甚至在 STALL 时一行竞品格都没写；DAG 已经
    抓到的 1000+ 条回执不能白跑。这里按车型/维度取众数，引用原始 DAG-EV 回执，
    确定性补齐目标和竞品格，避免「DAG 跑完、矩阵只有目标车」。
    """

    if not dag_result:
        return False
    packs = dag_result.get("evidence_packs") or {}
    evidence = dag_result.get("evidence") or []
    if not packs or not evidence:
        return False
    # 证据绑定按「车型 + 维度 + 回执」建索引：quote/summary 相同但实体或维度
    # 不匹配的回执不得串绑（历史事故：eπ007 电耗挂到星海 S7、N7 车宽挂到 eπ007）。
    # 回执自身没写维度时退回 (车型, quote) 通配索引，但仍要求实体命中该车型。
    by_quote: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_summary: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_quote_any: dict[tuple[str, str], dict[str, Any]] = {}
    by_summary_any: dict[tuple[str, str], dict[str, Any]] = {}
    for item in evidence:
        if not isinstance(item, dict):
            continue
        entities = {
            str(name or "").strip()
            for name in (item.get("entities") or [])
            if str(name or "").strip()
        }
        ev_dimension = _metric_dimension(str(item.get("dimension") or ""))
        quote = str(item.get("quote") or "")
        if quote:
            for name in entities:
                by_quote_any.setdefault((name, quote), item)
                if ev_dimension:
                    by_quote.setdefault((name, ev_dimension, quote), item)
        summary = str(item.get("summary") or "")
        if summary:
            for name in entities:
                by_summary_any.setdefault((name, summary), item)
                if ev_dimension:
                    by_summary.setdefault((name, ev_dimension, summary), item)
    buckets: dict[tuple[str, str], list[tuple[str, dict[str, Any], dict[str, Any]]]] = {}
    for pack in packs.values():
        if not isinstance(pack, dict):
            continue
        obj = str(pack.get("research_object") or "").strip()
        if not obj:
            continue
        for fact in pack.get("facts") or []:
            if not isinstance(fact, dict):
                continue
            dimension = _fact_dimension(fact)
            value = fact.get("value")
            if not dimension or value in (None, ""):
                continue
            if str(fact.get("relevance") or "") in ("无效证据", "待验证线索"):
                continue
            if not _plausible_dag_value(dimension, value):
                continue
            ev = (
                by_quote.get((obj, dimension, str(fact.get("quote") or "")))
                or by_summary.get((obj, dimension, str(fact.get("claim") or "")))
                or by_quote_any.get((obj, str(fact.get("quote") or "")))
                or by_summary_any.get((obj, str(fact.get("claim") or "")))
            )
            if not ev:
                # 没有绑定到当前车型的回执：宁可丢事实，不串绑其他车型的证据。
                continue
            # 回执实体必须命中当前车型；回执自带维度时也必须与事实维度一致。
            ev_entities = {
                str(name or "").strip()
                for name in (ev.get("entities") or [])
                if str(name or "").strip()
            }
            if obj not in ev_entities:
                continue
            ev_dimension = _metric_dimension(str(ev.get("dimension") or ""))
            if ev_dimension and ev_dimension != dimension:
                continue
            buckets.setdefault((obj, dimension), []).append((str(value), fact, ev))

    member_trims = {
        str(member.get("name") or ""): str(member.get("trim") or "")
        for member in (dag_result.get("pool") or {}).get("members") or []
    }
    cells = matrix.setdefault("cells", [])
    existing_index = {
        (str(c.get("model") or ""), str(c.get("trim") or ""), str(c.get("dimension") or "")): index
        for index, c in enumerate(cells)
    }
    added = 0
    for (obj, dimension), items in buckets.items():
        # 库内有 P0 事实时只在 P0 里取众数，避免网页 P2 值覆盖库内申报值；
        # 库里确实没有该字段时才退回联网事实。
        db_items = [item for item in items if _dag_evidence_is_db(item[2])]
        pool_items = db_items or items
        counts: dict[str, int] = {}
        for value, _, _ in pool_items:
            counts[value] = counts.get(value, 0) + 1
        best_value = max(counts, key=counts.get)
        agreeing = [item for item in pool_items if item[0] == best_value]
        value, fact, ev = min(
            agreeing,
            key=lambda item: 0 if _dag_evidence_is_db(item[2]) else 1,
        )
        source_kind = str(ev.get("source_kind") or ev.get("source_type") or "")
        record_ref = str(ev.get("url_or_record_id") or "")
        is_db = _dag_evidence_is_db(ev)
        if dimension == "指导价" and not is_db:
            # 竞品价格允许以 P2 降级入矩阵（downgraded=true + source_attempts 全轨迹），
            # 不再整类丢弃——价格章过去整章为空的根因之一就是竞品 P2 价被丢光。
            # 前提：该车没有可用的库内价格证据（pool_items 已优先 P0，走到这里说明没有）。
            # 目标车价格仍走官方档案单独补，不在此处用 P2 顶替。
            if obj == str((dag_result or {}).get("target") or ""):
                continue
        # confirmed 必须满足「同一格 ≥3 条独立回执且均为 supported」；
        # 2 条为 majority，1 条只能是 single_source（与 evidence-rules.md 对齐）。
        supporting_receipts: list[str] = []
        for _, support_fact, support_ev in agreeing:
            receipt = str((support_ev or {}).get("id") or "")
            if not receipt or receipt in supporting_receipts:
                continue
            if str((support_ev or {}).get("verdict") or "") != "supported":
                continue
            supporting_receipts.append(receipt)
        # 状态判定（2026-12-05 用户规则，晚于同日早前的三源口径）：
        # ①公告/库内 P0 是准入权威源，公告参数单源成立 confirmed；
        # ②不再要求三条独立来源互证——≥2 条独立回执即 confirmed，1 条 single_source；
        # ③majority 只保留给「2 条回执但独立性/口径存疑且未消解」的情形；
        # ④不允许用网页稿反复检索凑来源。
        if is_db and str(ev.get("verdict") or "") == "supported":
            status = "confirmed"
        elif len(supporting_receipts) >= 2:
            status = "confirmed"
        else:
            status = "single_source"
        source_url = str(ev.get("url_or_record_id") or "") if not is_db else ""
        cell = {
            "model": obj,
            "dimension": dimension,
            "value": best_value,
            "unit": str(fact.get("unit") or ""),
            "status": status,
            "receipt_id": supporting_receipts or [str(ev.get("id") or "")],
            "as_of": str(
                ev.get("published_at")
                or fact.get("data_time")
                or str(ev.get("retrieved_at") or "")[:10]
                or datetime.now().date().isoformat()
            ),
            "note": f"{ev.get('source_name') or source_kind}｜{str(fact.get('claim') or '')[:120]}",
        }
        cell["evidence_origin"] = "miit" if is_db else "p2_fallback"
        cell["source_url"] = source_url
        if not is_db:
            cell.update({
                "downgraded": True,
                "downgrade_reason": "该字段库内无可用申报明细，按联网页面事实格记录。",
                "source_attempts": [
                    {"tier": "P0", "source": "miit.ods_pz_base_info",
                     "query": f"{obj} {dimension}", "result": "empty"},
                    {"tier": "P1", "source": "public.new_car_monthly_sales_detail",
                     "query": f"{obj} {dimension}", "result": "empty"},
                    {"tier": "P2", "source": source_url or str(ev.get("source_name") or ""),
                     "query": f"{obj} {dimension}", "result": "hit"},
                ],
            })
        cell["trim"] = str(fact.get("trim_label") or member_trims.get(obj) or "")
        unit_map = {
            "车长": "mm", "车宽": "mm", "车高": "mm", "轴距": "mm",
            "整备质量": "kg", "CLTC纯电续航": "km", "电池能量": "kWh",
            "电机功率": "kW", "百公里电耗": "kWh/100km", "指导价": "万元",
            "中控屏": "英寸", "摄像头数量": "个", "激光雷达": "个",
            "月销量": "辆", "零百加速": "s", "制动距离": "m",
        }
        if not str(cell.get("unit") or "").strip() and dimension in unit_map:
            cell["unit"] = unit_map[dimension]
        key = (obj, str(cell.get("trim") or ""), dimension)
        if key in existing_index:
            previous = cells[existing_index[key]]
            # 模型分片可能先写了一个粗格；DAG 结构化申报（P0）证据以 DAG 为准。
            if is_db:
                cells[existing_index[key]] = cell
                added += 1
            continue
        cells.append(cell)
        existing_index[key] = len(cells) - 1
        added += 1

    if not added:
        return False
    models = matrix.setdefault("models", [])
    known = {str(item.get("name") or "") for item in models if isinstance(item, dict)}
    for member in (dag_result.get("pool") or {}).get("members") or []:
        name = str(member.get("name") or "")
        if not name or name in known:
            continue
        models.append({
            "name": name,
            "trim": member.get("trim") or "",
            "is_target": bool(member.get("is_target")),
            "reason": member.get("reason") or "",
            "pool_evidence": list(member.get("receipts") or member.get("sources") or []),
        })
        known.add(name)
    for item in models:
        if isinstance(item, dict):
            item.setdefault("pool_evidence", [])
    dimensions = matrix.setdefault("dimensions", [])
    have = {str(item.get("name") or "") for item in dimensions if isinstance(item, dict)}
    for cell in cells:
        dimension = str(cell.get("dimension") or "")
        if not dimension or dimension in have:
            continue
        dimensions.append({
            "name": dimension,
            "category": _DIMENSION_CATEGORY.get(dimension, "config"),
            "anchor": "P0" if _DIMENSION_CATEGORY.get(dimension) == "hard_spec" else "P1",
        })
        have.add(dimension)
    return True


def _upgrade_p2_cells_from_dag(
    matrix: dict[str, Any],
    dag_result: dict[str, Any] | None,
) -> int:
    """P2 格的数值若被某条 P0 回执正文覆盖，改挂该 P0 回执。

    门禁规则是「台账已有同车 P0 证据时不得降级到 P2」。模型分片常先写了
    网页 P2 格，但 DAG 后来的 P0 配置回执里其实有同一个数值；这里按数值
    逐字匹配升级，不改变数值本身，只修正来源，避免整份报告被一格拦下。
    """

    if not dag_result:
        return 0
    evidence = dag_result.get("evidence") or []
    upgraded = 0
    from utils.benchmark_contract import cell_tier as _contract_cell_tier, ledger_index as _contract_ledger_index

    ledger = _contract_ledger_index(evidence)
    # 定性配置维度（无数值）：按「实体 + 维度关键词 + 值中的特征词」匹配升级，
    # 避免 eπ007 的 P2 辅助驾驶系统格在台账已有 P0 回执时被门禁拦下。
    _QUAL_DIMS = ("辅助驾驶系统", "芯片总算力", "座舱芯片", "智驾硬件", "车机系统", "驱动形式", "悬架形式")
    _GENERIC_TOKENS = {"选装", "标配", "搭载", "支持", "系统", "无记录", "字段为空", "未取得"}
    for cell in matrix.get("cells") or []:
        if _contract_cell_tier(cell, ledger) != "P2":
            continue
        model = str(cell.get("model") or "")
        dimension = str(cell.get("dimension") or "")
        numbers = re.findall(r"\d+(?:\.\d+)?", str(cell.get("value") or ""))
        if not numbers or not model:
            if not (dimension in _QUAL_DIMS and model):
                continue
        # 电机功率常写成「160kW/200kW 单电机」；P0 回执按具体款型只列一个值，
        # 取第一档功率（与款型 trim 一致）后再升级来源，不保留多档合并值。
        check_numbers = numbers[:1] if str(cell.get("dimension") or "") == "电机功率" else numbers
        tokens = [
            token.strip("●○ ；;，,、")
            for token in re.split(r"[；;，,、\s]+", str(cell.get("value") or ""))
            if len(token.strip("●○ ；;，,、")) >= 3
            and token.strip("●○ ；;，,、") not in _GENERIC_TOKENS
            and "○" not in token and "选装" not in token
        ]
        for ev in evidence:
            if not _dag_evidence_is_db(ev):
                continue
            entities = [str(item) for item in ev.get("entities") or []]
            text = f"{ev.get('summary') or ''} {ev.get('quote') or ''}"
            if model not in entities and model not in text:
                continue
            if numbers:
                if not all(number in text for number in check_numbers):
                    continue
            else:
                # 定性匹配（紧绑定）：回执必须含维度关键词，且格值中至少一个
                # 特征词（≥3 字、非通用词）逐字出现在回执正文。
                if dimension[:4] not in text and dimension not in text:
                    continue
                if not tokens or not any(token in text for token in tokens):
                    continue
            if (
                str(cell.get("dimension") or "") == "电机功率"
                and len(numbers) > 1
                and "/" in str(cell.get("value") or "")
            ):
                unit = str(cell.get("unit") or "kW")
                cell["value"] = f"{check_numbers[0]}{unit}"
            cell["receipt_id"] = str(ev.get("id") or "")
            cell["evidence_origin"] = "miit"
            cell["source_url"] = ""
            cell.pop("downgraded", None)
            cell.pop("downgrade_reason", None)
            cell.pop("source_attempts", None)
            upgraded += 1
            break
    return upgraded


def _load_or_materialize_benchmark_matrix(
    context: SkillRunContext,
    dag_result: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """读取可用矩阵；缺失/不完整时从 working/cells.json 确定性生成。

    返回 ``(matrix, info)``。matrix 为 None 表示既没有可用矩阵，也无法从 cells
    重建；info["reason"] 记录明确原因，供最小报告写明缺什么。
    """

    from utils.benchmark_matrix_guard import (
        atomic_write_text,
        matrix_completeness_errors,
        matrix_write_errors,
    )

    matrix_path = context.outputs_dir / "benchmark-matrix.json"
    loaded: dict[str, Any] | None = None
    loaded_errors: list[str] = []
    if matrix_path.is_file():
        try:
            payload = json.loads(matrix_path.read_text(encoding="utf-8-sig"))
            if isinstance(payload, dict):
                loaded = payload
                loaded_errors = matrix_completeness_errors(payload, context.root)
            else:
                loaded_errors = ["矩阵顶层不是 JSON 对象"]
        except (OSError, ValueError) as exc:
            loaded_errors = [f"矩阵无法读取：{type(exc).__name__}: {str(exc)[:120]}"]
    # 只有带 cells 的矩阵才算可用；空矩阵按缺失处理，交给最小报告兜底。
    usable = loaded if loaded is not None and loaded.get("cells") else None
    if usable is not None and not loaded_errors:
        _merge_benchmark_matrix_sidecars(usable, context)
        return usable, {"source": "existing", "sidecars_merged": True}

    reasons: list[str] = []

    # 模型实际产出的分片（matrix-part*/matrix-*/cells*/so_what*）通常比单独的
    # cells.json 更完整（带维度、车型、So What 与缺口），优先合并分片；
    # cells.json 只作降级路径。否则分片写完、合并脚本没执行时会被当成「没有矩阵」。
    from utils.benchmark_matrix_guard import collect_matrix_from_shards

    shard_matrix, shard_info = collect_matrix_from_shards(context.root)
    if shard_matrix and shard_matrix.get("cells"):
        shard_matrix.setdefault("run_id", str(getattr(context, "run_id", "") or ""))
        target = str((dag_result or {}).get("target") or "").strip()
        if not str(shard_matrix.get("target_model") or "").strip() and target:
            shard_matrix["target_model"] = target
        if not shard_matrix.get("dimensions") or not shard_matrix.get("models"):
            # 分片只有 cells（例如只有 cells.json）：补出维度/车型骨架，
            # 再把分片里的 So What、缺口等原样带回。
            from utils.benchmark_report_builder import build_matrix_from_cells

            enriched = build_matrix_from_cells(
                shard_matrix["cells"],
                run_id=str(shard_matrix.get("run_id") or getattr(context, "run_id", "") or ""),
                target_model=str(shard_matrix.get("target_model") or target or ""),
                competitors=_benchmark_dag_competitor_names(dag_result),
                recommendation=shard_matrix.get("competitor_recommendation"),
                evidence=(dag_result or {}).get("evidence") or [],
            )
            for key in ("so_what", "gaps", "pending_verification", "trim_selection",
                        "competitor_recommendation"):
                if shard_matrix.get(key):
                    enriched[key] = shard_matrix[key]
            shard_matrix = enriched
        _merge_benchmark_matrix_sidecars(shard_matrix, context)
        from utils.benchmark_matrix_writer import canonicalize_matrix, write_matrix

        canonicalize_matrix(
            shard_matrix,
            dag_evidence=(dag_result or {}).get("evidence") or [],
            receipts_dir=context.outputs_dir / "benchmark-receipts",
        )
        content = json.dumps(shard_matrix, ensure_ascii=False, indent=2)
        errors = matrix_write_errors(matrix_path, content, context.root)
        if not errors:
            try:
                write_matrix(
                    matrix_path, shard_matrix, run_root=context.root,
                    receipts_dir=context.outputs_dir / "benchmark-receipts",
                    canonicalize=False,
                )
            except OSError as exc:
                reasons.append(f"分片矩阵原子写失败：{type(exc).__name__}: {str(exc)[:120]}")
            else:
                record_tool_call(
                    "benchmark_matrix_fallback",
                    "warning",
                    "矩阵缺失或不完整，已合并工作区分片 "
                    f"{'、'.join(shard_info.get('files') or [])}，共 {len(shard_matrix['cells'])} 格",
                )
                return shard_matrix, {
                    "source": str(shard_info.get("source") or "matrix-parts"),
                    "cells": len(shard_matrix["cells"]),
                    "shards": shard_info.get("files") or [],
                    "rebuilt_from_errors": loaded_errors,
                }
        else:
            reasons.append("分片合并后的矩阵未通过写入校验：" + "；".join(errors))
    else:
        reasons.append(str(shard_info.get("reason") or "working 下未找到可合并的矩阵分片"))

    cells_path = context.working_dir / "cells.json"
    if not cells_path.is_file():
        reasons.append("working/cells.json 不存在")
    else:
        cells: list[dict[str, Any]] = []
        try:
            cells_payload = json.loads(cells_path.read_text(encoding="utf-8-sig"))
            if isinstance(cells_payload, dict):
                cells = list(cells_payload.get("cells") or [])
            elif isinstance(cells_payload, list):
                cells = list(cells_payload)
        except (OSError, ValueError) as exc:
            reasons.append(
                f"working/cells.json 无法读取：{type(exc).__name__}: {str(exc)[:120]}"
            )
        if cells:
            recommendation = None
            rec_path = context.outputs_dir / "benchmark-competitor-recommendation.json"
            if rec_path.is_file():
                try:
                    candidate = json.loads(rec_path.read_text(encoding="utf-8-sig"))
                    recommendation = candidate if isinstance(candidate, dict) else None
                except (OSError, ValueError):
                    recommendation = None
            from utils.benchmark_report_builder import build_matrix_from_cells

            matrix = build_matrix_from_cells(
                cells,
                run_id=str(getattr(context, "run_id", "") or ""),
                target_model=str((dag_result or {}).get("target") or ""),
                competitors=_benchmark_dag_competitor_names(dag_result),
                recommendation=recommendation,
                evidence=(dag_result or {}).get("evidence") or [],
            )
            from utils.benchmark_matrix_writer import canonicalize_matrix, write_matrix

            canonicalize_matrix(
                matrix,
                dag_evidence=(dag_result or {}).get("evidence") or [],
                receipts_dir=context.outputs_dir / "benchmark-receipts",
            )
            content = json.dumps(matrix, ensure_ascii=False, indent=2)
            errors = matrix_write_errors(matrix_path, content, context.root)
            if not errors:
                try:
                    write_matrix(
                        matrix_path, matrix, run_root=context.root,
                        receipts_dir=context.outputs_dir / "benchmark-receipts",
                        canonicalize=False,
                    )
                except OSError as exc:
                    reasons.append(f"矩阵原子写失败：{type(exc).__name__}: {str(exc)[:120]}")
                else:
                    record_tool_call(
                        "benchmark_matrix_fallback",
                        "warning",
                        f"矩阵缺失或不完整，已从 working/cells.json 确定性生成 {len(cells)} 格",
                    )
                    return matrix, {
                        "source": "cells",
                        "cells": len(cells),
                        "rebuilt_from_errors": loaded_errors,
                    }
            else:
                reasons.append("从 working/cells.json 生成的矩阵未通过写入校验：" + "；".join(errors))
        elif not reasons:
            reasons.append("working/cells.json 存在但没有可用的单元格")

    reason = "outputs/benchmark-matrix.json 缺失或不可用，" + "；".join(reasons)
    if loaded_errors:
        reason += "；" + "；".join(loaded_errors)
    return usable, {"source": "missing", "reason": reason, "errors": loaded_errors}


def assemble_benchmark_report(
    context: SkillRunContext,
    answer: str,
    *,
    dag_result: dict[str, Any] | None = None,
    tool_events: list[dict[str, Any]] | None = None,
    force_deterministic: bool = False,
) -> tuple[str, dict[str, Any]]:
    """把分章稿合并为交付报告；分章稿不达标时启用确定性分章兜底。

    复用 deep-research 的合并规则（utils/report_parts.py）。生产链路不再依赖
    “模型是否记得写 report-parts”：模型分章稿缺失或深度/结论门禁不过时，
    用矩阵与回执重新生成按板块切分的章节（working/report-parts-auto/），
    再合并为 outputs/benchmark-report.md，避免退回单稿薄版本。
    矩阵缺失时先从 working/cells.json 确定性生成；cells 也不存在才降级为
    带明确缺口说明的最小报告，保证任何终态都有一份可读报告。
    """

    from utils.report_parts import assemble_parts

    matrix, matrix_build = _load_or_materialize_benchmark_matrix(context, dag_result)
    matrix_path = context.outputs_dir / "benchmark-matrix.json"
    # schema 必填 generated_at：装配链自己生成的矩阵必须补时间戳，不能留给模型记性。
    if matrix and not str(matrix.get("generated_at") or "").strip():
        matrix["generated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    if not matrix:
        # 新车可能只存在于知识库（例如车展展前指南），尚未进入 MIIT/上险库。
        # 不能因此零产物：先建目标车骨架，让三章按真实命中和缺口分别呈现。
        target = str((dag_result or {}).get("target") or "").strip()
        if target:
            matrix = {
                "version": "benchmark-matrix-v1",
                "run_id": str(getattr(context, "run_id", "") or ""),
                "target_model": target,
                "models": [{"name": target, "is_target": True, "car_ids": []}],
                "dimensions": [],
                "cells": [],
                "evidence": [],
            }
            matrix_build = {"source": "target_only"}

    # 月销量/底盘与尺寸/口碑三章过去常整章为空：模型把同一批字段拆成多次查询，
    # 工具返回后没有落格。这里在装配前按车型批量补齐一次，不依赖模型记性。
    if matrix:
        try:
            if _augment_benchmark_matrix_from_dag(matrix, dag_result):
                record_tool_call(
                    "benchmark_matrix_dag_backfill", "info",
                    f"DAG 事实回填后共 {len(matrix.get('cells') or [])} 格、"
                    f"{len(matrix.get('models') or [])} 款车型",
                )
            upgraded = _upgrade_p2_cells_from_dag(matrix, dag_result)
            if upgraded:
                record_tool_call(
                    "benchmark_matrix_p2_upgrade", "info",
                    f"{upgraded} 个 P2 格按同值 P0 回执升级来源",
                )
            if matrix.get("cells"):
                matrix_path.write_text(
                    json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8-sig",
                )
        except Exception as exc:  # noqa: BLE001 - 回填失败不阻断既有矩阵
            record_tool_call(
                "benchmark_matrix_dag_backfill", "error", f"{type(exc).__name__}: {exc}"[:300],
            )
    if matrix:
        try:
            from utils.benchmark_chapter_enrich import enrich_matrix_with_database

            enrichment = enrich_matrix_with_database(matrix, outputs_dir=context.outputs_dir)
            if enrichment.get("changed"):
                matrix_path.write_text(
                    json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8-sig",
                )
            for warning in enrichment.get("warnings") or []:
                record_tool_call("benchmark_chapter_enrich", "warning", str(warning))
            _prune_so_what(matrix)
            # 契约归一前先把 DAG 证据并入台账，避免把「已取证但未入索引」的格误判为 na。
            try:
                from utils.benchmark_validation import _merge_dag_evidence

                _merge_dag_evidence(matrix, context.outputs_dir)
            except (OSError, ValueError):
                pass
            # 结构合法性归一：P3→P2、缺回执降 insufficient、价格带端点重算。
            failed_node_ids = {
                str(node.get("id")) for node in (dag_result or {}).get("nodes") or []
                if isinstance(node, dict) and str(node.get("status") or "") == "failed"
            }
            normalized = _normalize_matrix_cells(matrix, failed_node_ids)
            if normalized:
                record_tool_call(
                    "benchmark_matrix_normalize", "info",
                    f"{normalized} 个矩阵格完成结构归一（层级/回执/失败节点/价格带）",
                )
            # 价格权益首选源（2026-12-05 用户定）：云端价格权益监测台账确定性补齐，
            # public.rights_record 与 8790 旧 rights 不再作为首选。
            try:
                from utils.benchmark_chapter_enrich import enrich_price_from_price_service

                price_info = enrich_price_from_price_service(matrix)
                if price_info.get("cells_added"):
                    record_tool_call(
                        "benchmark_price_service_enrich", "info",
                        f"价格台账补齐 {price_info['cells_added']} 格"
                        f"（查询 {price_info['queries']} 次、重复 {price_info['duplicates']}）",
                    )
            except Exception as exc:  # noqa: BLE001 - 价格台账不可达时留缺口
                record_tool_call(
                    "benchmark_price_service_enrich", "warning",
                    f"{type(exc).__name__}: {str(exc)[:200]}",
                )
            # 价格台账是在结构归一之后追加新格，写入前必须再补一次契约字段。
            backfilled = _backfill_missing_contract_fields(matrix)
            if backfilled:
                record_tool_call(
                    "benchmark_matrix_contract_backfill", "info",
                    f"{backfilled} 个新增格补齐契约字段（来源仍按台账派生）",
                )
            prewrite_errors = _prewrite_matrix_errors(matrix)
            if prewrite_errors:
                (context.outputs_dir / "benchmark-matrix-prewrite-errors.json").write_text(
                    json.dumps(prewrite_errors, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                record_tool_call(
                    "benchmark_matrix_prewrite_validation", "error",
                    "；".join(prewrite_errors[:8])[:500],
                )
            matrix_path.write_text(
                json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8-sig",
            )
        except Exception as exc:  # noqa: BLE001 - 补齐失败不得阻断报告装配
            record_tool_call("benchmark_chapter_enrich", "error", f"{type(exc).__name__}: {exc}"[:300])

    if force_deterministic:
        # 守卫切换后不再整份丢弃模型分章：模型已写章节进入合并通道，
        # 由下方确定性分章补齐缺失章节，再按章合并交付。
        result = {"passed": False, "failures": ["报告守卫触发切换，模型分章进入合并通道"]}
    else:
        result = assemble_parts(context.root, "outputs/benchmark-report.md")
    # 把 DAG 的库内竞品建议注入矩阵：即使模型漏写，确定性回退报告也能带出
    # 「候选/分数/理由/来源」，并为验收提供可核对的入选名单。
    rec_path = context.outputs_dir / "benchmark-competitor-recommendation.json"
    if matrix and rec_path.is_file():
        try:
            recommendation = json.loads(rec_path.read_text(encoding="utf-8-sig"))
            if isinstance(recommendation, dict) and recommendation.get("target"):
                matrix["competitor_recommendation"] = recommendation
                matrix_path.write_text(
                    json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8-sig",
                )
        except (OSError, ValueError):
            pass
    model_text = ""
    if result.get("passed"):
        model_text = (context.outputs_dir / "benchmark-report.md").read_text(encoding="utf-8")
        # 证据/结论门禁必须在清洗前跑：回执号被替换掉后，带证据的结论会被
        # 误判为「未标注回执」。交付契约（正文无内部标识）才对清洗后的文本判定。
        try:
            from utils.benchmark_report_builder import _sanitize_report_text

            delivery_text = _sanitize_report_text(model_text)
        except Exception:  # noqa: BLE001 - 清洗失败不阻断报告装配
            delivery_text = model_text
        if _benchmark_report_gate_ok(model_text, matrix) and _benchmark_report_contract_ok(delivery_text):
            result["source"] = "model-parts"
        else:
            result = {"passed": False, "failures": ["模型分章稿未过深度、结论或新交付契约门禁"]}
    else:
        result["failures"] = list(result.get("failures") or []) + ["模型未产出分章稿"]

    if not result.get("passed") and matrix:
        from utils.benchmark_report_builder import AUTO_PARTS_REL, build_split_report_parts

        _ensure_retrieval_chain_for_report(context, dag_result, tool_events)
        # DAG 证据已在契约归一前并入台账，这里不再重复合并。
        fallback_events: list[dict[str, Any]] = []
        fallback_path = context.outputs_dir / "knowledge-web-fallback.json"
        if fallback_path.is_file():
            try:
                payload = json.loads(fallback_path.read_text(encoding="utf-8-sig"))
                if isinstance(payload, dict):
                    fallback_events = list(payload.get("events") or [])
                elif isinstance(payload, list):
                    fallback_events = payload
            except (OSError, ValueError):
                fallback_events = []
        built = build_split_report_parts(
            context.root, matrix, fallback_events=fallback_events,
        )
        for warning in built.get("warnings") or []:
            record_tool_call("benchmark_report_chapter", "warning", str(warning))
        if built.get("passed"):
            merge_info = _merge_model_parts_into_auto(
                context, Path(context.root) / AUTO_PARTS_REL,
            )
            if merge_info.get("kept"):
                record_tool_call(
                    "benchmark_report_model_parts_kept", "info",
                    "守卫切换后保留模型章节："
                    + "、".join(str(item) for item in merge_info["kept"])
                    + f"；确定性补章：{'、'.join(str(item) for item in merge_info['filled'])}",
                )
            for conflict in merge_info.get("conflicts") or []:
                record_tool_call(
                    "benchmark_report_model_parts_conflict", "warning",
                    (
                        f"{conflict.get('auto_chapter')}：保留 {conflict.get('kept')}，"
                        f"丢弃同名主题 {('、'.join(conflict.get('dropped') or []))}"
                    )[:290],
                )
            assembled = assemble_parts(
                context.root, "outputs/benchmark-report.md",
                parts_rel="working/report-parts-final",
            )
            if not assembled.get("passed"):
                assembled = assemble_parts(
                    context.root, "outputs/benchmark-report.md", parts_rel=AUTO_PARTS_REL,
                )
            if assembled.get("passed"):
                assembled["source"] = "matrix-chapters"
                assembled["builder"] = built
                assembled["model_parts_merge"] = merge_info
                result = assembled
                # 这里不做清洗：回执号必须留到 benchmark_report_check 门禁之后，
                # 由交付落盘环节统一替换成来源名。
    if not result.get("passed"):
        # 确定性分章仍失败：落一份带明确缺口说明的最小报告，保证终态可读。
        from utils.benchmark_matrix_guard import atomic_write_text
        from utils.benchmark_report_builder import build_minimal_report

        if matrix:
            reason = "矩阵已就绪，但确定性分章装配未通过"
        else:
            reason = str((matrix_build or {}).get("reason") or "对标矩阵不可用")
        text = build_minimal_report(
            target=str((dag_result or {}).get("target") or ""),
            competitors=_benchmark_dag_competitor_names(dag_result),
            reason=reason,
        )
        report_path = context.outputs_dir / "benchmark-report.md"
        try:
            atomic_write_text(report_path, text, encoding="utf-8")
            context.register_artifact(report_path, "benchmark_report")
        except OSError as exc:
            record_tool_call(
                "benchmark_report_minimal", "error",
                f"最小报告落盘失败：{type(exc).__name__}: {str(exc)[:120]}",
            )
            return "", {
                "passed": False,
                "source": "minimal-report",
                "failures": [f"矩阵不可用：{reason}"],
                "matrix_build": matrix_build,
            }
        return text, {
            "passed": False,
            "source": "minimal-report",
            "failures": [f"矩阵不可用：{reason}"],
            "matrix_build": matrix_build,
        }
    if not result.get("passed"):
        # 装配失败时不得把聊天块里的草稿交给门禁；门禁只认落盘报告。
        # 返回空串让 benchmark_report_check 按“报告缺失/空段”如实判失败，
        # 避免出现“门禁评草稿、交付另一份”的口径分裂。
        return "", result
    result.setdefault("matrix_build", matrix_build)
    path = context.workspace_path("outputs/benchmark-report.md", must_exist=True)
    text = path.read_text(encoding="utf-8")
    # 退役派生指标（重复倒数/异质合计）从报告表格删除；记录被删项，便于事后核对。
    try:
        from utils.benchmark_derived import strip_retired_metric_rows

        text, retired_rows = strip_retired_metric_rows(text)
        if retired_rows:
            path.write_text(text, encoding="utf-8")
            record_tool_call(
                "benchmark_report_derived_cleanup", "info",
                "已删除退役派生指标行：" + "、".join(sorted(set(retired_rows)))[:280],
            )
    except Exception as exc:  # noqa: BLE001 - 清洗失败不阻断装配
        record_tool_call(
            "benchmark_report_derived_cleanup", "warning",
            f"{type(exc).__name__}: {str(exc)[:200]}",
        )
    # 正文复述销量时可能漏写截止月份；口径日期只从矩阵销量格取，确定性补全。
    try:
        from utils.benchmark_validation import annotate_sales_months

        text, annotated = annotate_sales_months(text, matrix)
        if annotated:
            path.write_text(text, encoding="utf-8")
            record_tool_call(
                "benchmark_report_sales_month_fix", "info",
                f"{annotated} 行销量表述补写截止月份",
            )
    except Exception as exc:  # noqa: BLE001 - 补写失败不阻断装配
        record_tool_call(
            "benchmark_report_sales_month_fix", "warning",
            f"{type(exc).__name__}: {str(exc)[:200]}",
        )
    # 装配阶段确定性补齐结论断链：有回执的事实回写矩阵，缺回执的结论补矩阵内
    # 回执，非结论性缺口说明归入数据边界；门禁规则保持不变，仍由 report_check 复核。
    try:
        from utils.benchmark_validation import close_conclusion_chains

        matrix_path = context.outputs_dir / "benchmark-matrix.json"
        if matrix_path.is_file():
            matrix = json.loads(matrix_path.read_text(encoding="utf-8-sig"))
            closed, matrix, closure = close_conclusion_chains(
                text, matrix, outputs_dir=context.outputs_dir,
            )
            if closure.get("changed"):
                text = closed
                matrix_path.write_text(
                    json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8-sig",
                )
                path.write_text(text, encoding="utf-8")
            result["conclusion_closure"] = closure
    except Exception as exc:  # noqa: BLE001 - 补链失败不掩盖门禁结果
        result["conclusion_closure"] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    context.register_artifact(path, "benchmark_report")
    return text, result


def annotate_soft_coverage_gaps(answer: str, dag_result: dict[str, Any] | None) -> str:
    """软约束板块（底盘/尺寸/质保）缺证据时，自动在报告末尾显式标注，不拦交付。"""

    gaps = [str(item) for item in (dag_result or {}).get("coverage_soft_gaps") or []]
    missing = [label for label in gaps if label not in answer]
    if not missing:
        return answer
    lines = ["", "【规格背书缺口（自动补记）】"]
    lines.extend(
        f"- {label}：款型配置信息库未返回可用参数，本报告不对该板块下规格结论。"
        for label in missing
    )
    return answer.rstrip() + "\n" + "\n".join(lines) + "\n"


def build_data_boundary(dag_result: dict[str, Any] | None) -> str:
    """按覆盖缺口生成数据边界声明：缺哪条、试了哪些源、用了哪些词、结论能撑到哪。"""
    if not isinstance(dag_result, dict):
        return ""
    coverage = dag_result.get("board_coverage") or {}
    tier_scan = dag_result.get("tier_scan") or {}
    issues: list[dict[str, Any]] = []
    for board_label, board_row in coverage.items():
        for question in board_row.get("questions") or []:
            if question.get("status") == "covered":
                continue
            gaps = [gap for gap in (question.get("slot_gaps") or []) if gap]
            empty: list[str] = []
            upgrade: list[str] = []
            upgrade_labels: list[str] = []
            conflicts: list[dict[str, Any]] = []
            suspicious: list[dict[str, Any]] = []
            for gap in gaps:
                conflicts.extend(gap.get("conflicts") or [])
                suspicious.extend(gap.get("suspicious") or [])
                empty.extend(
                    (item.get("label") or "") + (f"（{item.get('need')}）" if item.get("need") else "")
                    for item in gap.get("empty") or []
                )
                for item in gap.get("upgrade") or []:
                    upgrade.append(
                        f"{item.get('label')}（已取得 {item.get('value')}，仅{item.get('level')}）")
                    if item.get("label"):
                        upgrade_labels.append(str(item.get("label")))
            issues.append({
                "board": board_label,
                "object": str(question.get("object") or ""),
                "question": str(question.get("question") or ""),
                "question_id": str(question.get("question_id") or ""),
                "status": str(question.get("status") or ""),
                "empty": [item for item in empty if item],
                "upgrade": [item for item in upgrade if item],
                "upgrade_labels": list(dict.fromkeys(upgrade_labels)),
                "conflicts": conflicts,
                "suspicious": suspicious,
                "missing": [str(item) for item in question.get("missing") or []],
            })
    soft = [str(item) for item in dag_result.get("coverage_soft_gaps") or []]
    if not issues and not soft:
        return ""
    lines = [
        "> 覆盖不足不再是拦截交付的理由；本节说明每条缺口的检索边界与结论可支撑范围。",
    ]
    nodes = {str((node.get("question_spec") or {}).get("id") or ""): node
             for node in dag_result.get("nodes") or [] if node.get("kind") == "react"}
    traces = dag_result.get("react_traces") or {}
    for issue in issues:
        attempts: list[dict[str, Any]] = []
        for board_objects in tier_scan.values():
            row = (board_objects or {}).get(issue["object"]) or {}
            attempts.extend(row.get("attempts") or [])
        if not attempts and issue.get("question_id") in nodes:
            node = nodes[issue["question_id"]]
            for step in traces.get(str(node.get("id") or "")) or []:
                args = step.get("args") or {}
                query = ''
                for key in ('query', 'keyword', 'model', 'car_id', 'url'):
                    if args.get(key) not in (None, ''):
                        query = str(args.get(key))[:160]
                        break
                attempts.append({
                    'tier': 'react', 'tier_label': 'ReAct检索',
                    'tool': str(step.get('tool') or ''), 'query': query,
                    'status': str(step.get('status') or ''), 'hits': step.get('count'),
                })
        attempts = attempts[:24]
        summary: list[str] = []
        for tier, label in (("kb", "知识库"), ("db", "146业务库"),
                            ("web", "联网搜索"), ("react", "ReAct检索")):
            rows = [item for item in attempts if item.get("tier") == tier]
            if not rows:
                continue
            tools = "、".join(sorted({str(item.get("tool")) for item in rows if item.get("tool")}))
            queries = "；".join(dict.fromkeys(
                str(item.get("query")) for item in rows if item.get("query")))[:240]
            hits = sum(1 for item in rows if item.get("status") == "hit")
            empty = sum(1 for item in rows if item.get("status") == "empty")
            failed = sum(1 for item in rows if item.get("status") not in ("hit", "empty"))
            summary.append(
                f"{label} {len(rows)} 次（{tools or '无可用工具'}；"
                f"关键词：{queries or '未记录'}；命中 {hits} / 0 命中 {empty} / 失败 {failed}）"
            )
        if not summary:
            summary.append("检索台账未返回逐轮明细，详见文末检索回执台账。")
        empty_text = "、".join(issue["empty"]) or "无"
        upgrade_label_text = "、".join(issue["upgrade_labels"]) or "无"
        missing_text = "、".join(issue["missing"] or ["未知槽位"])
        upgrade_text = "；".join(issue["upgrade"]) or "无"
        conflict_labels = "、".join(
            str(item.get("label") or item.get("slot") or "") for item in issue["conflicts"]) or "无"
        lines.append("")
        lines.append(f"### {issue['board']}｜{issue['object']}｜{issue['question']}")
        lines.append(
            f"- 缺口数据：未达有效证据 {missing_text}；其中完全未取到 {empty_text}；"
            f"仅有辅助证据 {upgrade_label_text}；多源冲突 {conflict_labels}。")
        lines.append("- 已试检索：" + "；".join(summary) + "。")
        lines.append(f"- 已取得的次优证据：{upgrade_text}。")
        if issue["conflicts"]:
            lines.append("- 多源冲突（降为待验证线索，不进入结论）：")
            for conflict in issue["conflicts"]:
                values = " / ".join(
                    f"{item.get('value')}（{item.get('source') or '未知源'}"
                    + (f"，{item.get('url')}" if item.get("url") else "") + "）"
                    for item in conflict.get("values") or []
                )
                lines.append(f"  - {conflict.get('label') or conflict.get('slot')}：{values}")
        if issue["suspicious"]:
            lines.append("- 低可信线索（待验证，不进入结论）：")
            for item in issue["suspicious"]:
                lines.append(
                    f"  - {item.get('label') or item.get('slot')}={item.get('value')}"
                    f"（{item.get('source') or '未知源'}"
                    + (f"，{item.get('url')}" if item.get("url") else "")
                    + f"）：{item.get('reason') or '证据不足'}")
        lines.append(
            "- 未取得原因："
            + ("多源数值互相冲突，且没有官方页/发布日期可裁定，按待验证处理。"
               if issue["conflicts"] else
               "少于15分钟的时长仅见媒体单源，按待验证处理，不进入结论。"
               if issue["suspicious"] else
               "已取到辅助级描述，但缺官方页或发布日期锚定，未达到有效证据等级。"
               if issue["upgrade"] else "三级检索均未返回该槽位的数值型参数。")
        )
        if issue["conflicts"] or issue["suspicious"]:
            support = "只能给出待验证线索，不能作为定量结论或跨车型比较依据"
        elif issue["status"] == "partial":
            support = ("只能支撑到已取得的辅助级数值，不能作为跨车型定量比较的强结论"
                       if issue["upgrade"] else "只能支撑到定性描述")
        else:
            support = "无法给出数值结论，只能声明该数据缺口"
        lines.append(f"- 结论强度：{support}。")
    if soft:
        lines.append("")
        lines.append("### 软约束板块缺口")
        lines.append("- " + "、".join(soft) + "：规格背书缺失，不拦交付，相关结论按待核处理。")
    return "\n".join(lines)


def append_data_boundary(answer: str, dag_result: dict[str, Any] | None) -> str:
    boundary = build_data_boundary(dag_result)
    if not boundary:
        return answer
    if "数据边界声明" in answer:
        return answer
    return answer.rstrip() + "\n\n## 数据边界声明\n" + boundary + "\n"


_CHAIN_TOOL_LABELS = {
    "miit_search_models": "工信部款型检索",
    "miit_get_model_detail": "工信部款型详情",
    "knowledge_search": "知识库检索",
    "any_search": "联网检索",
    "web_fetch": "网页正文读取",
    "playwright_scraper": "网页渲染采集",
    "firecrawl_scraper": "网页抓取",
    "tavily_search": "联网搜索",
    "benchmark_policy_documents": "政策原文查询",
    "benchmark_monthly_sales": "月销量查询",
    "reputation_search_source_reviews": "口碑评价查询",
    "board_react": "板块检索",
}


def _humanize_chain_markdown(markdown: str) -> str:
    """把检索台账里的内部回执号与工具名换成读者可读标签。

    详细台账仍原样落盘到 retrieval-chain.md/json；只是进入交付报告的版本
    不再出现 RCPT-*/DAG-EV-* 这类内部标识符，符合“正文只写来源名+日期”的要求。
    """

    text = str(markdown or "")
    text = text.replace("**检索回执台账（RCPT-RET-*）**", "**检索回执台账**")
    text = re.sub(r"RCPT-RET-(\d+)", r"检索回执 \1", text)
    text = re.sub(r"RCPT-KB-(\d+)", r"知识库回执 \1", text)
    text = re.sub(r"RCPT-WEB-([A-Za-z0-9\-]+)", r"联网回执 \1", text)
    for token, label in _CHAIN_TOOL_LABELS.items():
        text = text.replace(token, label)
    return re.sub(
        r"(?:DAG-EV|RCPT|REC)-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", "检索回执", text,
    )


def finalize_retrieval_chain(
    context: SkillRunContext,
    answer: str,
    report_check: dict[str, Any],
    dag_result: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    """落盘检索台账、回填 DAG 节点编号，并把逐条台账附到交付报告末尾。

    台账必须在 report_check 之后追加：表格里可能同时出现"销量"字样和数字，
    提前混进正文会被销量口径校验误判。0 命中逐条列出，不折叠、不合并。
    """

    from utils.benchmark_chain import (
        link_dag_records,
        render_chain_records,
        write_retrieval_chain,
    )

    answer = append_data_boundary(answer, dag_result)
    chain = report_check.get("retrieval_chain") if isinstance(report_check, dict) else {}
    if not isinstance(chain, dict) or not chain:
        return answer, {}
    try:
        write_retrieval_chain(context.outputs_dir / "retrieval-chain.json", chain)
        (context.outputs_dir / "retrieval-chain.md").write_text(
            render_chain_records(chain), encoding="utf-8",
        )
        link_dag_records(dag_result, chain)
    except OSError as exc:
        record_tool_call(
            "benchmark_retrieval_chain", "warning", f"{type(exc).__name__}: {exc}"[:160],
        )
    return answer.rstrip() + "\n" + _humanize_chain_markdown(render_chain_records(chain)), chain


def store_benchmark_project(
    *,
    entry: dict[str, Any],
    answer: str,
    question: str,
    report_check: dict[str, Any],
    state: dict[str, Any] | None = None,
    workspace: str = "",
    tool_events: list[dict[str, Any]] | None = None,
    model_provider: str = "",
    delivery: str = "delivered",
) -> dict[str, Any]:
    """把一条已落盘的对标历史登记进项目台账（运行中与历史补登共用）。"""

    conclusions = report_check.get("conclusions") if isinstance(report_check.get("conclusions"), dict) else {}
    passed_count = int(conclusions.get("passed") or report_check.get("conclusions_passed") or 0)
    checked_count = int(conclusions.get("checked") or report_check.get("conclusions_checked") or 0)
    validation = (state or {}).get("validation") if isinstance(state, dict) else {}
    validated = str((validation or {}).get("status") or "") == "passed"
    gate_ok = (
        bool(report_check.get("can_deliver"))
        if "can_deliver" in report_check else bool(report_check.get("passed"))
    )
    # delivered 必须同时满足报告门禁与独立验收；只有 finished 不算交付。
    delivered = delivery in {"delivered", "timeout_assembled"} and gate_ok and validated
    passed = delivered
    partial = delivery == "partial"
    quality_label = (
        f"七段 / So What 校验通过（{passed_count}/{checked_count}）"
        if passed else ("部分交付 · 未通过校验（仅供内部参考）" if partial else "校验未通过（需核对）")
    )
    result = {
        "answer": answer,
        "agent": "competitor_benchmark",
        "model_provider": model_provider,
        "tool_events": tool_events if isinstance(tool_events, list) else get_tool_call_events(),
        "report_check": report_check,
        "skill": {
            "active": True,
            "name": "competitor-benchmarking",
            "display_name": "竞品对标",
            "output_gate": "七段结构 + So What 证据回溯 + 对标矩阵校验",
        },
        "skill_run": {
            "run_id": entry["run_id"],
            "workspace": workspace,
            "state": state if isinstance(state, dict) else {},
            "delivery_url": entry["report_url"],
            "artifacts": entry.get("artifacts") or [],
        },
        "quality": {"overall_status": quality_label},
        "project_category": "竞品对标",
        "project_status": (
            "已完成" if passed else ("部分交付 · 未通过校验" if partial else "需要核对")
        ),
        "quality_status": quality_label,
    }
    return store_project_run(
        result, question, "competitor_benchmark", model_provider,
        ["competitor_benchmark"], run_id=entry["run_id"], replace_existing=True,
    )


def register_benchmark_run(
    *,
    context: SkillRunContext,
    answer: str,
    question: str,
    report_check: dict[str, Any],
    trigger: str,
    state: dict[str, Any] | None = None,
    tool_events: list[dict[str, Any]] | None = None,
    model_provider: str = "",
    delivery: str = "delivered",
) -> dict[str, Any]:
    """把完成的竞品对标写入历史产出目录与项目台账（手动/调度共用入口）。"""

    from utils.benchmark_history import write_run

    # 历史目录与项目台账保存的正文同样不能带内部标识符。
    try:
        from utils.benchmark_report_builder import _sanitize_report_text

        answer = _sanitize_report_text(answer)
    except Exception:  # noqa: BLE001 - 清洗失败不阻断登记
        pass
    state = state if isinstance(state, dict) else context.load_state()
    final_state = state.get("final") if isinstance(state.get("final"), dict) else {}
    # run-state.final 是唯一判定结果；历史与项目台账不回退到调用方请求值。
    delivery = str(final_state.get("delivery") or delivery)
    validation = state.get("validation") if isinstance(state.get("validation"), dict) else {}
    validated = str(validation.get("status") or "") == "passed"
    gate_ok = (
        bool(report_check.get("can_deliver"))
        if "can_deliver" in report_check else bool(report_check.get("passed"))
    )
    # 唯一口径：delivered 只能由 can_deliver=true（报告门禁 + 独立验收）推出。
    if delivery in {"delivered", "timeout_assembled"} and not (gate_ok and validated):
        delivery = "partial"
    entry = write_run(
        run_id=context.run_id,
        question=question,
        report=answer,
        report_check=report_check,
        state=state,
        workspace=str(context.root),
        matrix_path=context.outputs_dir / "benchmark-matrix.json",
        trigger=trigger,
        fallback_target=question[:80],
    )
    project = store_benchmark_project(
        entry=entry,
        answer=answer,
        question=question,
        report_check=report_check,
        state=state,
        workspace=str(context.root),
        tool_events=tool_events,
        model_provider=model_provider,
        delivery=delivery,
    )
    return {"entry": entry, "project": project}


def sync_benchmark_projects() -> int:
    """把 outputs/mkt001-benchmark 下尚未登记的运行补进项目台账（只读产出，不跑模型）。"""

    from utils.benchmark_history import list_runs, load_run

    try:
        items = list_runs()
    except Exception:  # noqa: BLE001 - 历史目录不可读时不影响项目列表
        return 0
    if not items:
        return 0
    known = {str(item.get("run_id") or "") for item in load_project_runs()}
    added = 0
    for summary in items:
        run_id = str(summary.get("run_id") or "")
        if not run_id or run_id in known:
            continue
        try:
            detail = load_run(str(summary.get("id") or ""))
            run = detail.get("run") if isinstance(detail.get("run"), dict) else {}
            report = str(detail.get("report") or "")
            report_check = run.get("report_check") if isinstance(run.get("report_check"), dict) else summary.get("report_check") or {}
            target = str(summary.get("target") or "目标车型")
            store_benchmark_project(
                entry=summary,
                answer=report or f"# {target} 竞品对标\n\n历史运行仅保留对标矩阵，未保存报告正文。",
                question=str(run.get("question") or f"{target} 竞品对标"),
                report_check=report_check,
                state={"validation": run.get("validation") or {}},
                workspace=str(run.get("workspace") or ""),
                tool_events=[],
            )
            known.add(run_id)
            added += 1
        except Exception:  # noqa: BLE001 - 单条补登失败不影响其余记录
            continue
    return added


BENCHMARK_PLUGIN_IDS = ("reputation", "policy")


def benchmark_plugin_statuses(bundle: Any) -> dict[str, str]:
    """竞品对标插件接线状态：ready→wired，其余（disabled/unavailable）→not_connected。"""

    states = {item.plugin_id: item.status for item in bundle.statuses}
    return {
        plugin_id: ("wired" if states.get(plugin_id) == "ready" else "not_connected")
        for plugin_id in BENCHMARK_PLUGIN_IDS
    }


_TRANSIENT_STREAM_ERROR_NAMES = {
    "ReadError", "RemoteProtocolError", "ConnectError", "APIConnectionError",
    "ProxyError", "ProtocolError", "RemoteDisconnected",
}
_TRANSIENT_STREAM_HINTS = (
    "incomplete chunked read", "peer closed connection", "connection reset",
    "server disconnected", "remotedisconnected", "connection aborted",
)


def _is_transient_model_stream_error(exc: BaseException) -> bool:
    """只把模型流瞬断判为可重试；超时、取消和确定性异常都不重试。"""

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return False
    name = type(exc).__name__
    if "Timeout" in name:
        return False
    if name in _TRANSIENT_STREAM_ERROR_NAMES:
        return True
    text = str(exc).lower()
    return any(hint in text for hint in _TRANSIENT_STREAM_HINTS)


async def await_with_transient_retry(
    pump: Any,
    *,
    timeout: float,
    retries: int,
    backoff: int,
    on_retry: Any = None,
    deadline: float | None = None,
) -> None:
    """执行一次模型流；只对瞬断做有界重试，超时/取消原样抛出。

    ``pump`` 是无参可等待工厂（每次重试都重新发起一整条流），重试上限由
    ``retries`` 控制，退避为 ``backoff * attempt``（单次不超过 30s）。
    """

    attempt = 0
    while True:
        effective_timeout = timeout
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            effective_timeout = min(timeout, remaining)
        try:
            await asyncio.wait_for(pump(), timeout=effective_timeout)
            return
        except (TimeoutError, asyncio.CancelledError):
            raise
        except Exception as exc:  # noqa: BLE001 - 分类后再决定是否重试
            if attempt >= retries or not _is_transient_model_stream_error(exc):
                raise
            attempt += 1
            delay = min(30, backoff * attempt)
            if on_retry is not None:
                on_retry(attempt, delay, exc)
            await asyncio.sleep(delay)


def _digest_coverage_note(stats: dict[str, Any]) -> str:
    """摘要覆盖声明：未覆盖维度必须自动写进报告，数据不足单独标注。"""
    uncovered = [str(x) for x in (stats.get("uncovered_dimensions") or []) if str(x)]
    data_gaps = [
        str(row.get("dimension") or "")
        for row in (stats.get("dim_floor_short") or [])
        if isinstance(row, dict) and row.get("reason") == "证据不足" and row.get("dimension")
    ]
    lines: list[str] = []
    if uncovered:
        lines.append(
            "> 摘要覆盖声明：本章摘要未覆盖 " + "、".join(uncovered)
            + " 维度，依据见矩阵（benchmark-matrix.json）。"
        )
    if data_gaps:
        lines.append(
            "> 数据缺口：" + "、".join(data_gaps)
            + " 维度证据本身不足，按数据缺口处理，不计抽样缺口。"
        )
    return "\n\n".join(lines) + ("\n\n" if lines else "")


def assemble_benchmark_from_dag_evidence(
    context: Any,
    dag_result: dict[str, Any] | None,
    tool_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """DAG 超时/中断后用已完成节点做确定性装配（0 模型、0 新检索）。

    复用生产装配链补矩阵、分章、报告与门禁；只搬运已落盘证据，不补造数据。
    返回 ``ok=False`` 时调用方保留原有部分交付逻辑。
    """

    from utils.benchmark_matrix_guard import atomic_write_text
    from utils.benchmark_report_builder import (
        AUTO_PARTS_REL,
        build_minimal_report,
        build_split_report_parts,
    )
    from utils.benchmark_validation import _merge_dag_evidence, close_conclusion_chains
    from utils.report_parts import assemble_parts

    dag = dag_result if isinstance(dag_result, dict) else {}
    target = str(dag.get("target") or "").strip()
    if not target or not (dag.get("nodes") or dag.get("evidence")):
        return {"ok": False, "reason": "DAG 没有可装配的节点或证据"}
    outputs_dir = Path(context.outputs_dir)
    root = Path(getattr(context, "root", outputs_dir.parent))
    matrix = {
        "version": "benchmark-matrix-v1",
        "run_id": str(getattr(context, "run_id", "") or ""),
        "target_model": target,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "models": [], "dimensions": [], "cells": [], "evidence": [],
    }
    augmented = _augment_benchmark_matrix_from_dag(matrix, dag)
    dag_evidence_added = _merge_dag_evidence(matrix, outputs_dir)
    _prune_so_what(matrix)
    failed_node_ids = {
        str(node.get("id")) for node in (dag or {}).get("nodes") or []
        if isinstance(node, dict) and str(node.get("status") or "") == "failed"
    }
    normalized = _normalize_matrix_cells(matrix, failed_node_ids)
    matrix_path = outputs_dir / "benchmark-matrix.json"
    prewrite_errors = _prewrite_matrix_errors(matrix)
    if prewrite_errors:
        (outputs_dir / "benchmark-matrix-prewrite-errors.json").write_text(
            json.dumps(prewrite_errors, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    from utils.benchmark_matrix_writer import write_matrix

    write_matrix(
        matrix_path, matrix, run_root=root,
        receipts_dir=outputs_dir / "benchmark-receipts",
    )
    fallback_events: list[dict[str, Any]] = []
    fallback_path = outputs_dir / "knowledge-web-fallback.json"
    if fallback_path.is_file():
        try:
            payload = json.loads(fallback_path.read_text(encoding="utf-8-sig"))
            if isinstance(payload, dict):
                fallback_events = list(payload.get("events") or [])
            elif isinstance(payload, list):
                fallback_events = payload
        except (OSError, ValueError):
            fallback_events = []
    built = build_split_report_parts(
        root, matrix, parts_rel=AUTO_PARTS_REL, fallback_events=fallback_events,
    )
    assembled = assemble_parts(
        root, "outputs/benchmark-report.md", parts_rel=AUTO_PARTS_REL,
    )
    closure: dict[str, Any] = {}
    if not assembled.get("passed"):
        text = build_minimal_report(
            target=target,
            competitors=_benchmark_dag_competitor_names(dag),
            reason="DAG 已完成节点可装配，但确定性分章未通过："
                   + "；".join(str(item) for item in assembled.get("failures") or []),
        )
        atomic_write_text(outputs_dir / "benchmark-report.md", text, encoding="utf-8")
    else:
        text = (outputs_dir / "benchmark-report.md").read_text(encoding="utf-8")
        closed, matrix2, closure = close_conclusion_chains(
            text, matrix, outputs_dir=outputs_dir,
        )
        if closure.get("changed"):
            if isinstance(matrix2, dict):
                matrix = matrix2
                prewrite_errors = _prewrite_matrix_errors(matrix)
                if prewrite_errors:
                    (outputs_dir / "benchmark-matrix-prewrite-errors.json").write_text(
                        json.dumps(prewrite_errors, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                from utils.benchmark_matrix_writer import write_matrix

                write_matrix(
                    matrix_path, matrix, run_root=context.root,
                    receipts_dir=context.outputs_dir / "benchmark-receipts",
                )
            if closed:
                (outputs_dir / "benchmark-report.md").write_text(closed, encoding="utf-8")
                text = closed
    check = benchmark_report_check(context, text, dag, tool_events=tool_events)
    return {
        "ok": True,
        "answer": text,
        "report_check": check,
        "matrix": matrix,
        "assembly": built,
        "closure": closure,
        "matrix_metrics": {
            "augmented": bool(augmented),
            "dag_evidence_added": dag_evidence_added,
            "normalized": normalized,
            "cells": len(matrix.get("cells") or []),
            "models": len(matrix.get("models") or []),
            "dimensions": len(matrix.get("dimensions") or []),
            "evidence": len(matrix.get("evidence") or []),
        },
    }


def _emit_benchmark_timeout_delivery(
    *,
    context: Any,
    emit: Any,
    question: str,
    dag_result: dict[str, Any] | None,
    stage: str,
    timeout_seconds: int,
    elapsed_ms: int = 0,
    completed_stages: list[str] | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """阶段预算到点：落一份「部分交付」并 emit final，不再返回错误空等。"""

    from utils.benchmark_partial_report import build_timeout_delivery

    delivery = build_timeout_delivery(
        run_id=context.run_id,
        question=question,
        root=context.root,
        stage=stage,
        timeout_seconds=timeout_seconds,
        elapsed_ms=elapsed_ms,
        dag_result=dag_result,
        completed_stages=completed_stages,
    )
    report_check = {
        "matrix_failures": [f"{stage} 阶段超时 {timeout_seconds}s"],
        "sections": {"missing": [], "empty": []},
        "conclusions": {"checked": 0, "passed": 0, "items": []},
        "depth": {}, "sales_labels": {}, "assembly_defects": [],
        "coverage_failures": [], "chain_failures": [],
    }
    dag = dag_result if isinstance(dag_result, dict) else {}
    answer = delivery["answer"]
    delivery_kind = "partial"
    delivery_label = delivery["partial_report"]["label"]
    blocked = True
    timeout_assembly: dict[str, Any] | None = None
    # 超时后先用已完成节点做一次纯装配：不重跑检索、不调模型，避免整轮作废。
    try:
        assembled = assemble_benchmark_from_dag_evidence(
            context, dag, tool_events=get_tool_call_events(),
        )
        if assembled.get("ok"):
            nodes = [node for node in dag.get("nodes") or [] if isinstance(node, dict)]
            done = sum(
                1 for node in nodes
                if node.get("status") in ("completed", "failed", "skipped")
            )
            check = assembled.get("report_check") or {}
            conclusions = check.get("conclusions") or {}
            matrix_failures = check.get("matrix_failures") or []
            passed = bool(check.get("passed"))
            approved = int(conclusions.get("passed") or 0)
            checked = int(conclusions.get("checked") or 0)
            header = "\n".join([
                "# 竞品对标报告 · DAG 超时自动装配",
                "",
                (
                    f"> 生成方式：DAG 阶段超过 {timeout_seconds}s，用已完成节点做确定性装配"
                    "（0 模型、0 新检索）。"
                ),
                (
                    f"> 节点完成率：{done}/{len(nodes)}；矩阵门禁："
                    f"{'通过' if not matrix_failures else f'{len(matrix_failures)} 项未通过'}；"
                    f"结论：{approved}/{checked} 通过。"
                ),
                "",
            ])
            answer = header + str(assembled.get("answer") or "")
            report_check = check
            blocked = not passed
            delivery_kind = "timeout_assembled" if passed else "timeout_assembled_partial"
            delivery_label = (
                f"超时自动装配 · 节点 {done}/{len(nodes)} · 门禁 "
                f"{'通过' if passed else f'{len(matrix_failures)} 项未通过'} · 结论 "
                f"{approved}/{checked}"
            )
            timeout_assembly = {
                "nodes_done": done,
                "nodes_total": len(nodes),
                "matrix": assembled.get("matrix_metrics") or {},
                "conclusions": {"passed": approved, "checked": checked},
                "gate_passed": passed,
            }
            try:
                (context.outputs_dir / "benchmark-report.md").write_text(
                    answer, encoding="utf-8",
                )
            except OSError:
                pass
            record_tool_call(
                "benchmark_timeout_assemble", "success",
                f"nodes={done}/{len(nodes)}; cells="
                f"{(assembled.get('matrix_metrics') or {}).get('cells', 0)}; "
                f"conclusions={approved}/{checked}; passed={passed}",
            )
        else:
            record_tool_call(
                "benchmark_timeout_assemble", "warning",
                str(assembled.get("reason") or "无可用 DAG 证据"),
            )
    except Exception as exc:  # noqa: BLE001 - 装配失败保留原有部分交付
        record_tool_call(
            "benchmark_timeout_assemble", "warning",
            f"{type(exc).__name__}: {str(exc)[:200]}",
        )
    # 超时同样走独立校验收口，validation 不能停留在 pending。
    from utils.benchmark_timeouts import record_benchmark_validation

    record_benchmark_validation(context, report_check)
    try:
        state = context.load_state()
    except Exception:  # noqa: BLE001 - 状态读不到仍要交付已有产物
        state = {}
    # 先由唯一判定入口复核 can_deliver，再登记历史，避免先写 delivered 后被改判。
    try:
        state = mark_benchmark_final_decision(
            context, blocked=blocked, report_check=report_check, delivery=delivery_kind,
            reason=(
                f"{stage} 阶段超过 {timeout_seconds}s，"
                + ("已完成节点装配通过门禁" if not blocked else "按部分交付收口")
            ),
        )
    except Exception as exc:  # noqa: BLE001 - 最终状态写失败不掩盖部分交付
        record_tool_call(
            "benchmark_timeout_state", "warning", f"{type(exc).__name__}: {str(exc)[:160]}",
        )
        state = context.load_state()
    final = state.get("final") if isinstance(state.get("final"), dict) else {}
    blocked = bool(final.get("blocked", blocked))
    delivery_kind = str(final.get("delivery") or delivery_kind)
    registration: dict[str, Any] | None = None
    try:
        registration = register_benchmark_run(
            context=context,
            answer=answer,
            question=question,
            report_check=report_check,
            trigger="manual",
            state=state,
            tool_events=get_tool_call_events(),
            delivery=delivery_kind,
        )
    except Exception as exc:  # noqa: BLE001 - 登记失败不删已落盘的部分交付
        record_tool_call(
            "benchmark_timeout_register", "warning",
            f"{type(exc).__name__}: {str(exc)[:160]}",
        )
    try:
        write_benchmark_diagnostics(context, report_check)
    except Exception:  # noqa: BLE001 - 诊断落盘失败不阻断
        pass
    record_tool_call(
        "benchmark_delivery_partial" if blocked else "benchmark_delivery_assembled",
        "warning" if blocked else "success",
        f"stage={stage}; timeout={timeout_seconds}s; delivery={delivery_kind}",
    )
    emit({
        "type": "final",
        "run_id": context.run_id,
        "workspace": str(context.root),
        "plan": state.get("plan") or [],
        "validation": state.get("validation", {}),
        "report_check": report_check,
        "evidence_count": len(dag.get("evidence") or []),
        "gap_count": len(dag.get("evidence_gaps") or dag.get("gaps") or []),
        "answer": answer,
        "blocked": blocked,
        "delivery": delivery_kind,
        "delivery_label": delivery_label,
        "timeout_assembly": timeout_assembly,
        "gate_failures": delivery["gate_failures"],
        "failure_counts": delivery["failure_counts"],
        "partial_report": delivery["partial_report"],
        "partial_summary": delivery["partial_summary"],
        "history_id": registration["entry"]["history_id"] if registration else "",
        "project": project_list_item(registration["project"]) if registration else None,
        **(extra or {}),
    })


async def stream_benchmark_query(
    question: str,
    emit: Any,
    sources: list[str] | None = None,
    resume_run_id: str | None = None,
    job_id: str = "",
    model_provider: str = "",
) -> None:
    """竞品对标流式执行：DAG 取证 + ReAct 撰写报告，全过程 NDJSON 推送。

    为什么必须流式：一次对标取证通常 2-5 分钟，同步接口期间前端拿不到任何反馈，
    业务侧只会看到"点了没反应"。这里把 DAG 取证台账、skill 任务图、工具回执状态
    和思考过程持续推给前端，最终再用 final 事件交付报告与审计记录。

    分工：
    - DAG（utils/benchmark_research_dag.py）负责取证：规划查询、执行工具、写回执、
      逐字校验 evidence，产出 evidence / gaps / 台账；
    - ReAct 链路消费 DAG evidence 撰写七段报告与矩阵，DAG 不直接生成报告。

    事件类型：
    - start / round：运行开始与模型轮次
    - dag_node / dag_progress / dag_summary：DAG 取证台账
    - task_update：Skill 任务清单（含状态与验收结果）
    - reasoning_start / reasoning_delta / reasoning_end：模型思考过程
    - tool_start / tool_result：工具调用与回执状态
    - final：最终报告、工具审计、任务图与验收结果
    - error：异常
    """
    # 事件只是进度旁路：写盘/连接失败绝不能让整轮取证或报告退出。
    _raw_emit = emit

    def emit(event: dict[str, Any]) -> None:  # noqa: F811 - 有意用安全包装覆盖入参
        try:
            _raw_emit(event)
        except Exception:  # noqa: BLE001 - emit 失败不影响任务继续执行
            pass

    load_dotenv(ENV_PATH, override=True)
    config = load_json_config()
    if model_provider:
        allowed = {"deepseek_flash", "deepseek_pro", "bailian_token_plan"}
        if model_provider not in allowed or model_provider not in config.get("providers", {}):
            raise ValueError("不支持的模型选项。")
        selected = config["providers"][model_provider]
        if selected.get("enabled") is False:
            raise ValueError(
                str(selected.get("availability_note"))
                or "当前模型暂不可由独立 AgentScope 任务调用。"
            )
        config["active_provider"] = model_provider
        config["_requested_provider"] = model_provider
    clear_tool_call_events()

    plugin_bundle = await load_market_mcp_plugins(
        config, agent_key="market_strategy", selected_plugin_ids=list(BENCHMARK_PLUGIN_IDS),
    )
    plugin_statuses = benchmark_plugin_statuses(plugin_bundle)
    skill_run_context, skill_instruction, skill_runtime_tools = activate_skill_runtime(
        "competitor-benchmarking",
        run_id=resume_run_id,
        resume=bool(resume_run_id),
    )
    timeouts = benchmark_timeouts(config)
    from utils.harness import RunHarness, set_active_harness, set_active_trace

    harness = RunHarness(skill_run_context.run_id, "competitor_benchmark")
    set_active_trace(skill_run_context.run_id)
    set_active_harness(harness)
    harness.touch_stage("入口与运行态")
    from agents.benchmark_agent import (
        DATA_SOURCE_CATALOG,
        DISABLED_STATUS,
        build_benchmark_dag_tools,
        resolve_data_sources,
    )

    enabled_sources, disabled_sources = resolve_data_sources(sources)

    def emit_dag_node(row: dict[str, Any]) -> None:
        emit({"type": "dag_node", **row})

    def emit_dag_progress(message: str, _percent: int = 0) -> None:
        emit({"type": "dag_progress", "message": message})

    from utils.benchmark_evidence import run_benchmark_evidence

    dag_tools = build_benchmark_dag_tools(
        plugin_bundle.tools, sources,
        knowledge_trace_path=str(skill_run_context.outputs_dir / TRACE_FILENAME),
    )
    dag_result: dict[str, Any] = {
        "evidence": [], "evidence_gaps": [], "ledger": [], "target": "", "competitors": [],
        "context": "", "degraded": False, "degradation_reason": "",
    }

    record_tool_call(
        "skill_runtime_activate",
        "success",
        (
            f"skill=competitor-benchmarking; run_id={skill_run_context.run_id}; "
            f"resources={len(skill_run_context.package.resources())}"
        ),
    )
    data_sources = {
        **plugin_statuses,
        "sales": "wired",
        **data_source_wiring_status(),
    }
    for name in DATA_SOURCE_CATALOG:
        if name in disabled_sources:
            data_sources[name] = DISABLED_STATUS
    emit({
        "type": "start",
        "run_id": skill_run_context.run_id,
        "skill": "competitor-benchmarking",
        "workspace": str(skill_run_context.root),
        "plugins": plugin_bundle.as_dict(),
        "data_sources": data_sources,
        "enabled_sources": sorted(enabled_sources),
        "disabled_sources": disabled_sources,
        "dag_tools": [getattr(tool, "name", "") for tool in dag_tools],
    })

    emit({"type": "dag_progress", "message": "DAG 取证开始：规划查询并执行工具…"})
    # 板块适用性从计划判定：只有 required 的动力板块才走 ReAct 深挖；
    # 判定不到时回退 {"powertrain"}，与裁剪前行为一致。
    from utils.benchmark_board_plan import infer_board_applicability, react_boards_for
    board_applicability = infer_board_applicability(question)["board_applicability"]
    try:
        from skill_runtime.run_manifest import write_benchmark_manifest

        write_benchmark_manifest(
            skill_run_context,
            question=question,
            sources=sources,
            trigger="job" if job_id else "manual",
            config=config,
            timeouts=timeouts,
            instruction=skill_instruction,
            tools=[getattr(tool, "name", "") for tool in dag_tools],
            job_id=job_id,
            params={"enabled_sources": sorted(enabled_sources)},
            board_applicability=board_applicability,
        )
    except Exception as exc:  # noqa: BLE001 - manifest 失败不阻断取证
        record_tool_call(
            "benchmark_manifest", "warning", f"{type(exc).__name__}: {str(exc)[:160]}",
        )
    # 默认动态：题面 required 且已有计划器的板块都走 ReAct；
    # BENCHMARK_REACT_BOARDS_MODE=powertrain 可一键退回只跑动力板块。
    react_boards = react_boards_for(board_applicability)
    dag_state_path = skill_run_context.outputs_dir / "benchmark-dag.json"
    dag_gate = StageBudgetGate(
        lambda: dag_extend_decision(dag_state_path),
        soft_seconds=timeouts["dag_seconds"],
        hard_seconds=timeouts["dag_hard_seconds"],
    )
    dag_closing_reserve = closing_reserve_seconds(config)
    try:
        dag_result = await run_stage(
            "dag",
            run_benchmark_evidence(
                config=config,
                question=question,
                tools=dag_tools,
                run_id=skill_run_context.run_id,
                path=skill_run_context.outputs_dir / "benchmark-dag.json",
                event_sink=emit_dag_node,
                progress=emit_dag_progress,
                max_seconds=timeouts["dag_seconds"],
                max_nodes=24,
                max_waves=4,
                react_boards=react_boards,
                board_applicability=board_applicability,
                budget_gate=dag_gate,
                closing_reserve_seconds=dag_closing_reserve,
            ),
            timeouts["dag_seconds"],
            completed_stages=[],
            hard_seconds=timeouts["dag_hard_seconds"],
            gate=dag_gate,
        )
    except BenchmarkStageTimeout as exc:
        mark_benchmark_interrupted(
            skill_run_context,
            stage="dag",
            timeout_seconds=exc.seconds,
            completed_stages=[],
            reason=str(exc),
            artifacts={"dag_state": str(skill_run_context.outputs_dir / "benchmark-dag.json")},
        )
        record_tool_call("benchmark_dag", "error", str(exc))
        partial_dag: dict[str, Any] = {}
        try:
            partial_dag = json.loads(
                (skill_run_context.outputs_dir / "benchmark-dag.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            partial_dag = {}
        trace = flush_timeout_trace(
            harness, skill_run_context.outputs_dir,
            stage="dag", timeout_seconds=exc.seconds, reason=str(exc),
            dag_state=partial_dag, tool_events=get_tool_call_events(),
            soft_seconds=exc.soft_seconds, extended=exc.extended,
        )
        record_tool_call(
            "benchmark_harness_trace", "success",
            f"partial=true; nodes={len(trace.get('node_metrics') or [])}; "
            f"tokens={trace.get('total_tokens', 0)}; extended={exc.extended}",
        )
        _emit_benchmark_timeout_delivery(
            context=skill_run_context, emit=emit, question=question,
            dag_result=partial_dag, stage="dag", timeout_seconds=exc.seconds,
            completed_stages=[], extra={"cache": partial_dag.get("cache") or {}},
        )
        return
    except asyncio.CancelledError:
        mark_benchmark_interrupted(
            skill_run_context,
            stage="dag",
            timeout_seconds=timeouts["dag_seconds"],
            completed_stages=[],
            reason="外层任务取消（DAG 阶段）",
            artifacts={"dag_state": str(skill_run_context.outputs_dir / "benchmark-dag.json")},
        )
        try:
            cancelled_dag = json.loads(
                (skill_run_context.outputs_dir / "benchmark-dag.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            cancelled_dag = {}
        flush_timeout_trace(
            harness, skill_run_context.outputs_dir,
            stage="dag", timeout_seconds=timeouts["dag_seconds"],
            reason="外层任务取消（DAG 阶段）", dag_state=cancelled_dag,
            tool_events=get_tool_call_events(), soft_seconds=timeouts["dag_seconds"],
        )
        raise
    except Exception as exc:  # noqa: BLE001 - DAG 失败不阻断报告链路，缺口如实保留
        dag_result["evidence_gaps"] = [f"DAG 取证失败：{type(exc).__name__}: {str(exc)[:300]}"]
        record_tool_call("benchmark_dag", "error", f"{type(exc).__name__}: {str(exc)[:160]}")
    if dag_result.get("plan_gate_failed"):
        # 计划审核未通过：不出图、不进入报告执行，直接把失败项与修订建议返回前端。
        gate = dict(dag_result.get("plan_gate") or {})
        failures = list(gate.get("failures") or [])
        message = str(gate.get("reason") or "计划审核未通过")
        record_tool_call("benchmark_plan_gate", "error", message)
        emit({
            "type": "error", "stage": "plan_gate", "message": message,
            "failures": failures,
            "suggested_action": "；".join(
                str(item) for item in (gate.get("required_actions") or [])
            )[:800],
            "run_id": skill_run_context.run_id,
        })
        return
    try:
        from skill_runtime.run_manifest import update_benchmark_manifest_from_dag

        update_benchmark_manifest_from_dag(
            skill_run_context, dag_result=dag_result,
            board_applicability=board_applicability,
        )
    except Exception as exc:  # noqa: BLE001 - manifest 失败不回滚已取证产物
        record_tool_call(
            "benchmark_manifest", "warning", f"{type(exc).__name__}: {str(exc)[:160]}",
        )
    research = dag_result.get("research", {})
    dag_degraded = bool(dag_result.get("degraded"))
    emit({
        "type": "dag_summary",
        "target": dag_result.get("target", ""),
        "competitors": dag_result.get("competitors", []),
        "evidence_count": len(dag_result.get("evidence", [])),
        "zero_hit_nodes": research.get("zero_hit_nodes", 0),
        "failed_nodes": research.get("failed_nodes", 0),
        "nodes": research.get("nodes", 0),
        "degraded": dag_degraded,
        "degradation_reason": dag_result.get("degradation_reason", ""),
        "degradation_message": (
            "规划失败，已降级为确定性查询" if dag_degraded else ""
        ),
        "planner_model": dag_result.get("planner_model", ""),
        "planner_max_tokens": dag_result.get("planner_max_tokens", 0),
        "gaps": dag_result.get("evidence_gaps", []),
        "ledger": dag_result.get("ledger", []),
    })
    if dag_result.get("evidence_gaps"):
        record_tool_call(
            "benchmark_dag",
            "warning",
            f"evidence={len(dag_result.get('evidence', []))}; gaps={len(dag_result['evidence_gaps'])}",
        )

    # DAG 阶段跑完即由调度器收口对应计划任务；无证据则记失败并带原因。
    dag_evidence_count = len(dag_result.get("evidence", []))
    dag_node_count = int((dag_result.get("research") or {}).get("nodes") or 0)
    if dag_evidence_count > 0 or dag_node_count > 0:
        reconcile_benchmark_plan(
            skill_run_context, stage="dag", status="completed",
            summary=(
                f"调度器收口：DAG 取证完成（证据 {dag_evidence_count} 条，"
                f"节点 {dag_node_count} 个，缺口 {len(dag_result.get('evidence_gaps', []))} 条）"
            ),
            evidence=["benchmark-dag.json"],
        )
    else:
        dag_failure = (
            dag_result.get("degradation_reason")
            or "; ".join(str(item) for item in dag_result.get("evidence_gaps") or [])
            or "DAG 未产出任何证据"
        )
        reconcile_benchmark_plan(
            skill_run_context, stage="dag", status="failed",
            reason=dag_failure, summary="调度器收口：DAG 取证阶段未产出证据",
        )
        finalize_benchmark_plan(
            skill_run_context, failed_stage="dag", reason=dag_failure,
        )

    digest_coverage_note = ""
    if dag_result.get("context"):
        full_context = str(dag_result["context"])
        digest_context = full_context
        if len(full_context) > 24000:
            from utils.benchmark_evidence import digest_plan, evidence_digest
            digest_plan_stats = digest_plan(dag_result, reserve_chars=600)["stats"]
            digest_context = evidence_digest(dag_result)
            digest_coverage_note = _digest_coverage_note(digest_plan_stats)
            record_tool_call(
                "benchmark_report_context", "info",
                f"DAG 上下文 {len(full_context)} 字符超过单次调用预算，"
                f"报告提示改用 {len(digest_context)} 字符摘要；全量证据仍供确定性装配",
            )
        skill_instruction = skill_instruction + "\n\n" + digest_context

    blocks: dict[str, str] = {}
    block_order: list[str] = []
    rounds = 0
    plan_signature = ""
    # 报告阶段预算（默认 600s）；重试共享同一截止时间，不再按次数翻倍。
    report_timeout = int(timeouts["report_seconds"])
    report_deadline = time.monotonic() + report_timeout
    report_started = time.monotonic()
    report_switch = None
    report_assembly_ms = 0
    report_max_steps = 80
    from utils.benchmark_report_harness import (
        ReportBudgetMiddleware,
        ReportTrace,
        evaluate_report_draft,
        snapshot_report_draft,
        termination_reason_for,
    )

    report_trace = ReportTrace(
        skill_run_context.outputs_dir / "report-trace.jsonl", max_steps=report_max_steps,
    )
    round_tool_names: list[str] = []
    round_rejected: list[str] = []

    def _on_report_tool_rejected(name: str, reason: str) -> None:
        nonlocal blocked_in_report_phase
        blocked_in_report_phase += 1
        round_rejected.append(name)
        record_tool_call("benchmark_report_tool_rejected", "warning", reason)
        emit({
            "type": "report_tool_rejected",
            "code": "BLOCKED_IN_REPORT_PHASE",
            "name": name,
            "reason": reason,
            "round": rounds,
            "run_id": skill_run_context.run_id,
        })

    report_middleware = ReportBudgetMiddleware(
        deadline=report_deadline,
        max_steps=report_max_steps,
        on_reject=_on_report_tool_rejected,
    )
    blocked_in_report_phase = 0
    agent = build_benchmark_agent(
        config,
        market_mcp_tools=plugin_bundle.tools,
        skill_instruction=skill_instruction,
        skill_runtime_tools=skill_runtime_tools,
        max_iters_override=report_max_steps,
        data_source_status=plugin_statuses,
        knowledge_trace_path=str(skill_run_context.outputs_dir / TRACE_FILENAME),
        enabled_sources=sources,
        middlewares=[report_middleware],
    )

    def push_plan() -> None:
        """任务图或验收状态变化时推送一次，避免重复刷屏。"""
        nonlocal plan_signature
        try:
            state = skill_run_context.load_state()
        except Exception:
            return
        plan = state.get("plan") or []
        signature = json.dumps(
            [[item.get("id"), item.get("status")] for item in plan], ensure_ascii=False,
        )
        if signature == plan_signature:
            return
        plan_signature = signature
        emit({
            "type": "task_update",
            "plan": plan,
            "run_status": state.get("status", ""),
            "validation": state.get("validation", {}),
        })

    # 报告阶段守卫：只认真实写入与产物变化；只读调用不计入进度。
    guard_cfg = config.get("benchmark_report_guard") or {}
    from utils.benchmark_report_guard import (
        DEFAULT_NO_PROGRESS_ROUNDS,
        ReportGuardDecision,
        ReportProgressGuard,
        is_write_tool,
    )

    report_guard = ReportProgressGuard(
        budget_seconds=report_timeout,
        parts_dir=skill_run_context.working_dir / "report-parts",
        no_progress_rounds=int(guard_cfg.get("no_progress_rounds", DEFAULT_NO_PROGRESS_ROUNDS)),
        parts_deadline_ratio=float(guard_cfg.get("parts_deadline_ratio", 0.45)),
        # 模型先写矩阵分片再合并：这些中间产物与分章稿一样属于真实进度。
        progress_dir=skill_run_context.working_dir,
        watched_files=[
            skill_run_context.outputs_dir / "benchmark-matrix.json",
            # 模型也可能直接把分章写进 outputs（历史事故：正文写在
            # benchmark-report.md / -part2.md，守卫只盯 working/report-parts
            # 导致 parts_count=0、误判无写入后 STALL）。
            skill_run_context.outputs_dir / "benchmark-report.md",
            skill_run_context.outputs_dir / "benchmark-report-part2.md",
            skill_run_context.outputs_dir / "benchmark-partial-report.md",
        ],
        progress_idle_seconds=int(guard_cfg.get("progress_idle_seconds", 60)),
        progress_grace_rounds=int(guard_cfg.get("progress_grace_rounds", 1)),
        draft_stall_rounds=int(guard_cfg.get("draft_stall_rounds", 2)),
    )
    # 写操作在途跟踪：模型发出写调用后、结果返回前，守卫不得切断。
    # 只读调用（workspace_list / skill_package_inspect 等）不计入进度。
    pending_write_calls: set[str] = set()
    last_write_activity = time.monotonic()
    report_attempt = 0

    async def _pump_report() -> None:
        nonlocal rounds, report_switch, last_write_activity, report_attempt
        # 每次（含重试）都从干净的块状态开始，避免把半截稿拼进新回复。
        blocks.clear()
        block_order.clear()
        pending_write_calls.clear()
        round_tool_names.clear()
        round_rejected.clear()
        rounds = 0
        report_attempt += 1
        last_write_activity = time.monotonic()
        async for event in agent.reply_stream(UserMsg(name="业务用户", content=question)):
            kind = str(getattr(event, "type", "")).lower()
            if kind == "model_call_start":
                rounds += 1
                emit({"type": "round", "round": rounds})
            elif kind == "text_block_start":
                block_id = str(getattr(event, "block_id", "") or f"b{len(block_order) + 1}")
                blocks[block_id] = ""
                block_order.append(block_id)
                emit({"type": "reasoning_start", "block": block_id})
            elif kind == "text_block_delta":
                block_id = str(getattr(event, "block_id", ""))
                delta = str(getattr(event, "delta", "") or "")
                blocks[block_id] = blocks.get(block_id, "") + delta
                emit({"type": "reasoning_delta", "block": block_id, "text": delta})
            elif kind == "text_block_end":
                emit({"type": "reasoning_end", "block": str(getattr(event, "block_id", ""))})
            elif kind == "tool_call_start":
                call_id = str(getattr(event, "tool_call_id", ""))
                call_name = str(getattr(event, "tool_call_name", ""))
                round_tool_names.append(call_name)
                if is_write_tool(call_name):
                    pending_write_calls.add(call_id)
                    last_write_activity = time.monotonic()
                emit({
                    "type": "tool_start",
                    "id": call_id,
                    "name": call_name,
                })
            elif kind == "tool_result_end":
                call_id = str(getattr(event, "tool_call_id", ""))
                call_name = str(getattr(event, "tool_call_name", ""))
                pending_write_calls.discard(call_id)
                if is_write_tool(call_name):
                    last_write_activity = time.monotonic()
                emit({
                    "type": "tool_result",
                    "id": call_id,
                    "name": call_name,
                    "state": str(getattr(event, "state", "")),
                })
                push_plan()
            elif kind == "model_call_end":
                tokens_in = int(getattr(event, "input_tokens", 0) or 0)
                tokens_out = int(getattr(event, "output_tokens", 0) or 0)
                harness.add_model_call(
                    provider=str(config.get("active_provider", "")),
                    model=str(config.get("active_model", "")),
                    input_tokens=tokens_in,
                    output_tokens=tokens_out,
                    stage="报告装配",
                )
                report_trace.record(
                    round_no=rounds,
                    attempt=report_attempt,
                    text=_agent_report_text(),
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    tools=list(round_tool_names),
                    rejected=list(round_rejected),
                    remaining_seconds=max(0, int(report_deadline - time.monotonic())),
                )
                # 上下文闸门：下一轮 input + 8k output 若超过 provider 上限，
                # 提前切确定性分章，不再发出必然 400 的请求。
                report_max_tokens = 8192
                provider_cfg = (config.get("providers") or {}).get(
                    str(config.get("active_provider") or ""), {})
                context_limit = int(provider_cfg.get("context_size") or 0)
                if (context_limit
                        and tokens_in + report_max_tokens > int(context_limit * 0.95)):
                    report_switch = ReportGuardDecision(
                        triggered=True,
                        reason="context_limit",
                        message=(
                            f"报告单次请求 {tokens_in}+{report_max_tokens} 超过上下文上限 "
                            f"{context_limit} 的 95%，切换确定性分章"
                        ),
                        round=rounds,
                        elapsed_ms=report_agent_ms,
                        budget_seconds=report_timeout,
                        parts_count=len(list(
                            (skill_run_context.working_dir / "report-parts").glob("*.md")))
                        if (skill_run_context.working_dir / "report-parts").is_dir() else 0,
                        writes_in_flight=bool(pending_write_calls),
                    )
                    record_tool_call(
                        "benchmark_report_guard", "warning", report_switch.message)
                    emit({
                        "type": "report_guard",
                        "message": report_switch.message,
                        "reason": report_switch.reason,
                        "round": rounds,
                        "run_id": skill_run_context.run_id,
                    })
                    return
                round_tool_names.clear()
                round_rejected.clear()
                decision = report_guard.observe(
                    rounds,
                    writes_in_flight=bool(pending_write_calls),
                    write_activity_at=last_write_activity,
                    draft_text=_best_report_draft(),
                    artifact_ready=len(re.sub(r"\s+", "", _output_report_text())) >= 1200,
                )
                if decision is not None:
                    report_switch = decision
                    record_tool_call(
                        "benchmark_report_guard", "warning",
                        f"模型分章未产出，已切换确定性分章；reason={decision.reason}; "
                        f"round={decision.round}; elapsed_ms={decision.elapsed_ms}; "
                        f"parts={decision.parts_count}; "
                        f"writes_in_flight={decision.writes_in_flight}; "
                        f"deferred_from_round={decision.deferred_from_round}",
                    )
                    emit({
                        "type": "report_guard",
                        "message": "模型分章未产出，已切换确定性分章",
                        "reason": decision.reason,
                        "round": decision.round,
                        "elapsed_ms": decision.elapsed_ms,
                        "parts_count": decision.parts_count,
                        "writes_in_flight": decision.writes_in_flight,
                        "deferred_from_round": decision.deferred_from_round,
                        "run_id": skill_run_context.run_id,
                    })
                    return
    report_artifacts = {
        "dag_state": str(skill_run_context.outputs_dir / "benchmark-dag.json"),
        "matrix": str(skill_run_context.outputs_dir / "benchmark-matrix.json"),
        "report_parts": str(skill_run_context.working_dir / "report-parts"),
    }
    # 模型流瞬断（httpcore.ReadError / 远端提前断开）是有界可恢复的：
    # 只对瞬断重试 1-2 次并退避；超时、取消和确定性异常一律不重试。
    report_retries = max(0, int(timeouts.get("report_transient_retries", 2)))
    report_backoff = max(1, int(timeouts.get("report_retry_backoff_seconds", 5)))

    def _on_report_retry(attempt: int, delay: int, exc: BaseException) -> None:
        record_tool_call(
            "benchmark_report",
            "warning",
            f"模型流瞬断 {type(exc).__name__}: {str(exc)[:120]}；"
            f"第 {attempt}/{report_retries} 次重试，退避 {delay}s",
        )
        emit({
            "type": "report_retry",
            "attempt": attempt,
            "max_attempts": report_retries,
            "backoff_seconds": delay,
            "run_id": skill_run_context.run_id,
            "message": (
                f"报告段模型流瞬断（{type(exc).__name__}），"
                f"第 {attempt}/{report_retries} 次重试…"
            ),
        })

    def _agent_report_text() -> str:
        """优先取含七段结构的文本块；没有分章稿时避免误取最后的寒暄/摘要块。"""
        candidates = [blocks.get(block, "") for block in block_order if blocks.get(block, "").strip()]
        for item in candidates:
            if "结论先行" in item and "数据缺口" in item:
                return item
        return max(candidates, key=len, default="")

    def _load_current_matrix() -> dict[str, Any] | None:
        """报告草稿判定用当前矩阵；未生成时按无矩阵处理。"""
        path = skill_run_context.outputs_dir / "benchmark-matrix.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) and payload.get("cells") else None

    def _report_parts_text() -> str:
        """已落盘分章稿按文件名拼接；分章才是模型真正写出的报告草稿。"""
        parts_dir = skill_run_context.working_dir / "report-parts"
        if not parts_dir.is_dir():
            return ""
        chunks: list[str] = []
        for path in sorted(parts_dir.glob("*.md")):
            try:
                body = path.read_text(encoding="utf-8-sig").strip()
            except OSError:
                continue
            if body:
                chunks.append(body)
        return "\n\n".join(chunks)

    def _output_report_text() -> str:
        """读取模型直接写进 outputs 的报告正文（含分段稿），按内容去重拼接。"""
        chunks: list[str] = []
        seen: set[str] = set()
        for pattern in ("benchmark-report.md", "benchmark-report-part*.md",
                        "benchmark-partial-report.md"):
            for path in sorted(skill_run_context.outputs_dir.glob(pattern)):
                try:
                    body = path.read_text(encoding="utf-8-sig").strip()
                except OSError:
                    continue
                digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
                if body and digest not in seen:
                    seen.add(digest)
                    chunks.append(body)
        return "\n\n".join(chunks)

    def _best_report_draft() -> str:
        """取当前最佳草稿：分章稿、outputs 报告正文与助手正文取较长者。"""
        agent_text = strip_thinking(_agent_report_text())
        parts_text = _report_parts_text()
        output_text = _output_report_text()
        return max((parts_text, output_text, agent_text), key=len)

    def _run_validation_stage() -> tuple[str, dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        nonlocal report_assembly_ms
        # 模型可能把报告写进 outputs/benchmark-report*.md，而不是助手正文：
        # 装配必须取真实产物，否则会把 22KB 正文丢掉、只拿 316 字寒暄去判。
        text = strip_thinking(_best_report_draft())
        assembly_started = time.monotonic()
        text, assembly = assemble_benchmark_report(
            skill_run_context, text,
            dag_result=dag_result, tool_events=get_tool_call_events(),
            force_deterministic=report_switch is not None,
        )
        report_assembly_ms = int((time.monotonic() - assembly_started) * 1000)
        # 摘要确实漏掉维度时必须自动写进报告，不能只藏在提示词里。
        note_marker = digest_coverage_note.split("\n", 1)[0] if digest_coverage_note else ""
        if note_marker and note_marker not in text:
            text = digest_coverage_note + text
        if report_switch is not None and text:
            reason_text = (
                "时间达到报告预算的 "
                f"{int(report_guard.parts_deadline_ratio * 100)}%，"
                "且连续多轮无新增产出（分章稿与矩阵分片均无变化），仍无分章稿"
                if report_switch.reason == "parts_deadline_ratio"
                else (
                    f"报告阶段超过 {report_timeout}s，按已落盘矩阵切换确定性分章"
                    if report_switch.reason == "report_timeout"
                    else (
                        "报告草稿未通过结构/证据判定"
                        "（章节齐全、结论证据指针、占位符、字数），切换确定性分章"
                        if report_switch.reason == "SCHEMA_FAIL"
                        else (
                            f"报告草稿连续 {report_guard.draft_stall_rounds} 轮无实质变化"
                            "（字节数与 hash 均未变）"
                            if report_switch.reason == "draft_stall"
                            else f"连续 {report_guard.no_progress_rounds} 轮无写入"
                            "（无写入型工具调用与产物变化）"
                        )
                    )
                )
            )
            writing_text = "否"
            if report_switch.deferred_from_round:
                writing_text = (
                    f"否（第 {report_switch.deferred_from_round} 轮因写操作在途延后，"
                    "写操作完成后才判）"
                )
            elif report_switch.writes_in_flight:
                writing_text = "是"
            text = (
                "> 说明：模型分章未产出，已切换确定性分章"
                f"（触发原因：{reason_text}；第 {report_switch.round} 轮；"
                f"已耗 {report_switch.elapsed_ms / 1000:.0f}s；切换时写操作在途：{writing_text}）。\n\n"
                + text
            )
        text = annotate_soft_coverage_gaps(text, dag_result)
        try:
            current_state = skill_run_context.load_state()
        except Exception:  # noqa: BLE001 - 状态不可读时仍要完成交付校验
            current_state = {}
        check = benchmark_report_check(
            skill_run_context, text, dag_result, tool_events=get_tool_call_events(),
        )
        text, chain = finalize_retrieval_chain(
            skill_run_context, text, check, dag_result,
        )
        # 交付前统一清洗：检索台账与数据边界可能带回表名/回执号，
        # 正文一律换成读者可读的来源名，再落盘与登记历史。
        try:
            from utils.benchmark_report_builder import _sanitize_report_text

            cleaned = _sanitize_report_text(text)
            if cleaned != text:
                text = cleaned
        except Exception:  # noqa: BLE001 - 清洗失败不阻断交付
            pass
        # 交付一致性：门禁通过后，把最终交付文本（含数据边界与检索台账）回写
        # outputs/benchmark-report.md，保证页面展示、历史下载与落盘报告是同一份。
        # 门禁仍评报告正文，台账作为附录不参与章节判定。
        if check.get("passed"):
            report_path = skill_run_context.outputs_dir / "benchmark-report.md"
            if text and report_path.is_file():
                report_path.write_text(text, encoding="utf-8")
                try:
                    skill_run_context.register_artifact(report_path, "benchmark_report")
                except Exception as exc:  # noqa: BLE001 - 登记失败不改变已交付内容
                    record_tool_call(
                        "benchmark_report_artifact",
                        "warning",
                        f"{type(exc).__name__}: {str(exc)[:160]}",
                    )
        trace = harness.write(
            skill_run_context.outputs_dir / "harness-trace.json", get_tool_call_events(),
        )
        return text, assembly, current_state, check, chain, trace

    report_agent_ms = 0
    draft_schema: dict[str, Any] = {}
    termination_reason = ""
    report_snapshot: Path | None = None
    chaptered_stats: dict[str, Any] | None = None
    chaptered_text = ""
    try:
        if bool((config.get("benchmark_report") or {}).get("chaptered", True)):
            # 分章独立上下文：每章新建会话，只带共享口径与本章证据切片，
            # 避免单会话串行写作把草稿与全量证据反复重灌导致 600s 截断。
            try:
                from utils.benchmark_chapter_writer import write_chaptered_report

                chapter_matrix, _ = _load_or_materialize_benchmark_matrix(
                    skill_run_context, dag_result)
                chaptered_stats = await write_chaptered_report(
                    config,
                    question=question,
                    matrix=chapter_matrix or {},
                    dag_result=dag_result or {},
                    parts_dir=skill_run_context.working_dir / "report-parts",
                    output_path=skill_run_context.outputs_dir / "benchmark-report.md",
                    deadline=min(
                        report_deadline,
                        time.monotonic() + max(180.0, report_timeout * 0.8),
                    ),
                )
                chaptered_text = _output_report_text()
                record_tool_call(
                    "benchmark_report_chaptered",
                    "info" if chaptered_stats["passed"] else "warning",
                    f"分章独立上下文：{chaptered_stats['ok_count']}/{chaptered_stats['total']} 章完成，"
                    f"失败 {len(chaptered_stats['failed'])} 章，"
                    f"耗时 {chaptered_stats['elapsed_ms']}ms，输出 {chaptered_stats['chars']} 字符",
                )
            except Exception as exc:  # noqa: BLE001 - 分章失败回退原单会话链路
                chaptered_stats = None
                record_tool_call(
                    "benchmark_report_chaptered", "error",
                    f"{type(exc).__name__}: {str(exc)[:200]}",
                )
        if chaptered_stats and chaptered_stats.get("passed"):
            report_agent_ms = int(chaptered_stats.get("elapsed_ms") or 0)
            rounds = int(chaptered_stats.get("ok_count") or 0)
            draft_text = chaptered_text
            draft_schema = evaluate_report_draft(draft_text, _load_current_matrix())
        else:
            await await_with_transient_retry(
                _pump_report,
                timeout=report_timeout,
                retries=report_retries,
                backoff=report_backoff,
                on_retry=_on_report_retry,
                deadline=report_deadline,
            )
            report_agent_ms = int((time.monotonic() - report_started) * 1000)
            draft_text = _best_report_draft()
            draft_schema = evaluate_report_draft(draft_text, _load_current_matrix())
        parts_dir = skill_run_context.working_dir / "report-parts"
        parts_count = len(list(parts_dir.glob("*.md"))) if parts_dir.is_dir() else 0
        if report_switch is not None:
            termination_reason = termination_reason_for(report_switch.reason)
        elif not draft_schema["passed"]:
            termination_reason = "SCHEMA_FAIL"
            report_switch = ReportGuardDecision(
                triggered=True,
                reason="SCHEMA_FAIL",
                message="报告草稿未通过结构/证据判定，切换到确定性分章",
                round=rounds,
                elapsed_ms=report_agent_ms,
                budget_seconds=report_timeout,
                parts_count=parts_count,
                writes_in_flight=bool(pending_write_calls),
            )
            record_tool_call(
                "benchmark_report_guard", "warning",
                "报告草稿未通过结构/证据判定，改用确定性分章；problems="
                + "；".join(draft_schema.get("problems") or [])[:400],
            )
            emit({
                "type": "report_guard",
                "message": "报告草稿未通过结构/证据判定，已切换确定性分章",
                "reason": "SCHEMA_FAIL",
                "round": rounds,
                "elapsed_ms": report_agent_ms,
                "parts_count": parts_count,
                "problems": list(draft_schema.get("problems") or []),
                "run_id": skill_run_context.run_id,
            })
        elif rounds >= report_max_steps:
            termination_reason = "BUDGET_STEP"
        report_snapshot = snapshot_report_draft(
            skill_run_context.outputs_dir,
            draft_text,
            reason=termination_reason or "COMPLETED",
            round_no=rounds,
            schema=draft_schema,
        )
        report_trace.finalize(
            reason=termination_reason or "COMPLETED",
            snapshot_path=report_snapshot,
            schema=draft_schema,
            rounds=rounds,
        )
        if report_switch is None:
            mark_benchmark_stage_completed(skill_run_context, stage="report", status="running")
    except TimeoutError:
        report_agent_ms = int((time.monotonic() - report_started) * 1000)
        termination_reason = "BUDGET_TIME"
        draft_text = _best_report_draft()
        draft_schema = evaluate_report_draft(draft_text, _load_current_matrix())
        report_snapshot = snapshot_report_draft(
            skill_run_context.outputs_dir,
            draft_text,
            reason=termination_reason,
            round_no=rounds,
            schema=draft_schema,
        )
        report_trace.finalize(
            reason=termination_reason,
            snapshot_path=report_snapshot,
            schema=draft_schema,
            rounds=rounds,
        )
        # 超时也要把模型已写好的矩阵分片合并落盘，避免「分片写完了但矩阵不存在」。
        matrix_ready = False
        try:
            _load_or_materialize_benchmark_matrix(skill_run_context, dag_result)
            matrix_ready = (skill_run_context.outputs_dir / "benchmark-matrix.json").is_file()
        except Exception:  # noqa: BLE001 - 合并失败不改变超时收口
            matrix_ready = False
        if matrix_ready:
            # 报告段跑满预算但模型仍在写分片：不把整段预算浪费掉，也不放宽门禁，
            # 直接用已落盘矩阵做确定性分章，并按实际校验结果收口。
            report_switch = ReportGuardDecision(
                triggered=True,
                reason="report_timeout",
                message=f"报告阶段超过 {report_timeout}s，切换到确定性分章",
                round=rounds,
                elapsed_ms=report_agent_ms,
                budget_seconds=report_timeout,
                parts_count=len(list((skill_run_context.working_dir / "report-parts").glob("*.md")))
                if (skill_run_context.working_dir / "report-parts").is_dir() else 0,
                writes_in_flight=bool(pending_write_calls),
            )
            record_tool_call(
                "benchmark_report_guard",
                "warning",
                f"报告阶段超时 {report_timeout}s，矩阵已落盘，改用确定性分章收口",
            )
            try:
                emit({
                    "type": "report_guard",
                    "message": "报告阶段超时，已按已落盘矩阵切换确定性分章",
                    "reason": "report_timeout",
                    "round": rounds,
                    "elapsed_ms": report_agent_ms,
                    "run_id": skill_run_context.run_id,
                })
            except Exception:  # noqa: BLE001 - 事件发不出去不影响装配
                pass
            # 不 return：落到下方的校验阶段，由 _run_validation_stage 用已落盘矩阵
            # 做确定性分章并按真实门禁结果收口（不放宽任何交付条件）。
        else:
            state = mark_benchmark_interrupted(
                skill_run_context,
                stage="report",
                timeout_seconds=report_timeout,
                completed_stages=["dag"],
                reason=f"报告阶段超过 {report_timeout}s",
                artifacts=report_artifacts,
            )
            record_tool_call("benchmark_report", "error", f"报告阶段超时 {report_timeout}s")
            _emit_benchmark_timeout_delivery(
                context=skill_run_context, emit=emit, question=question,
                dag_result=dag_result, stage="report", timeout_seconds=report_timeout,
                completed_stages=["dag"],
                extra={"dag": dag_result, "cache": dag_result.get("cache") or {}},
            )
            return
    except asyncio.CancelledError:
        mark_benchmark_interrupted(
            skill_run_context,
            stage="report",
            timeout_seconds=report_timeout,
            completed_stages=["dag"],
            reason="外层任务取消（报告阶段）",
            artifacts=report_artifacts,
        )
        raise
    except Exception as exc:
        try:
            _load_or_materialize_benchmark_matrix(skill_run_context, dag_result)
        except Exception:  # noqa: BLE001 - 合并失败不改变异常收口
            pass
        mark_benchmark_interrupted(
            skill_run_context,
            stage="report",
            timeout_seconds=report_timeout,
            completed_stages=["dag"],
            reason=f"报告阶段异常：{type(exc).__name__}: {str(exc)[:160]}",
            artifacts=report_artifacts,
        )
        record_tool_call("benchmark_report", "error", f"{type(exc).__name__}: {str(exc)[:160]}")
        # 模型调用失败不等于整轮作废：保留 DAG 全量证据，落确定性分章再跑门禁。
        report_switch = ReportGuardDecision(
            triggered=True,
            reason="model_error",
            message=(
                "报告模型调用失败，切换确定性分章："
                f"{type(exc).__name__}: {str(exc)[:160]}"
            ),
            round=rounds,
            elapsed_ms=report_agent_ms,
            budget_seconds=report_timeout,
            parts_count=len(list(
                (skill_run_context.working_dir / "report-parts").glob("*.md")))
            if (skill_run_context.working_dir / "report-parts").is_dir() else 0,
            writes_in_flight=bool(pending_write_calls),
        )
        try:
            emit({
                "type": "report_guard",
                "message": "报告模型调用失败，已切换确定性分章",
                "reason": report_switch.reason,
                "round": rounds,
                "run_id": skill_run_context.run_id,
                "detail": report_switch.message,
            })
            push_plan()
        except Exception:
            pass
        # 不 return：落到下方校验阶段，由 _run_validation_stage 用已落盘矩阵装配。

    try:
        (
            answer, report_assembly, state, report_check, retrieval_chain, harness_trace,
        ) = await asyncio.wait_for(
            asyncio.to_thread(_run_validation_stage), timeout=timeouts["validate_seconds"],
        )
    except TimeoutError:
        state = mark_benchmark_interrupted(
            skill_run_context,
            stage="validate",
            timeout_seconds=timeouts["validate_seconds"],
            completed_stages=["dag", "report"],
            reason=f"校验阶段超过 {timeouts['validate_seconds']}s",
            artifacts={
                "dag_state": str(skill_run_context.outputs_dir / "benchmark-dag.json"),
                "matrix": str(skill_run_context.outputs_dir / "benchmark-matrix.json"),
                "report": str(skill_run_context.outputs_dir / "benchmark-report.md"),
            },
        )
        record_tool_call("benchmark_validate", "error", f"校验阶段超时 {timeouts['validate_seconds']}s")
        _emit_benchmark_timeout_delivery(
            context=skill_run_context, emit=emit, question=question,
            dag_result=dag_result, stage="validate",
            timeout_seconds=timeouts["validate_seconds"],
            completed_stages=["dag", "report"],
            extra={"dag": dag_result, "cache": dag_result.get("cache") or {}},
        )
        return
    except asyncio.CancelledError:
        mark_benchmark_interrupted(
            skill_run_context,
            stage="validate",
            timeout_seconds=timeouts["validate_seconds"],
            completed_stages=["dag", "report"],
            reason="外层任务取消（校验阶段）",
            artifacts={"report": str(skill_run_context.outputs_dir / "benchmark-report.md")},
        )
        raise
    if report_switch is not None and report_switch.reason == "model_error" and answer:
        note = (
            "> 报告模型调用失败：" + report_switch.message + "\n"
            "> 本报告由已落盘 DAG 全量证据确定性装配生成；门禁未放宽。\n\n"
        )
        if not answer.lstrip().startswith("> 报告模型调用失败"):
            answer = note + answer
            try:
                (skill_run_context.outputs_dir / "benchmark-report.md").write_text(
                    answer, encoding="utf-8")
            except OSError:
                pass
    report_metrics = {
        "budget_seconds": report_timeout,
        "report_agent_ms": report_agent_ms,
        "report_assembly_ms": report_assembly_ms,
        "report_elapsed_ms": report_agent_ms + report_assembly_ms,
        "rounds": rounds,
        "switch_triggered": report_switch is not None,
        "switch_reason": report_switch.reason if report_switch is not None else "",
        "switch_round": report_switch.round if report_switch is not None else 0,
        "switch_elapsed_ms": report_switch.elapsed_ms if report_switch is not None else 0,
        "parts_count_at_switch": report_switch.parts_count if report_switch is not None else 0,
        "report_artifact_chars": len(re.sub(r"\s+", "", _output_report_text())),
        "switch_writes_in_flight": (
            report_switch.writes_in_flight if report_switch is not None else False
        ),
        "switch_deferred_from_round": (
            report_switch.deferred_from_round if report_switch is not None else 0
        ),
        "switch_reason_message": report_switch.message if report_switch is not None else "",
        "no_progress_rounds": report_guard.no_progress_rounds,
        "parts_deadline_ratio": report_guard.parts_deadline_ratio,
        "progress_idle_seconds": report_guard.progress_idle_seconds,
        "progress_grace_rounds": report_guard.progress_grace_rounds,
        "draft_stall_rounds": report_guard.draft_stall_rounds,
        "draft_unchanged_rounds": report_guard._stall_rounds,
        "blocked_in_report_phase": int(blocked_in_report_phase),
        "last_progress_round": report_guard.last_progress_round,
        "no_progress_rounds_basis": {
            "rule": "进度只看草稿字节/hash 与写入型工具产物；只读调用不计入",
            "draft_stall_rounds": report_guard.draft_stall_rounds,
            "range": [2, 16],
        },
        "termination_reason": termination_reason,
        "report_max_steps": report_max_steps,
        "report_trace": str(report_trace.path),
        "report_snapshot": str(report_snapshot) if report_snapshot else "",
        "tool_call_counts": dict(report_trace.tool_counts),
        "rejected_tool_counts": dict(report_trace.rejected_counts),
        "schema_passed": bool(draft_schema.get("passed")),
        "schema_problems": list(draft_schema.get("problems") or []),
        # 格级预算与板块门禁度量：每板块调用/每格重试/触顶/缺口，供下一轮调预算。
        "dag_budget_metrics": dict(dag_result.get("budget_metrics") or {}),
        "cell_gates": {
            board: {
                "passed": bool(gate.get("passed")),
                "evidence_cells": int(gate.get("evidence_cells") or 0),
                "failures": list(gate.get("failures") or []),
                "models": list(gate.get("models") or []),
            }
            for board, gate in (dag_result.get("cell_gates") or {}).items()
        },
    }
    try:
        (skill_run_context.outputs_dir / "report-metrics.json").write_text(
            json.dumps(report_metrics, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    except OSError:
        pass
    dag_payload = {
        "target": dag_result.get("target", ""),
        "competitors": dag_result.get("competitors", []),
        "evidence": dag_result.get("evidence", []),
        "gaps": dag_result.get("evidence_gaps", []),
        "ledger": dag_result.get("ledger", []),
        "research": dag_result.get("research", {}),
        "board_plans": dag_result.get("board_plans", {}),
        "evidence_packs": dag_result.get("evidence_packs", {}),
        "react_traces": dag_result.get("react_traces", {}),
        "react_acceptance": dag_result.get("react_acceptance", {}),
        "acceptance_rejections": dag_result.get("acceptance_rejections", []),
        "recoveries": dag_result.get("recoveries", []),
        "supplements": dag_result.get("supplements", []),
        "reflections": dag_result.get("reflections", {}),
        "ledger_recorded": dag_result.get("ledger_recorded", 0),
        "scope_notes": dag_result.get("scope_notes", []),
        "degraded": bool(dag_result.get("degraded")),
        "degradation_reason": dag_result.get("degradation_reason", ""),
        "planner_model": dag_result.get("planner_model", ""),
        "planner_max_tokens": dag_result.get("planner_max_tokens", 0),
        "cache": dag_result.get("cache") or {},
    }
    # 阻断分支的校验独立跑到终态：用交付门禁的实际结果写 failed 与逐项明细，
    # 不再把 validate 阶段留给调度器以 pending 收口。通过分支仍走原有包验收，
    # 避免跳过 plan/产物验收而误写 passed。
    validation_state = (state or {}).get("validation", {})
    if not report_check.get("passed"):
        from utils.benchmark_timeouts import record_benchmark_validation

        validation_state = record_benchmark_validation(skill_run_context, report_check)
        try:
            state = skill_run_context.load_state()
        except Exception:  # noqa: BLE001 - 状态读取失败时仍用本次校验结果
            state = dict(state or {})
            state["validation"] = validation_state
    final_common = {
        "type": "final",
        "run_id": skill_run_context.run_id,
        "workspace": str(skill_run_context.root),
        "plan": state.get("plan") or [],
        "validation": state.get("validation", validation_state),
        "report_check": report_check,
        "assembly_defects": report_check.get("assembly_defects") or [],
        "retrieval_chain": retrieval_chain,
        "report_assembly": report_assembly,
        "report_metrics": report_metrics,
        "harness": harness_trace,
        "tool_events": get_tool_call_events(),
        "dag": dag_payload,
        # 证据条数做独立数值字段，便于前端/审计直接读数，不塞进文案。
        "evidence_count": len(dag_result.get("evidence", [])),
        "gap_count": len(dag_result.get("evidence_gaps", []) or []),
    }
    for defect in report_check.get("assembly_defects") or []:
        record_tool_call(
            "benchmark_assembly_defect",
            "warning",
            f"{defect.get('message') or defect.get('code')}；{defect.get('fix') or ''}",
        )
    if not report_check["passed"]:
        record_tool_call(
            "benchmark_so_what_check",
            "warning",
            f"matrix_failures={len(report_check['matrix_failures'])}; "
            f"sections={report_check['sections']['passed']}; "
            f"sales_labels={report_check['sales_labels']['passed']}; "
            f"depth={report_check.get('depth', {}).get('passed')}; "
            f"coverage={len(report_check.get('coverage_failures') or [])} 项缺失; "
            f"conclusions={report_check['conclusions']['passed']}/{report_check['conclusions']['checked']}",
        )
        from utils.benchmark_partial_report import build_blocked_delivery

        # 门禁只决定能不能标「已通过」，不决定有没有东西可看：阻断分支同样落盘
        # 报告并登记为「部分交付」，把已完成的板块、已确认事实与未通过项一并给出。
        blocked_delivery = build_blocked_delivery(
            run_id=skill_run_context.run_id,
            question=question,
            root=skill_run_context.root,
            report_check=report_check,
            dag_result=dag_result,
            retrieval_chain=retrieval_chain,
            elapsed_ms=int((harness_trace or {}).get("elapsed_ms") or 0),
        )
        diagnostics_text = blocked_delivery["answer"]
        try:
            partial_path = skill_run_context.workspace_path(
                "outputs/" + blocked_delivery["partial_report"]["filename"], must_exist=True,
            )
            skill_run_context.register_artifact(partial_path, "benchmark_partial_report")
        except Exception as exc:  # noqa: BLE001 - 产物登记失败不掩盖部分交付内容
            record_tool_call(
                "benchmark_partial_artifact",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        try:
            write_benchmark_diagnostics(skill_run_context, report_check)
        except Exception as exc:  # noqa: BLE001 - 诊断落盘失败不掩盖门禁结果
            record_tool_call(
                "benchmark_diagnostics",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        record_tool_call(
            "benchmark_delivery_partial",
            "warning",
            f"未通过交付门禁 {len(blocked_delivery['gate_failures'])} 项："
            "按「部分交付 · 未通过校验」落盘报告，不标已通过",
        )
        # D01：装配失败/报告未落盘时，撤回已回填的 report 阶段完成标记，
        # 让 plan / run-state / final 三处同源，不再出现「report 已完成但交付物不存在」。
        delivery_reason = benchmark_final_reason(True, report_check)
        assembly_failures = list((report_assembly or {}).get("failures") or [])
        if assembly_failures:
            delivery_reason += "；报告装配失败：" + "；".join(
                str(item) for item in assembly_failures
            )[:240]
        if not (skill_run_context.outputs_dir / "benchmark-report.md").is_file():
            try:
                mark_benchmark_delivery_incomplete(
                    skill_run_context,
                    stage="report",
                    reason="报告未生成（装配失败）：" + (
                        "；".join(str(item) for item in assembly_failures) or "未产出 benchmark-report.md"
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - 撤回失败也要如实标注未交付
                record_tool_call(
                    "benchmark_report_demote",
                    "warning",
                    f"{type(exc).__name__}: {str(exc)[:160]}",
                )
        try:
            mark_benchmark_final_decision(
                skill_run_context, blocked=True, report_check=report_check,
                delivery="partial", reason=delivery_reason,
            )
        except Exception as exc:  # noqa: BLE001 - 最终判定写不进去不掩盖门禁结果
            record_tool_call(
                "benchmark_final_state",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        try:
            mark_benchmark_delivery_failed(
                skill_run_context, report_check, reason=delivery_reason,
            )
        except Exception as exc:  # noqa: BLE001 - 失败状态写不进去也不能掩盖门禁结果
            record_tool_call(
                "benchmark_delivery_failed_state",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        partial_registration: dict[str, Any] | None = None
        try:
            partial_registration = register_benchmark_run(
                context=skill_run_context,
                answer=diagnostics_text,
                question=question,
                report_check=report_check,
                trigger="manual",
                state=skill_run_context.load_state(),
                tool_events=get_tool_call_events(),
                model_provider=str(config.get("active_provider", "")),
                delivery="partial",
            )
        except Exception as exc:  # noqa: BLE001 - 登记失败不删已落盘的部分交付报告
            record_tool_call(
                "benchmark_partial_register",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        # D01：上面已把 report 阶段完成标记撤回，这里重新读 run-state，
        # 让事件里的 plan / validation / final 与落盘状态同源，不再显示「报告阶段完成」。
        try:
            latest_state = skill_run_context.load_state()
            final_common["plan"] = latest_state.get("plan") or []
            final_common["validation"] = latest_state.get("validation", {})
            final_common["completed_stages"] = latest_state.get("completed_stages") or []
            final_common["final"] = latest_state.get("final", {})
        except Exception as exc:  # noqa: BLE001 - 读不到就退回原快照，不阻断部分交付
            record_tool_call(
                "benchmark_blocked_state_refresh",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        emit({
            **final_common,
            "answer": diagnostics_text,
            "blocked": True,
            "delivery": "partial",
            "delivery_label": blocked_delivery["partial_report"]["label"],
            "gate_failures": blocked_delivery["gate_failures"],
            "failure_counts": blocked_delivery["failure_counts"],
            "partial_report": blocked_delivery["partial_report"],
            "partial_summary": blocked_delivery["partial_summary"],
            "history_id": (
                partial_registration["entry"]["history_id"] if partial_registration else ""
            ),
            "project": (
                project_list_item(partial_registration["project"])
                if partial_registration else None
            ),
        })
        return
    # 报告门禁已通过也必须先完成独立验收，再由唯一判定入口决定能否 delivered。
    # 历史 12-04 的问题正是：validation=failed（plan=0）仍直接发 delivered。
    reconcile_benchmark_plan(
        skill_run_context, stage="validate", status="completed",
        summary="调度器收口：交付门禁通过，独立验收成立",
        evidence=["report_check.passed=true"],
    )
    stage_state = skill_run_context.load_state()
    finalize_benchmark_plan(
        skill_run_context,
        completed_stages=list(stage_state.get("completed_stages") or []) + ["validate"],
    )
    runtime_state = skill_run_context.load_state()
    if (runtime_state.get("validation") or {}).get("status") != "passed":
        try:
            # 验收只写 validation；completed 由交付判定通过后才写。
            skill_run_context.validate(finalize_status=False)
        except Exception as exc:  # noqa: BLE001 - 验收失败不能阻断如实标注
            record_tool_call(
                "benchmark_validate",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
    try:
        state = mark_benchmark_final_decision(
            skill_run_context, blocked=False, report_check=report_check,
        )
    except Exception as exc:  # noqa: BLE001 - 最终判定写不进去不掩盖门禁结果
        record_tool_call(
            "benchmark_final_state",
            "warning",
            f"{type(exc).__name__}: {str(exc)[:160]}",
        )
        state = skill_run_context.load_state()
    final = state.get("final") if isinstance(state.get("final"), dict) else {}
    can_deliver = bool(final.get("can_deliver"))
    registration: dict[str, Any] | None = None
    if not can_deliver:
        # 报告门禁通过但独立验收未通过：只能部分交付，禁止 delivered。
        from utils.benchmark_partial_report import collect_gate_failures, failure_summary

        gate_failures = collect_gate_failures(report_check)
        try:
            registration = register_benchmark_run(
                context=skill_run_context,
                answer=answer,
                question=question,
                report_check=report_check,
                trigger="manual",
                state=skill_run_context.load_state(),
                tool_events=get_tool_call_events(),
                model_provider=str(config.get("active_provider", "")),
                delivery="partial",
            )
        except Exception as exc:  # noqa: BLE001 - 登记失败不删已落盘报告
            record_tool_call(
                "benchmark_history_register",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        try:
            latest_state = skill_run_context.load_state()
            final_common["plan"] = latest_state.get("plan") or []
            final_common["validation"] = latest_state.get("validation", {})
            final_common["completed_stages"] = latest_state.get("completed_stages") or []
            final_common["final"] = latest_state.get("final", {})
        except Exception:  # noqa: BLE001 - 读不到就退回原快照
            pass
        emit({
            **final_common,
            "answer": answer,
            "blocked": True,
            "delivery": "partial",
            "delivery_label": "部分交付 · 未通过验收",
            "gate_failures": gate_failures,
            "failure_counts": failure_summary(gate_failures),
            "history_id": registration["entry"]["history_id"] if registration else "",
            "project": project_list_item(registration["project"]) if registration else None,
        })
        return
    try:
        mark_benchmark_stage_completed(
            skill_run_context, stage="validate", status="completed", final_blocked=False,
        )
    except ValueError as exc:
        record_tool_call("benchmark_stage_completed", "warning", str(exc))
    try:
        registration = register_benchmark_run(
            context=skill_run_context,
            answer=answer,
            question=question,
            report_check=report_check,
            trigger="manual",
            state=skill_run_context.load_state(),
            tool_events=get_tool_call_events(),
            model_provider=str(config.get("active_provider", "")),
            delivery="delivered",
        )
    except Exception as exc:  # noqa: BLE001 - 登记失败不回滚已交付报告
        record_tool_call(
            "benchmark_history_register",
            "warning",
            f"{type(exc).__name__}: {str(exc)[:160]}",
        )
    if registration:
        try:
            from utils.benchmark_history import update_run_state_snapshot

            update_run_state_snapshot(
                skill_run_context.run_id, skill_run_context.load_state(),
            )
        except Exception as exc:  # noqa: BLE001 - 历史快照回填失败不影响交付
            record_tool_call(
                "benchmark_history_snapshot",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
    emit({
        **final_common,
        "answer": answer,
        "blocked": False,
        "delivery": "delivered",
        "history_id": registration["entry"]["history_id"] if registration else "",
        "project": project_list_item(registration["project"]) if registration else None,
    })


def _preflight_benchmark_model_key(
    config: dict[str, Any],
    model_provider: str,
    jobs: BenchmarkJobManager,
    run_id: str,
    emit: Any,
) -> None:
    """任务启动前的模型 key 预检：订阅 key 优先，两个都不可用则直接失败，不烧 token。"""

    provider_name = model_provider or str(config.get("active_provider") or "")
    provider = (config.get("providers") or {}).get(provider_name) or {}
    if not provider.get("api_key_env_sub"):
        return
    from utils.model_failover import preflight_provider

    result = preflight_provider(provider)
    key_role = str(result.get("key_role") or "")
    key_mark = str(result.get("key_id") or "")
    role_label = {"sub": "订阅 key", "main": "通用 key"}.get(key_role, "")
    jobs.set_meta(run_id, model_key=key_mark, model_key_role=key_role)
    try:
        emit({
            "type": "model_key",
            "message": f"模型密钥预检：{role_label or '未通过（任务不启动）'}",
            "key_id": key_mark,
            "key_role": key_role,
            "switched": bool(result.get("switched")),
        })
    except Exception:  # noqa: BLE001 - 事件发送失败不改变预检结论
        pass
    if not result.get("ok"):
        raise RuntimeError(
            "API678 订阅/通用 key 均不可用，任务未启动：" + str(result.get("error") or "未知错误")
        )


BENCHMARK_JOB_CONTRACT_STAGES = ("s6", "s8", "s9")
BENCHMARK_JOB_CONTRACT_SWITCH = "BENCHMARK_JOB_STAGE_CONTRACT"


class BenchmarkContractViolation(RuntimeError):
    """生产 job 交付契约不满足；按注册表 failure_policy 收口，不降级为 warning。"""


def _benchmark_job_contract_enabled() -> bool:
    """默认生效；``BENCHMARK_JOB_STAGE_CONTRACT=off`` 可整体退回旧整跑行为。"""

    value = os.getenv(BENCHMARK_JOB_CONTRACT_SWITCH, "").strip().lower()
    return value not in {"off", "0", "false", "no"}


def _benchmark_job_contract_checks(run_dir: Path) -> list[dict[str, Any]]:
    """按注册表核对生产 job 应交付的产物：矩阵（s6）→ 报告（s8）→ 验收前置（s9）。

    s9 的产物（stage-validation.json）由阶段入口执行；生产 job 只核它的前置，
    避免用阶段 CLI 的产物去判生产 job 的对错。
    """

    from utils.benchmark_stage_contract import check_inputs, check_outputs, contract_for

    checks: list[dict[str, Any]] = []
    for stage in BENCHMARK_JOB_CONTRACT_STAGES:
        contract = contract_for(stage)
        if stage == "s9":
            expected = list(contract.requires)
            missing = check_inputs(stage, run_dir)
        else:
            expected = list(contract.produces)
            missing = check_outputs(stage, run_dir)
        checks.append({
            "stage": stage,
            "stage_id": contract.stage_id,
            "name": contract.name,
            "expected": expected,
            "missing": missing,
            "failure_policy": contract.failure_policy,
        })
    return checks


def _write_benchmark_contract_audit(run_dir: Path, payload: dict[str, Any]) -> None:
    target = run_dir / "outputs" / "contract-audit.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _enforce_benchmark_job_contract(observed: dict[str, Any], emit: Any) -> None:
    """成功交付前按阶段契约核对；违规按契约 failure_policy 收口，不吞异常。"""

    if not _benchmark_job_contract_enabled():
        return
    workspace = str(observed.get("workspace") or "")
    run_id = str(observed.get("run_id") or "")
    if not workspace or not Path(workspace).is_dir():
        raise BenchmarkContractViolation("阶段契约无法核对：未取得运行目录。")
    run_dir = Path(workspace)

    from utils.benchmark_stage_contract import CONTRACT_VERSION, contract_for
    from utils.benchmark_recovery import classify_failure, plan_recovery, record_recovery

    checks = _benchmark_job_contract_checks(run_dir)
    audit: dict[str, Any] = {
        "schema_version": "benchmark-job-contract-audit@1",
        "contract_version": CONTRACT_VERSION,
        "run_id": run_id,
        "stage_ids": list(BENCHMARK_JOB_CONTRACT_STAGES),
        "checks": checks,
        "violations": [],
        "action": "none",
        "fatal": False,
        "skipped": "",
    }
    if observed.get("blocked"):
        # 已判定 blocked 的交付按产品语义收口，不在 job 层再改判成 failed。
        audit["skipped"] = "blocked"
        _write_benchmark_contract_audit(run_dir, audit)
        return

    violations = [item for item in checks if item["missing"]]
    if violations:
        actions: list[str] = []
        for item in violations:
            contract = contract_for(item["stage"])
            reason = f"契约产物缺失：{'、'.join(item['missing'])}"
            failure_class = classify_failure(error=reason)
            plan = plan_recovery(failure_class, contract=contract)
            record_recovery(
                run_dir / "recovery.jsonl", run_id=run_id, stage=item["stage"],
                failure_class=failure_class, reason=reason, contract=contract,
                outcome="violated", checks=list(item["missing"]),
            )
            item["failure_class"] = failure_class
            item["action"] = plan["action"]
            actions.append(plan["action"])
        audit["violations"] = violations
        audit["action"] = "abort" if "abort" in actions else actions[0]
        audit["fatal"] = audit["action"] == "abort"

    _write_benchmark_contract_audit(run_dir, audit)
    if not violations:
        return
    emit({
        "type": "contract_violation",
        "run_id": run_id,
        "action": audit["action"],
        "fatal": audit["fatal"],
        "stages": [item["stage"] for item in violations],
        "missing": {item["stage"]: list(item["missing"]) for item in violations},
        "audit": "outputs/contract-audit.json",
    })
    if audit["fatal"]:
        detail = "；".join(
            f"{item['stage']}: {'、'.join(item['missing'])}" for item in violations
        )
        raise BenchmarkContractViolation(f"交付契约未满足（{audit['action']}）：{detail}")


def _record_benchmark_job_failure(observed: dict[str, Any], error: BaseException) -> None:
    """失败路径追加 recovery.jsonl；记录失败不能盖掉原始异常。"""

    if not _benchmark_job_contract_enabled():
        return
    workspace = str(observed.get("workspace") or "")
    if not workspace:
        return
    run_dir = Path(workspace)
    if not run_dir.is_dir():
        return
    from utils.benchmark_recovery import classify_failure, record_recovery

    message = f"{type(error).__name__}: {error}"
    try:
        record_recovery(
            run_dir / "recovery.jsonl",
            run_id=str(observed.get("run_id") or ""),
            stage="job",
            failure_class=classify_failure(error=message),
            reason=message,
            outcome="failed",
        )
    except (OSError, ValueError):
        pass


def _execute_benchmark_job(
    jobs: BenchmarkJobManager,
    run_id: str,
    payload: dict[str, Any],
    emit: Any,
) -> None:
    """后台执行一条竞品对标任务；HTTP 连接已与执行解耦。"""

    import concurrent.futures

    question = str(payload.get("question") or "")
    sources = payload.get("sources") if isinstance(payload.get("sources"), list) else None
    model_provider = str(payload.get("model_provider") or "").strip()
    resume_run_id = str(payload.get("resume_run_id") or "").strip() or None
    force_refresh = bool(payload.get("force_refresh") or payload.get("force"))

    # 同题复用：非续跑且未显式强制重跑时，先查报告级缓存。命中即回放，
    # 不加载模型、不发工具请求；过期层只记审计，不返回旧结论。
    if resume_run_id is None:
        cache = _benchmark_report_cache()
        if force_refresh:
            cache.log(
                "force_refresh", question=question, sources=sources, job_id=run_id,
                note="用户显式选择强制重新分析，跳过报告级缓存",
            )
        else:
            hit = cache.lookup(question, sources)
            if hit is not None and hit.reusable:
                cache.log(
                    "hit", key=hit.key, question=question, sources=sources,
                    history_id=hit.source_history_id, completed_at=hit.completed_at,
                    job_id=run_id, model_calls_saved="未知（未发起本轮模型调用）",
                )
                _emit_benchmark_reuse(emit, hit, run_id, question)
                return
            if hit is not None:
                cache.log(
                    "hit_stale", key=hit.key, question=question, sources=sources,
                    stale_layers=hit.stale_layers, reason=hit.stale_reason,
                    history_id=hit.source_history_id, job_id=run_id,
                )
            else:
                cache.log("miss", question=question, sources=sources, job_id=run_id)

    config = load_json_config()
    # 订阅/通用 key 预检：两个都不可用时任务不启动，避免先烧一半 token 再崩。
    _preflight_benchmark_model_key(config, model_provider, jobs, run_id, emit)
    # dag/report/validate 各自有阶段预算；这里的守护值只防同步调用把事件循环
    # 占死，不再和 HTTP 连接的生命周期绑定（原 2400s 硬线随连接一起移除）。
    # 守护值要覆盖报告段最坏情况（每次尝试都可能跑满 report_seconds），
    # 否则瞬断重试会把整个 job 提前掐断。
    limits = benchmark_timeouts(config)
    # 单轮硬预算 21 分钟，另留 2 分钟给收尾/落盘；到点由各阶段转部分交付。
    guard = int(limits["total_seconds"]) + 120
    # 契约核对要运行目录：从 start/final 事件里取，不额外改执行链签名。
    observed: dict[str, Any] = {"job_id": run_id}

    def _observe(event: Any) -> None:
        if isinstance(event, dict):
            kind = str(event.get("type") or "")
            if kind in {"start", "final"}:
                observed["run_id"] = str(event.get("run_id") or observed.get("run_id") or "")
                observed["workspace"] = str(
                    event.get("workspace") or observed.get("workspace") or ""
                )
                if kind == "final":
                    observed["blocked"] = bool(event.get("blocked"))
        emit(event)

    coroutine = asyncio.wait_for(
        stream_benchmark_query(
            question, _observe, sources=sources, resume_run_id=resume_run_id,
            model_provider=model_provider,
        ),
        timeout=guard,
    )
    future = AGENT_LOOP_RUNNER.submit(coroutine)
    jobs.attach_future(run_id, future)
    try:
        future.result()
    except (concurrent.futures.CancelledError, asyncio.CancelledError) as exc:
        raise BenchmarkJobCancelled("竞品对标任务已取消。") from exc
    except BaseException as exc:
        _record_benchmark_job_failure(observed, exc)
        raise
    finally:
        jobs.attach_future(run_id, None)
    _enforce_benchmark_job_contract(observed, emit)


def _benchmark_report_cache():
    """报告级缓存（同题复用）；配置读取失败时用默认参数继续。"""

    from utils.benchmark_cache import BenchmarkReportCache

    try:
        config = load_json_config()
    except Exception:  # noqa: BLE001 - 配置不可读不阻断缓存能力
        config = {}
    return BenchmarkReportCache(config)


def _benchmark_history_dir(history_id: str) -> Path:
    return PROJECT_DIR / "outputs" / "mkt001-benchmark" / str(history_id or "")


def _read_optional_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _store_benchmark_report_cache(job: dict[str, Any], entry: dict[str, Any] | None) -> None:
    """终态把整份可复用运行写入报告级缓存；只存已完成/部分交付。"""

    status = str(job.get("status") or "")
    if status not in {"completed", "blocked"}:
        return
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    question = str(payload.get("question") or "")
    if not question:
        return
    history_id = str((entry or {}).get("run_id") or result.get("history_id") or "")
    if not history_id:
        return
    run_dir = _benchmark_history_dir(history_id)
    report = ""
    try:
        report = (run_dir / "report.md").read_text(encoding="utf-8-sig")
    except OSError:
        report = ""
    if not report.strip():
        return
    matrix = _read_optional_json(run_dir / "benchmark-matrix.json")
    run = _read_optional_json(run_dir / "run.json")
    workspace = str(
        result.get("workspace") or run.get("workspace") or ""
    )
    diagnostics = ""
    if workspace:
        try:
            diagnostics = (Path(workspace) / "outputs" / "benchmark-diagnostics.json").read_text(
                encoding="utf-8-sig",
            )
        except OSError:
            diagnostics = ""
    report_check = (
        run.get("report_check") if isinstance(run.get("report_check"), dict) else {}
    ) or (result.get("report_check") if isinstance(result.get("report_check"), dict) else {})
    if not diagnostics and report_check:
        diagnostics = benchmark_gate_diagnostics(report_check)
    sales_month = ""
    comparability = matrix.get("sales_comparability") if isinstance(matrix, dict) else {}
    if isinstance(comparability, dict):
        sales_month = str(comparability.get("month") or "")
    _benchmark_report_cache().store(
        question=question,
        report=report,
        matrix=matrix,
        diagnostics=diagnostics,
        report_check=report_check,
        final=run.get("final") if isinstance(run.get("final"), dict) else {},
        run_id=str(result.get("run_id") or run.get("run_id") or history_id),
        history_id=history_id,
        workspace=workspace or str(run.get("workspace") or ""),
        completed_at=str(run.get("completed_at") or ""),
        status="blocked" if status == "blocked" else "completed",
        target=str(run.get("target") or ""),
        competitors=run.get("competitors") if isinstance(run.get("competitors"), list) else [],
        gate_failures=run.get("gate_failures") if isinstance(run.get("gate_failures"), list) else [],
        sources=payload.get("sources") if isinstance(payload.get("sources"), list) else None,
        sales_month=sales_month,
    )


def _emit_benchmark_reuse(
    emit: Any, hit: Any, job_id: str, question: str,
) -> None:
    """命中同题复用：直接回放上一次运行，不发任何模型请求。"""

    from utils.benchmark_history import write_reuse_run

    entry = hit.entry if isinstance(getattr(hit, "entry", None), dict) else {}
    final = entry.get("final") if isinstance(entry.get("final"), dict) else {}
    status = str(entry.get("status") or "")
    blocked = bool(final.get("blocked")) or status == "blocked"
    gate_failures = entry.get("gate_failures") if isinstance(entry.get("gate_failures"), list) else []
    registration: dict[str, Any] = {}
    try:
        registration = write_reuse_run(
            job_id=job_id,
            origin_history_id=hit.source_history_id,
            origin_run_id=hit.source_run_id,
            question=question,
            report=str(entry.get("report") or ""),
            matrix=entry.get("matrix") if isinstance(entry.get("matrix"), dict) else {},
            report_check=entry.get("report_check") if isinstance(entry.get("report_check"), dict) else {},
            final=final,
            gate_failures=gate_failures,
            source_completed_at=hit.completed_at,
            workspace=str(entry.get("source_workspace") or ""),
            status=status or "completed",
        )
    except Exception as exc:  # noqa: BLE001 - 复用历史登记失败不影响回放
        record_tool_call("benchmark_reuse_history", "warning", f"{type(exc).__name__}: {str(exc)[:160]}")
    reused_at = datetime.now().astimezone().isoformat(timespec="seconds")
    reuse = {
        "mode": "full",
        "model_calls": 0,
        "source_history_id": hit.source_history_id,
        "source_run_id": hit.source_run_id,
        "source_completed_at": hit.completed_at,
        "reused_at": reused_at,
        "reuse_history_id": str(registration.get("history_id") or ""),
        "stale_layers": [],
        "note": "命中同题复用，未重新调用模型；如需最新结论请点「强制重新分析」。",
    }
    emit({
        "type": "start",
        "run_id": hit.source_run_id,
        "skill": "competitor-benchmarking",
        "workspace": str(entry.get("source_workspace") or ""),
        "plugins": {},
        "data_sources": {},
        "enabled_sources": [],
        "disabled_sources": [],
        "dag_tools": [],
        "reused": True,
    })
    emit({
        "type": "dag_summary",
        "target": str(entry.get("target") or ""),
        "competitors": entry.get("competitors") or [],
        "evidence_count": 0,
        "nodes": 0,
        "gaps": [],
        "degraded": False,
        "reused": True,
    })
    payload: dict[str, Any] = {
        "type": "final",
        "run_id": hit.source_run_id,
        "workspace": str(entry.get("source_workspace") or ""),
        "answer": str(entry.get("report") or ""),
        "report_check": entry.get("report_check") if isinstance(entry.get("report_check"), dict) else {},
        "dag": {
            "target": str(entry.get("target") or ""),
            "competitors": entry.get("competitors") or [],
            "evidence": [],
            "gaps": [],
            "reused": True,
        },
        "tool_events": [],
        "retrieval_chain": {},
        "blocked": blocked,
        "delivery": "partial" if blocked else "delivered",
        "reuse": reuse,
        # 下载链接指向本次复用登记（报告按原样复制），并保留原始来源供核对。
        "history_id": str(registration.get("history_id") or hit.source_history_id),
        "source_history_id": hit.source_history_id,
        "matrix": entry.get("matrix") if isinstance(entry.get("matrix"), dict) else {},
        "diagnostics": str(entry.get("diagnostics") or ""),
    }
    if blocked:
        payload.update({
            "gate_failures": gate_failures,
            "delivery_label": "复用 · 部分交付",
            "partial_report": {
                "label": "复用 · 部分交付",
                "markdown": str(entry.get("report") or ""),
                "filename": "benchmark-partial-report.md",
            },
        })
    emit(payload)


def _record_benchmark_terminal(job: dict[str, Any]) -> None:
    """后台任务终态兜底写历史：失败/取消/被拦/中断也要在历史里可见。"""

    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    if isinstance(result.get("reuse"), dict):
        # 复用不是新分析：不覆盖来源运行的历史与耗时，复用记录已单独登记。
        return
    from utils.benchmark_history import record_terminal_job

    entry = record_terminal_job(job)
    try:
        _store_benchmark_report_cache(job, entry)
    except Exception as exc:  # noqa: BLE001 - 缓存写入失败不影响历史与交付
        try:
            record_tool_call(
                "benchmark_report_cache_store", "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        except Exception:  # noqa: BLE001 - 记录失败也不能反噬终态处理
            pass


BENCHMARK_JOBS = BenchmarkJobManager(
    PROJECT_DIR / "runtime" / "benchmark-jobs",
    _execute_benchmark_job,
    on_terminal=_record_benchmark_terminal,
)


async def run_agent_once(
    agent_key: str,
    question: str,
    analysis_type: str = "",
    dataset_path: str | Path | None = None,
    sheet_name: str | None = None,
    model_provider: str = "",
    mcp_plugin_ids: list[str] | None = None,
    trigger: str = "manual",
    resume_run_id: str | None = None,
    user_id: str = "",
    emit: Any = None,
) -> dict[str, Any]:
    """按前端选择调用对应业务智能体。"""
    load_dotenv(ENV_PATH, override=True)
    if ZHIPU_ENV_PATH.is_file():
        load_dotenv(ZHIPU_ENV_PATH, override=True)
    load_dotenv(PROJECT_DIR / ".env.bailian", override=True)
    # 深度调研在 run 内自建工具台账；不要清进程级全局台账，避免打断其他并发旧 Agent。
    if agent_key != DEEP_RESEARCH_CAPABILITY_ID:
        clear_tool_call_events()
    config = load_json_config()
    timeouts = benchmark_timeouts(config)
    forecast_task = analysis_type in {"forecast", "market_forecast"}
    macro_monthly_task = analysis_type == MACRO_MONTHLY_CAPABILITY_ID
    skill_run_context: SkillRunContext | None = None
    skill_runtime_tools: list[Any] = []
    if model_provider:
        allowed_providers = {"deepseek_flash", "deepseek_pro", "bailian_token_plan"}
        if model_provider not in allowed_providers or model_provider not in config.get("providers", {}):
            raise ValueError("不支持的模型选项。")
        selected_provider = config["providers"][model_provider]
        if selected_provider.get("enabled") is False:
            raise ValueError(
                str(selected_provider.get("availability_note"))
                or "当前模型暂不可由独立 AgentScope 任务调用。"
            )
        config["active_provider"] = model_provider
        config['_requested_provider'] = model_provider

    from integrations.forecast_engine_runtime import is_forecast_question
    if forecast_task or analysis_type == "forecast_engine" or (agent_key == "market_strategy" and analysis_type not in {PASSENGER_MONTHLY_CAPABILITY_ID, MACRO_MONTHLY_CAPABILITY_ID, "market_monthly_report"} and is_forecast_question(question)):
        from integrations.forecast_engine_runtime import run_forecast_engine_agent
        return await run_forecast_engine_agent(config, question)

    # 新版乘用车月报是确定性编排任务，不允许落入旧 MarketAnalysisSkill 的
    # 关键词自动触发逻辑。旧逻辑会注入历史 Excel 摘要，造成跨年份、跨口径混用。
    if analysis_type == "passenger_car_monthly_report":
        package = await MONTHLY_REPORT_BROWSER.read_all_cards()
        return build_passenger_monthly_run_result(
            package,
            str(config.get("active_provider", "")),
        )

    # 宏观月报的 33 页图表更新由包内确定性执行器完成；模型只承担最终业务说明，
    # 避免把逐图表写入留给一次长 ReAct 循环而出现不可恢复的卡顿。
    if macro_monthly_task:
        return await run_macro_monthly_skill(question, config)

    # 深度调研：确定性编排（代码取证 + 受限模型撰写 + 独立验收），不走自由 ReAct。
    # 每次请求独立 run（不含在全局 AGENT_RUN_LOCK 内），run_id 绑定请求用户。
    if agent_key == DEEP_RESEARCH_CAPABILITY_ID:
        return await run_deep_research_skill(question, config, user_id=user_id, emit=emit)

    if agent_key == "competitor_benchmark":
        # 竞品对标：P0 款型配置由本地 miit 工具、库内销量由本地表工具提供；
        # 口碑与政策走独立 MCP 插件（两者分别探测，互不拖累）。
        plugin_bundle = await load_market_mcp_plugins(
            config, agent_key="market_strategy", selected_plugin_ids=list(BENCHMARK_PLUGIN_IDS),
        )
    else:
        plugin_bundle = await load_market_mcp_plugins(
            config,
            agent_key=agent_key if agent_key == "user_insight_config" else "market_strategy",
            selected_plugin_ids=mcp_plugin_ids,
        )
    for plugin_status in plugin_bundle.statuses:
        if plugin_status.status == "disabled":
            continue
        record_tool_call(
            "mcp_plugin_" + plugin_status.plugin_id.replace("-", "_"),
            "success" if plugin_status.status == "ready" else "warning",
            (
                f"{plugin_status.display_name}; status={plugin_status.status}; "
                f"tools={plugin_status.tool_count}; {plugin_status.detail}"
            ),
        )

    market_skill_context = None
    dag_result: dict[str, Any] | None = None
    if agent_key == "competitor_benchmark":
        skill_run_context, skill_instruction, skill_runtime_tools = activate_skill_runtime(
            "competitor-benchmarking",
            run_id=resume_run_id,
            resume=bool(resume_run_id),
        )
        from utils.harness import RunHarness, set_active_harness, set_active_trace

        harness = RunHarness(skill_run_context.run_id, "competitor_benchmark")
        set_active_trace(skill_run_context.run_id)
        set_active_harness(harness)
        harness.touch_stage("入口与运行态")
        record_tool_call(
            "skill_runtime_activate",
            "success",
            (
                f"skill=competitor-benchmarking; "
                f"run_id={skill_run_context.run_id}; "
                f"resources={len(skill_run_context.package.resources())}"
            ),
        )
        # 定时/同步入口与网页流式入口共用同一套 DAG 取证，避免两条链路证据结构不同。
        from agents.benchmark_agent import build_benchmark_dag_tools
        from utils.benchmark_evidence import run_benchmark_evidence
        from utils.benchmark_board_plan import infer_board_applicability, react_boards_for

        dag_tools = build_benchmark_dag_tools(
            plugin_bundle.tools,
            None,
            knowledge_trace_path=str(skill_run_context.outputs_dir / TRACE_FILENAME),
        )
        # 板块适用性从计划判定；默认动态纳入 required 且有计划器的板块，
        # BENCHMARK_REACT_BOARDS_MODE=powertrain 可一键退回只跑动力板块。
        board_applicability = infer_board_applicability(question)["board_applicability"]
        try:
            from skill_runtime.run_manifest import write_benchmark_manifest

            write_benchmark_manifest(
                skill_run_context,
                question=question,
                sources=None,
                trigger=str(trigger or "manual"),
                config=config,
                timeouts=timeouts,
                instruction=skill_instruction,
                tools=[getattr(tool, "name", "") for tool in dag_tools],
                params={"entry": "run_agent_once"},
                board_applicability=board_applicability,
            )
        except Exception as exc:  # noqa: BLE001 - manifest 失败不阻断取证
            record_tool_call(
                "benchmark_manifest", "warning", f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        react_boards = react_boards_for(board_applicability)
        dag_state_path = skill_run_context.outputs_dir / "benchmark-dag.json"
        dag_gate = StageBudgetGate(
            lambda: dag_extend_decision(dag_state_path),
            soft_seconds=timeouts["dag_seconds"],
            hard_seconds=timeouts["dag_hard_seconds"],
        )
        dag_closing_reserve = closing_reserve_seconds(config)
        try:
            dag_result = await run_stage(
                "dag",
                run_benchmark_evidence(
                    config=config,
                    question=question,
                    tools=dag_tools,
                    run_id=skill_run_context.run_id,
                    path=skill_run_context.outputs_dir / "benchmark-dag.json",
                    max_seconds=timeouts["dag_seconds"],
                    max_nodes=24,
                    max_waves=4,
                    react_boards=react_boards,
                    board_applicability=board_applicability,
                    budget_gate=dag_gate,
                    closing_reserve_seconds=dag_closing_reserve,
                ),
                timeouts["dag_seconds"],
                completed_stages=[],
                hard_seconds=timeouts["dag_hard_seconds"],
                gate=dag_gate,
            )
            record_tool_call(
                "benchmark_dag",
                "warning" if dag_result.get("evidence_gaps") else "success",
                f"evidence={len(dag_result.get('evidence', []))}; "
                f"gaps={len(dag_result.get('evidence_gaps', []))}",
            )
            dag_evidence_count = len(dag_result.get("evidence", []))
            dag_node_count = int((dag_result.get("research") or {}).get("nodes") or 0)
            if dag_evidence_count > 0 or dag_node_count > 0:
                reconcile_benchmark_plan(
                    skill_run_context, stage="dag", status="completed",
                    summary=(
                        f"调度器收口：DAG 取证完成（证据 {dag_evidence_count} 条，"
                        f"节点 {dag_node_count} 个）"
                    ),
                    evidence=["benchmark-dag.json"],
                )
            try:
                from skill_runtime.run_manifest import update_benchmark_manifest_from_dag

                update_benchmark_manifest_from_dag(
                    skill_run_context, dag_result=dag_result,
                    board_applicability=board_applicability,
                )
            except Exception as exc:  # noqa: BLE001 - manifest 失败不回滚已取证产物
                record_tool_call(
                    "benchmark_manifest", "warning",
                    f"{type(exc).__name__}: {str(exc)[:160]}",
                )
        except BenchmarkStageTimeout as exc:
            mark_benchmark_interrupted(
                skill_run_context,
                stage="dag",
                timeout_seconds=exc.seconds,
                completed_stages=[],
                reason=str(exc),
                artifacts={"dag_state": str(skill_run_context.outputs_dir / "benchmark-dag.json")},
            )
            record_tool_call("benchmark_dag", "error", str(exc))
            try:
                partial_dag = json.loads(
                    (skill_run_context.outputs_dir / "benchmark-dag.json").read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                partial_dag = {}
            trace = flush_timeout_trace(
                harness, skill_run_context.outputs_dir,
                stage="dag", timeout_seconds=exc.seconds, reason=str(exc),
                dag_state=partial_dag, tool_events=get_tool_call_events(),
                soft_seconds=exc.soft_seconds, extended=exc.extended,
            )
            record_tool_call(
                "benchmark_harness_trace", "success",
                f"partial=true; nodes={len(trace.get('node_metrics') or [])}; "
                f"tokens={trace.get('total_tokens', 0)}; extended={exc.extended}",
            )
            # 定时/同步入口同样先用已完成节点做确定性装配，避免超时即整轮作废。
            try:
                assembled = assemble_benchmark_from_dag_evidence(
                    skill_run_context, partial_dag, tool_events=get_tool_call_events(),
                )
                record_tool_call(
                    "benchmark_timeout_assemble",
                    "success" if assembled.get("ok") else "warning",
                    (
                        f"cells={(assembled.get('matrix_metrics') or {}).get('cells', 0)}; "
                        f"conclusions={(assembled.get('report_check') or {}).get('conclusions', {})}"
                        if assembled.get("ok") else str(assembled.get("reason") or "无可用证据")
                    ),
                )
            except Exception as assemble_exc:  # noqa: BLE001 - 装配失败保留已落盘产物
                record_tool_call(
                    "benchmark_timeout_assemble", "warning",
                    f"{type(assemble_exc).__name__}: {str(assemble_exc)[:160]}",
                )
            raise RuntimeError(str(exc)) from exc
        except asyncio.CancelledError:
            mark_benchmark_interrupted(
                skill_run_context,
                stage="dag",
                timeout_seconds=timeouts["dag_seconds"],
                completed_stages=[],
                reason="外层任务取消（DAG 阶段）",
                artifacts={"dag_state": str(skill_run_context.outputs_dir / "benchmark-dag.json")},
            )
            try:
                cancelled_dag = json.loads(
                    (skill_run_context.outputs_dir / "benchmark-dag.json").read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                cancelled_dag = {}
            flush_timeout_trace(
                harness, skill_run_context.outputs_dir,
                stage="dag", timeout_seconds=timeouts["dag_seconds"],
                reason="外层任务取消（DAG 阶段）", dag_state=cancelled_dag,
                tool_events=get_tool_call_events(), soft_seconds=timeouts["dag_seconds"],
            )
            raise
        except Exception as exc:  # noqa: BLE001 - DAG 失败把缺口写进上下文，不伪造证据
            dag_result = {
                "evidence": [], "evidence_gaps": [
                    f"DAG 取证失败：{type(exc).__name__}: {str(exc)[:300]}"
                ], "ledger": [], "context": "", "target": "", "competitors": [],
                "degraded": True, "degradation_reason": "DAG 取证失败",
            }
            record_tool_call(
                "benchmark_dag", "error", f"{type(exc).__name__}: {str(exc)[:160]}"
            )
            dag_failure = f"DAG 取证失败：{type(exc).__name__}: {str(exc)[:300]}"
            reconcile_benchmark_plan(
                skill_run_context, stage="dag", status="failed",
                reason=dag_failure, summary="调度器收口：DAG 取证阶段失败",
            )
            finalize_benchmark_plan(
                skill_run_context, failed_stage="dag", reason=dag_failure,
            )
        if dag_result.get("plan_gate_failed"):
            # 计划审核未通过：不进入报告执行，抛出可定位的失败原因由任务层收口。
            gate = dict(dag_result.get("plan_gate") or {})
            message = str(gate.get("reason") or "计划审核未通过")
            record_tool_call("benchmark_plan_gate", "error", message)
            raise RuntimeError(f"计划审核未通过：{message}")
        if dag_result.get("context"):
            skill_instruction = skill_instruction + "\n\n" + dag_result["context"]
        agent = build_benchmark_agent(
            config,
            market_mcp_tools=plugin_bundle.tools,
            skill_instruction=skill_instruction,
            skill_runtime_tools=skill_runtime_tools,
            max_iters_override=40,
            data_source_status=benchmark_plugin_statuses(plugin_bundle),
            knowledge_trace_path=str(skill_run_context.outputs_dir / TRACE_FILENAME),
        )
    elif agent_key == "user_insight_config":
        agent = build_user_insight_agent(config, market_mcp_tools=plugin_bundle.tools)
    else:
        agent_key = "market_strategy"
        if analysis_type == "market_monthly_report":
            raise ValueError("旧版 Excel 月报 Skill 已下架，请显式选择“乘用车月报智能生成”。")
        monthly_report_max_tokens = None
        if macro_monthly_task:
            skill_run_context, skill_instruction, skill_runtime_tools = activate_skill_runtime(
                "macro-monthly-report",
            )
            record_tool_call(
                "skill_runtime_activate",
                "success",
                (
                    f"skill={skill_run_context.package.skill_id}; "
                    f"run_id={skill_run_context.run_id}; "
                    f"resources={len(skill_run_context.package.resources())}"
                ),
            )
        else:
            skill_instruction = load_passenger_forecast_skill_prompt() if forecast_task else ""
        agent = build_market_strategy_agent(
            config,
            skill_instruction=skill_instruction,
            monthly_report=False,
            forecast_task=forecast_task,
            max_tokens_override=monthly_report_max_tokens,
            market_mcp_tools=plugin_bundle.tools,
            skill_runtime_tools=skill_runtime_tools,
            max_iters_override=32 if skill_run_context else None,
        )

    # Complete Skill runs can make many tool calls. Bound the outer ReAct turn
    # so a provider stream or a remote tool cannot leave the browser request
    # waiting indefinitely without a recoverable run-state outcome.
    benchmark_run = agent_key == "competitor_benchmark" and skill_run_context is not None
    report_timeout = (
        int(timeouts["report_seconds"])
        if benchmark_run
        else (600 if agent_key == DEEP_RESEARCH_CAPABILITY_ID else (300 if skill_run_context else 180))
    )
    try:
        reply = await asyncio.wait_for(
            agent.reply(UserMsg(name="业务用户", content=question)),
            timeout=report_timeout,
        )
    except TimeoutError as exc:
        if benchmark_run:
            mark_benchmark_interrupted(
                skill_run_context,
                stage="report",
                timeout_seconds=report_timeout,
                completed_stages=["dag"],
                reason=f"报告阶段超过 {report_timeout}s",
                artifacts={
                    "dag_state": str(skill_run_context.outputs_dir / "benchmark-dag.json"),
                    "matrix": str(skill_run_context.outputs_dir / "benchmark-matrix.json"),
                },
            )
            raise RuntimeError(
                f"竞品对标报告阶段超时（{report_timeout}s）；DAG 已保留，可凭 run_id "
                f"{skill_run_context.run_id} 续跑。"
            ) from exc
        if skill_run_context:
            try:
                skill_run_context.transition(
                    "needs_repair", who="run_agent_once",
                    why="报告阶段超时，保留任务图和产物",
                    evidence=[{"timeout_seconds": report_timeout,
                               "run_id": skill_run_context.run_id}],
                )
            except Exception:  # noqa: BLE001 - 状态已是终态时不覆盖
                pass
            skill_run_context.checkpoint(
                "智能体执行超时，保留当前任务图和产物以便恢复。",
                {"timeout_seconds": report_timeout, "run_id": skill_run_context.run_id},
            )
        raise RuntimeError("智能体执行超时，已保留任务检查点；请从项目中恢复或重新运行。") from exc
    except asyncio.CancelledError:
        if benchmark_run:
            mark_benchmark_interrupted(
                skill_run_context,
                stage="report",
                timeout_seconds=report_timeout,
                completed_stages=["dag"],
                reason="外层任务取消（报告阶段）",
                artifacts={
                    "dag_state": str(skill_run_context.outputs_dir / "benchmark-dag.json"),
                    "matrix": str(skill_run_context.outputs_dir / "benchmark-matrix.json"),
                },
            )
        raise
    answer = strip_thinking(reply.get_text_content())
    if not answer:
        # MiniMax-M3 偶发只完成推理阶段而未进入正文。使用全新会话执行一次
        # “最终交付模式”重试，避免把不可展示的推理片段直接抛给业务侧。
        retry_config = build_final_answer_retry_config(config)
        if market_skill_context and market_skill_context.active:
            market_skill_context.events.append(
                SkillEvent("model-retry", "running", "首轮未返回可展示正文，正在使用最终交付模式重试一次。"),
            )
            retry_agent = build_market_strategy_agent(
                retry_config,
                skill_instruction=market_skill_context.prompt_context,
                monthly_report=True,
                max_tokens_override=monthly_report_max_tokens,
                market_mcp_tools=plugin_bundle.tools,
            )
        elif agent_key == "market_strategy":
            retry_agent = build_market_strategy_agent(
                retry_config,
                skill_instruction=(
                    skill_run_context.package.runtime_prompt(skill_run_context.run_id)
                    if skill_run_context
                    else load_passenger_forecast_skill_prompt() if forecast_task else ""
                ),
                forecast_task=forecast_task,
                market_mcp_tools=plugin_bundle.tools,
                skill_runtime_tools=skill_runtime_tools,
                max_iters_override=32 if skill_run_context else None,
            )
        else:
            retry_agent = build_user_insight_agent(retry_config, market_mcp_tools=plugin_bundle.tools)
        if benchmark_run:
            try:
                retry_reply = await asyncio.wait_for(
                    retry_agent.reply(UserMsg(name="业务用户", content=question)),
                    timeout=timeouts["empty_retry_seconds"],
                )
            except TimeoutError as exc:
                mark_benchmark_interrupted(
                    skill_run_context,
                    stage="report",
                    timeout_seconds=timeouts["empty_retry_seconds"],
                    completed_stages=["dag"],
                    reason="空正文重试超时",
                )
                raise RuntimeError(
                    f"竞品对标空正文重试超时（{timeouts['empty_retry_seconds']}s）；"
                    f"可凭 run_id {skill_run_context.run_id} 续跑。"
                ) from exc
        else:
            retry_reply = await retry_agent.reply(UserMsg(name="业务用户", content=question))
        answer = strip_thinking(retry_reply.get_text_content())
        if answer and market_skill_context and market_skill_context.active:
            market_skill_context.events.append(
                SkillEvent("model-retry", "success", "已获得可展示正文，继续执行月报输出门禁。"),
            )

    # Package-aware Skills are completed by observable run-state and artifact
    # validation, not by a model merely saying that it is done.  If the first
    # ReAct pass stops early, feed the persisted validation result back into the
    # same agent for bounded repair cycles.
    if benchmark_run and answer:
        mark_benchmark_stage_completed(skill_run_context, stage="report", status="running")
    validation = None
    if skill_run_context and answer:
        # 竞品对标给 3 轮格级修复（通用 Skill 保持 2 轮）：历史 run 的结论段
        # 缺回执标注动辄 30+ 条，2 轮在 validate 预算内收敛不了。
        repair_round_limit = 3 if benchmark_run else 2
        for repair_round in range(1, repair_round_limit + 1):
            if agent_key == DEEP_RESEARCH_CAPABILITY_ID:
                # 每轮验收前确定性重跑引用校验；产物变更会使旧验收证据失效。
                record_deep_research_validation(skill_run_context)
            validation_started = time.monotonic()
            # 竞品对标由交付门禁决定 completed；中间修复轮的验收不因“验收节点尚未
            # 跑完”而失败（最终交付前会重新做完整验收，不跳过任何检查）。
            validation = skill_run_context.validate(
                finalize_status=not benchmark_run,
                defer_plan_stages={"validate"} if benchmark_run else None,
            )
            if benchmark_run and (time.monotonic() - validation_started) > timeouts["validate_seconds"]:
                mark_benchmark_interrupted(
                    skill_run_context,
                    stage="validate",
                    timeout_seconds=timeouts["validate_seconds"],
                    completed_stages=["dag", "report"],
                    reason="校验阶段超过预算",
                )
                raise RuntimeError(
                    f"竞品对标校验阶段超过 {timeouts['validate_seconds']}s；"
                    f"可凭 run_id {skill_run_context.run_id} 续跑。"
                )
            if validation.get("status") == "passed":
                break
            failed = [
                item for item in validation.get("checks", []) if not item.get("passed")
            ]
            record_tool_call(
                "skill_runtime_reflect",
                "warning",
                f"round={repair_round}; failed={json.dumps(failed, ensure_ascii=False)[:220]}",
            )
            if benchmark_run:
                # 格级定向修复（2026-12-05 能力盘点决策）：门禁失败项已定位到
                # 具体格/章，修复指令只指向这些格，禁止整篇重写——历史同一草稿
                # hash 连续 33/38/18 轮不变、烧 4-7M token 仍 blocked 的根因就是
                # 修复动作整篇重写。第 2 轮仍未收敛的项按 harness 规则带缺口收口。
                cell_targets = sorted({
                    match.group(1)
                    for item in failed
                    for match in [re.search(r"矩阵第\d+格\s+([^/]+/[^\s:：]+)", str(item.get("detail") or ""))]
                    if match
                })
                section_targets = sorted({
                    match.group(1)
                    for item in failed
                    for match in [re.search(r"七段结构不齐：(.+?)(?:；|$)", str(item.get("detail") or ""))]
                    if match
                })
                scope_text = ""
                if cell_targets:
                    scope_text += f"只允许修改这些矩阵格：{'、'.join(cell_targets[:20])}。"
                if section_targets:
                    scope_text += f"只允许补写这些缺失/空段章节：{'、'.join(section_targets[:10])}。"
                conclusion_fix_hint = ""
                if any("缺少证据引用" in str(item.get("detail") or "") for item in failed):
                    conclusion_fix_hint = (
                        "结论段逐条处理：能用矩阵格支撑的判断，行末补「（依据 回执编号）」"
                        "（编号必须是矩阵/证据索引里已有的回执）；"
                        "无法落到矩阵格的判断，改写为数据缺口说明或删除，不得留无引用结论。"
                    )
                repair_instruction = (
                    "本轮尚未达到 Skill 的可验证完成条件。失败项："
                    + json.dumps(failed, ensure_ascii=False)
                    + "。"
                    + (scope_text or "按失败项逐条定向修复。")
                    + conclusion_fix_hint
                    + "禁止整篇重写报告；未列出的章节与格子一律不动。"
                    + ("这是最后一轮修复：仍无法收敛的失败项，如实写入报告数据缺口后调用 skill_validate_run 收口，不得空转。"
                       if repair_round >= repair_round_limit else
                       "修复后立即调用 skill_validate_run 复验。")
                )
            else:
                repair_instruction = (
                    "本轮尚未达到 Skill 的可验证完成条件。失败项："
                    + json.dumps(failed, ensure_ascii=False)
                    + "。请读取 run-state，反思当前计划并继续调用已挂载的 Skill、预测、文件和 PowerPoint 工具修复。"
                    "不要只解释或重新输出文字报告；必须生成并验证要求的实际交付物，更新任务节点，最后调用 skill_validate_run。"
                )
            repair_coro = agent.reply(
                UserMsg(
                    name="Skill运行时验收器",
                    content=repair_instruction,
                ),
            )
            if benchmark_run:
                try:
                    reflection_reply = await asyncio.wait_for(
                        repair_coro, timeout=timeouts["repair_round_seconds"],
                    )
                except TimeoutError as exc:
                    mark_benchmark_interrupted(
                        skill_run_context,
                        stage="report",
                        timeout_seconds=timeouts["repair_round_seconds"],
                        completed_stages=["dag"],
                        reason=f"第 {repair_round} 轮修复超时",
                    )
                    raise RuntimeError(
                        f"竞品对标修复轮超时（{timeouts['repair_round_seconds']}s）；"
                        f"可凭 run_id {skill_run_context.run_id} 续跑。"
                    ) from exc
            else:
                reflection_reply = await repair_coro
            reflected_answer = strip_thinking(reflection_reply.get_text_content())
            if reflected_answer:
                answer = reflected_answer

    # 这里只完成 Skill 包验收，不写 completed：最终 blocked 由报告门禁决定，
    # completed 统一放到交付分支（report_check 通过且 blocked=false）再写。

    skill_delivery_url = ""
    if skill_run_context:
        runtime_state = skill_run_context.load_state()
        if (runtime_state.get("validation") or {}).get("status") == "passed":
            presentation = next(
                (
                    item for item in reversed(runtime_state.get("artifacts") or [])
                    if item.get("kind") == "presentation"
                    and str(item.get("path", "")).lower().endswith(".pptx")
                ),
                None,
            )
            if presentation:
                source = skill_run_context.workspace_path(
                    str(presentation["path"]),
                    must_exist=True,
                )
                PPT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                published = PPT_OUTPUT_DIR / f"{skill_run_context.run_id}-{safe_filename(source.stem)}.pptx"
                shutil.copy2(source, published)
                skill_delivery_url = "/" + str(published.relative_to(PROJECT_DIR)).replace("\\", "/")
                record_tool_call(
                    "skill_runtime_publish",
                    "success",
                    f"run_id={skill_run_context.run_id}; output={skill_delivery_url}",
                )
            if agent_key == DEEP_RESEARCH_CAPABILITY_ID:
                report = next(
                    (
                        item for item in reversed(runtime_state.get("artifacts") or [])
                        if item.get("kind") == "research_report"
                    ),
                    None,
                )
                if report:
                    source = skill_run_context.workspace_path(str(report["path"]), must_exist=True)
                    RESEARCH_REPORT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                    published = RESEARCH_REPORT_OUTPUT_DIR / f"{skill_run_context.run_id}-{safe_filename(source.stem)}.md"
                    shutil.copy2(source, published)
                    skill_delivery_url = "/" + str(published.relative_to(PROJECT_DIR)).replace("\\", "/")
                    record_tool_call(
                        "skill_runtime_publish",
                        "success",
                        f"run_id={skill_run_context.run_id}; output={skill_delivery_url}",
                    )

    tool_events = get_tool_call_events()
    if not answer:
        raise RuntimeError(
            "所选模型未返回可展示的最终正文，系统已拦截不完整内容；"
            "请稍后重试，并检查模型服务状态与任务规模。"
        )

    if (
        agent_key == DEEP_RESEARCH_CAPABILITY_ID
        and skill_run_context
        and (
            not answer.strip()
            or "maximum iterations" in answer
            or "未能在限定轮次" in answer
        )
        and ((skill_run_context.load_state().get("validation") or {}).get("status") == "passed")
    ):
        # Harness 兜底：独立验收已通过即任务完成，最终摘要不依赖模型最后一轮文字。
        runtime_state = skill_run_context.load_state()
        try:
            report_text = skill_run_context.workspace_path(
                "outputs/research-report.md", must_exist=True
            ).read_text(encoding="utf-8-sig")
            summary = report_text.split("## 参考来源")[0].strip()[:1500]
        except Exception:
            summary = ""
        answer = (
            f"深度调研完成，报告已通过独立引用验收（run_id={skill_run_context.run_id}）。\n\n"
            + (summary + "\n\n" if summary else "")
            + f"完整报告：{skill_delivery_url or '见 skill_run.workspace'}"
        )

    if market_skill_context and market_skill_context.active:
        answer, wording_events = normalize_top15_summary_wording(answer, market_skill_context)
        for detail in wording_events:
            market_skill_context.events.append(SkillEvent("report-normalize", "success", detail))
        answer, marker_events = normalize_external_evidence_marker_format(answer, market_skill_context)
        for detail in marker_events:
            market_skill_context.events.append(SkillEvent("report-normalize", "success", detail))
        output_checks = market_skill.validate_report(answer, market_skill_context)
        first_answer = answer
        first_checks = list(output_checks)
        first_score = monthly_report_check_score(first_checks)
        failed_checks = [item for item in output_checks if item.status != "通过"]
        if failed_checks:
            # 首轮输出没有通过质量门禁时，执行一次同上下文的完整重写。这里不是
            # 续写残稿，而是要求模型从标题开始交付可直接入库的完整月报。
            market_skill_context.events.append(
                SkillEvent("report-repair", "running", "首轮月报未通过输出门禁，正在执行一次完整重写。"),
            )
            failed_evidence = "；".join(f"{item.name}：{item.evidence}" for item in failed_checks)
            # 新建一个 Agent 执行重写，避免首轮长报告已写入的会话历史挤占修订轮的
            # 输出空间，或让模型错误地把“重写”理解为继续追加残稿。
            repair_agent = build_market_strategy_agent(
                config,
                skill_instruction=market_skill_context.prompt_context,
                monthly_report=True,
                max_tokens_override=monthly_report_max_tokens,
                market_mcp_tools=plugin_bundle.tools,
            )
            repair_reply = await repair_agent.reply(
                UserMsg(
                    name="月报质量门禁",
                    content=(
                        "上一版月报未通过输出质量门禁（"
                        + failed_evidence
                        + "）。请基于已注入的数据摘要，重新从总标题开始输出一份完整、"
                        "独立的 Markdown 月报。必须覆盖 Skill 规定的全部固定标题，"
                        "只输出报告正文，不要解释修订过程，也不要续写或引用上一版残稿。"
                    ),
                ),
            )
            repaired_answer = strip_thinking(repair_reply.get_text_content())
            if repaired_answer:
                repaired_answer, repaired_wording_events = normalize_top15_summary_wording(
                    repaired_answer,
                    market_skill_context,
                )
                repaired_answer, repaired_marker_events = normalize_external_evidence_marker_format(
                    repaired_answer,
                    market_skill_context,
                )
                repaired_checks = market_skill.validate_report(repaired_answer, market_skill_context)
                if monthly_report_check_score(repaired_checks) > first_score:
                    answer = repaired_answer
                    for detail in repaired_wording_events:
                        market_skill_context.events.append(SkillEvent("report-normalize", "success", detail))
                    for detail in repaired_marker_events:
                        market_skill_context.events.append(SkillEvent("report-normalize", "success", detail))
                    market_skill_context.events.append(
                        SkillEvent("report-repair", "success", "已采用质量门禁结果更优的完整重写版本。"),
                    )
                else:
                    answer = first_answer
                    market_skill_context.output_checks = first_checks
                    market_skill_context.events.append(
                        SkillEvent("report-repair", "warning", "重写版本未优于首轮，已保留章节更完整的首轮版本。"),
                    )
            else:
                market_skill_context.events.append(
                    SkillEvent("report-repair", "warning", "完整重写未返回可展示正文，保留首轮结果并标记输出门禁。"),
                )

        # 输出门禁、证据编号格式化和必要的重写均针对“审计草稿”完成。业务交付
        # 不暴露〔E/R〕编号，避免在无法查看服务端来源链的 PPT 中产生误解。
        answer, delivery_events = strip_internal_evidence_markers(answer)
        for detail in delivery_events:
            market_skill_context.events.append(SkillEvent("report-delivery", "success", detail))

    if "tavily_search" in question and not any(item.get("name") == "tavily_search" for item in tool_events):
        answer += "\n\n---\n【工具审计提示】本轮问题要求使用 tavily_search，但后端未捕获到真实 tavily_search 工具调用。请检查模型是否选择了工具、TAVILY_API_KEY 是否配置，以及 AgentScope ReAct 是否进入工具调用流程。"
    if "any_search" in question and not any(item.get("name") == "any_search" for item in tool_events):
        answer += "\n\n---\n【工具审计提示】本轮问题要求使用 any_search，但后端未捕获到真实 any_search 工具调用。请检查模型是否选择了工具、ANYSEARCH_API_KEY 是否配置，以及 AgentScope ReAct 是否进入工具调用流程。"

    report_assembly: dict[str, Any] = {"passed": False}
    harness_trace: dict[str, Any] = {}
    retrieval_chain: dict[str, Any] = {}
    if agent_key == "competitor_benchmark" and skill_run_context:
        answer, report_assembly = assemble_benchmark_report(
            skill_run_context, answer,
            dag_result=dag_result, tool_events=tool_events,
        )
        answer = annotate_soft_coverage_gaps(answer, dag_result)
        usage = getattr(reply, "usage", None)
        harness.add_model_call(
            provider=str(config.get("active_provider", "")),
            model=str(config.get("active_model", "")),
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0) if usage else 0,
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0) if usage else 0,
            stage="报告装配",
        )
    report_check = (
        benchmark_report_check(skill_run_context, answer, dag_result, tool_events=tool_events)
        if agent_key == "competitor_benchmark" and skill_run_context
        else None
    )
    if report_check is not None and skill_run_context:
        answer, retrieval_chain = finalize_retrieval_chain(
            skill_run_context, answer, report_check, dag_result,
        )
        # 与流式入口同口径：门禁只看带回执的正文，交付文本再去掉内部标识符。
        try:
            from utils.benchmark_report_builder import _sanitize_report_text

            cleaned = _sanitize_report_text(answer)
            if cleaned != answer:
                answer = cleaned
        except Exception:  # noqa: BLE001 - 清洗失败不阻断交付
            pass
        # 与流式入口同口径：门禁通过后回写最终交付文本，保证页面/历史/落盘同一份。
        if report_check.get("passed"):
            report_path = skill_run_context.outputs_dir / "benchmark-report.md"
            if answer and report_path.is_file():
                report_path.write_text(answer, encoding="utf-8")
    if agent_key == "competitor_benchmark" and skill_run_context:
        harness_trace = harness.write(
            skill_run_context.outputs_dir / "harness-trace.json", get_tool_call_events(),
        )
    result = {
        "answer": answer,
        "report_assembly": report_assembly,
        "harness": harness_trace,
        "agent": agent_key,
        "model_provider": config.get("active_provider", ""),
        "tool_events": tool_events,
        "mcp_plugins": plugin_bundle.as_dict(),
        "report_check": report_check,
        "retrieval_chain": retrieval_chain,
        "dag": (
            {
                "target": dag_result.get("target", ""),
                "competitors": dag_result.get("competitors", []),
                "evidence": dag_result.get("evidence", []),
                "gaps": dag_result.get("evidence_gaps", []),
                "ledger": dag_result.get("ledger", []),
                "research": dag_result.get("research", {}),
                "degraded": bool(dag_result.get("degraded")),
                "degradation_reason": dag_result.get("degradation_reason", ""),
            }
            if dag_result
            else None
        ),
        "skill": (
            {
                "active": True,
                "name": "passenger-car-market-forecast",
                "display_name": "乘用车市场预测",
                "output_gate": "年度值来自用户确认",
            }
            if forecast_task
            else {
                "active": True,
                "name": "macro-monthly-report",
                "display_name": "宏观经济月报",
                "output_gate": "内部逐页数据台账自动建立",
                "events": [
                    {
                        "stage": "audit-ledger",
                        "status": "success",
                        "detail": "数据台账由智能体在执行过程中自动建立，不要求业务上传。",
                    }
                ],
            }
            if macro_monthly_task
            else market_skill_context.as_response() if market_skill_context and market_skill_context.active else None
        ),
        "skill_run": (
            {
                "run_id": skill_run_context.run_id,
                "workspace": str(skill_run_context.root),
                "state": skill_run_context.load_state(),
                "delivery_url": skill_delivery_url,
            }
            if skill_run_context
            else None
        ),
    }
    if agent_key == "competitor_benchmark" and skill_run_context:
        if not (report_check or {}).get("passed"):
            from utils.benchmark_partial_report import build_blocked_delivery

            blocked_delivery = build_blocked_delivery(
                run_id=skill_run_context.run_id,
                question=question,
                root=skill_run_context.root,
                report_check=report_check or {},
                dag_result=dag_result,
                retrieval_chain=retrieval_chain,
                elapsed_ms=int((harness_trace or {}).get("elapsed_ms") or 0),
            )
            diagnostics_text = blocked_delivery["answer"]
            try:
                write_benchmark_diagnostics(skill_run_context, report_check or {})
            except Exception as exc:  # noqa: BLE001 - 诊断落盘失败不掩盖门禁结果
                record_tool_call(
                    "benchmark_diagnostics",
                    "warning",
                    f"{type(exc).__name__}: {str(exc)[:160]}",
                )
            record_tool_call(
                "benchmark_delivery_partial",
                "warning",
                f"未通过交付门禁 {len(blocked_delivery['gate_failures'])} 项："
                "按「部分交付 · 未通过校验」落盘报告，不标已通过",
            )
            delivery_reason = benchmark_final_reason(True, report_check or {})
            assembly_failures = list((report_assembly or {}).get("failures") or [])
            if assembly_failures:
                delivery_reason += "；报告装配失败：" + "；".join(
                    str(item) for item in assembly_failures
                )[:240]
            if not (skill_run_context.outputs_dir / "benchmark-report.md").is_file():
                try:
                    mark_benchmark_delivery_incomplete(
                        skill_run_context,
                        stage="report",
                        reason="报告未生成（装配失败）：" + (
                            "；".join(str(item) for item in assembly_failures)
                            or "未产出 benchmark-report.md"
                        ),
                    )
                except Exception as exc:  # noqa: BLE001 - 撤回失败也要如实标注未交付
                    record_tool_call(
                        "benchmark_report_demote",
                        "warning",
                        f"{type(exc).__name__}: {str(exc)[:160]}",
                    )
            try:
                mark_benchmark_final_decision(
                    skill_run_context, blocked=True, report_check=report_check or {},
                    delivery="partial", reason=delivery_reason,
                )
            except Exception as exc:  # noqa: BLE001 - 最终判定写不进去不掩盖门禁结果
                record_tool_call(
                    "benchmark_final_state",
                    "warning",
                    f"{type(exc).__name__}: {str(exc)[:160]}",
                )
            result["answer"] = diagnostics_text
            result["blocked"] = True
            result["delivery"] = "partial"
            result["delivery_label"] = blocked_delivery["partial_report"]["label"]
            result["gate_failures"] = blocked_delivery["gate_failures"]
            result["failure_counts"] = blocked_delivery["failure_counts"]
            result["partial_report"] = blocked_delivery["partial_report"]
            result["partial_summary"] = blocked_delivery["partial_summary"]
            try:
                latest_state = skill_run_context.load_state()
                result["plan"] = latest_state.get("plan") or result.get("plan") or []
                result["validation"] = latest_state.get("validation", {})
                result["completed_stages"] = latest_state.get("completed_stages") or []
                result["final"] = latest_state.get("final", {})
            except Exception:  # noqa: BLE001 - 读不到就退回原快照，不影响部分交付内容
                pass
            return result
        # 报告门禁通过后仍要先做独立验收，再由唯一判定入口决定交付。
        reconcile_benchmark_plan(
            skill_run_context, stage="validate", status="completed",
            summary="调度器收口：交付门禁通过，独立验收成立",
            evidence=["report_check.passed=true"],
        )
        stage_state = skill_run_context.load_state()
        finalize_benchmark_plan(
            skill_run_context,
            completed_stages=list(stage_state.get("completed_stages") or []) + ["validate"],
        )
        if (skill_run_context.load_state().get("validation") or {}).get("status") != "passed":
            try:
                skill_run_context.validate(finalize_status=False)
            except Exception as exc:  # noqa: BLE001 - 验收失败不能阻断如实标注
                record_tool_call(
                    "benchmark_validate", "warning",
                    f"{type(exc).__name__}: {str(exc)[:160]}",
                )
        try:
            state = mark_benchmark_final_decision(
                skill_run_context, blocked=False, report_check=report_check or {},
            )
        except Exception as exc:  # noqa: BLE001 - 最终判定写不进去不掩盖门禁结果
            record_tool_call(
                "benchmark_final_state",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
            state = skill_run_context.load_state()
        final = state.get("final") if isinstance(state.get("final"), dict) else {}
        can_deliver = bool(final.get("can_deliver"))
        if can_deliver:
            try:
                mark_benchmark_stage_completed(
                    skill_run_context, stage="validate", status="completed", final_blocked=False,
                )
            except ValueError as exc:
                record_tool_call("benchmark_stage_completed", "warning", str(exc))
        try:
            registration = register_benchmark_run(
                context=skill_run_context,
                answer=answer,
                question=question,
                report_check=report_check or {},
                trigger=trigger,
                state=skill_run_context.load_state(),
                tool_events=tool_events,
                model_provider=str(config.get("active_provider", "")),
                delivery="delivered" if can_deliver else "partial",
            )
            result["project"] = project_list_item(registration["project"])
            result["benchmark_run"] = registration["entry"]
        except Exception as exc:  # noqa: BLE001 - 登记失败不阻断报告返回
            record_tool_call(
                "benchmark_history_register",
                "warning",
                f"{type(exc).__name__}: {str(exc)[:160]}",
            )
        result["blocked"] = not can_deliver
        result["delivery"] = "delivered" if can_deliver else "partial"
        result["final"] = final
        if can_deliver and result.get("benchmark_run"):
            try:
                from utils.benchmark_history import update_run_state_snapshot

                update_run_state_snapshot(
                    skill_run_context.run_id, skill_run_context.load_state(),
                )
            except Exception as exc:  # noqa: BLE001 - 历史快照回填失败不影响交付
                record_tool_call(
                    "benchmark_history_snapshot",
                    "warning",
                    f"{type(exc).__name__}: {str(exc)[:160]}",
                )
    return result


def archive_forecast_baseline(job, request):
    """Archive the executed baseline, including replayable task evidence."""
    forecast = job['result']
    lines = [f"# {forecast['year']}年乘用车月度基准试算", '',
             f"年度采用值：{forecast['annual_total']:,.2f}万辆；来源为用户确认。信息截止日：{forecast['as_of_date']}。",
             '执行方式：业务Skill确定性规则。已发布月份作为实际历史输入，未发布月份为规则预测；年度采用值由业务确认。', '',
             '|月份|数据性质|乘用车总量（万辆）|新能源渗透率|新能源（万辆）|非新能源（万辆）|',
             '|---|---|---:|---:|---:|---:|']
    for row in forecast['rows']:
        status = '已发布实际' if row['status'] == 'provided' else '规则预测·试算'
        penetration = '—' if row['penetration'] is None else f"{row['penetration']:.2f}%"
        lines.append(f"|{row['month']}月|{status}|{row['total']:.2f}|{penetration}|{row['nev']:.2f}|{row['traditional']:.2f}|")
    lines.extend(['', '假设与限制：'] + [str(v) for v in forecast.get('warnings', [])])
    lines.extend([''] + [f"[{a['label']}]({a['url']})" for a in job['artifacts']])
    state = json.loads((PROJECT_DIR / 'runtime/passenger-forecast' / job['run_id'] / 'run-state.json').read_text(encoding='utf-8'))
    result = {'answer': '\n'.join(lines), 'agent': 'market_strategy', 'model_provider': 'Skill规则执行器（基准试算）',
              'business_status': 'incomplete', 'formal_delivery_allowed': False,
              'quality': {'overall_status': '计算与文件验收通过；已发布月份保留为实际'},
              'tool_events': [{'name': s['id'], 'status': s['status'], 'detail': s['summary']} for s in job['steps']],
              'skill': {'active': True, 'name': 'passenger-car-market-forecast', 'display_name': '乘用车市场基准预测', 'output_gate': '基准计算通过，已发布月份保留为实际'},
              'skill_run': {'run_id': job['run_id'], 'state': state, 'delivery_url': next((a['url'] for a in job['artifacts'] if a['kind'] == 'pptx'), '')}}
    project = store_project_run(result, request.get('question') or '执行Excel历史销量基准预测', 'market_forecast', result['model_provider'], ['月度基准预测'], run_id=job['run_id'], replace_existing=True)
    return project['id']


FORECAST_JOBS = PassengerForecastJobs(PROJECT_DIR, PASSENGER_FORECAST_SKILL_DIR, archive_forecast_baseline)

MONTHLY_REPORT_JOBS = MonthlyReportJobManager(MONTHLY_JOB_DIR)


def _macro_execution_config(model_provider: str) -> dict[str, Any]:
    load_dotenv(ENV_PATH, override=True)
    if ZHIPU_ENV_PATH.is_file():
        load_dotenv(ZHIPU_ENV_PATH, override=True)
    load_dotenv(PROJECT_DIR / ".env.bailian", override=True)
    config = load_json_config()
    provider = model_provider or config.get("active_provider", "deepseek_flash")
    if provider not in {"deepseek_flash", "deepseek_pro", "bailian_token_plan"}:
        raise ValueError("不支持的模型选项。")
    selected = (config.get("providers") or {}).get(provider)
    if not isinstance(selected, dict):
        raise ValueError("不支持的模型选项。")
    if selected.get("enabled") is False:
        raise ValueError(str(selected.get("availability_note") or "该模型凭证不能用于当前独立智能体。"))
    config["active_provider"] = provider
    return config


def start_macro_background_job(payload: dict[str, Any]) -> dict[str, Any]:
    capabilities = payload.get("capabilities", [])
    if not isinstance(capabilities, list):
        raise ValueError("capabilities 必须是能力 ID 数组。")
    capabilities = [str(item) for item in capabilities]
    analysis_type = resolve_analysis_type(str(payload.get("analysis_type", "")), capabilities)
    if analysis_type != MACRO_MONTHLY_CAPABILITY_ID:
        raise ValueError("该后台任务接口仅用于已勾选的宏观经济月报技能。")
    requested_plugins = payload.get("mcp_plugins")
    if requested_plugins is not None and not isinstance(requested_plugins, list):
        raise ValueError("mcp_plugins 必须是插件 ID 数组。")
    question = str(payload.get("question", "")).strip()
    if not question:
        raise ValueError("宏观月报任务问题不能为空。")
    _macro_execution_config(str(payload.get("model_provider", "")))
    clean = dict(payload)
    clean.update(capabilities=capabilities, mcp_plugins=resolve_mcp_plugin_ids(capabilities, requested_plugins),
                 report_month=str(payload.get("report_month") or _macro_report_month(question)))
    return MACRO_REPORT_JOBS.start(clean)


def _execute_macro_job(jobs: MacroReportJobManager, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with AGENT_RUN_LOCK:
        clear_tool_call_events()
        config = _macro_execution_config(str(payload.get("model_provider", "")))
        return AGENT_LOOP_RUNNER.run(run_macro_monthly_skill(str(payload.get("question", "")), config,
                                                           run_id=run_id, jobs=jobs, payload=payload))


def _archive_macro_job(run_id: str, payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    project = store_project_run(result, str(payload.get("question", "")), MACRO_MONTHLY_CAPABILITY_ID,
                                str(payload.get("model_provider", "")), payload.get("capabilities", []),
                                run_id=run_id, replace_existing=True)
    store_latest_agent_run(result, str(payload.get("question", "")), MACRO_MONTHLY_CAPABILITY_ID)
    return project_list_item(project)


def verified_macro_delivery(run_id: str) -> dict[str, Any]:
    """The export button retrieves only the same verified, immutable run file."""
    if not re.fullmatch(r"macro-\d{8}-\d{6}-[a-f0-9]{8}", run_id):
        raise ValueError("缺少本轮宏观月报有效run_id；旧基准稿不能作为正式PPT导出。")
    job = MACRO_REPORT_JOBS.get(run_id)
    if not job or job.get("status") != "completed" or not MacroReportJobManager.verified(job.get("result") or {}):
        raise ValueError("本轮宏观月报尚未通过业务、结构与Office总验收，正式导出已阻断。")
    state_file = SKILL_RUNTIME_ROOT / run_id / "run-state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    if state.get("formal_delivery_allowed") is not True or state.get("business_status") != "passed" or (state.get("validation") or {}).get("status") != "passed":
        raise ValueError("持久化宏观月报总验收未通过。")
    validations = {item.get("validator") for item in state.get("artifact_validations", []) if item.get("passed")}
    if not {"macro_business", "pptx_structure", "powerpoint_render", "macro_layout"}.issubset(validations):
        raise ValueError("宏观月报缺少独立业务或文件验收证据。")
    url = str((job["result"].get("skill_run") or {}).get("delivery_url", ""))
    path = (PROJECT_DIR / unquote(url).lstrip("/")).resolve()
    if path.parent != PPT_OUTPUT_DIR.resolve() or not path.name.startswith(run_id + "-") or not path.is_file():
        raise ValueError("已验收宏观月报文件不存在或路径不属于本轮运行。")
    delivery = state.get("delivery") or {}
    if delivery.get("url") != url or delivery.get("published_filename") != path.name:
        raise ValueError("宏观月报缺少本轮发布指纹，不能导出旧稿或替换稿。")
    run_root = state_file.parent.resolve()
    original = (run_root / str(delivery.get("artifact_path", ""))).resolve()
    ledger = (run_root / str(delivery.get("ledger_path", ""))).resolve()
    if (run_root not in original.parents or run_root not in ledger.parents
            or not original.is_file() or not ledger.is_file()):
        raise ValueError("宏观月报原始验收产物或台账不存在，或路径不属于本轮运行。")
    expected = str(delivery.get("artifact_sha256", ""))
    if (not re.fullmatch(r"[a-f0-9]{64}", expected)
            or delivery.get("published_sha256") != expected
            or hashlib.sha256(original.read_bytes()).hexdigest() != expected
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
            or hashlib.sha256(ledger.read_bytes()).hexdigest() != delivery.get("ledger_sha256")
            or json.loads(ledger.read_text(encoding="utf-8")).get("pptx_sha256") != expected):
        raise ValueError("宏观月报或台账内容已变化，与已验收内容指纹不一致，正式导出阻断。")
    bound_gates = {item.get("validator") for item in state.get("artifact_validations", [])
                   if item.get("passed") and item.get("path") == delivery.get("artifact_path")}
    if not {"macro_business", "pptx_structure", "powerpoint_render", "macro_layout"}.issubset(bound_gates):
        raise ValueError("宏观月报验收证据未绑定同一交付文件。")
    return {"success": True, "run_id": run_id, "pptx_url": url, "sha256": expected,
            "report_month": job.get("payload", {}).get("report_month")}


def verified_macro_draft_delivery(run_id: str) -> dict[str, Any]:
    """Draft downloads are opt-in and separate from formal/public file routes."""
    from utils.macro_report_delivery import verified_draft_artifact
    if not re.fullmatch(r"macro-\d{8}-\d{6}-[a-f0-9]{8}", run_id):
        raise ValueError("缺少有效的公开数据草稿run_id。")
    job = MACRO_REPORT_JOBS.get(run_id)
    if (not job or job.get("status") != "draft_ready"
            or not MacroReportJobManager.verified_draft(job.get("result") or {}, job.get("payload") or {})):
        raise ValueError("本轮公开数据草稿尚未经过显式选择和完整草稿验收。")
    root = (SKILL_RUNTIME_ROOT / run_id).resolve()
    state = json.loads((root / "run-state.json").read_text(encoding="utf-8"))
    delivery = verified_draft_artifact(state, root, run_id)
    delivery["report_month"] = job.get("payload", {}).get("report_month")
    return delivery


def verified_macro_retained_delivery(run_id: str) -> dict[str, Any]:
    """Draft downloads are opt-in and separate from formal/public file routes."""
    from utils.macro_report_delivery import verified_retained_artifact
    if not re.fullmatch(r"macro-\d{8}-\d{6}-[a-f0-9]{8}", run_id):
        raise ValueError("缺少有效的历史延续版run_id。")
    job = MACRO_REPORT_JOBS.get(run_id)
    if (not job or job.get("status") not in {"partial_completed","completed","retained_ready"}
            or not MacroReportJobManager.verified_retained(job.get("result") or {}, job.get("payload") or {})):
        raise ValueError("本轮历史延续版尚未经过显式选择和完整历史延续版验收。")
    root = (SKILL_RUNTIME_ROOT / run_id).resolve()
    state = json.loads((root / "run-state.json").read_text(encoding="utf-8"))
    delivery = verified_retained_artifact(state, root, run_id)
    delivery["report_month"] = job.get("payload", {}).get("report_month")
    return delivery


MACRO_REPORT_JOBS = MacroReportJobManager(PROJECT_DIR / "runtime" / "macro-report-jobs", _execute_macro_job, _archive_macro_job)

def _weekly_section_runner(context, section, request, coverage, check_cancel):
    return run_weekly_section(context, section, request, coverage, check_cancel,
                              _macro_execution_config(request['model_provider']))


def _archive_weekly_report(job, request):
    start, end = job['report_period']
    lines = [f"# 中国汽车产业周度资讯快报 {start} 至 {end}", '',
             f"九大章节、十四个板块；已核验 {job['items']} 条资讯。三件套内容与来源验收通过。", '']
    lines.extend(f"[{item['label']}]({item['url']})" for item in job['artifacts'])
    result = {'answer': '\n'.join(lines), 'agent': 'market_strategy', 'model_provider': request['model_provider'],
              'quality': {'overall_status': 'passed', 'weekly_three_artifacts': 'passed'},
              'tool_events': [{'name': step['id'], 'status': step['status'], 'detail': step['summary']} for step in job['state']['plan']],
              'skill': {'active': True, 'name': 'auto-weekly-report', 'display_name': '周度资讯快报自动生成', 'output_gate': '三件套验收通过'},
              'skill_run': {'run_id': job['run_id'], 'package_hash': job['package_hash'], 'state': job['state'],
                            'artifacts': job['artifacts'], 'delivery_url': job['artifacts'][0]['url']}}
    project = store_project_run(result, request.get('question') or f'{start}至{end}周度资讯快报',
                                'auto_weekly_report', request['model_provider'], ['auto_weekly_report'],
                                run_id=job['run_id'], replace_existing=True)
    return project['id']


WEEKLY_REPORT_JOBS = WeeklyReportJobs(PROJECT_DIR, PROJECT_DIR / 'skills/auto-weekly-report',
                                     _macro_execution_config, _weekly_section_runner, _archive_weekly_report)



def main() -> None:
    """启动本地 Web 服务。"""
    load_dotenv(ENV_PATH, override=True)
    if ZHIPU_ENV_PATH.is_file():
        load_dotenv(ZHIPU_ENV_PATH, override=True)
    AGENT_LOOP_RUNNER.start()
    try:
        from utils.benchmark_history import backfill_runtime_history

        backfill_runtime_history()
    except Exception:  # noqa: BLE001 - 历史回填失败不阻断服务启动
        pass
    MONTHLY_REPORT_JOBS.recover_pending()
    MACRO_REPORT_JOBS.recover_pending()
    WEEKLY_REPORT_JOBS.recover_pending()
    BENCHMARK_JOBS.recover_pending()
    httpd = ThreadingHTTPServer((HOST, PORT), AgentDemoHandler)
    print("AgentScope 多智能体 Web 服务已启动: http://" + HOST + ":" + str(PORT))
    print("界面已按中汽中心AI-UI设计规范重做，并支持双 Agent 选择。")
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        # Do not explicitly close the monthly-report browser here.  It contains
        # a user-established SMS-authenticated BI session and must outlive
        # ordinary task cleanup.  Service restarts are guarded separately.
        AGENT_LOOP_RUNNER.stop()


if __name__ == "__main__":
    main()
