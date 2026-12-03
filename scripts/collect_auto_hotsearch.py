# -*- coding: utf-8 -*-
"""汽车热榜采集（微博热搜 + 抖音热榜），零成本公开页面路线。

微博 2026-11-30 改版：/top/summary 只剩约 3KB 的页面壳、无 table 行、无内嵌 JSON。
现优先请求公开 AJAX JSON（weibo.com/ajax/side/hotSearch，realtime + hotgov），
失败再退回 Playwright DOM，避免页面结构变化直接断供。

断采补齐：热榜是“断一天少一天”的实时序列，单次计划任务漏跑无法事后追。
--ensure-today 在开机/启动时先查当日是否有成功快照，缺则补跑一次（幂等）；
仅当本次爬虫补跑 grab 失败（empty/failed）才按 MKT-004 TASK 9.4 调 1 次付费兜底，
且每平台每日 ≤1 次、两平台合计 ≤2 次。运行方式写入 collect_run.run_kind，
区分 scheduled（09:30 准点）/ catch_up（补跑）/ qovia_fallback（付费兜底）/ manual（人工）。

产物：
- external_data.hotsearch_snapshot        整榜明细（平台/日期/位次/标题/热度/标签/链接）
- external_data.hotsearch_auto_entry      按汽车关键词筛出的车型/品牌条目
- external_data.hotsearch_auto_keyword    可维护关键词表（miit 品牌/车型 + 人工别名/通用词）
- external_data.hotsearch_collect_run     采集台账（成功/部分/空/失败都落库并写明原因）

用法：
    python scripts/collect_auto_hotsearch.py --ddl-only
    python scripts/collect_auto_hotsearch.py                  # 手动跑一次（默认两个平台）
    python scripts/collect_auto_hotsearch.py --platforms douyin
    python scripts/collect_auto_hotsearch.py --dry-run        # 只抓不落库，仍写 outputs 原始快照
    python scripts/collect_auto_hotsearch.py --check          # 断采检查 + 两表行数

约束：
- 只用公开页面，不调用任何付费接口；不读写 external_data 以外的业务表。
- 同日同平台同标题只保留一行；重复抓取刷新位次/热度并累计 capture_count，不新增重复行。
- 页面改版解析不出、整榜为空、抓取异常都写 hotsearch_collect_run 的 failed/empty 并带 error_text，不静默跳过。
- 本脚本不改 automation/*，不打开全局调度开关；连续跑靠外部手动或另行授权的定时任务。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urljoin

import psycopg2
import requests
from psycopg2.extras import Json

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / "outputs" / "auto-hotsearch"
DB_HOST = "192.168.3.146"
DB_PORT = 5432
DB_NAME = "vectordb"

WEIBO_URL = "https://s.weibo.com/top/summary"
# 2026-11-30 页面改为约 3KB 的壳、无 table 行；改用公开 AJAX JSON（realtime + hotgov）
WEIBO_AJAX_URL = "https://weibo.com/ajax/side/hotSearch"
DOUYIN_WEB_URL = (
    "https://www.douyin.com/aweme/v1/web/hot/search/list/"
    "?device_platform=webapp&aid=6383"
)
DOUYIN_IES_URL = "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
PLATFORMS = ("weibo", "douyin")
MIN_EXPECTED_ROWS = 20
# 付费兜底（TASK 9.4）：仅爬虫 empty/failed 时启用，每平台每日 1 次、两平台合计 2 次
QOVIA_BASE = "https://api.qovia.ai/v1/raw"
QOVIA_PATHS = {"weibo": "weibo/hot_search", "douyin": "douyin/hot_search"}
QOVIA_MAX_PER_PLATFORM_DAY = 1
QOVIA_MAX_TOTAL_DAY = 2
RUN_KIND_LABEL = {"scheduled": "准点", "catch_up": "补跑",
                  "qovia_fallback": "付费兜底", "manual": "人工"}
# 抖音 label 码 → 文字：已用官方前端图标逐码核对（1 新 / 2 商 / 3 热 / 4 爆 / 5 首发）
DOUYIN_LABEL = {1: "新", 2: "商", 3: "热", 4: "爆", 5: "首发"}

# 人工别名：miit 品牌名与热榜常用简称不一致时补一层（keyword → canonical）
MANUAL_BRAND_ALIASES = [
    ("零跑", "零跑汽车"),
    ("吉利", "吉利汽车"),
    ("极狐", "ARCFOX极狐"),
    ("问界", "AITO 问界"),
    ("鸿蒙智行", "鸿蒙智行"),
    ("华为汽车", "鸿蒙智行"),
    ("智界", "鸿蒙智行"),
    ("享界", "鸿蒙智行"),
    ("尊界", "尊界"),
    ("小米", "小米汽车"),
    ("小米汽车", "小米汽车"),
    ("埃安", "埃安"),
    ("AION", "埃安"),
    ("深蓝", "深蓝汽车"),
    ("岚图", "岚图汽车"),
    ("智己", "智己汽车"),
    ("理想", "理想汽车"),
    ("萤火虫", "firefly萤火虫"),
    ("名爵", "MG"),
    ("大通", "大通"),
    ("北汽", "北京汽车"),
    ("北京越野", "北京越野"),
    ("昊铂", "广汽昊铂"),
    ("传祺", "广汽传祺"),
    ("宝骏", "宝骏"),
    ("哪吒", "哪吒汽车"),
    ("极越", "极越"),
    ("高合", "高合汽车"),
    ("合创", "合创汽车"),
    ("极石", "极石汽车"),
    ("远航", "远航汽车"),
    ("东风纳米", "东风纳米"),
    ("创维", "创维汽车"),
    ("江淮", "江淮汽车"),
    ("江铃", "江铃集团新能源"),
    ("五菱", "五菱汽车"),
    ("红旗", "红旗"),
    ("奔腾", "奔腾"),
    ("长安启源", "长安启源"),
    ("欧尚", "长安欧尚"),
    ("阿维塔", "阿维塔"),
    ("魏牌", "魏牌"),
    ("坦克", "坦克"),
    ("哈弗", "哈弗"),
    ("欧拉", "欧拉"),
    ("领克", "领克"),
    ("极氪", "极氪"),
    ("乐道", "乐道"),
    ("蔚来", "蔚来"),
    ("小鹏", "小鹏"),
    ("特斯拉", "特斯拉"),
    ("比亚迪", "比亚迪"),
    ("腾势", "腾势"),
    ("方程豹", "方程豹"),
    ("仰望", "仰望"),
    ("奇瑞", "奇瑞"),
    ("星途", "星途"),
    ("捷途", "捷途"),
    ("iCAR", "iCAR"),
    ("荣威", "荣威"),
    ("启辰", "启辰"),
    ("现代", "现代"),
    ("起亚", "起亚"),
    ("福特", "福特"),
    ("别克", "别克"),
    ("雪佛兰", "雪佛兰"),
    ("凯迪拉克", "凯迪拉克"),
    ("沃尔沃", "沃尔沃"),
    ("雷克萨斯", "雷克萨斯"),
    ("马自达", "马自达"),
    ("本田", "本田"),
    ("丰田", "丰田"),
    ("日产", "日产"),
    ("大众", "大众"),
    ("奥迪", "奥迪"),
    ("宝马", "宝马"),
    ("奔驰", "奔驰"),
    ("保时捷", "保时捷"),
    ("路虎", "路虎"),
    ("捷豹", "捷豹"),
    ("宾利", "宾利"),
    ("法拉利", "法拉利"),
    ("兰博基尼", "兰博基尼"),
    ("玛莎拉蒂", "玛莎拉蒂"),
    ("阿斯顿·马丁", "阿斯顿·马丁"),
    ("smart", "smart"),
    ("MINI", "MINI"),
    ("Jeep", "Jeep"),
]

# 通用汽车语境词：用于兜底命中“车展/新车/智驾”这类没有明确品牌的标题。
# 只保留汽车强相关词；充电/续航/召回这类跨行业词不放入，避免手机或食品新闻误入。
GENERIC_KEYWORDS = [
    "汽车", "车展", "新车", "新能源车", "电动车", "纯电", "混动", "插混",
    "增程", "智驾", "自动驾驶", "辅助驾驶", "动力电池", "车企", "造车",
    "车机", "提车", "车主", "车型", "乘用车", "智能座舱", "激光雷达",
    "换电", "超充",
]

DDL = """
-- 整榜明细：一个平台一天一条标题一行；重复抓取刷新位次与热度
create table if not exists external_data.hotsearch_snapshot (
    snapshot_id       bigserial primary key,
    platform          text not null check (platform in ('weibo','douyin')),
    capture_date      date not null,
    rank              integer,
    is_top            boolean not null default false,
    is_promoted       boolean not null default false,
    title             text not null,
    heat_value        bigint,
    label             text,
    url               text,
    raw_payload       jsonb,
    first_captured_at timestamptz not null default now(),
    last_captured_at  timestamptz not null default now(),
    capture_count     integer not null default 1,
    last_run_id       text,
    unique (platform, capture_date, title)
);
create index if not exists hotsearch_snapshot_date_idx
    on external_data.hotsearch_snapshot (capture_date, platform);

