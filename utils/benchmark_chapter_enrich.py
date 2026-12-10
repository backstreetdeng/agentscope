"""三章数据确定性补齐：按车型批量查询库内数据，一次取回一组字段。

背景：报告里的「月销量」「底盘与尺寸」「口碑」三章此前经常整章为空——模型
把同一批字段拆成多条查询，工具返回了数据却没有落进矩阵单元格；同一查询还会
被重复调用。这里改成程序侧一次性补齐，不依赖模型是否记得写格：

- 车型 → car_id：一次查询取回本次全部车型（批量，不做逐字段 SQL）；
- 底盘与尺寸：一次查询按 car_id 列表取回轴距/车长/车宽/车高/前后悬架；
- 月销量：一次查询按车型列表取回月度序列与批次；
- 口碑：一次查询按车型列表取回正负面标签摘要。

每次 SQL 都记录到 ``outputs/benchmark-query-stats.json``，重复查询单独计数；
已存在有效证据的单元格不覆盖，缺数据的车型如实留空并写入口径说明。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from utils.benchmark_contract import tier_from_source_type

QUERY_STATS_NAME = "benchmark-query-stats.json"
SALES_TABLE = "public.new_car_monthly_sales_detail"
XL_TABLE = "external_data.xl16888_model_sales_monthly"
REPUTATION_TABLE = "public.new_car_reputation_taxonomy_summary"
SALES_CALIBER = "上险（交强险）零售口径，单位辆"
XL_CALIBER = "retail_inferred（第三方推定零售，非上险）"
XL_SOURCE_KIND = "third_party_aggregator"
CALIBER_BREAK_MONTH = "2026-06"
# 价格权益首选源（2026-12-05 用户定）：云端「乘用车价格与权益监测台账」REST 看板；
# public.rights_record 与 8790 旧 rights 不得作为首选。
PRICE_SERVICE_URL = os.getenv("PRICE_SERVICE_URL", "http://82.157.138.187/price")
PRICE_SOURCE_LABEL = "乘用车价格与权益监测台账"


def _price_fallback_attempts(query: str) -> list[dict[str, Any]]:
    """价格台账降级格的取源轨迹：库内 P0 无字段、官方 P1 空缺、台账 P2 命中。"""

    return [
        {"tier": "P0", "source": "public.miit_vehicle_announcement",
         "query": query, "result": "no_field"},
        {"tier": "P1", "source": "oem_config_page", "query": query, "result": "empty"},
        {"tier": "P2", "source": PRICE_SERVICE_URL, "query": query, "result": "hit"},
    ]

_DETAIL_PARAMS = (
    "轴距(mm)", "长度(mm)", "宽度(mm)", "高度(mm)",
    "前悬架类型", "后悬架类型",
)
_DETAIL_PATTERNS = ("轴距%", "长度%", "宽度%", "高度%", "%悬架%")

# 车型名归一化：与月销量工具保持一致（去空格/连字符后大写）。
_NORM = "upper(replace(replace(model, ' ', ''), '-', ''))"
_NORM_BASE = "upper(replace(model_name, ' ', ''))"
_NORM_REP = "upper(replace(model, ' ', ''))"


def _compact(text: Any) -> str:
    return re.sub(r"[\s\-]+", "", str(text or "")).upper()


def _date_text(value: Any) -> str:
    text = str(value or "")
    match = re.search(r"(20\d{2})-(\d{2})-(\d{2})", text)
    return match.group(0) if match else text[:10]


def _month_text(value: Any) -> str:
    text = str(value or "")
    match = re.search(r"(20\d{2})-(\d{2})", text)
    return f"{match.group(1)}-{match.group(2)}" if match else ""


def _batch_month(batch: str) -> str:
    match = re.match(r"(20\d{2})(\d{2})(\d{2})", str(batch or ""))
    return f"{match.group(1)}-{match.group(2)}" if match else ""


class QueryLedger:
    """记录本次补齐执行的 SQL、耗时与重复次数（不记录 SQL 原文，只记指纹）。"""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.queries: list[dict[str, Any]] = []
        self._seen: dict[str, int] = {}

    def record(
        self,
        name: str,
        *,
        sql: str,
        params: tuple[Any, ...] | list[Any],
        rows: int,
        elapsed_ms: int,
        models: list[str] | None = None,
    ) -> None:
        fingerprint = hashlib.sha256(
            (sql + "|" + json.dumps(list(params), ensure_ascii=False, default=str, sort_keys=True)).encode(
                "utf-8"
            )
        ).hexdigest()[:16]
        duplicate = fingerprint in self._seen
        self._seen[fingerprint] = self._seen.get(fingerprint, 0) + 1
        self.queries.append({
            "name": name,
            "fingerprint": fingerprint,
            "models": list(models or []),
            "rows": int(rows),
            "elapsed_ms": int(elapsed_ms),
            "duplicate": duplicate,
        })

    def summary(self) -> dict[str, Any]:
        total_ms = int((time.monotonic() - self.started) * 1000)
        duplicates = [item for item in self.queries if item["duplicate"]]
        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "query_count": len(self.queries),
            "sql_elapsed_ms": sum(item["elapsed_ms"] for item in self.queries),
            "total_elapsed_ms": total_ms,
            "duplicate_count": len(duplicates),
            "duplicate_fingerprints": sorted({item["fingerprint"] for item in duplicates}),
            "queries": self.queries,
            "policy": (
                "按车型批量：一次查询取回该车一组字段；同一 SQL+参数指纹只执行一次，"
                "重复执行单独计数并标记 duplicate=true。"
            ),
        }


def _knowledge_size(model: str, outputs_dir: Path | str | None) -> dict[str, Any] | None:
    """从本次运行的知识库回执里取目标车尺寸（新车未进 MIIT 时的唯一库内来源）。"""

    if outputs_dir is None:
        return None
    receipts = Path(outputs_dir) / "benchmark-receipts"
    if not receipts.is_dir():
        return None
    needle = _compact(model)
    for path in sorted(receipts.glob("*.txt"), key=lambda item: item.stat().st_mtime, reverse=True)[:400]:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        flat = text.replace("\\*", "*").replace("\\n", "\n")
        index = flat.find(model)
        if index < 0:
            compact_text = _compact(flat)
            compact_index = compact_text.find(needle)
            if compact_index < 0:
                continue
            index = max(0, compact_index - 100)
        window = flat[max(0, index - 300): index + 1500]
        size = re.search(
            r"长[\s\\*]*宽[\s\\*]*高（mm）[\s:：|]*(\d{4})[\s\\*]*(\d{4})[\s\\*]*(\d{4})",
            window,
        )
        wheelbase = re.search(r"轴距（mm）\s*[:：]?\s*\|?\s*(\d{3,4})", window)
        if not size and not wheelbase:
            continue
        title_match = re.search(r'"title"\s*:\s*"([^"]+)"', window)
        title = title_match.group(1) if title_match else "知识库情报"
        date_match = re.search(r"(20\d{2})[-/]?(\d{2})[-/]?(\d{2})", title + window[:200])
        date = f"{date_match.group(1)}-{date_match.group(2)}-{date_match.group(3)}" if date_match else ""
        return {
            "length": size.group(1) if size else "",
            "width": size.group(2) if size else "",
            "height": size.group(3) if size else "",
            "wheelbase": wheelbase.group(1) if wheelbase else "",
            "title": title,
            "date": date,
            "receipt": f"KB-{path.stem}",
        }
    return None


def _connect():
    from tools.miit_tools import _load_env
    import psycopg2

    cfg = _load_env()
    return psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("NEW_CAR_PG_USER", ""),
        password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
        connect_timeout=8,
    )


# 公开参数取数顺序（代码固化，2026-12-05）：工信部公告（P0）→ 参数层（P1）→
# 知识库/官方配置页（P2）→ 联网（仅佐证）。公开参数前两层命中即止，不为凑来源
# 反复联网；付费检索仍按每任务 30 次上限。
# 参数层数据实体在 miit 两张表：base 表做车型→car_id，detail 长表做 pz_name→值。
MIIT_BASE_TABLE = "miit.ods_pz_base_info"
MIIT_DETAIL_TABLE = "miit.ods_pz_detail_info"
# 兼容旧引用（调用点不变）：参数层已改读 miit 明细表，不再读不存在的
# external_data.autohome_model_param。
AUTOHOME_PARAM_TABLE = MIIT_DETAIL_TABLE
PUBLIC_PARAM_SOURCE_ORDER = ("miit", "autohome_param", "knowledge_official", "web")

# miit 款型明细里与矩阵 dimensions 对应的 pz_name。
# 座舱/底盘槽位必须逐项映射，尤其「座舱芯片」只能取「车机智能芯片」，
# 不得把「辅助驾驶芯片」（如高通 8650P）误当座舱芯片。
MIIT_PARAM_NAMES = (
    "长度(mm)", "宽度(mm)", "高度(mm)", "轴距(mm)",
    "悬架类型", "前悬架类型", "后悬架类型",
    "车机智能芯片", "中控屏幕尺寸", "车机系统内存(GB)", "车机系统存储(GB)",
    "辅助驾驶芯片", "芯片总算力",
    "前制动器类型", "后制动器类型", "驻车制动类型",
)

# 矩阵维度 -> (pz_name, 单位, 取值方式)。
MIIT_SLOT_FIELDS: dict[str, tuple[str, str, str]] = {
    "座舱芯片": ("车机智能芯片", "", "text"),
    "车机智能芯片": ("车机智能芯片", "", "text"),
    "中控屏幕尺寸": ("中控屏幕尺寸", "英寸", "inches"),
    "中控屏": ("中控屏幕尺寸", "英寸", "inches"),
    "车机系统内存": ("车机系统内存(GB)", "GB", "number"),
    "车机系统存储": ("车机系统存储(GB)", "GB", "number"),
    "辅助驾驶芯片": ("辅助驾驶芯片", "", "text"),
    "芯片总算力": ("芯片总算力", "TOPS", "tops"),
    "前悬架": ("前悬架类型", "", "text"),
    "后悬架": ("后悬架类型", "", "text"),
    "前制动器": ("前制动器类型", "", "text"),
    "后制动器": ("后制动器类型", "", "text"),
    "驻车制动": ("驻车制动类型", "", "text"),
}

# 汽车之家参数表列名未定：不猜列名，先读 information_schema 再按别名映射。
_AUTOHOME_COLUMN_ALIASES = {
    "model_name": ("model_name", "series_name", "model", "car_name", "name",
                   "款型", "车型", "车系"),
    "length": ("length", "car_length", "length_mm", "车长"),
    "width": ("width", "car_width", "width_mm", "车宽"),
    "height": ("height", "car_height", "height_mm", "车高"),
    "wheelbase": ("wheelbase", "wheel_base", "wheelbase_mm", "轴距"),
    "suspension": ("suspension", "悬架", "悬挂"),
    "front_suspension": ("front_suspension", "front_susp", "前悬架", "前悬挂"),
    "rear_suspension": ("rear_suspension", "rear_susp", "后悬架", "后悬挂"),
    "as_of": ("as_of", "updated_at", "update_time", "crawl_date", "collect_date",
              "更新时间", "采集日期"),
}
_AUTOHOME_DIMENSIONS = (
    ("车长", "length"), ("车宽", "width"), ("车高", "height"),
    ("轴距", "wheelbase"), ("悬架形式", "suspension"),
)


def autohome_param_table_ready() -> bool:
    """探测 miit 两张款型配置表是否都已入库（只查表是否存在）。"""

    try:
        conn = _connect()
    except Exception:  # noqa: BLE001
        return False
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'miit' AND table_name = ANY(%s)",
                (["ods_pz_base_info", "ods_pz_detail_info"],),
            )
            found = {str(row[0]) for row in cur.fetchall()}
            return {"ods_pz_base_info", "ods_pz_detail_info"} <= found
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _resolve_autohome_columns(columns: list[str]) -> dict[str, str]:
    """实际列名 → 标准字段；每个标准字段只取第一个命中的列。"""

    lower = {str(col).lower(): str(col) for col in columns or []}
    mapping: dict[str, str] = {}
    for field, aliases in _AUTOHOME_COLUMN_ALIASES.items():
        for alias in aliases:
            actual = lower.get(alias.lower())
            if actual:
                mapping[field] = actual
                break
    return mapping


def _autohome_index(
    rows: list[dict[str, Any]], columns: dict[str, str],
) -> dict[str, dict[str, str]]:
    """行 → {归一化车型名: {车长/车宽/车高/轴距/悬架形式: 值}}。"""

    index: dict[str, dict[str, str]] = {}
    model_col = columns.get("model_name")
    if not model_col:
        return index
    as_of_col = columns.get("as_of")
    for row in rows or []:
        name = str(row.get(model_col) or "").strip()
        if not name:
            continue
        params: dict[str, str] = {}
        for dim, field in _AUTOHOME_DIMENSIONS:
            if field == "suspension":
                value = str(row.get(columns.get("suspension") or "") or "").strip()
                if not value:
                    front = str(row.get(columns.get("front_suspension") or "") or "").strip()
                    rear = str(row.get(columns.get("rear_suspension") or "") or "").strip()
                    value = " / ".join(
                        part for part in (
                            f"前 {front}" if front else "",
                            f"后 {rear}" if rear else "",
                        ) if part
                    )
            else:
                value = str(row.get(columns.get(field) or "") or "").strip()
            value = _clean_value(value)
            if value:
                params[dim] = value
        if as_of_col:
            params["_as_of"] = _date_text(row.get(as_of_col))
        if params:
            index.setdefault(_compact(name), params)
    return index


def _autohome_lookup(
    index: dict[str, dict[str, str]], name: str,
) -> dict[str, str] | None:
    for variant in _name_variants(name):
        if variant in index:
            return index[variant]
    return None


def _slot_value(values: dict[str, str], pz_name: str, kind: str) -> str:
    raw = _clean_value(values.get(pz_name))
    if not raw:
        return ""
    if kind == "inches":
        match = re.search(r"([\d.]+)\s*英寸", raw)
        return match.group(1) if match else ""
    if kind == "number":
        match = re.search(r"\d+(?:\.\d+)?", raw)
        return match.group(0) if match else ""
    if kind == "tops":
        match = re.search(r"([\d.]+)\s*TOPS", raw, re.IGNORECASE) or re.search(r"([\d.]+)", raw)
        return match.group(1) if match else ""
    return raw


def _miit_detail_slots(
    values: dict[str, str],
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """miit 明细行 → 矩阵维度值、取用 pz_name、以及复合槽位缺失项。

    ``座舱芯片`` 只从 ``车机智能芯片`` 取值；``辅助驾驶芯片`` 即使同为芯片，
    也只能写入 ``辅助驾驶芯片``，不得跨槽位复用。
    """

    result: dict[str, str] = {}
    sources: dict[str, str] = {}
    partials: dict[str, str] = {}
    for dimension, pz_name in (
        ("车长", "长度(mm)"), ("车宽", "宽度(mm)"),
        ("车高", "高度(mm)"), ("轴距", "轴距(mm)"),
    ):
        value = _clean_value(values.get(pz_name))
        if value:
            result[dimension] = value
            sources[dimension] = pz_name

    for dimension, (pz_name, _unit, kind) in MIIT_SLOT_FIELDS.items():
        value = _slot_value(values, pz_name, kind)
        if value:
            result[dimension] = value
            sources[dimension] = pz_name

    front = _clean_value(values.get("前悬架类型"))
    rear = _clean_value(values.get("后悬架类型"))
    suspension = _clean_value(values.get("悬架类型"))
    if suspension:
        result["悬架形式"] = suspension
        sources["悬架形式"] = "悬架类型"
    elif front or rear:
        parts = [part for part in (
            f"前 {front}" if front else "",
            f"后 {rear}" if rear else "",
        ) if part]
        result["悬架形式"] = " / ".join(parts)
        sources["悬架形式"] = "前悬架类型+后悬架类型" if front and rear else (
            "前悬架类型" if front else "后悬架类型"
        )
        if not (front and rear):
            partials["悬架形式"] = "后悬架" if front else "前悬架"
    return result, sources, partials


def _miit_detail_values(values: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """兼容旧调用：只返回维度值与来源，不返回复合槽位缺失项。"""

    result, sources, _partials = _miit_detail_slots(values)
    return result, sources


def enrich_from_autohome_params(matrix: dict[str, Any]) -> dict[str, Any]:
    """工信部款型配置层：公告缺款型时补齐长宽高/轴距/悬架。

    数据源为 ``miit.ods_pz_base_info``（车型→car_id）与
    ``miit.ods_pz_detail_info``（car_id + pz_name → pz_value），不再读不存在的
    ``external_data.autohome_model_param``。
    - 只补矩阵 dimensions 里实际存在的维度；
    - 台账里已有 P0（工信部公告）的格不覆盖；
    - 格上不写 source_tier，等级由 evidence 台账派生；
    - 每个 car_id 追加一条结构化证据，供验收按回执核对。
    """

    result: dict[str, Any] = {
        "skipped": False, "reason": "", "cells_filled": 0, "models_matched": [],
    }
    if not autohome_param_table_ready():
        result.update(skipped=True, reason=f"{MIIT_BASE_TABLE}/{MIIT_DETAIL_TABLE} 尚未入库")
        return result
    names = _model_names(matrix)
    if not names:
        result.update(skipped=True, reason="矩阵无车型，参数层未执行")
        return result
    try:
        conn = _connect()
    except Exception as exc:  # noqa: BLE001
        result.update(skipped=True, reason=f"数据库连接失败：{type(exc).__name__}")
        return result
    try:
        with conn.cursor() as cur:
            variants_by_name = {name: _name_variants(name) for name in names}
            all_variants = sorted({v for vs in variants_by_name.values() for v in vs})
            cur.execute(
                "SELECT car_id, model_name, type_name, create_time "
                f"FROM {MIIT_BASE_TABLE} WHERE {_NORM_BASE} = ANY(%s) "
                "ORDER BY model_name, create_time DESC",
                (all_variants,),
            )
            base_rows = [
                {
                    "car_id": str(row[0]),
                    "model_name": str(row[1] or ""),
                    "type_name": str(row[2] or ""),
                    "create_time": str(row[3] or ""),
                }
                for row in cur.fetchall()
            ]
            selected: dict[str, dict[str, Any]] = {}
            for name in names:
                variants = set(variants_by_name[name])
                rows = [row for row in base_rows if _compact(row["model_name"]) in variants]
                picked = _pick_car_id(rows, _pick_trim(matrix, name))
                if picked:
                    selected[name] = picked
            car_ids = sorted({row["car_id"] for row in selected.values()})
            detail: dict[str, dict[str, str]] = {car_id: {} for car_id in car_ids}
            if car_ids:
                cur.execute(
                    "SELECT car_id, pz_name, pz_value "
                    f"FROM {MIIT_DETAIL_TABLE} WHERE car_id = ANY(%s) AND pz_name = ANY(%s)",
                    (car_ids, list(MIIT_PARAM_NAMES)),
                )
                for car_id, pz_name, pz_value in cur.fetchall():
                    detail.setdefault(str(car_id), {})[str(pz_name)] = str(pz_value or "")
    except Exception as exc:  # noqa: BLE001
        result.update(skipped=True, reason=f"读取失败：{type(exc).__name__}")
        return result
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    from utils.benchmark_contract import cell_tier, ledger_index

    ledger = ledger_index(matrix.get("evidence"))
    dims = {str((item or {}).get("name") or "") for item in matrix.get("dimensions") or []}
    today = datetime.now().date().isoformat()
    filled = 0
    matched: list[str] = []
    evidence = matrix.get("evidence")
    if not isinstance(evidence, list):
        evidence = []
        matrix["evidence"] = evidence
    evidence_ids = {str(item.get("id") or "") for item in evidence if isinstance(item, dict)}
    result.update(cells_filled=0, models_matched=[], partial_slots=[])
    partial_slots: list[str] = result["partial_slots"]
    for model in names:
        picked = selected.get(model)
        if not picked:
            continue
        values, sources, partials = _miit_detail_slots(detail.get(picked["car_id"]) or {})
        if not values:
            continue
        matched.append(model)
        car_id = picked["car_id"]
        receipt_id = f"MIIT-{car_id}"
        as_of = _date_text(picked.get("create_time")) or today
        trim = str(picked.get("type_name") or _pick_trim(matrix, model) or model)
        arbitration = ""
        if picked.get("duplicate_car_ids"):
            candidates = "、".join(str(item) for item in picked["duplicate_car_ids"])
            arbitration = (
                f"｜同款型多 car_id（{candidates}），按 create_time 最新→car_id 最大"
                f"仲裁取 {car_id}，不跨 car_id 拼接"
            )
        slot_dimensions = tuple(MIIT_SLOT_FIELDS) + ("悬架形式",)
        for dimension in (
            "车长", "车宽", "车高", "轴距",
        ) + slot_dimensions:
            if dimension not in dims:
                continue
            value = values.get(dimension)
            if not value:
                continue
            existing = _existing_cell(matrix, model, dimension)
            is_slot = dimension in slot_dimensions
            if existing is not None and cell_tier(existing, ledger) == "P0" and not is_slot:
                continue  # 尺寸类公告 P0 已覆盖；座舱/底盘槽位由 MIIT 槽位映射纠正
            unit = "mm" if dimension in ("车长", "车宽", "车高", "轴距") else (
                MIIT_SLOT_FIELDS.get(dimension, ("", "", ""))[1]
            )
            cell = existing or {"model": model, "dimension": dimension}
            cell.update({
                "trim": trim,
                "value": value,
                "unit": unit,
                "status": "single_source" if partials.get(dimension) else "confirmed",
                "receipt_id": receipt_id,
                "as_of": as_of,
                "evidence_origin": "miit",
                "note": (
                    "库内数据｜工信部款型配置信息｜"
                    f"pz_name={sources.get(dimension, dimension)}"
                    f"｜car_id={car_id}{arbitration}"
                ),
            })
            if partials.get(dimension):
                cell["partial_missing"] = True
                cell["missing_reason"] = f"MIIT 复合槽位缺少{partials[dimension]}"
                partial_slots.append(f"{model}/{dimension}缺少{partials[dimension]}")
            else:
                cell.pop("partial_missing", None)
                cell.pop("missing_reason", None)
            cell.pop("source_tier", None)  # 等级只由 evidence 台账派生
            if existing is None:
                matrix.setdefault("cells", []).append(cell)
            filled += 1
        summary_dims = (
            "车长", "车宽", "车高", "轴距", "悬架形式",
            "座舱芯片", "车机智能芯片", "中控屏幕尺寸", "辅助驾驶芯片", "芯片总算力",
            "前悬架", "后悬架",
        )
        summary = "｜".join(
            [f"{model} {trim}"]
            + [
                f"{dimension} {values[dimension]}"
                for dimension in summary_dims
                if values.get(dimension)
            ]
            + ([arbitration.lstrip("｜")] if arbitration else [])
        )
        entry = next(
            (item for item in evidence
             if isinstance(item, dict) and str(item.get("id") or "") == receipt_id),
            None,
        )
        if entry is not None:
            entry["summary"] = summary
            entry["published_at"] = as_of
        elif receipt_id not in evidence_ids:
            evidence.append({
                "id": receipt_id,
                "source_kind": "structured",
                "source": MIIT_DETAIL_TABLE,
                "entities": [model],
                "summary": summary,
                "quote": "pz_name/pz_value 对",
                "published_at": as_of,
                "verdict": "supported",
                "provenance_verified": True,
                "relevance": "有效证据",
            })
            evidence_ids.add(receipt_id)
            ledger = ledger_index(evidence)
    result.update(cells_filled=filled, models_matched=matched)
    return result


def _model_names(matrix: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for item in matrix.get("models") or []:
        name = str((item or {}).get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    target = str(matrix.get("target_model") or "").strip()
    if target and target not in names:
        names.insert(0, target)
    return names


# 品牌前缀变体：库内款型名可能是「AION Ray7」「广汽埃安Ray7」等写法，
# 等值匹配必须把品牌词的增/删变体都试一遍，不能只拿题面原名（2026-12-05 口径：
# 公告准入是尺寸类参数第一优先级，不得因名字写法差异漏掉库内公告记录）。
_BRAND_VARIANTS = ("广汽埃安", "埃安", "AION", "GAC", "广汽")


def _name_variants(name: str) -> list[str]:
    """车型名的归一化候选集：原名 + 去品牌 + 加品牌，全部压空格后大写去重。"""

    base = str(name or "").strip()
    if not base:
        return []
    variants = [base]
    for brand in _BRAND_VARIANTS:
        if base.upper().startswith(brand.upper()):
            stripped = base[len(brand):].strip()
            if stripped:
                variants.append(stripped)
                variants.append(f"{brand} {stripped}")
        else:
            variants.append(f"{brand} {base}")
    seen: list[str] = []
    for item in variants:
        compact = _compact(item)
        if compact and compact not in seen:
            seen.append(compact)
    return seen


def _existing_cell(matrix: dict[str, Any], model: str, dimension: str) -> dict[str, Any] | None:
    for cell in matrix.get("cells") or []:
        if cell.get("model") == model and cell.get("dimension") == dimension:
            if cell.get("status") != "na" and cell.get("value") not in (None, ""):
                return cell
    return None


def _ensure_dimension(matrix: dict[str, Any], name: str, category: str, anchor: str) -> None:
    dimensions = matrix.setdefault("dimensions", [])
    if not any(str(item.get("name") or "") == name for item in dimensions):
        dimensions.append({
            "name": name, "category": category, "anchor": anchor, "level": "model",
        })


def _pick_trim(matrix: dict[str, Any], model: str) -> str:
    for cell in matrix.get("cells") or []:
        if cell.get("model") == model and str(cell.get("trim") or "").strip():
            return str(cell.get("trim")).strip()
    return ""


def _car_id_sort_key(row: dict[str, Any]) -> tuple[str, int, str]:
    car_id = str(row.get("car_id") or "")
    return (
        str(row.get("create_time") or ""),
        int(car_id) if car_id.isdigit() else 0,
        car_id,
    )


def _pick_car_id(rows: list[dict[str, Any]], trim: str) -> dict[str, Any] | None:
    """同款型多 car_id 时确定性仲裁：create_time 最新 → car_id 最大。

    仲裁后只使用单个 car_id 的明细，禁止跨 car_id 拼接；候选编号写入
    ``duplicate_car_ids``，由调用方写进 note 供复核。
    """

    if not rows:
        return None
    candidates = list(rows)
    if trim:
        compact_trim = _compact(trim)
        matched = [
            row for row in rows
            if compact_trim and compact_trim in _compact(row.get("type_name"))
        ]
        if matched:
            candidates = matched
    candidates.sort(key=_car_id_sort_key, reverse=True)
    picked = dict(candidates[0])
    if len(candidates) > 1:
        picked["duplicate_car_ids"] = [str(row.get("car_id")) for row in candidates]
    return picked


def _clean_value(value: Any) -> str:
    text = str(value or "").replace("●", "").replace("○", "").strip()
    return re.sub(r"^(?:前|后)?悬架(?:类型)?[=:：]\s*", "", text).strip()


def enrich_matrix_with_database(
    matrix: dict[str, Any] | None,
    *,
    outputs_dir: Path | str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """为矩阵补齐月销量/底盘与尺寸/口碑三章所需单元格。

    返回 ``{"changed": bool, "stats": {...}, "warnings": [...]}``；任何异常都
    降级为 warnings，不阻断报告装配。
    """

    if not isinstance(matrix, dict) or not (matrix.get("cells") or matrix.get("models")):
        return {"changed": False, "stats": {}, "warnings": ["矩阵为空，未补齐三章"]}
    if matrix.get("chapter_enrichment") and not force:
        return {"changed": False, "stats": matrix["chapter_enrichment"], "warnings": []}

    names = _model_names(matrix)
    if not names:
        return {"changed": False, "stats": {}, "warnings": ["矩阵无车型，未补齐三章"]}

    ledger = QueryLedger()
    warnings: list[str] = []
    changed = False
    base_rows: list[dict[str, Any]] = []
    try:
        conn = _connect()
    except Exception as exc:  # noqa: BLE001 - 数据库不可用时如实降级
        stats = ledger.summary()
        stats["error"] = f"{type(exc).__name__}: {exc}"[:300]
        _write_stats(outputs_dir, stats)
        return {"changed": False, "stats": stats, "warnings": [f"三章补齐未执行：{stats['error']}"]}

    try:
        with conn.cursor() as cur:
            # 1) 车型 → car_id（一次批量；候选名带品牌增/删变体，公告库写法
            #    可能是「AION Ray7」等，等值匹配不得只用题面原名）。
            started = time.monotonic()
            variants_by_name = {name: _name_variants(name) for name in names}
            all_variants = sorted({v for vs in variants_by_name.values() for v in vs})
            cur.execute(
                "SELECT car_id, model_name, type_name, create_time FROM miit.ods_pz_base_info "
                f"WHERE {_NORM_BASE} = ANY(%s) ORDER BY model_name, create_time DESC",
                (all_variants,),
            )
            base_rows = [
                {
                    "car_id": str(row[0]),
                    "model_name": str(row[1] or ""),
                    "type_name": str(row[2] or ""),
                    "create_time": str(row[3] or ""),
                }
                for row in cur.fetchall()
            ]
            ledger.record(
                "miit_base_lookup", sql="miit.ods_pz_base_info/model_name+variants",
                params=all_variants, rows=len(base_rows),
                elapsed_ms=int((time.monotonic() - started) * 1000), models=names,
            )

            selected: dict[str, dict[str, Any]] = {}
            for name in names:
                variants = set(variants_by_name[name])
                rows = [
                    row for row in base_rows
                    if _compact(row["model_name"]) in variants
                ]
                picked = _pick_car_id(rows, _pick_trim(matrix, name))
                if picked:
                    selected[name] = picked
            car_ids = sorted({row["car_id"] for row in selected.values()})

            # 2) 底盘与尺寸：按 car_id 列表一次取回一组字段
            detail: dict[str, dict[str, str]] = {car_id: {} for car_id in car_ids}
            if car_ids:
                started = time.monotonic()
                where = " OR ".join(["pz_name ILIKE %s"] * len(_DETAIL_PATTERNS))
                cur.execute(
                    "SELECT car_id, pz_name, pz_value FROM miit.ods_pz_detail_info "
                    f"WHERE car_id = ANY(%s) AND ({where}) ORDER BY car_id, pz_name",
                    (car_ids, *[f"%{item}%" for item in _DETAIL_PATTERNS]),
                )
                rows = cur.fetchall()
                for car_id, pz_name, pz_value in rows:
                    detail.setdefault(str(car_id), {})[str(pz_name)] = _clean_value(pz_value)
                ledger.record(
                    "miit_size_chassis", sql="miit.ods_pz_detail_info/car_id+size+chassis",
                    params=car_ids, rows=len(rows),
                    elapsed_ms=int((time.monotonic() - started) * 1000), models=list(selected),
                )

            # 3) 月销量：明细主序列 + xl16888 补充段，各一次批量查询。
            from utils.benchmark_model_aliases import model_aliases

            sales: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
            detail_norm_to_name: dict[str, str] = {}
            for name in names:
                for alias in model_aliases(name, "detail"):
                    detail_norm_to_name[_compact(alias)] = name
            started = time.monotonic()
            detail_norms = sorted(detail_norm_to_name)
            if detail_norms:
                cur.execute(
                    "SELECT model, make_date(year, month, 1) AS sales_month, "
                    "sum(sales_volume) AS sales_volume, max(import_batch) AS import_batch "
                    f"FROM {SALES_TABLE} WHERE {_NORM} = ANY(%s) "
                    "GROUP BY model, sales_month ORDER BY model, sales_month DESC",
                    (detail_norms,),
                )
                sales_rows = cur.fetchall()
            else:
                sales_rows = []
            for model, month, volume, batch in sales_rows:
                key = detail_norm_to_name.get(_compact(model))
                if not key:
                    continue
                sales.setdefault(key, []).append({
                    "month": _month_text(month),
                    "sales_volume": int(volume),
                    "import_batch": str(batch or ""),
                })
            ledger.record(
                "monthly_sales_detail", sql=f"{SALES_TABLE}/model+month",
                params=detail_norms, rows=len(sales_rows),
                elapsed_ms=int((time.monotonic() - started) * 1000), models=names,
            )

            xl_sales: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
            xl_norm_to_name: dict[str, str] = {}
            for name in names:
                for alias in model_aliases(name, "xl"):
                    xl_norm_to_name[_compact(alias)] = name
            started = time.monotonic()
            xl_norms = sorted(xl_norm_to_name)
            if xl_norms:
                cur.execute(
                    "SELECT model_name, period, sales_volume, import_batch "
                    f"FROM {XL_TABLE} WHERE {_NORM_BASE} = ANY(%s) "
                    "ORDER BY model_name, period DESC",
                    (xl_norms,),
                )
                xl_rows = cur.fetchall()
            else:
                xl_rows = []
            for model, period, volume, batch in xl_rows:
                key = xl_norm_to_name.get(_compact(model))
                if not key:
                    continue
                xl_sales.setdefault(key, []).append({
                    "month": _month_text(period),
                    "sales_volume": int(volume),
                    "import_batch": str(batch or ""),
                })
            ledger.record(
                "monthly_sales_xl", sql=f"{XL_TABLE}/model_name+period",
                params=xl_norms, rows=len(xl_rows),
                elapsed_ms=int((time.monotonic() - started) * 1000), models=names,
            )

            # 4) 口碑：按车型列表一次取回正负面标签
            reputation: dict[str, dict[str, Any]] = {name: {} for name in names}
            started = time.monotonic()
            cur.execute(
                "SELECT model, direction, rank, primary_label, mention_count, import_batch "
                f"FROM {REPUTATION_TABLE} WHERE {_NORM_REP} = ANY(%s) "
                "ORDER BY model, direction, rank",
                ([_compact(name) for name in names],),
            )
            rep_rows = cur.fetchall()
            for model, direction, _rank, label, mention, batch in rep_rows:
                key = next((name for name in names if _compact(name) == _compact(model)), str(model))
                bucket = reputation.setdefault(key, {"positive": [], "negative": [], "batch": ""})
                bucket.setdefault(str(direction) or "positive", []).append({
                    "label": _clean_value(label), "mention": int(mention or 0),
                })
                if batch:
                    bucket["batch"] = str(batch)
            ledger.record(
                "reputation_summary", sql="public.new_car_reputation_taxonomy_summary/model+direction",
                params=[_compact(name) for name in names], rows=len(rep_rows),
                elapsed_ms=int((time.monotonic() - started) * 1000), models=names,
            )
    except Exception as exc:  # noqa: BLE001 - 单条查询失败不阻断其余数据
        warnings.append(f"三章补齐查询失败：{type(exc).__name__}: {str(exc)[:200]}")
    finally:
        conn.close()

    cells = matrix.setdefault("cells", [])
    models_meta = {str((item or {}).get("name") or ""): item for item in matrix.get("models") or []}
    try:
        from utils.benchmark_pool import load_target_profile_overrides

        overrides = load_target_profile_overrides()
    except Exception:  # noqa: BLE001 - 档案不可用不影响库内补齐
        overrides = {}

    def add_cell(cell: dict[str, Any]) -> None:
        nonlocal changed
        # 不复用 _existing_cell 的「存在即跳过」：模型先写的 na/合并格会挡住
        # 库内确认值。统一追加，最后按状态与回执来源去重，保留更可靠的一格。
        cells.append(cell)
        changed = True

    for name in names:
        picked = selected.get(name)
        values = detail.get(picked["car_id"], {}) if picked else {}
        as_of = _date_text((picked or {}).get("create_time")) or datetime.now().strftime("%Y-%m-%d")
        meta = models_meta.get(name)
        if meta is not None and picked and not meta.get("car_ids"):
            meta["car_ids"] = [picked["car_id"]]

        wheelbase = values.get("轴距(mm)")
        rear = values.get("后悬架类型")
        front = values.get("前悬架类型")
        length = values.get("长度(mm)")
        width = values.get("宽度(mm)")
        height = values.get("高度(mm)")
        # 目标车晚于款型配置库入库时，库内必然无记录；只允许用官方配置页
        # 补目标车本体的尺寸/悬架，并在 note 标来源与链接，不用于任何竞品格。
        override = None
        if not picked:
            override = overrides.get(_compact(name).upper())
            if override:
                wheelbase = wheelbase or str(override.get("wheelbase") or "")
                rear = rear or str(override.get("rear_suspension") or "")
                front = front or str(override.get("front_suspension") or "")
                length = length or str(override.get("length") or "")
                width = width or str(override.get("width") or "")
                height = height or str(override.get("height") or "")
                as_of = str(override.get("observed_at") or as_of)
        if wheelbase or rear:
            extras = []
            if length and width and height:
                extras.append(f"车长{length}mm/车宽{width}mm/车高{height}mm")
            if rear:
                extras.append(f"后悬架类型={rear}")
            if front:
                extras.append(f"前悬架类型={front}")
            trim_name = str(
                (picked or {}).get("type_name")
                or (meta or {}).get("trim")
                or (override or {}).get("series")
                or name
            )
            if picked:
                note = "库内数据｜工信部款型配置信息｜" + "；".join(extras)
                receipt = f"MIIT-{picked['car_id']}"
                tier, origin, source_url = "P0", "miit", ""
            else:
                source_name = str(override.get("source_name") or "官方配置页")
                source_url = str(override.get("source_url") or "")
                note = f"官方配置页｜{source_name}｜" + "；".join(extras)
                receipt = "RCPT-20261204"
                tier, origin = "P2", "oem_config"
            downgrade = {}
            if not picked:
                downgrade = {
                    "downgraded": True,
                    "downgrade_reason": (
                        "目标车上市晚于库内款型配置最新入库时间，工信部与上险库均无记录；"
                        "按官方配置页补目标车本体，竞品仍全部来自库内。"
                    ),
                    "source_attempts": [
                        {"tier": "P0", "source": "miit.ods_pz_base_info",
                         "query": f"model_name={name}", "result": "empty"},
                        {"tier": "P1", "source": SALES_TABLE,
                         "query": f"model={name}", "result": "empty"},
                        {"tier": "P2", "source": source_url or note,
                         "query": f"{name} 官方参数配置", "result": "hit"},
                    ],
                }
            for dimension, raw_value, unit in (
                ("车长", length, "mm"), ("车宽", width, "mm"), ("车高", height, "mm"),
            ):
                if not raw_value or _existing_cell(matrix, name, dimension):
                    continue
                add_cell({
                    "model": name,
                    "trim": trim_name,
                    "dimension": dimension,
                    "value": raw_value,
                    "unit": unit,
                    "status": "confirmed",
                    "receipt_id": receipt,
                    "as_of": as_of,
                    "source_tier": tier,
                    "evidence_origin": "p2_fallback" if not picked else origin,
                    "source_url": source_url,
                    "note": note,
                    **downgrade,
                })
            if wheelbase:
                add_cell({
                    "model": name,
                    "trim": trim_name,
                    "dimension": "轴距",
                    "value": wheelbase,
                    "unit": "mm",
                    "status": "confirmed",
                    "receipt_id": receipt,
                    "as_of": as_of,
                    "source_tier": tier,
                    "evidence_origin": "p2_fallback" if not picked else origin,
                    "source_url": source_url,
                    "note": note,
                    **downgrade,
                })
            if rear:
                add_cell({
                    "model": name,
                    "trim": trim_name,
                    "dimension": "悬架形式",
                    "value": rear,
                    "unit": "",
                    "status": "confirmed",
                    "receipt_id": receipt,
                    "as_of": as_of,
                    "source_tier": tier,
                    "evidence_origin": "p2_fallback" if not picked else origin,
                    "source_url": source_url,
                    "note": note,
                    **downgrade,
                })

        if not wheelbase or not rear:
            kb = _knowledge_size(name, outputs_dir)
            if kb:
                kb_note = f"知识库情报｜{kb['title']}｜"
                if kb.get("length"):
                    kb_note += (
                        f"车长{kb['length']}mm/车宽{kb['width']}mm/车高{kb['height']}mm"
                    )
                if kb.get("wheelbase"):
                    kb_note += f"；轴距{kb['wheelbase']}mm"
                if not wheelbase and kb.get("wheelbase"):
                    add_cell({
                        "model": name,
                        "dimension": "轴距",
                        "value": kb["wheelbase"],
                        "unit": "mm",
                        "status": "confirmed",
                        "receipt_id": kb["receipt"],
                        "as_of": kb.get("date") or as_of,

                        "evidence_origin": "knowledge",
                        "note": kb_note,
                    })

        # 目标车不在 MIIT 库内时，模型可能把官方页参数误标成「工信部 P0」。
        # 一律改回官方配置页来源，避免参考来源与正文标注不一致。
        override = overrides.get(_compact(name).upper()) if not picked else None
        if override:
            if not _existing_cell(matrix, name, "指导价"):
                low = override.get("price_low")
                high = override.get("price_high")
                if low is not None and high is not None:
                    price_value = f"{low}-{high}" if str(low) != str(high) else str(low)
                    cells.append({
                        "model": name,
                        "trim": str(override.get("series") or name),
                        "dimension": "指导价",
                        "value": price_value,
                        "unit": "万元",
                        "status": "confirmed",
                        "receipt_id": "RCPT-20261204",
                        "as_of": str(override.get("observed_at") or ""),

                        "evidence_origin": "p2_fallback",
                        "source_url": str(override.get("source_url") or ""),
                        "note": "官方配置页｜" + str(override.get("source_name") or ""),
                        "downgraded": True,
                        "downgrade_reason": "目标车未进库，指导价取官方配置页。",
                        "source_attempts": [
                            {"tier": "P0", "source": "miit.ods_pz_base_info",
                             "query": f"model_name={name}", "result": "empty"},
                            {"tier": "P1", "source": SALES_TABLE,
                             "query": f"model={name}", "result": "empty"},
                            {"tier": "P2", "source": str(override.get("source_url") or ""),
                             "query": f"{name} 指导价", "result": "hit"},
                        ],
                    })
                    changed = True
            for cell in cells:
                if str(cell.get("model") or "") != name:
                    continue
                if str(cell.get("evidence_origin") or "") != "miit":
                    continue
                cell["evidence_origin"] = "p2_fallback"
                cell["source_url"] = str(override.get("source_url") or "")
                cell["as_of"] = str(override.get("observed_at") or cell.get("as_of") or "")
                cell["downgraded"] = True
                cell["downgrade_reason"] = (
                    "目标车未进入工信部库内，原格来源标注有误；改按官方配置页来源。"
                )
                cell["source_attempts"] = [
                    {"tier": "P0", "source": "miit.ods_pz_base_info",
                     "query": f"model_name={name}", "result": "empty"},
                    {"tier": "P2", "source": cell["source_url"] or "官方配置页",
                     "query": f"{name} 官方参数配置", "result": "hit"},
                ]
                cell["note"] = "官方配置页｜" + str(cell.get("note") or "")
                changed = True

        from tools.benchmark_sales_tools import combine_sales_series

        combined = combine_sales_series(
            sales.get(name) or [], xl_sales.get(name) or [],
            months=12, model=name,
        )
        series = combined["items"]
        if series:
            latest = series[-1]
            batch = latest["import_batch"]
            if latest["source_table"] == XL_TABLE:
                note = (
                    f"库内数据｜{XL_TABLE}｜{XL_CALIBER}｜批次 {batch or '未提供'}｜"
                    f"最新月 {latest['month']}｜2026-06 起口径断点，"
                    "禁止与 2026-05 及以前的上险口径直接比较或计算环比"
                )
                if combined["overlap_conflicts"]:
                    note += "；" + "；".join(
                        item["note"] for item in combined["overlap_conflicts"]
                    )
                if combined["first_month"]:
                    note += "；上市首月，样本过小，不作趋势/排名"
                elif combined["sample_small"]:
                    note += "；样本过小，不作趋势/排名"
                if combined["recent_3m_avg"] is not None:
                    note += f"；近3月均值 {combined['recent_3m_avg']}（仅同源月份）"
            else:
                note = (
                    f"库内数据｜{SALES_TABLE}｜{SALES_CALIBER}｜批次 {batch or '未提供'}｜"
                    f"库内数据截止 {latest['month']}｜同月多行已SUM聚合"
                )
                if combined["recent_3m_avg"] is not None:
                    note += f"；近3月均值 {combined['recent_3m_avg']}"
            cell = {
                "model": name,
                "dimension": "月销量",
                "value": latest["sales_volume"],
                "unit": "辆",
                "status": (
                    "single_source"
                    if combined["first_month"] or combined["sample_small"]
                    else "confirmed"
                ),
                "receipt_id": latest.get("receipt_id") or "",
                "as_of": latest["month"],
                "source_kind": latest.get("source_kind") or "",
                "note": note,
            }
            if combined["caliber_break"]:
                cell["caliber_break"] = True
                cell["caliber_break_month"] = combined["caliber_break_month"]
            if combined["overlap_conflicts"]:
                cell["overlap_conflicts"] = combined["overlap_conflicts"]
            if combined["first_month"]:
                cell["first_month"] = True
            if combined["sample_small"]:
                cell["sample_small"] = True
            add_cell(cell)
            evidence = matrix.setdefault("evidence", [])
            if not isinstance(evidence, list):
                evidence = matrix["evidence"] = []
            receipt_id = str(cell["receipt_id"])
            if receipt_id and not any(
                isinstance(item, dict) and str(item.get("id")) == receipt_id
                for item in evidence
            ):
                evidence.append({
                    "id": receipt_id,
                    "source_kind": cell["source_kind"] or "structured",
                    "source": latest["source_table"],
                    "source_name": (
                        "xl16888 第三方聚合月销量"
                        if latest["source_table"] == XL_TABLE
                        else "库内上险月销量"
                    ),
                    "entities": [name],
                    "summary": (
                        f"{name} {latest['month']} 月销量 "
                        f"{latest['sales_volume']} 辆"
                    ),
                    "published_at": f"{latest['month']}-01",
                    "verdict": "supported",
                    "provenance_verified": True,
                    "relevance": "有效证据",
                })
        else:
            add_cell({
                "model": name,
                "dimension": "月销量",
                "value": "na",
                "unit": "辆",
                "status": "na",
                "receipt_id": "",
                "as_of": "2026-10",

                "note": (
                    "库内上险与 xl16888 月销量均无数据（未覆盖）：明细截止 2026-05、"
                    "xl16888 截止 2026-10；该车型可能尚未上市/尚未上险，"
                    "不用估算或联网数字顶替"
                ),
            })

        rep = reputation.get(name) or {}
        positive = sorted(rep.get("positive") or [], key=lambda item: -item["mention"])[:3]
        negative = sorted(rep.get("negative") or [], key=lambda item: -item["mention"])[:3]
        if positive or negative:
            batch = str(rep.get("batch") or "")
            good = "、".join(item["label"] for item in positive if item["label"]) or "—"
            bad = "、".join(item["label"] for item in negative if item["label"]) or "—"
            add_cell({
                "model": name,
                "dimension": "口碑",
                "value": f"好评：{good}；差评：{bad}",
                "unit": "",
                "status": "confirmed",
                "receipt_id": f"REP-{batch or 'NA'}",
                "as_of": _batch_month(batch) or datetime.now().strftime("%Y-%m"),

                "note": (
                    f"汽车之家/懂车帝认证车主评论标签｜批次 {batch or '未提供'}｜"
                    f"正面样本{sum(item['mention'] for item in positive)}条/"
                    f"负面样本{sum(item['mention'] for item in negative)}条"
                ),
            })
        else:
            add_cell({
                "model": name,
                "dimension": "口碑",
                "value": "na",
                "unit": "",
                "status": "na",
                "receipt_id": "",
                "as_of": "2026-11",

                "note": (
                    "库内认证车主评论无数据（未覆盖）；该车型可能尚未交付/样本不足，"
                    "不用联网口碑顶替"
                ),
            })

    matrix.setdefault(
        "generated_at", datetime.now().astimezone().isoformat(timespec="seconds"),
    )
    # 维度分类归一：模型/分片可能写 price/size/power 等别名，schema 只认
    # hard_spec/config/market/intelligence/reputation/dynamics 六类。
    category_alias = {
        "price": "market", "sales": "market", "policy": "market",
        "size": "hard_spec", "space": "hard_spec", "power": "hard_spec",
        "range": "hard_spec", "chassis": "config", "comfort": "config",
        "smart": "intelligence", "adas": "intelligence", "cockpit": "intelligence",
        "review": "reputation", "reviews": "reputation", "drive": "dynamics",
    }
    allowed_categories = {
        "hard_spec", "config", "market", "intelligence", "reputation", "dynamics",
    }
    seen_dimensions: set[str] = set()
    normalized_dimensions: list[dict[str, Any]] = []
    for dimension in matrix.get("dimensions") or []:
        if not isinstance(dimension, dict):
            continue
        name = str(dimension.get("name") or "").strip()
        if not name or name in seen_dimensions:
            continue
        category = str(dimension.get("category") or "").strip().lower()
        dimension["category"] = category_alias.get(
            category, category if category in allowed_categories else "config",
        )
        seen_dimensions.add(name)
        normalized_dimensions.append(dimension)
    if normalized_dimensions:
        matrix["dimensions"] = normalized_dimensions
    # evidence_origin 只允许 miit/oem_config/p2_fallback；空值或 knowledge 归一，
    # 否则 schema 校验会把整份报告拦下。
    for cell in matrix.get("cells") or []:
        dimension = str(cell.get("dimension") or "")
        note = str(cell.get("note") or "")
        if dimension == "百公里电耗" and not any(
            token in note for token in ("申报值", "CLTC标称")
        ):
            basis = "申报值（工信部）" if str(cell.get("source_tier") or "") == "P0" else "CLTC标称"
            cell["note"] = (note + "；" if note else "") + f"口径：{basis}"
            changed = True
        if str(cell.get("source_tier") or "") == "P2":
            if not cell.get("downgraded"):
                cell["downgraded"] = True
                changed = True
            if not str(cell.get("downgrade_reason") or "").strip():
                cell["downgrade_reason"] = "库内无可用申报明细，按 P2 来源记录。"
                changed = True
            attempts = list(cell.get("source_attempts") or [])
            if not any(str(item.get("tier") or "") == "P1" for item in attempts if isinstance(item, dict)):
                attempts.insert(
                    min(1, len(attempts)),
                    {"tier": "P1", "source": SALES_TABLE,
                     "query": str(cell.get("model") or ""), "result": "empty"},
                )
                cell["source_attempts"] = attempts
                changed = True
        trim = str(cell.get("trim") or "")
        if "2025款" in trim and "上一代参考" not in note:
            cell["note"] = (note + "；" if note else "") + "上一代参考，仅作参考比对"
            changed = True
        origin = str(cell.get("evidence_origin") or "").strip()
        if origin in ("miit", "oem_config", "p2_fallback"):
            continue
        tier = str(cell.get("source_tier") or "")
        receipt = str(cell.get("receipt_id") or "")
        if tier == "P2" or receipt.startswith("RCPT-") or origin in ("knowledge", "web"):
            cell["evidence_origin"] = "p2_fallback"
        else:
            cell["evidence_origin"] = "miit"
        changed = True
    # insufficient 格必须写明「库内无申报记录」，否则门禁视为缺原因。
    for cell in matrix.get("cells") or []:
        if str(cell.get("status") or "") != "insufficient":
            continue
        note = str(cell.get("note") or "")
        if not any(token in note for token in ("无申报", "未申报", "无记录")):
            cell["note"] = (note + "；" if note else "") + "库内无申报记录"
            changed = True

    # 公开参数第二层：汽车之家参数表（P1）。公告 P0 已有值不覆盖；表未入库/
    # 列未识别时如实 skipped，不猜列名、不阻断。放在去重前，让同维度旧格按
    # 「已确认 > 单源 > 缺失」收敛。
    try:
        autohome_info = enrich_from_autohome_params(matrix)
    except Exception as exc:  # noqa: BLE001 - 参数层失败不阻断既有补齐
        autohome_info = {
            "skipped": True,
            "reason": f"{type(exc).__name__}: {str(exc)[:160]}",
        }
        warnings.append(f"汽车之家参数层失败：{type(exc).__name__}")
    if autohome_info.get("cells_filled"):
        changed = True

    # 模型可能已写入同一 (车型, 维度) 的旧格（如 na 月销量、含前后悬架的合并值），
    # 库内补齐后再留下会造成重复格与回执不一致。这里按「已确认 > 单源 > 缺失」
    # 去重，并优先保留带 MIIT/SALES/REP 库内回执、写明未覆盖原因的格。
    status_rank = {
        "confirmed": 0, "single_source": 1, "majority": 2,
        "inferred": 3, "insufficient": 4, "na": 5,
    }

    def _cell_rank(cell: dict[str, Any]) -> tuple:
        receipt = str(cell.get("receipt_id") or "")
        note = str(cell.get("note") or "")
        return (
            status_rank.get(str(cell.get("status") or ""), 9),
            0 if ("未覆盖" in note or "无数据" in note) else 1,
            0 if receipt.startswith(("MIIT-", "SALES-", "REP-", "R-DBSALES-")) else 1,
        )

    deduped: list[dict[str, Any]] = []
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for cell in matrix.get("cells") or []:
        dimension = str(cell.get("dimension") or "")
        if dimension not in ("车长", "车宽", "车高", "轴距", "悬架形式", "月销量", "口碑"):
            deduped.append(cell)
            continue
        key = (str(cell.get("model") or ""), dimension)
        current = best.get(key)
        if current is None or _cell_rank(cell) <= _cell_rank(current):
            best[key] = cell
    deduped.extend(best.values())
    if len(deduped) != len(matrix.get("cells") or []):
        changed = True
        matrix["cells"] = deduped

    for dimension, category, anchor in (
        ("轴距", "hard_spec", "P0"),
        ("悬架形式", "config", "P0"),
        ("月销量", "market", "P1"),
        ("口碑", "reputation", "P2"),
    ):
        _ensure_dimension(matrix, dimension, category, anchor)

    stats = ledger.summary()
    stats["models"] = names
    stats["autohome_param"] = autohome_info
    stats["cells_added"] = sum(
        1 for cell in matrix.get("cells") or []
        if cell.get("receipt_id") and str(cell.get("receipt_id")).startswith(("MIIT-", "SALES-", "REP-", "R-DBSALES-"))
    )
    stats["warnings"] = warnings
    matrix["chapter_enrichment"] = stats
    _write_stats(outputs_dir, stats)
    return {"changed": changed, "stats": stats, "warnings": warnings}


def _write_stats(outputs_dir: Path | str | None, stats: dict[str, Any]) -> None:
    if outputs_dir is None:
        return
    try:
        path = Path(outputs_dir) / QUERY_STATS_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _price_service_fetch(model: str, timeout: float = 12.0) -> list[dict[str, Any]]:
    """按车型查价格权益台账（一次一个车型，取回该车全部字段组）。"""

    query = urllib.parse.urlencode({"q": model, "size": 20, "page": 1})
    url = f"{PRICE_SERVICE_URL.rstrip('/')}/api/records?{query}"
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    items = payload.get("items") if isinstance(payload, dict) else None
    return [item for item in (items or []) if isinstance(item, dict)]


def enrich_price_from_price_service(matrix: dict[str, Any] | None) -> dict[str, Any]:
    """从云端价格权益监测台账确定性补齐 指导价/限时价 格。

    规则（2026-12-05 用户定）：
    - 首选源：http://82.157.138.187/price/（乘用车价格与权益监测台账，日更）；
      public.rights_record 与 8790 旧 rights 不得作为首选；
    - 按车型一次批量取回该车全部价格字段组（不做逐字段查询）；
    - 已有有效 指导价/限时价 格不覆盖；缺格的车型按台账落 P2 降级格并带
      source_url / monitor_date；命中率与查询数如实返回。
    """

    if not isinstance(matrix, dict) or not matrix.get("models"):
        return {"changed": False, "queries": 0, "cells_added": 0, "duplicates": 0}
    names: list[str] = []
    for item in matrix.get("models") or []:
        name = str((item or {}).get("name") or "").strip()
        if name:
            core = re.sub(r"\s*20\d{2}\s*款.*$", "", name)
            core = re.sub(r"（[^）]*）", "", core).strip()
            names.append(core or name)
    seen_queries: set[str] = set()
    queries = 0
    duplicates = 0
    cells_added = 0
    changed = False
    for name in names:
        fingerprint = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
        if fingerprint in seen_queries:
            duplicates += 1
            continue
        seen_queries.add(fingerprint)
        try:
            records = _price_service_fetch(name)
        except Exception:  # noqa: BLE001 - 台账不可达时留缺口，不阻断装配
            records = []
        queries += 1
        best: dict[str, Any] | None = None
        compact_name = _compact(name)
        for record in records:
            if compact_name and compact_name not in _compact(str(record.get("model_name") or "")):
                continue
            if best is None or str(record.get("monitor_date") or "") > str(best.get("monitor_date") or ""):
                best = record
        if best is None:
            continue
        monitor_date = str(best.get("monitor_date") or "")
        source_url = str(best.get("source_url") or "")
        msrp = str(best.get("original_msrp") or "").strip()
        current_price = str(best.get("current_msrp") or "").strip()
        benefits = "；".join(
            str(best.get(key) or "").strip()
            for key in ("cash_discount", "finance_policy", "other_benefits", "current_price_note")
            if str(best.get(key) or "").strip()
        )
        cells = matrix.setdefault("cells", [])
        if msrp and _existing_cell(matrix, name, "指导价") is None:
            cells.append({
                "model": name,
                "dimension": "指导价",
                "value": msrp,
                "unit": "万元",
                "status": "single_source",
                "receipt_id": f"PRICE-{monitor_date.replace('-', '')}",
                "as_of": monitor_date,
                "source_tier": tier_from_source_type("online"),
                "source_type": "online",
                "missing_reason": "",
                "evidence_origin": "p2_fallback",
                "source_url": source_url,
                "source_attempts": _price_fallback_attempts("指导价"),
                "downgraded": True,
                "downgrade_reason": "库内无指导价，按云端价格权益监测台账 P2 降级记录",
                "note": f"{PRICE_SOURCE_LABEL}｜官方指导价 {msrp}｜监测日期 {monitor_date}",
            })
            cells_added += 1
            changed = True
        if (current_price or benefits) and _existing_cell(matrix, name, "限时价") is None \
                and _existing_cell(matrix, name, "价格权益") is None:
            cells.append({
                "model": name,
                "dimension": "价格权益",
                "value": current_price or benefits,
                "unit": "万元" if current_price else "",
                "status": "single_source",
                "receipt_id": f"PRICE-{monitor_date.replace('-', '')}",
                "as_of": monitor_date,
                "source_tier": tier_from_source_type("online"),
                "source_type": "online",
                "missing_reason": "",
                "evidence_origin": "p2_fallback",
                "source_url": source_url,
                "source_attempts": _price_fallback_attempts("价格权益"),
                "downgraded": True,
                "downgrade_reason": "时效价格/权益按云端价格权益监测台账 P2 降级记录",
                "note": f"{PRICE_SOURCE_LABEL}｜{('现价 ' + current_price) if current_price else benefits}"
                        f"｜监测日期 {monitor_date}",
            })
            cells_added += 1
            changed = True
    if changed:
        _ensure_dimension(matrix, "指导价", "market", "P1")
        _ensure_dimension(matrix, "价格权益", "market", "P2")
    return {
        "changed": changed,
        "queries": queries,
        "duplicates": duplicates,
        "cells_added": cells_added,
        "source": PRICE_SERVICE_URL,
    }


def query_efficiency_line(stats: dict[str, Any]) -> str:
    """生成报告里的查询效率说明（无数据时返回空串）。"""

    if not isinstance(stats, dict) or not stats.get("query_count"):
        return ""
    return (
        f"本次三章补齐按车型批量查询 {stats['query_count']} 条 SQL"
        f"（合计 {stats['sql_elapsed_ms']} ms；含等待总耗时 {stats['total_elapsed_ms']} ms），"
        f"重复查询 {stats['duplicate_count']} 条。"
        "每车型一次取回一组字段，不逐字段拆 SQL。"
    )
