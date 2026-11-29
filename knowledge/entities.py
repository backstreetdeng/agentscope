"""品牌与车型识别：静态品牌表 + miit 款型名缓存（只读）。"""
from __future__ import annotations

import json
import time
from typing import Any

from knowledge.paths import ENTITY_CACHE_FILE, ensure_dirs

BRANDS = (
    "比亚迪", "特斯拉", "蔚来", "小鹏", "理想", "小米", "零跑", "问界", "极氪", "埃安",
    "深蓝", "阿维塔", "智己", "岚图", "腾势", "方程豹", "坦克", "哈弗", "魏牌", "吉利",
    "银河", "领克", "极狐", "奇瑞", "星途", "捷途", "长安", "东风", "广汽", "上汽",
    "大众", "丰田", "本田", "日产", "别克", "奥迪", "宝马", "奔驰", "现代", "起亚",
    "福特", "雪佛兰", "沃尔沃", "凯迪拉克", "雷克萨斯", "马自达", "标致", "雪铁龙",
)
_CACHE_TTL = 24 * 3600


def _load_miit_models() -> list[str]:
    """读取款型配置库车型名；失败返回空，不影响采集。"""

    try:
        if ENTITY_CACHE_FILE.is_file():
            cached = json.loads(ENTITY_CACHE_FILE.read_text(encoding="utf-8"))
            if time.time() - float(cached.get("ts", 0)) < _CACHE_TTL:
                return [str(item) for item in cached.get("models", [])]
    except Exception:  # noqa: BLE001 - 缓存坏了就重取
        pass
    try:
        import psycopg2

        from tools.miit_tools import _load_env

        cfg = _load_env()
        conn = psycopg2.connect(
            host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
            port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
            dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
            user=cfg.get("NEW_CAR_PG_USER", ""),
            password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
            connect_timeout=8,
        )
        try:
            with conn.cursor() as cur:
                cur.execute('SELECT DISTINCT model_name FROM "miit".ods_pz_base_info')
                models = [str(row[0]).strip() for row in cur.fetchall() if row[0]]
        finally:
            conn.close()
        models = sorted({item for item in models if 2 <= len(item) <= 30})
        ensure_dirs()
        ENTITY_CACHE_FILE.write_text(
            json.dumps({"ts": time.time(), "models": models}, ensure_ascii=False),
            encoding="utf-8",
        )
        return models
    except Exception:  # noqa: BLE001 - 数据源不可用时退化为品牌匹配
        return []


_MODEL_STOPWORDS = {"发现", "大众", "现代", "别克", "理想", "未来", "银河", "长安", "东风"}


def _valid_model(name: str) -> bool:
    if len(name) < 2 or name in _MODEL_STOPWORDS:
        return False
    # 两个汉字的通用词极易误命中；要求含数字（如“豹5”）或至少三个字符。
    return len(name) >= 3 or any(char.isdigit() for char in name)


def match_entities(text: str, limit: int = 20) -> tuple[list[str], list[str]]:
    text = str(text or "")
    brands = [brand for brand in BRANDS if brand in text][:limit]
    models = [
        model for model in _load_miit_models()
        if _valid_model(model) and model in text
    ][:limit]
    # 长名优先（“阿维塔06T”优先于“阿维塔06”），避免把具体车型降级为基础名。
    return brands, sorted(set(models), key=lambda item: (-len(item), item))


def entity_cache_status() -> dict[str, Any]:
    try:
        cached = json.loads(ENTITY_CACHE_FILE.read_text(encoding="utf-8"))
        return {"models": len(cached.get("models", [])), "ts": cached.get("ts", 0)}
    except Exception:  # noqa: BLE001
        return {"models": 0, "ts": 0}
