"""款型配置信息（miit schema）只读工具 + 硬参数映射 + car_id 对账（MKT-001 / S4）。

数据源：3.146 `vectordb` 库 `miit` schema（只读账户，psycopg2 直连）。
两张表：
  - ods_pz_base_info   款型基础信息（model_name / type_name / car_id / file_name / create_time）
  - ods_pz_detail_info 款型明细信息（key-value 长表：pz_name / pz_value，car_id 关联）

口径（2026-11-02 用户确认）：对外统一以「款型配置信息」描述，不带来源站点字样。
P0 硬参数以本表配置值为唯一锚；续航存在 CLTC/WLTC/NEDC 三种口径，P0 锚定优先 CLTC，
其余口径保留并标注，不得合并为单值。
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import psycopg2
import psycopg2.extras
from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from tools.custom_tools import ReadOnlyBusinessTool, record_tool_call

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "miit"

# pz_name → 标准字段（硬参数映射表）。续航三口径并列，CLTC 为 P0 首选锚。
# 尺寸/悬架/智驾是矩阵会引用的 P0 硬参数，且不依赖板块是否 applicable：
# 任何一次 miit 明细查询都兜底返回，保证矩阵 P0 格挂得到已验收回执。
HARD_PARAM_KEYS: dict[str, list[str]] = {
    "cltc_range_km": ["CLTC纯电续航里程(km)"],
    "wltc_range_km": ["WLTC纯电续航里程(km)"],
    "nedc_range_km": ["NEDC纯电续航里程(km)"],
    "curb_weight_kg": ["整备质量(kg)"],
    "energy_consumption_kwh_100km": ["百公里耗电量(kWh/100km)"],
    "battery_energy_kwh": ["电池能量(kWh)"],
    "dimensions_lwh": ["长*宽*高(mm)"],
    "length_mm": ["长度(mm)"],
    "width_mm": ["宽度(mm)"],
    "height_mm": ["高度(mm)"],
    "wheelbase_mm": ["轴距(mm)"],
    "front_suspension": ["前悬架类型"],
    "rear_suspension": ["后悬架类型"],
    "adas_system": ["辅助驾驶系统"],
    "adas_chip": ["辅助驾驶芯片"],
    "adas_compute_tops": ["芯片总算力"],
    "lidar_count": ["激光雷达数量"],
    "lidar_brand": ["激光雷达品牌"],
    "mmwave_count": ["毫米波雷达数量"],
    "camera_count": ["摄像头数量"],
}


# 款型明细按 car_id 只查一次：上层（板块取证/ReAct 补洞）会换个 keyword 再调同一款型，
# 若每次都回库就是「拿 N 个参数发 N 次查询」。这里缓存整款型明细，后续调用只在内存里筛。
_DETAIL_CACHE_TTL_SECONDS = 300.0
_DETAIL_CACHE_MAX_CARS = 32
_detail_cache: "OrderedDict[str, tuple[float, list[dict[str, Any]]]]" = OrderedDict()
_detail_cache_lock = threading.Lock()


def _detail_rows(cur: Any, car_id: str) -> list[dict[str, Any]]:
    """取某 car_id 的全部款型明细（单条 SQL，TTL 内复用内存结果）。"""
    now = time.time()
    with _detail_cache_lock:
        cached = _detail_cache.get(car_id)
        if cached is not None and now - cached[0] < _DETAIL_CACHE_TTL_SECONDS:
            _detail_cache.move_to_end(car_id)
            return cached[1]
    cur.execute(
        f'SELECT pz_name, pz_value, create_time '
        f'FROM "{SCHEMA}".ods_pz_detail_info '
        f'WHERE car_id = %s ORDER BY pz_name',
        (car_id,),
    )
    rows = [dict(row) for row in cur.fetchall()]
    with _detail_cache_lock:
        _detail_cache[car_id] = (now, rows)
        _detail_cache.move_to_end(car_id)
        while len(_detail_cache) > _DETAIL_CACHE_MAX_CARS:
            _detail_cache.popitem(last=False)
    return rows


def _load_env() -> dict[str, str]:
    cfg: dict[str, str] = {}
    for name in (".env", ".env.new-car"):
        f = PROJECT_ROOT / name
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return cfg


class MiitService:
    """款型配置信息只读访问（miit schema）。"""

    def __init__(self) -> None:
        self._cfg = _load_env()

    def _connect(self) -> psycopg2.extensions.connection:
        return psycopg2.connect(
            host=self._cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
            port=int(self._cfg.get("NEW_CAR_PG_PORT", "5432")),
            dbname=self._cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
            user=self._cfg.get("NEW_CAR_PG_USER", ""),
            password=self._cfg.get("NEW_CAR_PG_PASSWORD", ""),
            connect_timeout=8,
        )

    @staticmethod
    def _iso(ts: Any) -> str:
        return ts.strftime("%Y-%m-%d") if ts is not None else ""

    def stats(self) -> dict[str, Any]:
        """款型配置库概览（插件卡片用；只读轻量统计）。"""
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(f'SELECT count(*) AS n FROM "{SCHEMA}".ods_pz_base_info')
                base_rows = cur.fetchone()["n"]
                cur.execute(f'SELECT count(DISTINCT car_id) AS n FROM "{SCHEMA}".ods_pz_base_info')
                base_cars = cur.fetchone()["n"]
                cur.execute(f'SELECT count(DISTINCT model_name) AS n FROM "{SCHEMA}".ods_pz_base_info')
                model_count = cur.fetchone()["n"]
                cur.execute(f'SELECT count(DISTINCT pz_name) AS n FROM "{SCHEMA}".ods_pz_detail_info')
                pz_names = cur.fetchone()["n"]
                cur.execute(f'SELECT max(create_time) AS t FROM "{SCHEMA}".ods_pz_base_info')
                latest = cur.fetchone()["t"]
        finally:
            conn.close()
        return {
            "success": True,
            "source": "api",
            "source_name": "款型配置信息库（miit schema）",
            "storage_tables": ["miit.ods_pz_base_info", "miit.ods_pz_detail_info"],
            "base_rows": int(base_rows),
            "base_car_count": int(base_cars),
            "model_count": int(model_count),
            "param_item_count": int(pz_names),
            "latest_record_update": self._iso(latest),
        }

    def search_models(self, keyword: str, limit: int = 10) -> dict[str, Any]:
        keyword = (keyword or "").strip()
        # 车名内部空格归一：库内写作“海狮05 EV”，带空格写法“海狮 05 EV”
        # 原文 ILIKE 命中 0 条。原词保留原匹配，另加一条压空格列比较。
        compact = re.sub(r"\s+", "", keyword)
        limit = max(1, min(int(limit), 50))
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                if keyword:
                    clauses = ['(model_name ILIKE %s OR type_name ILIKE %s)']
                    params: list[Any] = [f"%{keyword}%", f"%{keyword}%"]
                    if compact and compact != keyword:
                        clauses.append(
                            "(replace(model_name, ' ', '') ILIKE %s "
                            "OR replace(type_name, ' ', '') ILIKE %s)"
                        )
                        params.extend((f"%{compact}%", f"%{compact}%"))
                    params.append(limit)
                    cur.execute(
                        f'SELECT model_name, type_name, car_id, file_name, create_time '
                        f'FROM "{SCHEMA}".ods_pz_base_info '
                        f'WHERE {" OR ".join(clauses)} '
                        f'ORDER BY create_time DESC LIMIT %s',
                        tuple(params),
                    )
                else:
                    cur.execute(
                        f'SELECT model_name, type_name, car_id, file_name, create_time '
                        f'FROM "{SCHEMA}".ods_pz_base_info ORDER BY create_time DESC LIMIT %s',
                        (limit,),
                    )
                rows = cur.fetchall()
        finally:
            conn.close()
        items = [
            {"model_name": r["model_name"], "type_name": r["type_name"],
             "car_id": r["car_id"], "file_name": r["file_name"],
             "create_time": self._iso(r["create_time"])}
            for r in rows
        ]
        return {"success": True, "total": len(items), "items": items}

    def search_model_groups(self, keyword: str, limit: int = 12, spec_limit: int = 80) -> dict[str, Any]:
        """按车型（车系级 model_name）聚合检索：车型卡片 + 摘要参数 + 款型清单。

        摘要参数取能源类型 / CLTC 纯电续航 / 整备质量三项，用于卡片展示；
        款型清单默认每个车型最多返回 12 条（页面可折叠展示全部）。
        """
        keyword = (keyword or "").strip()
        limit = max(1, min(int(limit), 30))
        spec_limit = max(1, min(int(spec_limit), 200))
        summary_params = ["能源类型", "CLTC纯电续航里程(km)", "整备质量(kg)"]
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                if keyword:
                    like = f"%{keyword}%"
                    cur.execute(
                        f'SELECT car_id, model_name, type_name, create_time '
                        f'FROM "{SCHEMA}".ods_pz_base_info '
                        f'WHERE model_name ILIKE %s '
                        f'ORDER BY model_name, create_time DESC, type_name LIMIT %s',
                        (like, spec_limit),
                    )
                    spec_rows = cur.fetchall()
                    cur.execute(
                        f'SELECT model_name, count(*) AS n FROM "{SCHEMA}".ods_pz_base_info '
                        f'WHERE model_name ILIKE %s '
                        f'GROUP BY model_name ORDER BY n DESC, model_name',
                        (like,),
                    )
                    counts = {r["model_name"]: int(r["n"]) for r in cur.fetchall()}
                    # 卡片按真实款型数降序排（关注度近似口径）
                    order = sorted(counts.keys(), key=lambda m: -counts[m])
                else:
                    cur.execute(
                        f'SELECT car_id, model_name, type_name, create_time '
                        f'FROM "{SCHEMA}".ods_pz_base_info '
                        f'ORDER BY create_time DESC, type_name LIMIT %s',
                        (spec_limit,),
                    )
                    spec_rows = cur.fetchall()
                    counts = {}
                    order = []
                if spec_rows:
                    car_ids = [r["car_id"] for r in spec_rows]
                    cur.execute(
                        f'SELECT car_id, pz_name, pz_value FROM "{SCHEMA}".ods_pz_detail_info '
                        f'WHERE car_id = ANY(%s) AND pz_name = ANY(%s)',
                        (car_ids, summary_params),
                    )
                    pz_rows = cur.fetchall()
                else:
                    pz_rows = []
        finally:
            conn.close()

        spec_by_car = {r["car_id"]: r for r in spec_rows}
        pz_by_car: dict[str, dict[str, str]] = {}
        for r in pz_rows:
            pz_by_car.setdefault(r["car_id"], {})[r["pz_name"]] = r["pz_value"]

        models: dict[str, dict[str, Any]] = {}
        for row in spec_rows:
            m = row["model_name"]
            card = models.setdefault(m, {
                "model_name": m,
                "spec_count": counts.get(m, 0),
                "years": set(), "energies": set(), "cltc_km": [],
                "latest_date": "", "specs": [],
            })
            card["specs"].append({
                "type_name": row["type_name"], "car_id": row["car_id"],
                "create_time": self._iso(row["create_time"]),
            })
            y = row["type_name"]
            import re as _re
            mm = _re.search(r"(\d{4})款", y)
            if mm:
                card["years"].add(mm.group(1) + "款")
            d = self._iso(row["create_time"])
            if d and d > card["latest_date"]:
                card["latest_date"] = d
            pz = pz_by_car.get(row["car_id"], {})
            if pz.get("能源类型"):
                card["energies"].add(pz["能源类型"])
            cltc = pz.get("CLTC纯电续航里程(km)")
            if cltc:
                try:
                    v = float(str(cltc).replace("km", "").strip())
                    if v not in card["cltc_km"]:
                        card["cltc_km"].append(v)
                except ValueError:
                    pass
        if not order:
            order = list(models.keys())
        items = []
        for m in order:
            card = models.get(m)
            if card is None:
                continue
            card["cltc_km"].sort()
            card["years"] = sorted(card["years"])
            card["energies"] = sorted(card["energies"])
            card["spec_count"] = card["spec_count"] or len(card["specs"])
            items.append(card)
        return {
            "success": True,
            "total_models": len(items),
            "spec_scanned": len(spec_rows),
            "spec_limit": spec_limit,
            "items": items,
        }

    def model_detail(self, car_id: str, max_items: int = 30,
                     keyword: str = "") -> dict[str, Any]:
        car_id = (car_id or "").strip()
        if not car_id:
            raise ValueError("car_id 不能为空。")
        max_items = max(1, min(int(max_items), 600))
        hard_keys = [k for keys in HARD_PARAM_KEYS.values() for k in keys]
        # 板块取证需要按参数名定向取（如车长|轴距|悬架），否则 1,162 项里只能拿到前 30 项。
        # 支持 `|`/`,`/`，` 分隔多个关键词，单次最多 8 个。
        terms = [item.strip() for item in re.split(r"[|,，]", keyword or "") if item.strip()][:8]
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    f'SELECT model_name, type_name, car_id, file_name, create_time '
                    f'FROM "{SCHEMA}".ods_pz_base_info WHERE car_id = %s LIMIT 1',
                    (car_id,),
                )
                base = cur.fetchone()
                if base is None:
                    raise ValueError(f"款型不存在：{car_id}")
                # 按 car_id 一次取全该款型全部配置，硬参数/关键词筛选都在内存里做，
                # 不再为「硬参数」「其余明细」各发一条 SQL。
                all_rows = _detail_rows(cur, car_id)
        finally:
            conn.close()
        hard_set = set(hard_keys)
        lower_terms = [item.lower() for item in terms]
        hard_rows = [r for r in all_rows if r["pz_name"] in hard_set]
        other_all = [
            r for r in all_rows
            if r["pz_name"] not in hard_set
            and (not lower_terms or any(t in str(r["pz_name"]).lower() for t in lower_terms))
        ]
        total_params = len(hard_rows) + len(other_all)
        other_rows = other_all[: max(0, max_items - len(hard_rows))]
        rows = hard_rows + other_rows
        items = [
            {"car_id": car_id, "model_name": base["model_name"], "type_name": base["type_name"],
             "create_time": self._iso(r["create_time"]), "pz_name": r["pz_name"], "pz_value": r["pz_value"]}
            for r in rows
        ]
        return {
            "success": True,
            "car_id": car_id,
            "model_name": base["model_name"],
            "type_name": base["type_name"],
            "total": len(items),
            "total_params": total_params,
            "truncated": len(items) < total_params,
            "keyword": keyword or "",
            "matched_keywords": len(terms),
            "items": items,
            "hard_params": self.extract_hard_params(rows),
        }

    @staticmethod
    def extract_hard_params(rows: list[dict[str, Any]]) -> dict[str, Any]:
        """从 detail 行提取硬参数，保留口径并列与原始 pz_name。"""
        by_name: dict[str, str] = {r["pz_name"]: r["pz_value"] for r in rows}
        params: dict[str, Any] = {}
        for field, keys in HARD_PARAM_KEYS.items():
            params[field] = {k: by_name.get(k) for k in keys if by_name.get(k) is not None}
        # 便捷字段：P0 首选 CLTC 续航
        cltc = params["cltc_range_km"]
        params["_primary_range_km"] = next((v for v in cltc.values() if v), "")
        return params

    def reconcile(self) -> dict[str, Any]:
        """base 与 detail 的 car_id 一致性对账（只读，不落库）。"""
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(f'SELECT count(DISTINCT car_id) AS n FROM "{SCHEMA}".ods_pz_base_info')
                base_count = cur.fetchone()["n"]
                cur.execute(f'SELECT count(DISTINCT car_id) AS n FROM "{SCHEMA}".ods_pz_detail_info')
                detail_count = cur.fetchone()["n"]
                cur.execute(
                    f'SELECT count(*) AS n FROM ('
                    f'SELECT car_id FROM "{SCHEMA}".ods_pz_base_info '
                    f'EXCEPT SELECT car_id FROM "{SCHEMA}".ods_pz_detail_info) t'
                )
                missing_detail = cur.fetchone()["n"]
                cur.execute(
                    f'SELECT count(*) AS n FROM ('
                    f'SELECT car_id FROM "{SCHEMA}".ods_pz_detail_info '
                    f'EXCEPT SELECT car_id FROM "{SCHEMA}".ods_pz_base_info) t'
                )
                missing_base = cur.fetchone()["n"]
        finally:
            conn.close()
        return {
            "success": True,
            "base_car_count": base_count,
            "detail_car_count": detail_count,
            "missing_in_detail": missing_detail,
            "missing_in_base": missing_base,
            "consistent": missing_detail == 0 and missing_base == 0,
        }


def _chunk(result: dict[str, Any]) -> ToolChunk:
    return ToolChunk(content=[TextBlock(text=json.dumps(result, ensure_ascii=False, default=str))])


class MiitSearchModelsTool(ReadOnlyBusinessTool):
    """按车型/款型名搜索款型基础信息（P0 款型配置信息）。"""

    name = "miit_search_models"
    description = (
        "在款型配置信息库（P0）中按车型名或款型名模糊搜索款型基础信息，"
        "返回 car_id、model_name、type_name、create_time。car_id 用于后续查询配置明细。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "model": {"type": "string", "description": "车型名或款型名关键词，例如：宋PLUS。"},
            "limit": {"type": "integer", "description": "返回条数，默认 10，最大 50。", "default": 10},
        },
        "required": ["model"],
    }

    async def call(self, model: str, limit: int = 10) -> ToolChunk:
        try:
            result = await asyncio.to_thread(MiitService().search_models, model, limit)
            record_tool_call(self.name, "success", f"model={model[:60]}; total={result.get('total', 0)}")
            return _chunk(result)
        except Exception as exc:
            record_tool_call(self.name, "error", f"model={model[:60]}; error={type(exc).__name__}: {exc}")
            raise


class MiitGetModelDetailTool(ReadOnlyBusinessTool):
    """按 car_id 获取款型配置明细（P0 款型配置信息）。"""

    name = "miit_get_model_detail"
    description = (
        "按 car_id 获取某款型的配置明细（硬参数优先，其余明细限量返回，默认 30 项），"
        "并附硬参数汇总（CLTC/WLTC/NEDC 续航、整备质量、百公里耗电量、电池能量）。"
        "P0 硬参数以此返回值为唯一锚。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "car_id": {"type": "string", "description": "款型唯一标识，来自 miit_search_models 返回。"},
            "max_items": {"type": "integer", "description": "返回明细条数上限（硬参数不计入），默认 30，最大 60。", "default": 30},
            "keyword": {"type": "string", "description": "可选：按参数名关键词定向取明细（如 车长|轴距|悬架|激光雷达），支持 | 分隔多个，最多 8 个。"},
        },
        "required": ["car_id"],
    }

    async def call(self, car_id: str, max_items: int = 30, keyword: str = "") -> ToolChunk:
        try:
            result = await asyncio.to_thread(
                MiitService().model_detail, car_id, max_items, keyword,
            )
            record_tool_call(
                self.name, "success",
                f"car_id={car_id}; keyword={keyword[:20]}; total={result.get('total', 0)}",
            )
            return _chunk(result)
        except Exception as exc:
            record_tool_call(self.name, "error", f"car_id={car_id}; error={type(exc).__name__}: {exc}")
            raise


def build_miit_toolkit() -> list[ReadOnlyBusinessTool]:
    """竞品对标 Agent 的 P0 款型配置信息只读工具集。

    2026-12-06 起统一从 ``tools.capability_registry`` 取工具；本函数只保留
    模块入口，不再硬编码具体工具类。
    """
    from tools.capability_registry import build_tools

    return build_tools("miit_db")
