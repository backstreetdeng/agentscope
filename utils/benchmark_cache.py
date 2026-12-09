"""竞品对标结果级缓存：只缓存可复用的确定性结果，不缓存时效结论。

严格范围（与业务口径对齐）：
- 可缓存：款型硬参数、官方配置页解析结果、car_id 与款型映射、检索到的 URL 清单、
  空/失败结果（短 TTL）。
- 绝不缓存：月销量、价格权益与优惠、政策生效/过期状态、口碑与访谈样本、任何
  “最新/当前”类结论。

缓存键固定包含 batch（入库批次/版本）与 as_of（运行日）；批次变化即自然失效。
结果落盘到 ``runtime/benchmark-cache/<category>/<key>.json``，可直接审阅。
命中写 ``cache_hit``，由 DAG 节点/工具回执与最终结果透出。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_ROOT = PROJECT_DIR / "runtime" / "benchmark-cache"

CONFIG_SECTION = "benchmark_cache"

# 仅这些分类允许落缓存；其余工具一律直连。
CATEGORY_TRIM_SPEC = "trim_spec"
CATEGORY_CAR_ID_MAP = "car_id_map"
CATEGORY_CONFIG_PAGE = "config_page"
CATEGORY_URL_LIST = "url_list"
CATEGORY_EMPTY_FAILURE = "empty_failure"

TRIM_SPEC_TOOLS = frozenset({"miit_get_model_detail"})
CAR_ID_MAP_TOOLS = frozenset({"miit_search_models"})
SEARCH_TOOLS = frozenset({
    "searxng_search", "any_search", "tavily_search", "agent_reach_search",
})
READER_TOOLS = frozenset({
    "web_fetch", "playwright_scraper", "firecrawl_scraper", "web_reader",
})

# 工具名命中即拒绝缓存：销量/价格/政策/口碑/访谈/月报。
NEVER_CACHE_PATTERN = re.compile(
    r"(?:sales|price|policy|reputation|interview|battle|survey|monthly|latest|current)",
    re.I,
)
# 参数意图命中即拒绝缓存（避免换词绕过工具名）。
SENSITIVE_INTENT_PATTERN = re.compile(
    r"(?:最新|当前|实时|今日|今天|现价|优惠|权益|售价|指导价|价格|月销|销量|政策|口碑|访谈|上市)",
    re.I,
)

DEFAULT_TTL_SECONDS = {
    CATEGORY_TRIM_SPEC: 7 * 24 * 3600,
    CATEGORY_CAR_ID_MAP: 7 * 24 * 3600,
    CATEGORY_CONFIG_PAGE: 7 * 24 * 3600,
    CATEGORY_URL_LIST: 3 * 3600,
    CATEGORY_EMPTY_FAILURE: 15 * 60,
}

STATUS_OK = "ok"
STATUS_EMPTY = "empty"
STATUS_ERROR = "error"


def tool_basename(name: Any) -> str:
    text = str(name or "")
    return text.rsplit("__", 1)[-1].strip()


def _flatten_args(args: Any) -> str:
    try:
        return json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001 - 无法序列化时按空参数处理
        return "{}"


def _specid_from_url(url: str) -> str:
    match = re.search(r"[?&]specid=(\d+)", url)
    if match:
        return match.group(1)
    match = re.search(r"/config/(?:spec|series)/(\d+)", url)
    return match.group(1) if match else ""


def _official_config_url(url: str) -> bool:
    from utils.benchmark_config_pages import CONFIG_PAGE_PATTERN

    return bool(CONFIG_PAGE_PATTERN.search(str(url or "")))


@dataclass
class CacheHit:
    """一次缓存命中的可审计结果。"""

    key: str
    category: str
    status: str
    text: str
    error: str
    content_sha256: str
    created_at: str
    expires_at: str
    path: str
    cache_hit: bool = True


class BenchmarkResultCache:
    """落盘的结果级缓存；跨 run 复用，批次变化失效。"""

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        root: Path | str | None = None,
        clock=None,
    ) -> None:
        section = {}
        if isinstance(config, dict) and isinstance(config.get(CONFIG_SECTION), dict):
            section = dict(config[CONFIG_SECTION])
        self.enabled = bool(section.get("enabled", True))
        self.batch = str(
            section.get("batch") or os.getenv("BENCHMARK_CACHE_BATCH") or "unversioned"
        )
        self.as_of = str(section.get("as_of") or datetime.now().strftime("%Y-%m-%d"))
        self.root = Path(root or section.get("root") or DEFAULT_CACHE_ROOT)
        ttl_override = section.get("ttl_seconds") if isinstance(section.get("ttl_seconds"), dict) else {}
        self.ttl = dict(DEFAULT_TTL_SECONDS)
        for key, value in ttl_override.items():
            try:
                self.ttl[str(key)] = max(1, int(value))
            except (TypeError, ValueError):
                continue
        self._clock = clock or time.time
        self.stats: dict[str, dict[str, int]] = {}

    # ---- 分类与键 ----

    def classify(self, tool: str, args: dict[str, Any] | None) -> str | None:
        """返回缓存分类；不允许缓存时返回 None。"""
        if not self.enabled:
            return None
        base = tool_basename(tool)
        if not base or NEVER_CACHE_PATTERN.search(base):
            return None
        args = args if isinstance(args, dict) else {}
        if base in TRIM_SPEC_TOOLS:
            return None if self._sensitive_intent(args) else CATEGORY_TRIM_SPEC
        if base in CAR_ID_MAP_TOOLS:
            return None if self._sensitive_intent(args) else CATEGORY_CAR_ID_MAP
        if base in READER_TOOLS:
            url = str(args.get("url") or "")
            # 官方配置页允许缓存；参数意图不参与判定，避免把配置页里的指导价误伤。
            return CATEGORY_CONFIG_PAGE if _official_config_url(url) else None
        if base in SEARCH_TOOLS:
            return None if self._sensitive_intent(args) else CATEGORY_URL_LIST
        return None

    def _sensitive_intent(self, args: dict[str, Any]) -> bool:
        text = " ".join(
            str(value) for value in args.values() if isinstance(value, (str, int, float))
        )
        return bool(SENSITIVE_INTENT_PATTERN.search(text))

    def cache_key(
        self, tool: str, args: dict[str, Any] | None, category: str, *,
        failure: bool = False,
    ) -> str:
        base = tool_basename(tool)
        args = args if isinstance(args, dict) else {}
        material: dict[str, Any] = {
            "v": 1,
            "tool": base,
            "category": category,
            "args": args,
            "batch": self.batch,
        }
        if failure:
            material["status_class"] = "empty_failure"
        # as_of 只对时效敏感的分类入键；款型/映射类由 batch 失效即可。
        if category in (CATEGORY_URL_LIST, CATEGORY_EMPTY_FAILURE):
            material["as_of"] = self.as_of
        if category == CATEGORY_CONFIG_PAGE:
            url = str(args.get("url") or "")
            material["specid"] = _specid_from_url(url)
        payload = json.dumps(material, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    # ---- 读写 ----

    def get(self, tool: str, args: dict[str, Any] | None) -> CacheHit | None:
        category = self.classify(tool, args)
        if category is None:
            return None
        hit = self._read_entry(tool, args, category, failure=False)
        if hit is not None:
            return hit
        # 成功结果优先；没有再查空/失败结果（短 TTL）。
        return self._read_entry(tool, args, category, failure=True)

    def _read_entry(
        self, tool: str, args: dict[str, Any] | None, category: str, *,
        failure: bool,
    ) -> CacheHit | None:
        key = self.cache_key(tool, args, category, failure=failure)
        path = self._entry_path(category, key)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if not failure:
                self._bump(category, "miss")
            return None
        try:
            expires = float(payload.get("expires_at_ts") or 0)
        except (TypeError, ValueError):
            expires = 0
        if expires and expires < float(self._clock()):
            self._bump(category, "expired")
            return None
        text = str(payload.get("text") or "")
        expected = str(payload.get("content_sha256") or "")
        actual = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if expected and expected != actual:
            # 内容被改过：当失效处理，不返回不可信结果。
            self._bump(category, "hash_mismatch")
            return None
        payload["hits"] = int(payload.get("hits") or 0) + 1
        payload["last_hit_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        self._bump(category, "hit")
        return CacheHit(
            key=key, category=category, status=str(payload.get("status") or STATUS_OK),
            text=text, error=str(payload.get("error") or ""),
            content_sha256=actual, created_at=str(payload.get("created_at") or ""),
            expires_at=str(payload.get("expires_at") or ""), path=str(path),
        )

    def put(
        self,
        tool: str,
        args: dict[str, Any] | None,
        text: str,
        *,
        status: str = STATUS_OK,
        error: str = "",
    ) -> bool:
        category = self.classify(tool, args)
        if category is None:
            return False
        text = str(text or "")
        if not text.strip() and status == STATUS_OK:
            status = STATUS_EMPTY
        ttl = int(self.ttl.get(category) or 0)
        if status in (STATUS_EMPTY, STATUS_ERROR):
            # 空/失败结果统一短 TTL，避免把临时故障固化一天。
            ttl = min(ttl or DEFAULT_TTL_SECONDS[CATEGORY_EMPTY_FAILURE],
                      DEFAULT_TTL_SECONDS[CATEGORY_EMPTY_FAILURE])
        if ttl <= 0:
            return False
        failure = status in (STATUS_EMPTY, STATUS_ERROR)
        key = self.cache_key(tool, args, category, failure=failure)
        path = self._entry_path(category, key)
        now = float(self._clock())
        payload = {
            "cache_version": 1,
            "key": key,
            "tool": tool_basename(tool),
            "category": category,
            "batch": self.batch,
            "as_of": self.as_of,
            "args": args or {},
            "status": status,
            "error": str(error or "")[:500],
            "text": text,
            "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "expires_at": datetime.fromtimestamp(now + ttl).isoformat(timespec="seconds"),
            "expires_at_ts": now + ttl,
            "ttl_seconds": ttl,
            "hits": 0,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            return False
        self._bump(category, "write")
        return True

    # ---- 统计与路径 ----

    def _entry_path(self, category: str, key: str) -> Path:
        return self.root / category / key[:2] / f"{key}.json"

    def _bump(self, category: str, name: str) -> None:
        bucket = self.stats.setdefault(category, {})
        bucket[name] = int(bucket.get(name) or 0) + 1

    def summary(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "batch": self.batch,
            "as_of": self.as_of,
            "root": str(self.root),
            "stats": {key: dict(value) for key, value in self.stats.items()},
            "hits": sum(int(row.get("hit") or 0) for row in self.stats.values()),
            "misses": sum(int(row.get("miss") or 0) for row in self.stats.values()),
        }


# ---------------------------------------------------------------------------
# 报告级缓存（同题复用）
#
# 与上面的工具结果缓存分工：工具缓存只存确定性中间结果；本缓存存“整份可交付
# 运行”（报告 + 矩阵 + 诊断 + 门禁结果），题面归一化后命中就直接返回上一次运行，
# 零模型调用。命中必须能追溯来源运行与生成时间，不能伪装成新分析。
#
# 分层失效：不按一个 TTL 一刀切。
# - hard_params：款型硬参数/配置/尺寸/智驾，长期有效（batch 变化才整体失效）。
# - sales：按统计月份判断；库内有更新月份即失效，即使没到 TTL。
# - price_rights / policy / reputation：时效性强，短周期失效。
# 任一层过期都不返回旧结论，只把这层判为需要重取；未过期层继续由既有工具缓存
# 供数，避免整体重算。
# ---------------------------------------------------------------------------

REPORT_CACHE_VERSION = 1
DEFAULT_REPORT_CACHE_ROOT = PROJECT_DIR / "runtime" / "benchmark-report-cache"

REPORT_CACHE_SECTION = "benchmark_report_cache"

LAYER_HARD = "hard_params"
LAYER_SALES = "sales"
LAYER_PRICE = "price_rights"
LAYER_POLICY = "policy"
LAYER_REPUTATION = "reputation"
REPORT_LAYERS = (LAYER_HARD, LAYER_SALES, LAYER_PRICE, LAYER_POLICY, LAYER_REPUTATION)

LAYER_LABELS = {
    LAYER_HARD: "硬参数/配置/尺寸/智驾",
    LAYER_SALES: "销量",
    LAYER_PRICE: "价格与权益",
    LAYER_POLICY: "政策",
    LAYER_REPUTATION: "口碑",
}

DEFAULT_REPORT_TTL_SECONDS = {
    LAYER_HARD: 180 * 24 * 3600,
    # 销量层正常按月份判断；月份源不可用时退化为 45 天 TTL。
    LAYER_SALES: 45 * 24 * 3600,
    LAYER_PRICE: 7 * 24 * 3600,
    LAYER_POLICY: 7 * 24 * 3600,
    LAYER_REPUTATION: 14 * 24 * 3600,
}

REPORT_REUSABLE_STATUSES = {"completed", "blocked", "partial"}


def _normalize_question_text(text: Any) -> str:
    import unicodedata

    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    value = re.sub(r"\s+", "", value)
    value = re.sub(r"[，。；;、,:：!！?？\"'“”‘’（）()\[\]【】<>《》/\\|]+", "", value)
    return value


def _question_facets(question: str, sources: list[str] | None = None) -> dict[str, Any]:
    """把题面拆成可比较的要素；只做确定性归一，不调用模型。"""
    from utils.benchmark_board_plan import infer_board_applicability

    text = str(question or "")
    years = sorted(set(re.findall(r"(20\d{2})", text)))
    price_intents = sorted(set(
        re.findall(
            r"(?:\d+(?:\.\d+)?\s*万\s*(?:级别|级|以内|内|以下|左右|以上))"
            r"|(?:\d+(?:\.\d+)?\s*[-~～至到]\s*\d+(?:\.\d+)?\s*万)"
            r"|(?:预算\s*\d+(?:\.\d+)?\s*万)",
            text,
        )
    ))
    try:
        applicability = infer_board_applicability(text)["board_applicability"]
    except Exception:  # noqa: BLE001 - 板块判定失败不阻断缓存键生成
        applicability = {}
    boards = sorted(
        key for key, value in applicability.items() if value in {"required", "optional"}
    )
    try:
        from utils.benchmark_evidence_pack import detect_powertrain

        powertrain = detect_powertrain(text)
    except Exception:  # noqa: BLE001
        powertrain = ""
    normalized = _normalize_question_text(text)
    return {
        "normalized": normalized,
        "years": years,
        "price_intents": price_intents,
        "boards": boards,
        "board_applicability": applicability,
        "powertrain": powertrain,
        "sources": sorted(str(item) for item in (sources or []) if str(item).strip()),
    }


def _default_sales_latest_month() -> str:
    """读取库内销量最新月份；失败返回空串（退化为 TTL 判断）。"""
    try:
        from tools.benchmark_sales_tools import MonthlySalesService

        service = MonthlySalesService()
        conn = service._connect()  # noqa: SLF001 - 复用只读连接配置
        try:
            with conn.cursor() as cur:
                return str((service._coverage(cur) or {}).get("data_cutoff_month") or "")
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - 数据源不可用不能阻断缓存判断
        return ""


@dataclass
class ReportCacheHit:
    """一次报告级缓存命中的可审计结果。"""

    key: str
    entry: dict[str, Any]
    path: str
    stale_layers: list[str]
    stale_reason: str = ""

    @property
    def reusable(self) -> bool:
        return not self.stale_layers

    @property
    def source_run_id(self) -> str:
        return str(self.entry.get("source_run_id") or "")

    @property
    def source_history_id(self) -> str:
        return str(self.entry.get("source_history_id") or "")

    @property
    def completed_at(self) -> str:
        return str(self.entry.get("completed_at") or "")

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "reusable": self.reusable,
            "stale_layers": list(self.stale_layers),
            "stale_reason": self.stale_reason,
            "source_run_id": self.source_run_id,
            "source_history_id": self.source_history_id,
            "completed_at": self.completed_at,
            "path": self.path,
        }


class BenchmarkReportCache:
    """整份运行结果的落盘缓存；题面归一化命中后可直接复用。"""

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        root: Path | str | None = None,
        clock=None,
        sales_month_provider: Any | None = None,
    ) -> None:
        section: dict[str, Any] = {}
        if isinstance(config, dict):
            for name in (REPORT_CACHE_SECTION, CONFIG_SECTION):
                if isinstance(config.get(name), dict):
                    section = dict(config[name])
                    break
        self.enabled = bool(section.get("enabled", True))
        self.root = Path(root or section.get("root") or DEFAULT_REPORT_CACHE_ROOT)
        self.log_path = self.root / "access.jsonl"
        ttl_override = section.get("ttl_seconds") if isinstance(section.get("ttl_seconds"), dict) else {}
        self.ttl = dict(DEFAULT_REPORT_TTL_SECONDS)
        for key, value in ttl_override.items():
            try:
                self.ttl[str(key)] = max(1, int(value))
            except (TypeError, ValueError):
                continue
        self._clock = clock or time.time
        self._sales_month_provider = sales_month_provider or _default_sales_latest_month

    # ---- 题面归一化与缓存键 ----

    def normalize(self, question: str, sources: list[str] | None = None) -> dict[str, Any]:
        return _question_facets(question, sources)

    def key_for(self, question: str, sources: list[str] | None = None) -> tuple[str, dict[str, Any]]:
        facets = self.normalize(question, sources)
        material = {
            "v": REPORT_CACHE_VERSION,
            "question": facets["normalized"],
            "years": facets["years"],
            "price_intents": facets["price_intents"],
            "boards": facets["boards"],
            "powertrain": facets["powertrain"],
            "sources": facets["sources"],
        }
        payload = json.dumps(material, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest(), facets

    def _entry_path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.json"

    # ---- 分层失效 ----

    def _layer_meta(self, layer: str, *, sales_month: str = "") -> dict[str, Any]:
        now = float(self._clock())
        ttl = int(self.ttl.get(layer) or DEFAULT_REPORT_TTL_SECONDS[layer])
        meta: dict[str, Any] = {
            "generated_at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "ttl_seconds": ttl,
            "expires_at_ts": now + ttl,
            "expires_at": datetime.fromtimestamp(now + ttl).isoformat(timespec="seconds"),
        }
        if layer == LAYER_SALES:
            meta["month"] = str(sales_month or "")
        return meta

    def stale_layers(self, entry: dict[str, Any]) -> tuple[list[str], str]:
        layers = entry.get("layers") if isinstance(entry.get("layers"), dict) else {}
        now = float(self._clock())
        stale: list[str] = []
        reasons: list[str] = []
        latest_sales = ""
        sales_checked = False
        for layer in REPORT_LAYERS:
            meta = layers.get(layer)
            if not isinstance(meta, dict):
                # 旧条目缺层信息：保守判过期，避免拿不确定的结论复用。
                stale.append(layer)
                reasons.append(f"{LAYER_LABELS[layer]}缺失效元数据")
                continue
            if layer == LAYER_SALES:
                if not sales_checked:
                    sales_checked = True
                    try:
                        latest_sales = str(self._sales_month_provider() or "")
                    except Exception:  # noqa: BLE001 - 月份源故障退化为 TTL
                        latest_sales = ""
                cached_month = str(meta.get("month") or "")
                if latest_sales and cached_month and latest_sales > cached_month:
                    stale.append(layer)
                    reasons.append(f"库内销量已更新到 {latest_sales}（旧运行 {cached_month}）")
                    continue
            try:
                expires = float(meta.get("expires_at_ts") or 0)
            except (TypeError, ValueError):
                expires = 0
            if not expires or expires < now:
                stale.append(layer)
                reasons.append(f"{LAYER_LABELS[layer]}已过期")
        return stale, "；".join(reasons)

    # ---- 读写 ----

    def lookup(
        self, question: str, sources: list[str] | None = None,
    ) -> ReportCacheHit | None:
        if not self.enabled:
            return None
        key, _facets = self.key_for(question, sources)
        path = self._entry_path(key)
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(entry, dict) or entry.get("key") != key:
            return None
        report = str(entry.get("report") or "")
        expected = str(entry.get("content_sha256") or "")
        if expected and hashlib.sha256(report.encode("utf-8")).hexdigest() != expected:
            self.log("miss", key=key, question=question, reason="内容指纹不一致")
            return None
        status = str(entry.get("status") or "")
        if status not in REPORT_REUSABLE_STATUSES:
            self.log("miss", key=key, question=question, reason=f"运行状态不可复用：{status}")
            return None
        stale, reason = self.stale_layers(entry)
        entry["hits"] = int(entry.get("hits") or 0) + 1
        entry["last_hit_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            path.write_text(json.dumps(entry, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        return ReportCacheHit(
            key=key, entry=entry, path=str(path), stale_layers=stale, stale_reason=reason,
        )

    def store(
        self,
        *,
        question: str,
        report: str,
        matrix: dict[str, Any] | None,
        diagnostics: str = "",
        report_check: dict[str, Any] | None = None,
        final: dict[str, Any] | None = None,
        run_id: str = "",
        history_id: str = "",
        workspace: str = "",
        completed_at: str = "",
        status: str = "completed",
        target: str = "",
        competitors: list[str] | None = None,
        gate_failures: list[Any] | None = None,
        sources: list[str] | None = None,
        sales_month: str = "",
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        report = str(report or "")
        if not report.strip():
            return None
        key, facets = self.key_for(question, sources)
        if not sales_month and LAYER_SALES in REPORT_LAYERS:
            try:
                sales_month = str(self._sales_month_provider() or "")
            except Exception:  # noqa: BLE001
                sales_month = ""
        layers = {
            layer: self._layer_meta(layer, sales_month=sales_month)
            for layer in REPORT_LAYERS
        }
        now = datetime.now()
        entry = {
            "cache_version": REPORT_CACHE_VERSION,
            "key": key,
            "question": str(question or ""),
            "facets": facets,
            "status": str(status or "completed"),
            "source_run_id": str(run_id or ""),
            "source_history_id": str(history_id or ""),
            "source_workspace": str(workspace or ""),
            "completed_at": str(completed_at or ""),
            "target": str(target or ""),
            "competitors": [str(item) for item in (competitors or []) if str(item).strip()],
            "report": report,
            "matrix": matrix if isinstance(matrix, dict) else {},
            "diagnostics": str(diagnostics or ""),
            "report_check": report_check if isinstance(report_check, dict) else {},
            "final": final if isinstance(final, dict) else {},
            "gate_failures": list(gate_failures or []),
            "layers": layers,
            "created_at": now.isoformat(timespec="seconds"),
            "content_sha256": hashlib.sha256(report.encode("utf-8")).hexdigest(),
            "hits": 0,
        }
        path = self._entry_path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            return None
        self.log(
            "store", key=key, question=question, history_id=history_id,
            run_id=run_id, status=status, sales_month=sales_month,
        )
        return {"key": key, "path": str(path), "facets": facets}

    # ---- 审计日志 ----

    def log(self, event: str, **fields: Any) -> None:
        """命中/未命中/强制重跑都留痕，便于事后核算省了多少调用。"""
        record = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "event": str(event),
            **{key: value for key, value in fields.items() if value is not None},
        }
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass

    def summary(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "root": str(self.root),
            "log_path": str(self.log_path),
            "layers": {layer: int(self.ttl.get(layer) or 0) for layer in REPORT_LAYERS},
        }
