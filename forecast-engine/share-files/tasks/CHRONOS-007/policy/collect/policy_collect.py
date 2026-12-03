# -*- coding: utf-8 -*-
"""CHRONOS-007 T011：政策周度增量采集 + 历史回溯（L1–L4 白名单）。

一条命令跑完：
    python policy_collect.py --since 7d
    python policy_collect.py --since 14d --database off
    python policy_collect.py --backfill 2022-01-01
    python policy_collect.py --backfill 2026-10-19 --until 2026-11-19

流程：检索 → 候选池 → 规则过滤（记原因）→ 分级 → 详情补文号/生效日 → 去重
      → 入库（external_data schema，unreviewed）→ 输出本周待评审清单。

硬约束：
- 不自动置 reviewed，不写 included_in_forecast=true；
- 文号/链接只取原文或官方检索字段，查不到就留空并标注，不编造；
- 采集/解析/来源失败全部写台账（state/failures.csv + 当次 summary）；
- 数据库对象一律 external_data.*；目标未就绪时只落 CSV 并写明 db_skipped，不改写 public。
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASK_DIR = HERE.parent                     # .../CHRONOS-007/policy
STATE_DIR = HERE / "state"
OUT_DIR = TASK_DIR / "outputs" / "weekly"
SOURCES = HERE / "sources.json"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) chronos007-policy-collector/1.0"
DB_HOST, DB_PORT, DB_NAME = "192.168.3.146", 5432, "vectordb"

# ---------------- 过滤规则（收紧边界，命中排除优先） ----------------
EXCLUDE_RULES = [
    ("销量数据", r"销量|上牌量|上险量|库存|保有量|产销数据|统计数据|同比增长|环比|月度数据"),
    ("行政目录批次", r"道路机动车辆生产企业及产品|车型目录|推荐车型目录"),
    ("非汽车消费品", r"家电|电动自行车|家具|家装|酒店电视|数码|智能产品|再生资源"),
    ("运输与行业标准", r"铁路运输|动力锂电池运输|售后维修服务能力|行业标准"),
    ("非乘用车", r"商用车|客车|货车|载货汽车|挂车|重卡|轻卡|微卡|专用车|摩托车|三轮车|拖拉机|农机|工程机械"),
    ("零部件上游", r"零部件|轮胎|电池材料|锂矿|稀土|正极|负极|隔膜|电解液"),
    ("出口海外", r"出口|海外|国际化|境外|进口汽车|贸易合作|国际贸易"),
    ("运营监管", r"网约车|出租汽车|运输服务|铁路运输|道路运输|物流"),
    ("政府采购", r"政府采购"),
    ("资金管理", r"补助地方资金|资金管理暂行办法|预拨资金|资金预算"),
    ("路段通行", r"东六环|禁止部分车辆通行|通行管理措施"),
    ("人事会议", r"人事|任免|表彰|会议|论坛|研讨会|培训班|招聘|座谈"),
    ("研报展望", r"研报|研究报告|展望|预测报告|白皮书"),
    ("油价成品油", r"油价|成品油|汽、柴油价格|汽油价格|柴油价格"),
    ("未生效征求意见", r"征求意见稿|征求意见"),
    ("申报征集名单", r"申报|征集|遴选|名单公示|评审结果|验收工作|项目指南|拟入选"),
    ("数据券算力", r"数据券|算力券|数据要素|算力基础设施"),
    ("采购招标", r"招标|中标|采购公告|环评"),
]

INCLUDE_RULES = [
    ("acquisition_tax", r"购置税|车船税|消费税|关税"),
    ("subsidy", r"补贴|以旧换新|报废更新|置换更新|汽车下乡|消费券"),
    ("new_energy", r"新能源汽车|新能源乘用车|纯电动|插电式|插电混动|增程式|燃料电池汽车"),
    ("dual_credit", r"双积分|积分管理|平均燃料消耗量|企业平均"),
    ("usage_condition", r"限购|限行|牌照|指标|路权|通行|停车|充电|换电|加氢"),
    ("standard", r"国六|国七|排放标准|安全技术条件|准入|强制性国家标准"),
    ("circulation", r"汽车流通|汽车消费|二手车|平行进口"),
    ("industry_plan", r"智能网联汽车|汽车产业|汽车行业|汽车工业"),
]

VEHICLE_CONTEXT = r"汽车|乘用车|车辆|车型|新能源车|整车"


def clean_title(s: str) -> str:
    s = re.sub(r"</?em>", "", s or "")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def classify(title: str):
    """返回 (是否纳入, 原因, 类别)。原因同时用于排除台账。"""
    t = clean_title(title)
    for name, pat in EXCLUDE_RULES:
        if re.search(pat, t):
            return False, "排除:" + name, ""
    for name, pat in INCLUDE_RULES:
        if re.search(pat, t):
            if not re.search(VEHICLE_CONTEXT, t):
                return False, "排除:无汽车语境", ""
            return True, "纳入:" + name, name
    return False, "排除:未命中纳入规则", ""


# ---------------- 通用工具 ----------------
def http_get(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept-Language": "zh-CN,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_get_text(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept-Language": "zh-CN,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        enc = r.headers.get_content_charset() or "utf-8"
    return raw.decode(enc, errors="replace")


def strip_tags(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    html = re.sub(r"<[^>]+>", " ", html)
    html = html.replace("&nbsp;", " ").replace("&gt;", ">").replace("&lt;", "<").replace("&amp;", "&")
    return re.sub(r"\s+", " ", html)


def parse_date(value: str):
    if not value:
        return None
    m = re.search(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})", value)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def normalize_url(raw: str) -> str:
    p = urllib.parse.urlsplit((raw or "").strip())
    host = p.netloc.lower()
    if host.endswith(":80"):
        host = host[:-3]
    if host.endswith(":443"):
        host = host[:-4]
    path = re.sub(r"/{2,}", "/", p.path)
    if len(path) > 1:
        path = path.rstrip("/")
    if not path:
        path = "/"
    pairs = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith(("utm_", "spm", "share", "from"))]
    pairs.sort()
    query = urllib.parse.urlencode(pairs, doseq=True)
    return host + path + (("?" + query) if query else "")


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def norm_doc_no(value: str) -> str:
    if not value:
        return ""
    s = (value or "").strip().upper()
    s = s.replace("〔", "(").replace("〕", ")").replace("【", "(").replace("】", ")")
    s = s.replace("[", "(").replace("]", ")").replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    s = s.replace("第", "")
    return s


def load_env():
    for p in [TASK_DIR, *TASK_DIR.parents]:
        env_file = p / ".env"
        if env_file.exists():
            env = {}
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
            return env
    return {}


# ---------------- 来源抓取 ----------------
def fetch_gov_search(pool: dict, start: date, end: date, failures: list):
    """中国政府网部门文件检索；按标题字段查，按发布时间排序。"""
    items = []
    for kw in pool["keywords"]:
        page = 1
        got = 0
        while page <= int(pool.get("max_pages", 10)):
            params = {
                "t": pool["channel"], "q": kw, "p": str(page),
                "n": str(pool.get("page_size", 100)),
                "timetype": "timezd",
                "mintime": start.isoformat(), "maxtime": end.isoformat(),
                "searchfield": pool.get("searchfield", "title"),
                "sort": pool.get("sort", "pubtime"),
            }
            url = pool["endpoint"] + "?" + urllib.parse.urlencode(params)
            try:
                payload = json.loads(http_get(url).decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                failures.append({"source_id": "l1_gov_bm", "stage": "search",
                                 "url": url, "error": "%s: %s" % (type(exc).__name__, exc)})
                break
            rows = ((payload.get("searchVO") or {}).get("listVO") or [])
            for row in rows:
                items.append({
                    "source_id": "l1_gov_bm",
                    "tier": "L1",
                    "title": clean_title(row.get("title")),
                    "doc_no": (row.get("pcode") or "").strip() or None,
                    "issuer": (row.get("puborg") or "").strip() or None,
                    "publish_date": parse_date(row.get("pubtimeStr")),
                    "url": (row.get("url") or "").strip(),
                    "publish_date_src": "source_api",
                    "geo_level": "national",
                    "geo_codes": [],
                    "keyword": kw,
                })
            got += len(rows)
            total = (payload.get("searchVO") or {}).get("totalCount") or 0
            if len(rows) < int(pool.get("page_size", 100)) or got >= int(total):
                break
            page += 1
            time.sleep(0.3)
        time.sleep(0.3)
    return items


DATE_RE = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")


def fetch_html_list(src: dict, failures: list):
    """政务公开列表页：通用 <li> 提取（标题链接 + 日期）。"""
    url = src["list_url"]
    try:
        html = http_get_text(url)
    except Exception as exc:  # noqa: BLE001
        failures.append({"source_id": src["id"], "stage": "list", "url": url,
                         "error": "%s: %s" % (type(exc).__name__, exc)})
        return []
    items, seen = [], set()
    for li in re.findall(r"(?is)<li\b[^>]*>(.*?)</li>", html):
        text = strip_tags(li)
        dm = DATE_RE.search(text)
        am = re.search(r"""(?is)<a\b[^>]*href=["']([^"']+)["'][^>]*>(.*?)</a>""", li)
        if not (dm and am):
            continue
        title = clean_title(strip_tags(am.group(2)))
        if len(title) < 6:
            continue
        link = urllib.parse.urljoin(url, am.group(1))
        if link in seen:
            continue
        seen.add(link)
        items.append({
            "source_id": src["id"],
            "tier": src["tier"],
            "title": title,
            "doc_no": None,
            "issuer": src.get("issuer"),
            "publish_date": date(int(dm.group(1)), int(dm.group(2)), int(dm.group(3))),
            "url": link,
            "publish_date_src": "list_page",
            "geo_level": src.get("geo_level", "province"),
            "geo_codes": src.get("geo_codes", []),
            "keyword": "",
        })
    return items


# ---------------- 详情补全 ----------------
DOC_NO_RE = re.compile(r"发文字号\s*[：:\s]*([^\n]{4,100}?)(?=\s*来\s*源|\s*主题分类|\s*公文种类|$)")
DOC_NO_RE2 = re.compile(r"文号\s*[：:\s]*([^\n]{4,100}?)(?=\s*来\s*源|\s*主题分类|\s*公文种类|$)")
DOC_NO_RE3 = re.compile(r"([\u4e00-\u9fa5]{2,20}〔\d{4}〕\d{1,4}号)")
DOC_NO_RE4 = re.compile(r"([\u4e00-\u9fa5]{2,20}\[\d{4}\]\d{1,4}号)")
DOC_NO_RE5 = re.compile(r"([\u4e00-\u9fa5]{2,20}公告\s*20\d{2}\s*年第\s*\d+\s*号)")
PUB_DATE_RE = re.compile(r"成文日期\s*[：:]\s*(20\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)")
WIN_RANGE_RE = re.compile(
    r"(?:自)?\s*(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*起\s*(?:至|到)\s*"
    r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
WIN_FROM_RE = re.compile(
    r"(?:自)?\s*(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*起[^。；]{0,12}?(?:施行|实施|执行|生效)")
# 原文常见写法：「对购置日期在2024年1月1日至2025年12月31日期间内的…」
WIN_RANGE2_RE = re.compile(
    r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(?:至|到|—|-)\s*"
    r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
RANGE_CONTEXT_RE = re.compile(r"购置|免征|减征|补贴|执行|实施|施行|生效|政策|优惠")
FROM_PUBLISH_RE = re.compile(r"自(?:本(?:通知|公告|意见|办法|规定|方案))?(?:发布|印发|公布)之日起")

QUANT_PATTERNS = [
    ("tax_rate", re.compile(r"(\d+(?:\.\d+)?)\s*%")),
    ("amount_wan", re.compile(r"(\d+(?:\.\d+)?)\s*万元")),
    ("amount_yuan", re.compile(r"(\d{3,7})\s*元\s*/\s*辆")),
    ("quota", re.compile(r"(\d+)\s*万?个?\s*(?:购车)?指标")),
]


def enrich_detail(url: str, title: str = ""):
    """返回 (info dict, error str|None)。只读官方原文，不推断。"""
    try:
        html = http_get_text(url)
    except Exception as exc:  # noqa: BLE001
        return {}, "%s: %s" % (type(exc).__name__, exc)
    text = strip_tags(html)
    info = {"text_len": len(text), "doc_no": None, "publish_date": None,
            "effective_start": None, "effective_end": None, "start_rule": None,
            "end_rule": None, "numbers": [], "snippet": text[:3000]}
    m = DOC_NO_RE.search(text) or DOC_NO_RE2.search(text)
    if not m:
        head = text[:3000]
        m = DOC_NO_RE3.search(head) or DOC_NO_RE4.search(head) or DOC_NO_RE5.search(head)
    if m:
        info["doc_no"] = m.group(1).strip().rstrip("，。；")
    m = PUB_DATE_RE.search(text)
    if m:
        info["publish_date"] = parse_date(m.group(1))
    m = WIN_RANGE_RE.search(text)
    if m:
        try:
            info["effective_start"] = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            info["effective_end"] = date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
            info["start_rule"] = "explicit_date"
            info["end_rule"] = "explicit_date"
        except ValueError:
            pass
    else:
        m2 = None
        # 「购置日期在…至…期间」只对税类文件生效，避免把文中引用的旧政策窗口当成新政策窗口
        if re.search(r"购置税|车船税|消费税", title):
            for cand in WIN_RANGE2_RE.finditer(text):
                ctx = text[max(0, cand.start() - 60): cand.end() + 60]
                if RANGE_CONTEXT_RE.search(ctx):
                    m2 = cand
                    break
        if m2:
            try:
                info["effective_start"] = date(int(m2.group(1)), int(m2.group(2)), int(m2.group(3)))
                info["effective_end"] = date(int(m2.group(4)), int(m2.group(5)), int(m2.group(6)))
                info["start_rule"] = "explicit_date"
                info["end_rule"] = "explicit_date"
            except ValueError:
                pass
        else:
            m = WIN_FROM_RE.search(text)
            if m:
                try:
                    info["effective_start"] = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                    info["start_rule"] = "explicit_date"
                    info["end_rule"] = "open_ended"
                except ValueError:
                    pass
            elif FROM_PUBLISH_RE.search(text):
                info["start_rule"] = "from_publish"
                info["end_rule"] = "open_ended"
    for name, pat in QUANT_PATTERNS:
        for val in pat.findall(text)[:3]:
            info["numbers"].append("%s=%s" % (name, val))
    return info, None


# ---------------- 推断字段（只做提示，评审时可改） ----------------
def infer_scope(title: str, text: str) -> str:
    blob = title + " " + text[:2000]
    if re.search(r"纯电动(?:乘用车)?", blob) and not re.search(r"插电|增程", blob):
        return "bev"
    if re.search(r"插电式混合动力|插电混动", blob):
        return "phev"
    if re.search(r"混合动力|常规混动", blob) and not re.search(r"插电|新能源", blob):
        return "hev"
    if re.search(r"新能源汽车|新能源乘用车|纯电动|插电|增程式|燃料电池汽车", blob):
        return "nev"
    if re.search(r"燃油|传统燃料|排放标准|国六|国七", blob):
        return "ice"
    return "all"


def infer_direction(title: str, text: str) -> str:
    blob = title + " " + text[:2000]
    pos = re.search(r"减免|免征|减半|补贴|奖励|支持|延续|扩大|放宽|优化|促进|鼓励|降低|取消限购", blob)
    neg = re.search(r"取消|停止|不再|收紧|提高门槛|退出|退坡|上调|加征|限制|禁止|管控|限购|限行", blob)
    if pos and neg:
        return "mixed"
    if neg:
        return "negative"
    if pos:
        return "positive"
    return "neutral"


def infer_vehicle_limited(title: str) -> (bool, str | None):
    if re.search(r"轻型|微型|特定车型|限车型|仅限|专用车", title):
        return True, "标题含车型限定，请评审确认范围"
    return False, None


def derive_window_from_title(title: str):
    """原文未写生效日时，只从标题里的年度区间派生窗口，并标记 derived。
    不做跨字段猜测；派生窗口在评估里单列，不与原文直述混算。"""
    m = re.search(r"(20\d{2})\s*[—\-~至]\s*(20\d{2})\s*年", title)
    if m:
        y1, y2 = int(m.group(1)), int(m.group(2))
        if 2000 < y1 <= y2 <= 2100:
            return date(y1, 1, 1), date(y2, 12, 31), "derived", "derived"
    return None


def quant_level(title: str, category: str, text: str) -> (str, str):
    """只认「政策参数本身」的数字，不从文中任意位置抓数字凑连续型。"""
    t = title or ""
    body = text or ""
    # 1) 补贴金额（仅补贴类标题）
    if re.search(r"补贴|以旧换新|报废更新|置换更新", t):
        m = re.search(r"(?:最高|不超过|上限|按)[^。；]{0,40}?(\d+(?:\.\d+)?)\s*万元", body)
        if not m:
            vals = re.findall(r"(\d+(?:\.\d+)?)\s*万元", body)
            m = re.match(r"(\d+(?:\.\d+)?)", vals[0]) if vals else None
        if m:
            return "continuous", "补贴金额=%s万元" % m.group(1)
    # 2) 税率（仅税类标题）：取原文中最早出现的口径，避免把后段退坡当成主窗口
    if re.search(r"购置税|车船税|消费税", t):
        cands = []
        for pat, label in ((r"减半", "税率=减半(50%)"),
                           (r"减按\s*(\d+(?:\.\d+)?)\s*%", None),
                           (r"免征|免税", "税率=0（免征）")):
            m = re.search(pat, body)
            if m:
                cands.append((m.start(), label or ("税率=%s%%" % m.group(1))))
        if cands:
            return "continuous", sorted(cands)[0][1]
    # 3) 双积分比例
    if re.search(r"双积分|平均燃料消耗量|积分管理", t):
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", body)
        if m:
            return "continuous", "积分比例=%s%%" % m.group(1)
    # 4) 限购指标数
    if re.search(r"指标|限购", t):
        m = re.search(r"(\d+)\s*万?个?\s*(?:购车)?指标", body)
        if m:
            return "continuous", "指标=%s" % m.group(1)
    # 5) 其余：能当 0/1 的存在性政策，或完全无法量化
    if category in ("acquisition_tax", "subsidy", "usage_condition", "standard",
                    "circulation", "dual_credit", "new_energy"):
        return "0/1", "政策存在性（原文无可提取参数）"
    return "unquantifiable", "仅方向/目标，无连续参数"


# ---------------- 状态与输出 ----------------
DOC_STATE = STATE_DIR / "documents.csv"
REJ_STATE = STATE_DIR / "rejections.csv"
FAIL_STATE = STATE_DIR / "failures.csv"

DOC_FIELDS = ["url_key", "doc_key", "event_id", "tier", "source_id", "title", "doc_no",
              "issuer", "publish_date", "publish_date_src", "url", "status",
              "first_seen", "last_seen"]


def read_csv(path: Path, fields: list):
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, fields: list, rows: list):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow(row)


def append_csv(path: Path, fields: list, rows: list):
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with path.open("a", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if not exists:
            w.writeheader()
        for row in rows:
            w.writerow(row)


def db_connect():
    import psycopg2  # 延迟导入：无 DB 环境也能跑 CSV 模式
    env = load_env()
    return psycopg2.connect(host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
                            user=env.get("USER_INSIGHT_LOADER_USER"),
                            password=env.get("USER_INSIGHT_LOADER_PASSWORD"),
                            connect_timeout=8, application_name="chronos007-policy-collect")


def db_target_ready(cur) -> (bool, str):
    cur.execute("select 1 from pg_namespace where nspname='external_data'")
    if not cur.fetchone():
        return False, "db_skipped: external_data schema 不存在（等待用户执行 000_authorize_external_data.sql）"
    cur.execute("select to_regclass('external_data.policy_event'), to_regclass('external_data.policy_document')")
    ev, doc = cur.fetchone()
    if not ev or not doc:
        return False, ("db_skipped: external_data.policy_event / policy_document 未建"
                       "（等待执行 010 迁移与 020_policy_collect.sql）")
    cur.execute("""select count(*) from pg_attribute
                   where attrelid='external_data.policy_event'::regclass
                     and attnum>0 and not attisdropped""")
    if cur.fetchone()[0] != 26:
        return False, ("db_skipped: external_data.policy_event 结构与新表不一致（非 26 列），"
                       "疑似旧 anysearch 表，需先按 010 文件头改名或删除")
    return True, "ok"


EVENT_INSERT = """
insert into external_data.policy_event
 (event_id, tier, title, doc_no, issuer, publish_date, url, geo_level, geo_codes,
  powertrain_scope, vehicle_limited, vehicle_note, direction, effective_start, start_rule,
  effective_end, end_rule, included_in_forecast, source_status, review_status, last_verified, note)