-- 汽车条目：同一标题同日同平台只保留一行，记录命中的最佳关键词
create table if not exists external_data.hotsearch_auto_entry (
    entry_id          bigserial primary key,
    snapshot_id       bigint references external_data.hotsearch_snapshot(snapshot_id) on delete cascade,
    platform          text not null check (platform in ('weibo','douyin')),
    capture_date      date not null,
    rank              integer,
    title             text not null,
    heat_value        bigint,
    label             text,
    url               text,
    matched_keyword   text not null,
    matched_type      text not null check (matched_type in ('model','brand','generic')),
    matched_canonical text,
    match_source      text not null check (match_source in ('miit','manual')),
    first_captured_at timestamptz not null default now(),
    last_captured_at  timestamptz not null default now(),
    unique (platform, capture_date, title)
);
create index if not exists hotsearch_auto_date_idx
    on external_data.hotsearch_auto_entry (capture_date, platform);

-- 关键词表：miit 同步 + 人工别名/通用词，可直接增删改 enabled
create table if not exists external_data.hotsearch_auto_keyword (
    keyword_id   serial primary key,
    keyword      text not null,
    keyword_type text not null check (keyword_type in ('model','brand','generic')),
    canonical    text,
    source       text not null default 'manual' check (source in ('miit','manual')),
    enabled      boolean not null default true,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now(),
    unique (keyword, keyword_type)
);

-- 采集台账：每次抓取每平台一条，失败/空榜必须落 error_text
create table if not exists external_data.hotsearch_collect_run (
    run_id        text not null,
    platform      text not null check (platform in ('weibo','douyin')),
    capture_date  date,
    started_at    timestamptz not null,
    finished_at   timestamptz,
    status        text not null check (status in ('success','partial','empty','failed')),
    http_status   integer,
    rows_fetched  integer not null default 0,
    rows_new      integer not null default 0,
    rows_updated  integer not null default 0,
    auto_matched  integer not null default 0,
    error_text    text,
    note          text,
    primary key (run_id, platform)
);
alter table external_data.hotsearch_collect_run
    add column if not exists capture_date date;
update external_data.hotsearch_collect_run
   set capture_date = (started_at at time zone 'Asia/Shanghai')::date
 where capture_date is null;
create index if not exists hotsearch_run_started_idx
    on external_data.hotsearch_collect_run (started_at desc);

-- 运行方式：区分 09:30 准点计划任务、开机补跑、付费兜底、人工触发
alter table external_data.hotsearch_collect_run
    add column if not exists run_kind text;
update external_data.hotsearch_collect_run
   set run_kind = 'qovia_fallback'
 where run_kind is null and run_id like 'hot-qovia-fallback-%';
update external_data.hotsearch_collect_run
   set run_kind = 'manual'
 where run_kind is null;
comment on column external_data.hotsearch_collect_run.run_kind is
    'scheduled=09:30准点计划任务；catch_up=开机/启动补跑；qovia_fallback=付费兜底；manual=人工触发';
