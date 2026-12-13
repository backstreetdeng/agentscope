"""深度调研语义层：实体消歧、槽位判定、实体×槽位检索词派生（MKT-002）。

只做确定性解析，不调模型；模型计划由调用方（n0）给出，这里负责把原问题与计划
归一成 DAG 可直接消费的实体/槽位/时间窗结构。

边界：
- 实体目录不直连业务表，也不自建第二套 adapter；车型/品牌用词表+正则识别，
  政策地区用行政区词表识别。统一能力注册表未提供 ``entity.resolve``，
  因此当前解析结果带 ``catalog="rules"``，并在未解析项里如实留痕。
- 不把猜测写成事实：识别不到就不产出实体，交给 unresolved。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

# 车型/品牌词表：只用于识别，不用于证明库内存在；存在性由取证层回执决定。
_BRANDS = (
    "理想", "零跑", "问界", "小鹏", "蔚来", "比亚迪", "深蓝", "埃安", "极氪", "领克",
    "魏牌", "哪吒", "岚图", "阿维塔", "智己", "乐道", "小米", "享界", "尊界", "特斯拉",
    "宝马", "奔驰", "奥迪", "大众", "丰田", "本田", "别克", "福特", "现代", "起亚",
    "奇瑞", "吉利", "长安", "哈弗", "坦克", "方程豹", "腾势", "仰望", "捷途", "星途",
    "红旗", "荣威", "名爵", "五菱", "宝骏", "传祺", "极狐", "高合", "合创", "创维",
    "Polestar", "极星", "MINI", "smart",
)
_BRAND_ALT = "|".join(sorted((re.escape(b) for b in _BRANDS), key=len, reverse=True))
# 车型名形态（品牌之后）：①中文短名+拉丁（元UP、宋PLUS、秦L）、②纯拉丁+数字（B10、M03）、
# ③中文短名+数字（钛3、海狮05）。
# 2026-12-12 修复：原正则要求「拉丁必须带数字」，导致「元UP」这类无数字车型名识别为空；
# 实体缺失后 DB/KB/Web 都没有车型锚点，会被误判成「库内无该车型」。
_MODEL_RE = re.compile(
    rf"({_BRAND_ALT})\s*("
    r"[\u4e00-\u9fa5]{1,5}[A-Za-z]{1,6}\d{0,4}[A-Za-z]?"
    r"|[A-Za-z]{1,6}\d{1,4}[A-Za-z]?"
    r"|[\u4e00-\u9fa5]{1,5}\d{1,4}[A-Za-z]{0,4}"
    r")"
)
_BRAND_RE = re.compile(_BRAND_ALT, re.IGNORECASE)
# 裸车型名兜底（无品牌前缀，如「元UP」「钛3」）：仅在 _MODEL_RE 未识别出任何车型时启用。
# 2026-12-13 线上实测：题面「元UP 最近销量怎么样」无品牌前缀，_MODEL_RE 要求品牌锚定，
# 实体为空 → 派生检索词退化成「上险 销量 2026」→ 库里明明有 元UP 也报「库内无该车型」。
# 量词/类别后缀（款/辆/台/个/次/代/级/万）不算车型名，用负向前瞻排除。
_BARE_MODEL_RE = re.compile(
    r"([\u4e00-\u9fa5]{1,3}[A-Za-z]{1,6}\d{0,4}[A-Za-z]?"
    r"|[\u4e00-\u9fa5]{1,3}\d{1,4}[A-Za-z]{0,4})"
    r"(?![款辆台个次代级万])"
)
# 车型名里不允许出现的通用词：避免把「比亚迪 SUV」「比亚迪 EV」拆成车型。
_GENERIC_MODEL_TOKENS = {
    "SUV", "MPV", "EV", "PHEV", "HEV", "EREV", "ICE", "NEV", "DM", "DMI", "DMP",
    "A0", "A00",
}

_REGIONS = (
    "全国", "广东", "广州", "深圳", "北京", "上海", "天津", "重庆", "浙江", "杭州",
    "江苏", "南京", "苏州", "山东", "济南", "青岛", "四川", "成都", "湖北", "武汉",
    "湖南", "长沙", "河南", "郑州", "河北", "石家庄", "福建", "厦门", "福州",
    "安徽", "合肥", "江西", "南昌", "陕西", "西安", "辽宁", "沈阳", "吉林", "长春",
    "黑龙江", "哈尔滨", "广西", "南宁", "云南", "昆明", "贵州", "贵阳", "山西", "太原",
    "内蒙古", "呼和浩特", "新疆", "乌鲁木齐", "甘肃", "兰州", "海南", "海口",
)
_REGION_RE = re.compile("|".join(sorted((re.escape(r) for r in _REGIONS), key=len, reverse=True)))

_MODEL_ALIASES = {
    "魏牌二代蓝山": "蓝山",
    "二代蓝山": "蓝山",
    "魏牌蓝山": "蓝山",
    "魏牌 蓝山": "蓝山",
}

_SLOT_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("params", "公告参数", ("公告", "参数", "配置", "款型", "工信部", "轴距", "续航", "电池")),
    ("sales", "销量", ("销量", "上险", "月销", "交付", "终端", "市场", "格局", "份额")),
    ("price", "价格权益", ("价格", "权益", "优惠", "售价", "指导价", "落地价", "金融政策", "价格带")),
    ("reputation", "车主口碑", ("口碑", "车主", "评价", "投诉", "满意度", "不满意", "用车体验")),
    ("policy", "适用政策", ("政策", "购置税", "以旧换新", "补贴", "法规", "准入", "标准")),
    ("market", "细分市场", ("市场", "格局", "细分", "份额", "渗透率")),
    ("tech", "技术路线", ("技术", "动力", "平台", "混动", "增程", "纯电", "架构", "电池", "智驾")),
    ("competition", "竞争态势", ("竞争", "竞品", "对手", "对比", "对标")),
)
_SLOT_KEYS = {"params", "sales", "price", "reputation", "policy", "policy_local",
              "market", "tech", "competition", "overview"}

# ---------------------------------------------------------------------------
# 约束抽取与查询改写（2026-12-07，取证层修复）
# 目标：把"给方盒子找空位"这类无车型锚点的问题，从原句检索改写为
# 「品类 + 价格带 + 意图」多条具体检索词，避免原句直查命中率为零。
# 只做规则抽取，不查库、不调模型；抽不到就不产出，交给缺口记录。
# ---------------------------------------------------------------------------
_CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("方盒子SUV", ("方盒子", "方盒", "硬派suv", "硬派越野", "越野suv", "越野风格", "硬派车型")),
    ("SUV", ("suv", "越野车")),
    ("MPV", ("mpv", "家用mpv")),
    ("轿车", ("轿车", "三厢", "两厢")),
)
_PRICE_BAND_RE = re.compile(
    r"(\d{1,3}(?:\.\d)?)\s*(?:-|–|—|~|～|到|至)\s*(\d{1,3}(?:\.\d)?)\s*万"
)
_PRICE_SINGLE_RE = re.compile(r"(\d{1,3}(?:\.\d)?)\s*万")
_GAP_WORDS = ("空位", "机会", "空白", "布局", "卡位", "赛道", "还有几个")
_LIST_WORDS = ("在售", "清单", "有哪些", "哪些车", "车型", "款型", "配置")


def extract_constraints(question: str) -> dict[str, Any]:
    """从问题抽取品类、价格带、意图；用于检索词改写与证据相关性判定。"""
    text = str(question or "")
    low = text.lower()
    category = ""
    category_terms: list[str] = []
    for name, words in _CATEGORY_RULES:
        hit = [word for word in words if word.lower() in low]
        if hit:
            category, category_terms = name, hit
            break
    price_min: float | None = None
    price_max: float | None = None
    band = _PRICE_BAND_RE.search(text)
    if band:
        try:
            price_min, price_max = float(band.group(1)), float(band.group(2))
        except ValueError:
            price_min = price_max = None
    if price_min is None:
        singles = [float(value) for value in _PRICE_SINGLE_RE.findall(text)]
        if len(singles) >= 2:
            price_min, price_max = min(singles[:2]), max(singles[:2])
        elif singles:
            price_min = price_max = singles[0]
    band_label = f"{price_min:g}-{price_max:g}万" if price_min is not None and price_max is not None else ""
    intent = "general"
    if any(word in text for word in _GAP_WORDS):
        intent = "market_gap"
    elif any(word in text for word in _LIST_WORDS):
        intent = "model_list"
    price_terms: list[str] = []
    if price_min is not None:
        for value in {price_min, price_max}:
            price_terms += [f"{value:g}", f"{value:g}万"]
    return {
        "category": category,
        "category_terms": category_terms,
        "price_min": price_min,
        "price_max": price_max,
        "price_band_label": band_label,
        "price_terms": list(dict.fromkeys(price_terms)),
        "intent": intent,
    }


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def strip_brand_prefix(model: str) -> str:
    """去掉车型名前的品牌前缀（比亚迪元UP → 元UP）；无前缀原样返回。

    库内车型表的 model 列多不带品牌，检索工具按原名可能匹配不到；
    调用方在未命中时用本函数做一次去前缀重试，不改变实体本身。
    """
    text = _norm(model)
    for brand in sorted(_BRANDS, key=len, reverse=True):
        if text.startswith(brand) and len(text) - len(brand) >= 2:
            return text[len(brand):]
    return text


def extract_entities(question: str) -> dict[str, list[str]]:
    """识别车型/品牌/地区/年份；只做词表与正则，不查库。"""
    text = str(question or "")
    models: list[str] = []
    for alias, canonical in _MODEL_ALIASES.items():
        if alias in text and canonical not in models:
            models.append(canonical)
    for match in _MODEL_RE.finditer(text):
        canonical = _norm(match.group(1) + match.group(2))
        if canonical.upper() in _GENERIC_MODEL_TOKENS:
            continue
        if canonical not in models:
            models.append(canonical)
    if not models:
        # 无品牌前缀时兜底识别裸车型名；带后缀通用词（SUV/EV/DM…）的命中跳过。
        for match in _BARE_MODEL_RE.finditer(text):
            canonical = _norm(match.group(1))
            latin = re.sub(r"[\u4e00-\u9fa5\d]", "", canonical).upper()
            if not canonical or latin in _GENERIC_MODEL_TOKENS:
                continue
            if canonical not in models:
                models.append(canonical)
    brands: list[str] = []
    for match in _BRAND_RE.finditer(text):
        brand = match.group(0)
        if brand not in brands:
            brands.append(brand)
    regions: list[str] = []
    for match in _REGION_RE.finditer(text):
        region = match.group(0)
        if region not in regions:
            regions.append(region)
    years = sorted({int(y) for y in re.findall(r"20\d{2}", text)})
    return {"models": models, "brands": brands, "regions": regions, "years": years}


def parse_time_window(question: str, years: list[int] | None = None) -> dict[str, str]:
    """把年份/区间归一成 [start, end]；无年份时用今年。"""
    years = years if years is not None else [int(y) for y in re.findall(r"20\d{2}", question)]
    today = date.today()
    if not years:
        return {"start": f"{today.year}-01-01", "end": today.isoformat(), "label": f"{today.year}"}
    if len(years) == 1:
        year = years[0]
        end = today.isoformat() if year == today.year else f"{year}-12-31"
        return {"start": f"{year}-01-01", "end": end, "label": str(year)}
    return {
        "start": f"{min(years)}-01-01",
        "end": f"{max(years)}-12-31",
        "label": f"{min(years)}-{max(years)}",
    }


def infer_slots(question: str, entities: dict[str, list[str]]) -> list[dict[str, Any]]:
    """由问题文本判定必需槽位；政策问题带地区时追加地方政策槽。"""
    text = str(question or "")
    slots: list[dict[str, Any]] = []
    for slot_id, name, keywords in _SLOT_RULES:
        if not any(word in text for word in keywords):
            continue
        slots.append({
            "id": slot_id,
            "name": name,
            "required": True,
            "min_evidence": 2 if slot_id == "reputation" else 1,
            "must_include": [],
            "layers": ["kb", "web"] if slot_id in {"market", "tech", "competition"}
            else ["db", "kb", "web"],
        })
    regions = [r for r in entities.get("regions", []) if r != "全国"]
    if any(slot["id"] == "policy" for slot in slots) and regions:
        region = regions[0]
        slots.append({
            "id": "policy_local",
            "name": f"{region}地方政策",
            "required": True,
            "min_evidence": 1,
            "must_include": [region],
            "layers": ["db", "kb", "web"],
        })
    if not slots:
        slots.append({
            "id": "overview", "name": "主题概况", "required": True,
            "min_evidence": 1, "must_include": [], "layers": ["kb", "web"],
        })
    return slots


def derive_slot_queries(
    entities: dict[str, list[str]],
    slots: list[dict[str, Any]],
    question: str,
    time_window: dict[str, str],
    constraints: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """实体×槽位派生检索词；每条标注来源槽位与下发通道（kb/web/both）。

    无具体车型/品牌锚点时（如"20–25 万方盒子还有几个空位"），改用
    约束改写：品类 + 价格带 + 意图，KB 与公网分别下发具体检索词。
    """
    constraints = constraints or extract_constraints(question)
    models = entities.get("models") or []
    entity = models[0] if models else (entities.get("brands") or [""])[0]
    label = time_window.get("label", "")
    region = next((r for r in entities.get("regions", []) if r != "全国"), "")
    category = constraints.get("category") or ""
    band = constraints.get("price_band_label") or ""
    base = " ".join(part for part in (band, category) if part).strip()
    queries: list[dict[str, str]] = []
    templates = {
        "params": f"{entity} {label} 公告 参数 配置",
        "sales": f"{entity} 上险 销量 {label}",
        "price": f"{entity} 价格 权益 优惠 {label}",
        "reputation": f"{entity} 车主 口碑 评价",
        "policy": f"新能源汽车 购置税 以旧换新 政策 {label}",
        "policy_local": f"{region} 汽车 以旧换新 购置税 补贴 实施细则",
        "market": f"{entity} 细分市场 格局 竞品 销量 {label}",
        "tech": f"{entity} 技术路线 动力 平台 混动 架构",
        "competition": f"{entity} 竞品 对比 理想 问界 领克 {label}",
        "overview": f"{question.strip()[:40]}",
    }
    for slot in slots:
        slot_id = slot["id"]
        if entity:
            query = re.sub(r"\s+", " ", templates.get(slot_id, "")).strip()
            if query:
                queries.append({"slot": slot_id, "query": query, "channel": "both"})
            continue
        # 无车型锚点：按约束改写成具体检索词，KB 与公网分开下发。
        if slot_id == "price" and base:
            queries.append({"slot": slot_id, "channel": "kb",
                            "query": f"{base} 价格 权益 优惠 {label}".strip()})
            queries.append({"slot": slot_id, "channel": "web",
                            "query": f"{band} {category} 在售车型 价格 配置".strip()})
        elif slot_id in {"market", "overview"} and base:
            queries.append({"slot": slot_id, "channel": "kb",
                            "query": f"{category} {band} 竞争格局 市场 份额".strip()})
            queries.append({"slot": slot_id, "channel": "web",
                            "query": f"{band} {category} 车型清单 在售".strip()})
            queries.append({"slot": slot_id, "channel": "web",
                            "query": f"{category} {band} 新车 上市 布局".strip()})
        else:
            query = re.sub(r"\s+", " ", templates.get(slot_id, "")).strip() or question.strip()[:40]
            if query:
                queries.append({"slot": slot_id, "query": query, "channel": "both"})
    return queries


def rule_plan(question: str) -> dict[str, Any]:
    """模型计划失败时的确定性兜底：只产出查询与子问题，不伪造判断。"""
    entities = extract_entities(question)
    slots = infer_slots(question, entities)
    window = parse_time_window(question)
    queries = derive_slot_queries(entities, slots, question, window)
    return {
        "intent": "report",
        "depth": "L2",
        "queries": [item["query"] for item in queries][:6],
        "sub_questions": [slot["name"] for slot in slots],
        "counter_queries": [],
        "source": "rules",
    }


def understand(question: str, plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """n0 输出：模型计划（若有）+ 规则兜底；实体/槽位由 resolve 继续归一。"""
    plan = dict(plan or {})
    fallback = rule_plan(question)
    if not plan.get("queries"):
        plan = fallback
    entities = extract_entities(question)
    slots = infer_slots(question, entities)
    window = parse_time_window(question, entities.get("years"))
    constraints = extract_constraints(question)
    slot_queries = derive_slot_queries(entities, slots, question, window, constraints)
    retrieval_queries: list[str] = []
    for item in [*slot_queries, *[{"query": q} for q in plan.get("queries") or []]]:
        query = str(item.get("query") or "").strip()
        if query and query not in retrieval_queries:
            retrieval_queries.append(query)
    return {
        "intent": plan.get("intent") or "report",
        "depth": plan.get("depth") or "L2",
        "plan_queries": list(plan.get("queries") or []),
        "sub_questions": list(plan.get("sub_questions") or []),
        "counter_queries": list(plan.get("counter_queries") or []),
        "plan_issues": list(plan.get("issues") or []),
        "plan_source": plan.get("source") or "model",
        "entities_raw": entities,
        "constraints": constraints,
        "slots": slots,
        "time_window": window,
        "slot_queries": slot_queries,
        "retrieval_queries": retrieval_queries[:8],
    }


def resolve(question: str, understood: dict[str, Any]) -> dict[str, Any]:
    """n1 输出：实体归一与未解析留痕；目录为规则词表（注册表暂无 entity.resolve）。"""
    entities = understood.get("entities_raw") or extract_entities(question)
    resolved: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    models = entities.get("models") or []
    if models:
        for model in models:
            resolved.append({
                "raw": model, "canonical": model, "type": "model",
                "matched_table": "", "ambiguous": False, "catalog": "rules",
            })
        if not entities.get("brands"):
            entities["brands"] = [next((b for b in _BRANDS if model.startswith(b)), "") for model in models]
            entities["brands"] = [b for b in entities["brands"] if b]
    elif entities.get("brands"):
        resolved.append({
            "raw": entities["brands"][0], "canonical": entities["brands"][0],
            "type": "brand", "matched_table": "", "ambiguous": False, "catalog": "rules",
        })
    else:
        model_centric = any(
            slot.get("id") in {"params", "sales", "price", "reputation"}
            for slot in understood.get("slots") or []
        )
        if model_centric:
            unresolved.append({
                "raw": question.strip()[:40], "type": "model",
                "reason": "词表未识别到车型/品牌；未查库，不得当作库内无此车型",
            })
    for region in entities.get("regions") or []:
        resolved.append({
            "raw": region, "canonical": region, "type": "region",
            "matched_table": "", "ambiguous": False, "catalog": "rules",
        })
    slots = [slot for slot in understood.get("slots") or [] if slot.get("id") in _SLOT_KEYS]
    required_slots = [slot["id"] for slot in slots if slot.get("required")]
    return {
        "entities": resolved,
        "unresolved": unresolved,
        "time_window": understood.get("time_window") or parse_time_window(question),
        "slots": slots,
        "required_slots": required_slots,
        "catalog": "rules",
        "catalog_note": "统一注册表未提供 entity.resolve，当前按词表/正则解析并保留 unresolved",
    }