values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,'unreviewed',%s,%s)
on conflict (event_id) do nothing
"""

DOC_INSERT = """
insert into external_data.policy_document
 (url_key, doc_key, normalized_url, url, tier, source_id, title, doc_no, issuer,
  publish_date, publish_date_src, event_id, geo_level, geo_codes, first_seen, last_seen, note)
values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,current_date,current_date,%s)
on conflict (url_key) do update set
  last_seen = current_date, doc_no = coalesce(excluded.doc_no, external_data.policy_document.doc_no),
  event_id = coalesce(excluded.event_id, external_data.policy_document.event_id),
  note = excluded.note
"""


def window_from_args(args):
    today = date.today()
    if args.backfill:
        start = date.fromisoformat(args.backfill)
        end = date.fromisoformat(args.until) if args.until else today
    else:
        m = re.fullmatch(r"(\d+)d", args.since or "7d")
        days = int(m.group(1)) if m else 7
        end = today
        start = end - timedelta(days=days - 1)
    if start > end:
        raise SystemExit("窗口非法：start=%s > end=%s" % (start, end))
    return start, end


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="政策周度增量采集 / 历史回溯")
    ap.add_argument("--since", default="7d", help="增量窗口，如 7d / 14d（默认 7d）")
    ap.add_argument("--backfill", help="回溯起始日 YYYY-MM-DD（给出则忽略 --since）")
    ap.add_argument("--until", help="回溯结束日，默认今天")
    ap.add_argument("--database", choices=["auto", "off"], default="auto",
                    help="auto=external_data 可用则入库；off=只落 CSV")
    ap.add_argument("--tier", help="只采集指定层级，如 L1（国家级）；不传则按 sources.json 全量")
    args = ap.parse_args(argv)

    start, end = window_from_args(args)
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S")
    mode = "backfill" if args.backfill else "weekly"

    cfg = json.loads(SOURCES.read_text(encoding="utf-8"))
    all_sources = cfg["sources"]
    enabled = [
        s for s in all_sources
        if s.get("enabled") and (not args.tier or s.get("tier") == args.tier)
    ]
    pool = cfg["gov_search_pool"]
    failures = []

    # 1) 抓取
    raw_items = []
    if any(s["type"] == "gov_search" for s in enabled):
        raw_items.extend(fetch_gov_search(pool, start, end, failures))
    for src in enabled:
        if src["type"] == "html_list":
            raw_items.extend(fetch_html_list(src, failures))

    # 2) 窗口过滤（列表页只能看到当前栏目，必须客户端按发布日期裁窗口）
    out_of_window = 0
    windowed = []
    for it in raw_items:
        pub = it.get("publish_date")
        if pub and (pub < start or pub > end):
            out_of_window += 1
            continue
        windowed.append(it)
    raw_items = windowed

    # 3) 首次去重（同次运行内，按规范化 URL）
    uniq, dup_in_run = {}, 0
    for it in raw_items:
        if not it.get("url"):
            failures.append({"source_id": it.get("source_id"), "stage": "normalize",
                             "url": "", "error": "条目缺 URL"})
            continue
        key = sha1(normalize_url(it["url"]))
        it["url_key"] = key
        if key in uniq:
            dup_in_run += 1
            continue
        uniq[key] = it

    # 3) 过滤 + 分级归口
    state = read_csv(DOC_STATE, DOC_FIELDS)
    seen_accepted = {r["url_key"] for r in state if r.get("status") in ("ready", "pending")}
    issuer_map = cfg["issuer_whitelist"]

    accepted, rejected, seen_before = [], [], 0
    for key, it in uniq.items():
        ok, reason, category = classify(it["title"])
        if it.get("source_id") == "l1_gov_bm":
            issuer = it.get("issuer") or ""
            hit = next((x for x in issuer_map if any(m in issuer for m in x["match"])), None)
            if not hit:
                ok, reason = False, "排除:发布主体不在L1白名单（%s）" % (issuer or "空")
            else:
                it["issuer_group"] = hit["name"]
        if not ok:
            rejected.append({**it, "reason": reason})
            continue
        if key in seen_accepted:
            seen_before += 1
            continue
        it["category"] = category
        accepted.append(it)

    # 4) 详情补全（只为通过过滤的条目抓原文；失败留台账）
    for it in accepted:
        info, err = ({}, None)
        if it.get("url", "").startswith("http"):
            info, err = enrich_detail(it["url"], it.get("title", ""))
            if err:
                failures.append({"source_id": it["source_id"], "stage": "detail",
                                 "url": it["url"], "error": err})
            time.sleep(0.2)
        # 文号：检索字段优先，详情页补齐；都查不到就留空
        if not it.get("doc_no") and info.get("doc_no"):
            it["doc_no"] = info["doc_no"]
        it["detail_ok"] = bool(info)
        it["detail_numbers"] = info.get("numbers", [])
        it["detail_text"] = info.get("snippet", "")
        it["effective_start"] = info.get("effective_start")
        it["effective_end"] = info.get("effective_end")
        it["start_rule"] = info.get("start_rule")
        it["end_rule"] = info.get("end_rule")
        if not it.get("publish_date") and info.get("publish_date"):
            it["publish_date"] = info["publish_date"]
            it["publish_date_src"] = "detail_page"

    # 5) 生成事件字段 + 判定 ready / pending
    pending, ready = [], []
    doc_key_titles = {}
    for it in accepted:
        pub = it.get("publish_date")
        it["event_id"] = "evt_" + it["url_key"][:12]
        it["doc_key"] = sha1(norm_doc_no(it.get("doc_no") or "")) if it.get("doc_no") else ""
        it["powertrain_scope"] = infer_scope(it["title"], it.get("detail_text", ""))
        it["direction"] = infer_direction(it["title"], it.get("detail_text", ""))
        it["vehicle_limited"], it["vehicle_note"] = infer_vehicle_limited(it["title"])
        it["quant_level"], it["quant_note"] = quant_level(it["title"], it.get("category", ""),
                                                          it.get("detail_text", ""))
        if not it.get("effective_start") and it.get("start_rule") != "from_publish":
            derived = derive_window_from_title(it["title"])
            if derived:
                it["effective_start"], it["effective_end"], it["start_rule"], it["end_rule"] = derived
        problems = []
        if not pub:
            problems.append("发布日期缺失")
        if it["tier"] == "L1" and not it.get("doc_no"):
            problems.append("L1 缺文号")
        if not it.get("effective_start") and it.get("start_rule") != "from_publish":
            problems.append("生效日期未在原文中明确")
        if not it.get("effective_end") and it.get("effective_start") and it.get("end_rule") is None:
            problems.append("结束日期未知且未标 open_ended")
        it["pending_problems"] = "；".join(problems)
        if problems:
            it["status"] = "pending"
            pending.append(it)
        else:
            it["status"] = "ready"
            ready.append(it)
        if it["doc_key"]:
            doc_key_titles.setdefault(it["doc_key"], []).append(it["title"])

    # 文号二次去重：同文号同标题视为同一文档（保留一条）；同文号不同标题只标记，不合并
    for it in accepted:
        titles = doc_key_titles.get(it.get("doc_key") or "", [])
        if len(titles) > 1 and len({clean_title(t) for t in titles}) > 1:
            it["pending_problems"] = (it.get("pending_problems", "") + "；文号重复但标题不同，待人工确认").strip("；")
            if it["status"] == "ready":
                it["status"] = "pending"
                ready.remove(it)
                pending.append(it)

    # 6) 入库（只写 external_data；失败不阻断 CSV 产出）
    inserted, db_note = 0, "db_off"
    if args.database == "auto":
        try:
            conn = db_connect()
            cur = conn.cursor()
            ready_flag, db_note = db_target_ready(cur)
            if ready_flag:
                for it in ready:
                    note = "采集: %s / %s；发布日来源=%s" % (
                        it["source_id"], it["category"], it["publish_date_src"])
                    cur.execute(EVENT_INSERT, (
                        it["event_id"], it["tier"], it["title"], it.get("doc_no"),
                        it.get("issuer"), it["publish_date"], it["url"], it["geo_level"],
                        "{" + ",".join(it.get("geo_codes") or []) + "}",
                        it["powertrain_scope"], it["vehicle_limited"], it.get("vehicle_note"),
                        it["direction"], it["effective_start"], it["start_rule"],
                        it["effective_end"], it["end_rule"],
                        "official_text" if it.get("detail_ok") else "official_derived",
                        date.today(), note))
                    inserted += cur.rowcount
                    cur.execute(DOC_INSERT, (
                        it["url_key"], it.get("doc_key") or None, normalize_url(it["url"]),
                        it["url"], it["tier"], it["source_id"], it["title"], it.get("doc_no"),
                        it.get("issuer"), it["publish_date"], it["publish_date_src"],
                        it["event_id"], it["geo_level"],
                        "{" + ",".join(it.get("geo_codes") or []) + "}", note))
                for it in pending:
                    cur.execute(DOC_INSERT, (
                        it["url_key"], it.get("doc_key") or None, normalize_url(it["url"]),
                        it["url"], it["tier"], it["source_id"], it["title"], it.get("doc_no"),
                        it.get("issuer"), it["publish_date"], it["publish_date_src"],
                        None, it["geo_level"],
                        "{" + ",".join(it.get("geo_codes") or []) + "}",
                        "待补: " + it["pending_problems"]))
                conn.commit()
            conn.close()
        except Exception as exc:  # noqa: BLE001
            db_note = "db_error: %s: %s（CSV 已产出，未丢数据）" % (type(exc).__name__, exc)

    # 7) 写状态与产物
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    today_s = date.today().isoformat()
    new_state = []
    for row in state:
        if row.get("url_key") in {it["url_key"] for it in accepted}:
            continue
        new_state.append(row)
    for it in accepted:
        new_state.append({
            "url_key": it["url_key"], "doc_key": it.get("doc_key", ""),
            "event_id": it["event_id"], "tier": it["tier"], "source_id": it["source_id"],
            "title": it["title"], "doc_no": it.get("doc_no") or "",
            "issuer": it.get("issuer") or "",
            "publish_date": it["publish_date"].isoformat() if it.get("publish_date") else "",
            "publish_date_src": it["publish_date_src"], "url": it["url"],
            "status": it["status"], "first_seen": today_s, "last_seen": today_s,
        })
    for it in rejected:
        new_state.append({
            "url_key": it["url_key"], "doc_key": "", "event_id": "", "tier": it["tier"],
            "source_id": it["source_id"], "title": it["title"], "doc_no": "",
            "issuer": it.get("issuer") or "",
            "publish_date": it["publish_date"].isoformat() if it.get("publish_date") else "",
            "publish_date_src": it["publish_date_src"], "url": it["url"],
            "status": "rejected", "first_seen": today_s, "last_seen": today_s,
        })
    write_csv(DOC_STATE, DOC_FIELDS, new_state)

    append_csv(REJ_STATE, ["run_id", "url_key", "source_id", "tier", "title", "publish_date", "url", "reason"],
               [{"run_id": run_id, "url_key": r["url_key"], "source_id": r["source_id"],
                 "tier": r["tier"], "title": r["title"],
                 "publish_date": r["publish_date"].isoformat() if r.get("publish_date") else "",
                 "url": r["url"], "reason": r["reason"]} for r in rejected])
    append_csv(FAIL_STATE, ["run_id", "source_id", "stage", "url", "error", "ts"],
               [{"run_id": run_id, "source_id": f["source_id"], "stage": f["stage"],
                 "url": f.get("url", ""), "error": f["error"], "ts": datetime.now().isoformat(timespec="seconds")}
                for f in failures])

    out_dir = OUT_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    review_fields = ["event_id", "status", "tier", "title", "doc_no", "issuer", "publish_date",
                     "publish_date_src", "url", "geo_level", "geo_codes", "powertrain_scope",
                     "direction", "vehicle_limited", "vehicle_note", "effective_start", "start_rule",
                     "effective_end", "end_rule", "source_id", "quant_level", "quant_note",
                     "pending_problems", "note"]
    review_rows = []
    for it in ready + pending:
        review_rows.append({
            "event_id": it["event_id"], "status": it["status"], "tier": it["tier"],
            "title": it["title"], "doc_no": it.get("doc_no") or "",
            "issuer": it.get("issuer") or "",
            "publish_date": it["publish_date"].isoformat() if it.get("publish_date") else "",
            "publish_date_src": it["publish_date_src"], "url": it["url"],
            "geo_level": it["geo_level"], "geo_codes": ";".join(it.get("geo_codes") or []),
            "powertrain_scope": it["powertrain_scope"], "direction": it["direction"],
            "vehicle_limited": str(it["vehicle_limited"]).lower(),
            "vehicle_note": it.get("vehicle_note") or "",
            "effective_start": it["effective_start"].isoformat() if it.get("effective_start") else "",
            "start_rule": it.get("start_rule") or "",
            "effective_end": it["effective_end"].isoformat() if it.get("effective_end") else "",
            "end_rule": it.get("end_rule") or "",
            "source_id": it["source_id"], "quant_level": it["quant_level"],
            "quant_note": it["quant_note"], "pending_problems": it.get("pending_problems") or "",
            "note": "采集自动生成，未评审",
        })
    write_csv(out_dir / "review_queue.csv", review_fields, review_rows)
    write_csv(out_dir / "candidates.csv",
              ["url_key", "source_id", "tier", "title", "doc_no", "issuer", "publish_date",
               "url", "status", "reason"],
              [{"url_key": it["url_key"], "source_id": it["source_id"], "tier": it["tier"],
                "title": it["title"], "doc_no": it.get("doc_no") or "",
                "issuer": it.get("issuer") or "",
                "publish_date": it["publish_date"].isoformat() if it.get("publish_date") else "",
                "url": it["url"], "status": "accepted", "reason": it.get("category", "")}
               for it in accepted] +
              [{"url_key": it["url_key"], "source_id": it["source_id"], "tier": it["tier"],
                "title": it["title"], "doc_no": "", "issuer": it.get("issuer") or "",
                "publish_date": it["publish_date"].isoformat() if it.get("publish_date") else "",
                "url": it["url"], "status": "rejected", "reason": it["reason"]}
               for it in rejected])

    by_source, by_reason, by_issuer = {}, {}, {}
    for it in accepted:
        by_source[it["source_id"]] = by_source.get(it["source_id"], 0) + 1
        if it.get("issuer_group"):
            by_issuer[it["issuer_group"]] = by_issuer.get(it["issuer_group"], 0) + 1
    for it in rejected:
        by_reason[it["reason"]] = by_reason.get(it["reason"], 0) + 1
    summary = {
        "run_id": run_id, "mode": mode, "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "sources_registered": len(all_sources), "sources_enabled": len(enabled),
        "sources_disabled": [{"id": s["id"], "reason": s.get("reason")} for s in all_sources if not s.get("enabled")],
        "sources_failed": sorted({f["source_id"] for f in failures}),
        "fetched": len(raw_items), "dedup_in_run": dup_in_run, "out_of_window": out_of_window,
        "accepted": len(accepted), "ready": len(ready), "pending": len(pending),
        "rejected": len(rejected), "seen_before": seen_before,
        "inserted_event": inserted, "database": db_note,
        "by_source": by_source, "by_issuer": by_issuer, "by_reject_reason": by_reason,
        "failures": len(failures),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 本周待评审清单（%s ~ %s）" % (start, end), "",
        "运行：`%s`　模式：%s　数据库：%s" % (run_id, mode, db_note), "",
        "| 指标 | 数 |", "|---|---|",
        "| 白名单来源（登记/启用） | %d / %d |" % (len(all_sources), len(enabled)),
        "| 抓取候选 | %d |" % len(raw_items),
        "| 窗口外丢弃 | %d |" % out_of_window,
        "| 通过过滤 | %d（ready %d / pending %d） |" % (len(accepted), len(ready), len(pending)),
        "| 被过滤 | %d |" % len(rejected),
        "| 历史已见跳过 | %d |" % seen_before,
        "| 入库事件 | %d |" % inserted, "",
    ]
    if review_rows:
        lines += ["## 待评审（全部 unreviewed）", "",
                  "| 状态 | 等级 | 标题 | 发布日 | 文号 | 生效 | 分量 | 方向 | 来源 | 待补 |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for r in review_rows:
            lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                r["status"], r["tier"], r["title"][:48], r["publish_date"],
                r["doc_no"] or "-", r["effective_start"] or "-", r["powertrain_scope"],
                r["direction"], r["source_id"], r["pending_problems"] or "-"))
        lines.append("")
    else:
        lines += ["## 待评审（全部 unreviewed）", "", "本窗口没有通过过滤的新政策。", ""]
    if by_reason:
        lines += ["## 过滤原因分布", "", "| 原因 | 条数 |", "|---|---|"]
        for k, v in sorted(by_reason.items(), key=lambda x: -x[1]):
            lines.append("| %s | %d |" % (k, v))
        lines.append("")
    if failures:
        lines += ["## 失败台账", "", "| 来源 | 阶段 | 错误 |", "|---|---|---|"]
        for f in failures[:30]:
            lines.append("| %s | %s | %s |" % (f["source_id"], f["stage"], f["error"][:80]))
        lines.append("")
    (out_dir / "REVIEW.md").write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps({k: summary[k] for k in
                      ("run_id", "mode", "window_start", "window_end", "sources_registered",
                       "sources_enabled", "fetched", "out_of_window", "accepted", "ready", "pending", "rejected",
                       "seen_before", "inserted_event", "database", "failures")},
                     ensure_ascii=False, indent=2))
    print("产物：", out_dir)
    return summary


if __name__ == "__main__":
    main(sys.argv[1:])