"""


# ------------------------------------------------------------------ 基础
def load_env() -> dict:
    for p in [ROOT, *ROOT.parents]:
        f = p / ".env"
        if f.exists():
            env = {}
            for line in f.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
            return env
    return {}


def connect():
    env = load_env()
    return psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=env.get("USER_INSIGHT_LOADER_USER"),
        password=env.get("USER_INSIGHT_LOADER_PASSWORD"),
        connect_timeout=10, application_name="auto-hotsearch",
    )


def today_shanghai() -> date:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Shanghai")).date()
    except Exception:
        return datetime.now().date()


def new_run_id() -> str:
    return "hot-" + datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]


# ------------------------------------------------------------------ 抓取
def fetch_weibo_ajax() -> dict:
    """微博公开 AJAX 热榜 JSON（抗改版），返回 {status, http_status, items, error}。"""
    try:
        resp = requests.get(
            WEIBO_AJAX_URL,
            headers={"User-Agent": UA, "Referer": "https://weibo.com/"},
            timeout=20,
        )
    except Exception as exc:
        return {"status": "failed", "http_status": None, "items": [],
                "error": f"微博 AJAX 异常：{type(exc).__name__}: {exc}"}
    if resp.status_code != 200:
        return {"status": "failed", "http_status": resp.status_code, "items": [],
                "error": f"微博 AJAX HTTP {resp.status_code}"}
    try:
        data = resp.json()
    except ValueError:
        return {"status": "failed", "http_status": resp.status_code, "items": [],
                "error": "微博 AJAX 返回非 JSON"}
    if data.get("ok") != 1:
        return {"status": "failed", "http_status": resp.status_code, "items": [],
                "error": f"微博 AJAX ok={data.get('ok')}"}

    body = data.get("data") or {}
    items = []
    hotgov = body.get("hotgov")
    if isinstance(hotgov, dict) and hotgov.get("name"):
        name = str(hotgov["name"]).strip("#")
        scheme = str(hotgov.get("name"))
        items.append({
            "rank": None, "is_top": True, "is_promoted": False,
            "title": name, "heat_value": None,
            "label": hotgov.get("icon_desc") or None,
            "url": "https://s.weibo.com/weibo?q=" + quote(scheme),
            "raw": {"source": "hotgov", "pos": hotgov.get("pos")},
        })

    seen = {it["title"] for it in items}
    for idx, row in enumerate(body.get("realtime") or [], 1):
        word = str(row.get("word") or row.get("note") or "").strip()
        if not word or word in seen:
            continue
        seen.add(word)
        pos = row.get("realpos") or idx
        scheme = row.get("word_scheme") or f"#{word}#"
        items.append({
            "rank": int(pos), "is_top": False, "is_promoted": False,
            "title": word, "heat_value": row.get("num"),
            "label": row.get("label_name") or None,
            "url": "https://s.weibo.com/weibo?q=" + quote(str(scheme)),
            "raw": {"source": "realtime", "realpos": row.get("realpos"),
                    "flag": row.get("flag"), "topic_flag": row.get("topic_flag")},
        })

    if not items:
        return {"status": "empty", "http_status": resp.status_code, "items": [],
                "error": "微博 AJAX 返回 realtime/hotgov 均为空"}
    status = "success" if len(items) >= MIN_EXPECTED_ROWS else "partial"
    error = None if status == "success" else f"微博 AJAX 仅 {len(items)} 行，低于预期 {MIN_EXPECTED_ROWS}"
    return {"status": status, "http_status": resp.status_code, "items": items, "error": error}


async def fetch_weibo() -> dict:
    """优先公开 AJAX JSON；失败再退回 DOM 解析。返回 {status, http_status, items, error}。"""
    ajax = await asyncio.to_thread(fetch_weibo_ajax)
    if ajax["status"] in ("success", "partial") and len(ajax["items"]) >= MIN_EXPECTED_ROWS:
        return ajax

    try:
        from playwright.async_api import async_playwright
    except Exception as exc:
        if ajax.get("items"):
            return {**ajax, "error": f"Playwright 不可用，使用 AJAX 部分数据（{len(ajax['items'])} 行）"}
        return {"status": "failed", "http_status": None, "items": [],
                "error": f"Playwright 不可用：{type(exc).__name__}: {exc}；AJAX：{ajax.get('error')}"}

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page(locale="zh-CN", user_agent=UA)
            resp = await page.goto(WEIBO_URL, wait_until="domcontentloaded", timeout=30000)
            http_status = resp.status if resp else None
            await page.wait_for_timeout(2500)
            html = await page.content()
            page_title = await page.title()
            if "Sina Visitor System" in html:
                await browser.close()
                return {"status": "failed", "http_status": http_status, "items": [],
                        "error": "微博返回访客验证页（Sina Visitor System），未拿到榜单"}
            rows = await page.locator("table tbody tr").count()
            items = []
            for i in range(rows):
                tr = page.locator("table tbody tr").nth(i)
                rank_raw = (await tr.locator("td.td-01").inner_text()).strip()
                link_el = tr.locator("td.td-02 a")
                if await link_el.count() == 0:
                    continue
                title = (await link_el.first.inner_text()).strip()
                if not title:
                    continue
                href = await link_el.first.get_attribute("href")
                if href and href.strip().lower().startswith(("javascript:", "#")):
                    href = None
                span_text = ""
                if await tr.locator("td.td-02 span").count():
                    span_text = (await tr.locator("td.td-02 span").first.inner_text()).strip()
                tag_text = (await tr.locator("td.td-03").inner_text()).strip()
                heat = None
                m = re.search(r"([\d,]+)\s*$", span_text)
                if m:
                    heat = int(m.group(1).replace(",", ""))
                prefix = re.sub(r"[\s\d,]+$", "", span_text).strip()
                label = tag_text or prefix or None
                is_top = rank_raw == ""
                is_promoted = rank_raw == "•"
                rank = int(rank_raw) if rank_raw.isdigit() else None
                items.append({
                    "rank": rank, "is_top": is_top, "is_promoted": is_promoted,
                    "title": title, "heat_value": heat, "label": label,
                    "url": urljoin("https://s.weibo.com", href) if href else None,
                    "raw": {"rank_text": rank_raw, "span": span_text, "tag": tag_text},
                })
            await browser.close()
    except Exception as exc:
        return {"status": "failed", "http_status": None, "items": [],
                "error": f"微博抓取异常：{type(exc).__name__}: {exc}"}

    if not items:
        if ajax.get("items"):
            return {**ajax, "error": (f"DOM 解析 0 行（title={page_title!r}），改用 AJAX JSON "
                                      f"（{len(ajax['items'])} 行）")}
        return {"status": "empty", "http_status": http_status, "items": [],
                "error": (f"微博页面可访问但未解析到任何榜单行（title={page_title!r}），疑似改版；"
                          f"AJAX 也失败：{ajax.get('error')}")}
    status = "success" if len(items) >= MIN_EXPECTED_ROWS else "partial"
    error = None if status == "success" else f"仅解析到 {len(items)} 行，低于预期 {MIN_EXPECTED_ROWS}"
    return {"status": status, "http_status": http_status, "items": items, "error": error}


def _douyin_item(word: str, heat, label, position, sentence_id) -> dict:
    label_text = DOUYIN_LABEL.get(label) if isinstance(label, int) else None
    if sentence_id:
        url = f"https://www.douyin.com/hot/{sentence_id}"
    else:
        url = f"https://www.douyin.com/search/{quote(word)}"
    return {
        "rank": position, "is_top": False,
        "is_promoted": label_text == "商",
        "title": word, "heat_value": heat, "label": label_text,
        "url": url,
        "raw": {"label_code": label, "sentence_id": sentence_id, "position": position},
    }


def fetch_douyin() -> dict:
    import requests

    headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
               "Accept-Language": "zh-CN,zh;q=0.9", "Referer": "https://www.douyin.com/"}
    last_error = ""
    # 首选：web 榜单，带 sentence_id/position/label
    try:
        r = requests.get(DOUYIN_WEB_URL, headers=headers, timeout=15)
        if r.status_code >= 400:
            last_error = f"web 接口 HTTP {r.status_code}"
        else:
            data = r.json()
            word_list = (data.get("data") or {}).get("word_list") or []
            if data.get("status_code") not in (0, None) or not word_list:
                last_error = f"web 接口 status_code={data.get('status_code')} 且 word_list 为空"
            else:
                items = [_douyin_item(
                    str(x.get("word", "")).strip(), x.get("hot_value"),
                    x.get("label"), x.get("position"), x.get("sentence_id"),
                ) for x in word_list]
                items = [i for i in items if i["title"]]
                status = "success" if len(items) >= MIN_EXPECTED_ROWS else "partial"
                error = None if status == "success" else f"仅解析到 {len(items)} 行，低于预期 {MIN_EXPECTED_ROWS}"
                return {"status": status, "http_status": r.status_code, "items": items, "error": error}
    except Exception as exc:
        last_error = f"web 接口异常：{type(exc).__name__}: {exc}"

    # 兜底：iesdouyin 公开 JSON
    try:
        r2 = requests.get(DOUYIN_IES_URL, headers={"User-Agent": UA}, timeout=15)
        data2 = r2.json()
        word_list = data2.get("word_list") or []
        if r2.status_code >= 400 or not word_list:
            detail = last_error or f"ies 接口 HTTP {r2.status_code} 且 word_list 为空"
            return {"status": "empty", "http_status": r2.status_code, "items": [],
                    "error": f"抖音榜单为空或解析失败；{detail}"}
        items = [_douyin_item(str(x.get("word", "")).strip(), x.get("hot_value"),
                              x.get("label"), idx + 1, None)
                 for idx, x in enumerate(word_list)]
        items = [i for i in items if i["title"]]
        status = "success" if len(items) >= MIN_EXPECTED_ROWS else "partial"
        error = None if status == "success" else f"兜底接口仅解析到 {len(items)} 行"
        return {"status": status, "http_status": r2.status_code, "items": items, "error": error}
    except Exception as exc:
        return {"status": "failed", "http_status": None, "items": [],
                "error": f"抖音 web/ies 接口均失败；{last_error}；最后异常 {type(exc).__name__}: {exc}"}


def qovia_key() -> str | None:
    """读取 Qovia 凭证：优先 QOVIA_KEY 环境变量，其次 QOVIA_ENV_FILE 指向的 .env。"""
    key = os.getenv("QOVIA_KEY", "").strip()
    if key:
        return key
    env_file = os.getenv("QOVIA_ENV_FILE", "").strip()
    if env_file:
        p = Path(env_file)
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("QOVIA_KEY=") and not line.startswith("#"):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    return value or None
    return None


def fetch_qovia(platform: str) -> dict:
    """付费兜底（TASK 9.4）：一次返回整榜，仅在爬虫补跑失败时调用。"""
    key = qovia_key()
    if not key:
        return {"status": "failed", "http_status": None, "items": [], "charged_usd": None,
                "error": "未配置 QOVIA_KEY/QOVIA_ENV_FILE，跳过付费兜底（零成本优先）"}
    try:
        resp = requests.get(
            f"{QOVIA_BASE}/{QOVIA_PATHS[platform]}",
            headers={"Authorization": f"Bearer {key}", "User-Agent": UA},
            timeout=30,
        )
    except Exception as exc:
        return {"status": "failed", "http_status": None, "items": [], "charged_usd": None,
                "error": f"Qovia 请求异常：{type(exc).__name__}: {exc}"}
    if resp.status_code != 200:
        return {"status": "failed", "http_status": resp.status_code, "items": [], "charged_usd": None,
                "error": f"Qovia HTTP {resp.status_code}"}
    try:
        payload = resp.json()
    except ValueError:
        return {"status": "failed", "http_status": resp.status_code, "items": [], "charged_usd": None,
                "error": "Qovia 返回非 JSON"}

    body = payload.get("data") or {}
    meta = payload.get("meta") or {}
    charged = meta.get("charged_usd")
    rows = list(body.get("pinned") or []) + list(body.get("items") or [])
    items, seen = [], set()
    for row in rows:
        word = str(row.get("word") or "").strip()
        if not word or word in seen:
            continue
        seen.add(word)
        rank = row.get("rank")
        items.append({
            "rank": int(rank) if isinstance(rank, int) else None,
            "is_top": rank is None,
            "is_promoted": platform == "douyin" and row.get("label") == "商",
            "title": word,
            "heat_value": row.get("heat") if platform == "weibo" else row.get("hot_value"),
            "label": row.get("label"),
            "url": row.get("url"),
            "raw": {"source": "qovia_fallback", "is_topic": row.get("is_topic"),
                    "sentence_id": row.get("sentence_id"), "pinned": row.get("pinned")},
        })

    if not items:
        return {"status": "empty", "http_status": resp.status_code, "items": [], "charged_usd": charged,
                "error": "Qovia 返回空榜单"}
    status = "success" if len(items) >= MIN_EXPECTED_ROWS else "partial"
    error = None if status == "success" else f"Qovia 仅 {len(items)} 行，低于预期 {MIN_EXPECTED_ROWS}"
    return {"status": status, "http_status": resp.status_code, "items": items,
            "error": error, "charged_usd": charged}


# ------------------------------------------------------------------ 关键词
def _valid_model_keyword(name: str) -> bool:
    """miit 车型名过滤：纯中文 2 字车型多为通用词（发现/世纪/汉/海鸥），只用品牌词兜底。"""
    if re.search(r"[A-Za-z0-9]", name):
        return True
    return len(name) >= 3


def sync_keywords(cur) -> dict:
    payload = []
    cur.execute(
        "select distinct brand from miit.vehicle_spec_master where brand is not null and brand <> ''"
    )
    for (brand,) in cur.fetchall():
        payload.append((brand, "brand", brand, "miit"))
    cur.execute(
        "select distinct model_name from miit.vehicle_spec_master where model_name is not null and model_name <> ''"
    )
    for (model,) in cur.fetchall():
        if _valid_model_keyword(model):
            payload.append((model, "model", model, "miit"))
    for kw, canonical in MANUAL_BRAND_ALIASES:
        payload.append((kw, "brand", canonical, "manual"))
    for kw in GENERIC_KEYWORDS:
        payload.append((kw, "generic", None, "manual"))

    inserted = 0
    for kw, kw_type, canonical, source in payload:
        cur.execute(
            """insert into external_data.hotsearch_auto_keyword
                   (keyword, keyword_type, canonical, source)
               values (%s, %s, %s, %s)
               on conflict (keyword, keyword_type) do nothing""",
            (kw, kw_type, canonical, source),
        )
        inserted += cur.rowcount

    # 规则收紧后清理历史遗留的低质量 miit 车型词，并停用已移出通用表的词
    cur.execute(
        "select keyword from external_data.hotsearch_auto_keyword "
        "where source='miit' and keyword_type='model'"
    )
    stale_models = [k for (k,) in cur.fetchall() if not _valid_model_keyword(k)]
    if stale_models:
        cur.execute(
            "delete from external_data.hotsearch_auto_keyword "
            "where source='miit' and keyword_type='model' and keyword = any(%s)",
            (stale_models,),
        )
    cur.execute(
        "update external_data.hotsearch_auto_keyword set enabled=false, updated_at=now() "
        "where source='manual' and keyword_type='generic' and not (keyword = any(%s))",
        (GENERIC_KEYWORDS,),
    )
    return {"candidates": len(payload), "inserted": inserted,
            "removed_stale_models": len(stale_models)}


def load_keywords(cur) -> list[dict]:
    cur.execute(
        """select keyword, keyword_type, canonical, source
             from external_data.hotsearch_auto_keyword
            where enabled order by length(keyword) desc"""
    )
    return [{"keyword": r[0], "type": r[1], "canonical": r[2], "source": r[3]}
            for r in cur.fetchall()]


def _is_ascii(s: str) -> bool:
    return all(ord(c) < 128 for c in s)


def keyword_matches(title: str, keyword: str) -> bool:
    t = title.lower()
    k = keyword.lower()
    variants = {k}
    if " " in k:
        variants.add(k.replace(" ", ""))
    for v in variants:
        if _is_ascii(v):
            if re.search(r"(?<![a-z0-9])" + re.escape(v) + r"(?![a-z0-9])", t):
                return True
        elif v in t:
            return True
    return False


TYPE_PRI = {"model": 3, "brand": 2, "generic": 1}


def best_match(title: str, keywords: list[dict]) -> dict | None:
    best = None
    best_score = (0, 0)
    for kw in keywords:
        if keyword_matches(title, kw["keyword"]):
            score = (TYPE_PRI[kw["type"]], len(kw["keyword"]))
            if score > best_score:
                best_score = score
                best = kw
    return best


# ------------------------------------------------------------------ 落库
def upsert_snapshot(cur, run_id: str, platform: str, capture_date: date, items: list[dict]):
    new = updated = 0
    results = []
    for it in items:
        cur.execute(
            """insert into external_data.hotsearch_snapshot
                   (platform, capture_date, rank, is_top, is_promoted, title,
                    heat_value, label, url, raw_payload, last_run_id)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               on conflict (platform, capture_date, title) do update
                 set rank = excluded.rank,
                     is_top = excluded.is_top,
                     is_promoted = excluded.is_promoted,
                     heat_value = excluded.heat_value,
                     label = excluded.label,
                     url = excluded.url,
                     raw_payload = excluded.raw_payload,
                     last_captured_at = now(),
                     capture_count = external_data.hotsearch_snapshot.capture_count + 1,
                     last_run_id = excluded.last_run_id
               returning snapshot_id, (xmax = 0) as inserted""",
            (platform, capture_date, it["rank"], it["is_top"], it["is_promoted"],
             it["title"], it["heat_value"], it["label"], it["url"],
             Json(it.get("raw") or {}), run_id),
        )
        snap_id, inserted = cur.fetchone()
        if inserted:
            new += 1
        else:
            updated += 1
        results.append((snap_id, it))
    return results, new, updated


def upsert_auto(cur, platform: str, capture_date: date, matched: list[tuple]) -> int:
    count = 0
    for snap_id, it, kw in matched:
        cur.execute(
            """insert into external_data.hotsearch_auto_entry
                   (snapshot_id, platform, capture_date, rank, title, heat_value, label, url,
                    matched_keyword, matched_type, matched_canonical, match_source)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               on conflict (platform, capture_date, title) do update
                 set snapshot_id = excluded.snapshot_id,
                     rank = excluded.rank,
                     heat_value = excluded.heat_value,
                     label = excluded.label,
                     url = excluded.url,
                     matched_keyword = excluded.matched_keyword,
                     matched_type = excluded.matched_type,
                     matched_canonical = excluded.matched_canonical,
                     match_source = excluded.match_source,
                     last_captured_at = now()""",
            (snap_id, platform, capture_date, it["rank"], it["title"], it["heat_value"],
             it["label"], it["url"], kw["keyword"], kw["type"], kw["canonical"], kw["source"]),
        )
        count += 1
    return count


def record_run(cur, run_id: str, platform: str, started_at, result: dict,
               rows_new: int, rows_updated: int, auto_matched: int,
               note: str | None = None, capture_date: date | None = None,
               run_kind: str | None = None):
    cur.execute(
        """insert into external_data.hotsearch_collect_run
               (run_id, platform, capture_date, started_at, finished_at, status, http_status,
                rows_fetched, rows_new, rows_updated, auto_matched, error_text, note, run_kind)
           values (%s,%s,%s,%s,now(),%s,%s,%s,%s,%s,%s,%s,%s,%s)
           on conflict (run_id, platform) do update
             set capture_date = excluded.capture_date,
                 finished_at = now(), status = excluded.status,
                 http_status = excluded.http_status, rows_fetched = excluded.rows_fetched,
                 rows_new = excluded.rows_new, rows_updated = excluded.rows_updated,
                 auto_matched = excluded.auto_matched,
                 error_text = excluded.error_text, note = excluded.note,
                 run_kind = excluded.run_kind""",
        (run_id, platform, capture_date, started_at, result["status"], result.get("http_status"),
         len(result.get("items") or []), rows_new, rows_updated, auto_matched,
         result.get("error"), note, run_kind),
    )


def day_coverage(cur, day: date) -> dict[str, dict]:
    """判断某日各平台是否已有“成功快照”，以及当日最后一次运行信息。"""
    cur.execute(
        """select platform, count(*) from external_data.hotsearch_snapshot
            where capture_date = %s group by platform""",
        (day,),
    )
    snaps = dict(cur.fetchall())
    cur.execute(
        """select distinct on (platform) platform, started_at, run_kind, rows_fetched
             from external_data.hotsearch_collect_run
            where capture_date = %s and status = 'success'
            order by platform, started_at desc""",
        (day,),
    )
    runs = {p: {"started_at": t, "run_kind": k, "rows": r}
            for p, t, k, r in cur.fetchall()}
    out = {}
    for p in PLATFORMS:
        rows = snaps.get(p, 0)
        out[p] = {"snapshot_rows": rows, "run": runs.get(p),
                  "covered": rows >= MIN_EXPECTED_ROWS and p in runs}
    return out


def can_qovia_fallback(cur, platform: str, day: date) -> bool:
    """TASK 9.4 成本闸门：每平台每日 1 次、两平台合计 2 次。"""
    cur.execute(
        """select platform, count(*) from external_data.hotsearch_collect_run
            where capture_date = %s and run_kind = 'qovia_fallback'
            group by platform""",
        (day,),
    )
    counts = dict(cur.fetchall())
    if counts.get(platform, 0) >= QOVIA_MAX_PER_PLATFORM_DAY:
        return False
    return sum(counts.values()) < QOVIA_MAX_TOTAL_DAY


def reconcile_auto(cur, platform: str, capture_date: date, matched_titles: set[str]) -> int:
    """删除当天该平台已不再命中任何关键词的条目（关键词规则变更或误判修正时保持派生表一致）。"""
    cur.execute(
        """select title from external_data.hotsearch_auto_entry
            where platform = %s and capture_date = %s""",
        (platform, capture_date),
    )
    stale = [t for (t,) in cur.fetchall() if t not in matched_titles]
    if stale:
        cur.execute(
            """delete from external_data.hotsearch_auto_entry
                where platform = %s and capture_date = %s and title = any(%s)""",
            (platform, capture_date, stale),
        )
    return len(stale)


def derive_auto_for_day(cur, platform: str, capture_date: date, keywords: list[dict]) -> int:
    """按当天整份快照重算汽车条目，返回命中条数。"""
    cur.execute(
        """select snapshot_id, rank, title, heat_value, label, url
             from external_data.hotsearch_snapshot
            where platform = %s and capture_date = %s""",
        (platform, capture_date),
    )
    matched, titles = [], set()
    for snap_id, rank, title, heat, label, url in cur.fetchall():
        kw = best_match(title, keywords)
        if not kw:
            continue
        matched.append((snap_id, {
            "rank": rank, "title": title, "heat_value": heat, "label": label, "url": url,
        }, kw))
        titles.add(title)
    count = upsert_auto(cur, platform, capture_date, matched)
    reconcile_auto(cur, platform, capture_date, titles)
    return count


# ------------------------------------------------------------------ 输出
def write_outputs(run_id: str, platform: str, result: dict, keywords_count: int) -> str:
    out_dir = OUTPUT_ROOT / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    f = out_dir / f"{platform}.json"
    f.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = out_dir / "manifest.json"
    entry = {"run_id": run_id, "platform": platform, "status": result["status"],
             "rows": len(result.get("items") or []), "keywords": keywords_count,
             "error": result.get("error"), "file": f.name,
             "created_at": datetime.now().isoformat(timespec="seconds")}
    data = []
    if manifest.exists():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except Exception:
            data = []
    data = [x for x in data if x.get("platform") != platform] + [entry]
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(f)


# ------------------------------------------------------------------ 主流程
def run_once(platforms: list[str], dry_run: bool, run_kind: str = "manual",
             allow_fallback: bool = False) -> int:
    run_id = new_run_id()
    capture_date = today_shanghai()
    conn = None
    keywords: list[dict] = []
    if not dry_run:
        conn = connect()
        conn.autocommit = False
        cur = conn.cursor()
        sync_keywords(cur)
        conn.commit()
        cur.execute(
            """select keyword, keyword_type, canonical, source
                 from external_data.hotsearch_auto_keyword
                where enabled order by length(keyword) desc"""
        )
        keywords = [{"keyword": r[0], "type": r[1], "canonical": r[2], "source": r[3]}
                    for r in cur.fetchall()]
        cur.close()
    else:
        # 干跑也尽量用库里的关键词；库不可达时退回人工词
        try:
            conn = connect()
            cur = conn.cursor()
            cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            keywords = load_keywords(cur)
            cur.close()
        except Exception as exc:
            keywords = ([{"keyword": k, "type": "brand", "canonical": c, "source": "manual"}
                         for k, c in MANUAL_BRAND_ALIASES]
                        + [{"keyword": k, "type": "generic", "canonical": None, "source": "manual"}
                           for k in GENERIC_KEYWORDS])
            print(f"[warn] 干跑读取关键词失败，使用人工词兜底：{type(exc).__name__}: {exc}")

    rc = 0
    for platform in platforms:
        started_at = datetime.now()
        print(f"\n=== {platform} @ {capture_date}（{RUN_KIND_LABEL.get(run_kind, run_kind)}）===")
        if platform == "weibo":
            result = asyncio.run(fetch_weibo())
        else:
            result = fetch_douyin()
        rows = result.get("items") or []
        matched = []
        for it in rows:
            kw = best_match(it["title"], keywords)
            if kw:
                matched.append((None, it, kw))
        print(f"status={result['status']} rows={len(rows)} matched={len(matched)} "
              f"error={result.get('error')}")
        for it in matched[:8]:
            print(f"  - [{it[2]['type']}:{it[2]['keyword']}] {it[1]['title']}")

        if dry_run:
            path = write_outputs(run_id, platform, result, len(keywords))
            print(f"dry-run 输出：{path}")
            continue

        try:
            cur = conn.cursor()
            rows_new = rows_updated = auto_matched = 0
            note = None
            if result["status"] in ("success", "partial"):
                _, rows_new, rows_updated = upsert_snapshot(
                    cur, run_id, platform, capture_date, rows)
                # 汽车条目按“当天该平台整份快照”重算，榜内中途换榜也不漏掉早先抓到的汽车条目
                auto_matched = derive_auto_for_day(cur, platform, capture_date, keywords)
            elif result["status"] == "empty":
                note = "整榜为空，未写入任何快照行"
            record_run(cur, run_id, platform, started_at, result,
                       rows_new, rows_updated, auto_matched, note, capture_date, run_kind)
            conn.commit()
            cur.close()
            print(f"入库：新增 {rows_new} / 更新 {rows_updated} / 汽车条目 {auto_matched}")
            if result["status"] == "failed":
                rc = 1

            # TASK 9.4：仅爬虫断供（empty/failed）且通过成本闸门时，付费兜底 1 次
            if allow_fallback and result["status"] in ("empty", "failed"):
                fb_run_id = f"{run_id}-fb"
                try:
                    cur = conn.cursor()
                    if not can_qovia_fallback(cur, platform, capture_date):
                        print(f"[skip] {platform} 今日付费兜底已达上限（≤1 次/平台、≤2 次/日）")
                        cur.close()
                    else:
                        fb = fetch_qovia(platform)
                        if fb["status"] in ("success", "partial"):
                            _, fb_new, fb_upd = upsert_snapshot(
                                cur, fb_run_id, platform, capture_date, fb["items"])
                            fb_auto = derive_auto_for_day(cur, platform, capture_date, keywords)
                            record_run(
                                cur, fb_run_id, platform, datetime.now(), fb, fb_new, fb_upd, fb_auto,
                                note=(f"爬虫 {result['status']}，按 TASK 9.4 用 Qovia hot_search 兜底 1 次；"
                                      f"charged_usd={fb.get('charged_usd')}"),
                                capture_date=capture_date, run_kind="qovia_fallback")
                            conn.commit()
                            print(f"兜底入库：{len(fb['items'])} 行（run_kind=qovia_fallback, "
                                  f"charged_usd={fb.get('charged_usd')}）")
                            result = fb
                        else:
                            record_run(
                                cur, fb_run_id, platform, datetime.now(), fb, 0, 0, 0,
                                note="爬虫断供后尝试付费兜底，兜底亦失败：" + str(fb.get("error")),
                                capture_date=capture_date, run_kind="qovia_fallback")
                            conn.commit()
                            print(f"[warn] {platform} 付费兜底失败：{fb.get('error')}")
                        cur.close()
                except Exception as fb_exc:
                    conn.rollback()
                    print(f"[warn] {platform} 付费兜底异常：{type(fb_exc).__name__}: {fb_exc}")

            write_outputs(run_id, platform, result, len(keywords))
        except Exception as exc:
            conn.rollback()
            print(f"[error] {platform} 入库失败：{type(exc).__name__}: {exc}")
            rc = 1
            # 入库失败也尝试补一条失败台账（独立事务）
            try:
                cur = conn.cursor()
                fail = {"status": "failed", "error": f"入库异常：{type(exc).__name__}: {exc}",
                        "items": [], "http_status": result.get("http_status")}
                record_run(cur, run_id, platform, started_at, fail, 0, 0, 0,
                           "入库事务已回滚", capture_date, run_kind)
                conn.commit()
                cur.close()
            except Exception:
                conn.rollback()

    if conn:
        conn.close()
    print(f"\nrun_id={run_id}")
    return rc


def run_ensure(platforms: list[str], dry_run: bool, run_kind: str = "catch_up") -> int:
    """开机/启动补跑：当日已有成功快照的平台跳过，缺的补跑一次（幂等、带进程锁）。"""
    day = today_shanghai()
    lock_conn = None
    try:
        if not dry_run:
            # 进程级互斥：计划任务与启动脚本可能同时触发，避免重复补跑
            lock_conn = connect()
            lcur = lock_conn.cursor()
            lcur.execute("select pg_try_advisory_lock(hashtext(%s)::bigint)",
                         (f"hotsearch_catchup_{day}",))
            if not lcur.fetchone()[0]:
                lcur.close()
                print(f"[skip] {day} 已有另一个补跑在执行，本次退出")
                return 0
            lcur.close()

        conn = connect()
        cur = conn.cursor()
        cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        cov = day_coverage(cur, day)
        cur.close()
        conn.close()

        missing = []
        for p in platforms:
            info = cov[p]
            if info["covered"]:
                run = info["run"] or {}
                kind = RUN_KIND_LABEL.get(run.get("run_kind"), run.get("run_kind") or "未知")
                print(f"[ok] {p} {day} 已有成功快照 {info['snapshot_rows']} 行"
                      f"（{kind}，{run.get('started_at')}），不重复采集")
            else:
                missing.append(p)
                print(f"[gap] {p} {day} 无成功快照（当前 {info['snapshot_rows']} 行），补跑")

        if not missing:
            print(f"今日无需补跑（{day}）")
            return 0
        return run_once(missing, dry_run=dry_run, run_kind=run_kind, allow_fallback=True)
    finally:
        if lock_conn is not None:
            try:
                lcur = lock_conn.cursor()
                lcur.execute("select pg_advisory_unlock(hashtext(%s)::bigint)",
                             (f"hotsearch_catchup_{day}",))
                lcur.close()
                lock_conn.close()
            except Exception:
                pass


def show_check() -> int:
    day = today_shanghai()
    start = day - timedelta(days=6)
    conn = connect()
    cur = conn.cursor()
    cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")

    print(f"=== 热榜断采检查 · {day}（Asia/Shanghai）===")
    counts = []
    for table in ("hotsearch_snapshot", "hotsearch_auto_entry",
                  "hotsearch_auto_keyword", "hotsearch_collect_run"):
        cur.execute(f"select count(*) from external_data.{table}")
        counts.append(f"{table.replace('hotsearch_', '')}={cur.fetchone()[0]}")
    print("行数：" + " | ".join(counts))

    cur.execute(
        """select platform, capture_date
             from external_data.hotsearch_collect_run
            where status in ('success','partial') and capture_date between %s and %s
            group by platform, capture_date""",
        (start, day),
    )
    ok_days = {p: set() for p in PLATFORMS}
    for p, d in cur.fetchall():
        ok_days.setdefault(p, set()).add(d)
    cur.execute(
        """select platform, max(capture_date) from external_data.hotsearch_collect_run
            where status in ('success','partial') group by platform"""
    )
    last_ok = dict(cur.fetchall())
    # 首次采集日：早于它的日期不算断档（当时还没开始采，不是漏采）
    cur.execute(
        """select platform, min(capture_date) from external_data.hotsearch_collect_run
            where capture_date is not null group by platform"""
    )
    first_run = dict(cur.fetchall())
    cov = day_coverage(cur, day)

    print("\n平台    最近成功日     距今   今日快照   连续断档  近7天断档")
    missing_today, past_gaps = [], []
    for p in PLATFORMS:
        lo = last_ok.get(p)
        gap = f"{(day - lo).days}天" if lo else "无记录"
        rows = cov[p]["snapshot_rows"]
        window_start = max(start, first_run[p]) if first_run.get(p) else start
        # 连续断档：从今天往前数，直到遇到有成功快照的日期
        consecutive = 0
        d = day
        while d >= window_start and d not in ok_days.get(p, set()) and consecutive < 7:
            consecutive += 1
            d -= timedelta(days=1)
        gaps = sorted(x for x in (window_start + timedelta(days=i)
                                  for i in range((day - window_start).days + 1))
                      if x not in ok_days.get(p, set()))
        past = [x.isoformat() for x in gaps if x != day]
        if not cov[p]["covered"]:
            missing_today.append(p)
        if past:
            past_gaps.append((p, past))
        print(f"{p:<7} {str(lo or '-'):<14} {gap:<5} {str(rows) + '行':<9} "
              f"{str(consecutive) + '天':<8} {','.join(past) if past else '无'}")

    print("\n今日采集方式（趋势分析需区分准点与补跑）：")
    cur.execute(
        """select distinct on (platform) platform, started_at, run_kind, rows_fetched, status
             from external_data.hotsearch_collect_run
            where capture_date = %s order by platform, started_at desc""",
        (day,),
    )
    today_runs = cur.fetchall()
    if not today_runs:
        print("  今日暂无任何采集记录")
    for p, started, kind, rows, status in today_runs:
        label = RUN_KIND_LABEL.get(kind, kind or "未标记")
        stamp = started.strftime("%H:%M") if started else "??:??"
        tail = "" if kind == "scheduled" else "  ← 非 09:30 准点数据"
        print(f"  {p:<7} {stamp} {label} {rows}行 {status}{tail}")

    if past_gaps:
        print("\n历史断档（近7天，不含今天）：")
        for p, dates in past_gaps:
            print(f"  {p}: {','.join(dates)} → 不可补（实时榜无历史回溯；"
                  f"抖音 EI trending_history 理论可回溯但未接入、需付费）")
    else:
        print("\n历史断档（近7天）：无")

    cur.execute(
        """select run_id, platform, started_at, status, rows_fetched, error_text
             from external_data.hotsearch_collect_run
            where status in ('failed','empty','partial')
            order by started_at desc limit 5"""
    )
    bad = cur.fetchall()
    if bad:
        print("\n最近失败/空榜（最多5条）：")
        for run_id, p, started, status, rows, err in bad:
            print(f"  {started:%Y-%m-%d %H:%M} {p} {status} {rows}行 {str(err or '')[:60]}")

    cur.close()
    conn.close()

    print()
    if missing_today:
        print(f"结论：今日缺 {'、'.join(missing_today)} → 立即补跑"
              f"（scripts\\run_hotsearch_catchup.cmd，零成本爬虫；失败才按 9.4 花 $0.001）")
    else:
        print("结论：今日两平台快照齐全，无需补跑。")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="汽车热榜采集（微博 + 抖音）")
    ap.add_argument("--platforms", default="weibo,douyin",
                    help="逗号分隔，可选 weibo,douyin；默认两个都跑")
    ap.add_argument("--dry-run", action="store_true", help="只抓不写库，仍输出原始快照")
    ap.add_argument("--ddl-only", action="store_true", help="只建表后退出")
    ap.add_argument("--check", action="store_true", help="断采检查：最近成功日/今天/断档天数/能否补")
    ap.add_argument("--ensure-today", action="store_true",
                    help="开机/启动补跑：今天已有成功快照则跳过，缺则补跑一次（幂等）")
    ap.add_argument("--run-kind", default="manual",
                    choices=["scheduled", "catch_up", "manual"],
                    help="运行方式标记：scheduled=09:30准点；catch_up=开机补跑；manual=人工")
    args = ap.parse_args()

    if args.ddl_only:
        conn = connect()
        cur = conn.cursor()
        cur.execute(DDL)
        conn.commit()
        cur.close()
        conn.close()
        print("DDL 已执行：external_data.hotsearch_{snapshot,auto_entry,auto_keyword,collect_run}")
        return 0
    if args.check:
        return show_check()

    platforms = [p.strip() for p in args.platforms.split(",") if p.strip() in PLATFORMS]
    if not platforms:
        print("没有有效平台，可选 weibo / douyin")
        return 2
    if args.ensure_today:
        return run_ensure(platforms, dry_run=args.dry_run, run_kind=args.run_kind)
    # 准点/补跑都是无人值守，断供时按 9.4 自动兜底一次并受成本闸门约束；人工运行保持可预期、不自动花钱
    allow_fallback = args.run_kind in ("scheduled", "catch_up")
    return run_once(platforms, dry_run=args.dry_run, run_kind=args.run_kind,
                    allow_fallback=allow_fallback)


if __name__ == "__main__":
    sys.exit(main())
