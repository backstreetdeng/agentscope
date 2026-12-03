# -*- coding: utf-8 -*-
"""车型热度面板采集（以车型为锚，社媒 MCP search_social_posts 每日一次）。

产物（external_data）：
- model_heat_model   车型名单（P0 靶心/竞品、P1 在售热门、P2 周轮换），关键词与 miit 对齐
- model_heat_daily   面板：车型 × 平台 × 采集日 的命中条数与互动量，含口径字段
- model_heat_post    每次返回的作品明细（用于按发布日期分桶与复核）
- model_heat_call    逐次调用台账（成功/失败/超配额/重复跳过，含花费）
- model_heat_run     采集运行台账（计划/执行/失败/跳过/花费/上限）

口径（必须随数字一起看）：
- 每个车型每个平台每天只检索 1 次，检索词取车型名（见 model_heat_model.search_keyword）。
- search_social_posts 的 count 是「供应商本次返回条数」，不是平台全量；落 provider_returned_count。
  hits_returned 是本地 limit 截断后的条数；count > hits_returned 表示本地截断，不是平台抽样。
- 平台窗口能力不同：微博可下推精确日期区间（day=近1天，可跨两个自然日）；
  小红书可传 day/week/month；抖音只有半年档（代码固定 half_year），拿到的是半年内相关样本。
- 平台只给「显示评论数」，没有赞/转；interaction_fields 固定 comment_count_only。
- 供应商未按 time_range 严格过滤（实测 day 窗口仍返回数月前作品），
  因此 hits_d0 / hits_d1 由作品 posted_at 按上海时区分桶，不是平台全量日声量。
- Qovia / EveryInfra 的搜索响应都没有平台总命中数字段；MCP 也未暴露翻页游标。
  因此本面板记录的是「命中条数」，不是热度强度。平台能力差异见
  external_data.model_heat_platform_capability 与 model_heat_daily_v.platform_usage。
  上游实际有翻页：微博 page 1..50、抖音 cursor+search_id、EI page_token；
  要按固定页数抽样，需先让 MCP 暴露 cursor 参数。
- 小红书 posted_at 常为空，无法分日，hits_d0/hits_d1 为 NULL，只保留 count 与返回条数。

预算：
- 单价实测：抖音 0.0005 USD/次，微博 0.001，小红书 0.005。
- 默认每日上限 max_calls=120、max_usd=0.60；P0+P1 25 款 × 3 平台 = 75 次/天，约 0.16 USD/天。
- 超限按 priority 从小到大截断，被截断的调用写 model_heat_call.status=skipped_quota，不静默丢。
- 同日同车型同平台已成功采集过则默认跳过（skipped_duplicate），避免重复扣费；--force 可强制重跑。

用法：
    python scripts/collect_model_heat.py --ddl-only
    python scripts/collect_model_heat.py --seed-roster
    python scripts/collect_model_heat.py --tiers P0,P1 --days 1
    python scripts/collect_model_heat.py --check
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg2
from psycopg2.extras import Json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DB_HOST = "192.168.3.146"
DB_PORT = 5432
DB_NAME = "vectordb"
OUTPUT_ROOT = ROOT / "outputs" / "model-heat"

PLATFORMS = ("douyin", "xiaohongshu", "weibo")
# 实测单次调用费用（USD），用于超配额前的保守预留。
EST_COST = {"douyin": 0.0005, "xiaohongshu": 0.005, "weibo": 0.001}
# 各平台实际生效的检索窗口（由 8765 MCP 实现决定，非本脚本可改）
PLATFORM_WINDOW_NOTE = {
    "weibo": "微博下推精确日期区间（day=近1天）",
    "xiaohongshu": "小红书按 day/week/month 过滤，但发布时间常为空",
    "douyin": "抖音供应商仅支持半年档，非日窗",
}
DEFAULT_MAX_CALLS = 120
DEFAULT_MAX_USD = 0.60
DEFAULT_LIMIT = 50
DEFAULT_TIME_RANGE = "day"
DEFAULT_SORT = "newest"

# 车型名单：P0 与预测/竞品对标靶心一致；P1 取 2026-10 批发销量 Top20；
# P2 为同价位/同级别竞品池，按周轮换。miit_model_name 为款型库对齐结果，空则未对齐。
ROSTER = [
    # key, display, brand, miit_model, keyword, tier, priority
    ("零跑B10", "零跑B10", "零跑汽车", "零跑B10", "零跑B10", "P0", 10),
    ("铂智3X", "铂智3X", "丰田", "铂智3X", "铂智3X", "P0", 11),
    ("iCAR 超级V23", "iCAR 超级V23", "iCAR", "iCAR 超级V23", "iCAR V23", "P0", 12),
    ("海狮05", "海狮05", "比亚迪", "海狮05 EV", "海狮05", "P0", 13),
    ("钛3", "钛3", "方程豹", "钛3", "钛3", "P0", 14),

    ("吉利星愿", "吉利星愿", "吉利银河", "星愿", "吉利星愿", "P1", 20),
    ("比亚迪元UP", "比亚迪元UP", "比亚迪", "元UP", "元UP", "P1", 21),
    ("海豚", "海豚", "比亚迪", None, "比亚迪海豚", "P1", 22),
    ("Model Y", "Model Y", "特斯拉", "Model Y", "Model Y", "P1", 23),
    ("MG4 EV", "MG4 EV", "MG", "MG4", "MG4", "P1", 24),
    ("长安启源Q05", "长安启源Q05", "长安启源", "长安启源Q05", "启源Q05", "P1", 25),
    ("海鸥", "海鸥", "比亚迪", "海鸥", "比亚迪海鸥", "P1", 26),
    ("宏光MINI EV", "宏光MINI EV", "五菱汽车", None, "宏光MINI", "P1", 27),
    ("宋Pro DM", "宋Pro DM", "比亚迪", None, "宋Pro DM", "P1", 28),
    ("零跑A10", "零跑A10", "零跑汽车", "零跑A10", "零跑A10", "P1", 29),
    ("元PLUS", "元PLUS", "比亚迪", "元PLUS", "元PLUS", "P1", 30),
    ("Model 3", "Model 3", "特斯拉", "Model 3", "Model 3", "P1", 31),
    ("星越L", "星越L", "吉利汽车", "星越L", "星越L", "P1", 32),
    ("银河星舰7", "银河星舰7", "吉利银河", "银河星舰7", "银河星舰7", "P1", 33),
    ("瑞虎7", "瑞虎7", "奇瑞", "瑞虎7", "瑞虎7", "P1", 34),
    ("元UP DM-i", "元UP DM-i", "比亚迪", "元UP", "元UP DM-i", "P1", 35),
    ("博越", "博越", "吉利汽车", "博越", "博越", "P1", 36),
    ("QQ3 EV", "QQ3 EV", "奇瑞QQ", "QQ3 EV", "QQ3 EV", "P1", 37),
    ("缤越", "缤越", "吉利汽车", "缤越", "缤越", "P1", 38),
    ("宋PLUS DM", "宋PLUS DM", "比亚迪", None, "宋PLUS DM", "P1", 39),

    ("五菱缤果Pro", "五菱缤果Pro", "五菱汽车", "缤果Pro", "缤果Pro", "P2", 50),
    ("钛7", "钛7", "方程豹", "钛7", "钛7", "P2", 51),
    ("小鹏MONA L03", "小鹏MONA L03", "小鹏", "小鹏MONA L03", "小鹏MONA L03", "P2", 52),
    ("瑞虎5X", "瑞虎5X", "奇瑞", "瑞虎5", "瑞虎5", "P2", 53),
    ("奔腾小马", "奔腾小马", "奔腾", "奔腾小马", "奔腾小马", "P2", 54),
    ("海狮06 EV", "海狮06 EV", "比亚迪", "海狮06", "海狮06", "P2", 55),
    ("途观L", "途观L", "大众", "途观L", "途观L", "P2", 56),
    ("捷途旅行者", "捷途旅行者", "捷途", "捷途旅行者", "捷途旅行者", "P2", 57),
    ("北京越野BJ30", "北京越野BJ30", "北京越野", "北京越野BJ30", "BJ30", "P2", 58),
    ("iCAR V27", "iCAR V27", "iCAR", "iCAR V27", "iCAR V27", "P2", 59),
]

DDL = """
create table if not exists external_data.model_heat_model (
    model_id          serial primary key,
    car_model_key     text not null unique,
    display_name      text not null,
    brand             text,
    miit_model_name   text,
    miit_aligned      boolean not null default false,
    search_keyword    text not null,
    tier              text not null check (tier in ('P0','P1','P2')),
    priority          integer not null,
    platforms         text[] not null default '{douyin,xiaohongshu,weibo}',
    enabled           boolean not null default true,
    source            text not null default 'manual',
    note              text,
    created_at        timestamptz not null default now(),
    updated_at        timestamptz not null default now()
);

create table if not exists external_data.model_heat_daily (
    heat_id               bigserial primary key,
    model_id              integer not null references external_data.model_heat_model(model_id),
    car_model_key         text not null,
    platform              text not null check (platform in ('douyin','xiaohongshu','weibo')),
    capture_date          date not null,
    window_start          date,
    window_end            date,
    search_keyword        text not null,
    time_range            text not null,
    sort                  text not null,
    provider_returned_count integer,
    hits_returned         integer not null,
    hits_d0               integer,
    hits_d1               integer,
    interaction_comment_d0 bigint,
    interaction_comment_d1 bigint,
    interaction_fields    text not null default 'comment_count_only',
    is_truncated          boolean not null default false,
    caliber_note          text,
    run_id                text not null,
    collected_at          timestamptz not null default now(),
    unique (model_id, platform, capture_date)
);
create index if not exists model_heat_daily_date_idx
    on external_data.model_heat_daily (capture_date, platform);

create table if not exists external_data.model_heat_post (
    post_row_id  bigserial primary key,
    model_id     integer not null references external_data.model_heat_model(model_id),
    platform     text not null,
    capture_date date not null,
    post_id      text not null,
    url          text,
    title        text,
    author       text,
    posted_at    timestamptz,
    posted_date  date,
    comment_count bigint,
    provider     text,
    run_id       text not null,
    collected_at timestamptz not null default now(),
    unique (platform, post_id, capture_date)
);
create index if not exists model_heat_post_model_idx
    on external_data.model_heat_post (model_id, platform, capture_date);

create table if not exists external_data.model_heat_call (
    call_id            bigserial primary key,
    run_id             text not null,
    capture_date       date not null,
    model_id           integer,
    car_model_key      text,
    platform           text,
    search_keyword     text,
    priority           integer,
    status             text not null check (status in
        ('success','failed','skipped_quota','skipped_duplicate','skipped_disabled')),
    charged_usd        numeric(10,6),
    hits_returned      integer,
    provider_returned_count integer,
    duration_ms        integer,
    error_text         text,
    created_at         timestamptz not null default now()
);
create index if not exists model_heat_call_date_idx
    on external_data.model_heat_call (capture_date, status);

create table if not exists external_data.model_heat_run (
    run_id            text primary key,
    started_at        timestamptz not null,
    finished_at       timestamptz,
    capture_date      date not null,
    status            text not null check (status in ('success','partial','failed','truncated')),
    tiers             text not null,
    models_planned    integer not null default 0,
    calls_planned     integer not null default 0,
    calls_executed    integer not null default 0,
    calls_failed      integer not null default 0,
    calls_skipped     integer not null default 0,
    spent_usd         numeric(10,6) not null default 0,
    max_calls_per_day integer not null,
    max_usd_per_day   numeric(10,6) not null,
    error_text        text,
    note              text
);

-- 兼容早期建表：补齐窗口字段
alter table external_data.model_heat_daily add column if not exists window_start date;
alter table external_data.model_heat_daily add column if not exists window_end date;

-- 兼容早期建表时的三值约束
alter table external_data.model_heat_run drop constraint if exists model_heat_run_status_check;
alter table external_data.model_heat_run add constraint model_heat_run_status_check
    check (status in ('success','partial','failed','truncated'));
"""


# ------------------------------------------------------------------ 基础
def load_env() -> dict:
    env = {}
    for p in [ROOT, *ROOT.parents]:
        f = p / ".env"
        if f.exists():
            for line in f.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
                    os.environ.setdefault(k.strip(), env[k.strip()])
            return env
    return env


def connect():
    env = load_env()
    return psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=env.get("USER_INSIGHT_LOADER_USER"),
        password=env.get("USER_INSIGHT_LOADER_PASSWORD"),
        connect_timeout=10, application_name="model-heat",
    )


def now_shanghai() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Shanghai"))
    except Exception:
        return datetime.now()


def new_run_id() -> str:
    return "heat-" + datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]


def parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Shanghai")
        return dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=tz)
    except Exception:
        return dt


def window_bounds(platform: str, time_range: str, call_date: date) -> tuple[date, date]:
    """供应商实际生效的窗口（与 8765 MCP 实现对齐）。"""
    if platform == "douyin":
        # MCP 对抖音固定 publish_time=half_year，与 time_range 无关
        return call_date - timedelta(days=183), call_date
    days = {"day": 1, "week": 7, "month": 30}.get(time_range, 7)
    return call_date - timedelta(days=days), call_date


def decode(result: Any) -> dict:
    is_error = bool(getattr(result, "isError", False))
    blocks = getattr(result, "content", None)
    if blocks is None and isinstance(result, (list, tuple)):
        blocks = result
    texts = []
    for block in blocks or []:
        text = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
        if text:
            texts.append(str(text))
    raw = "\n".join(texts).strip()
    if not raw:
        raise RuntimeError("社媒服务返回空结果")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"返回不是 JSON：{raw[:200]}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("返回结构异常")
    if is_error or data.get("ok") is False:
        raise RuntimeError(f"工具失败：{data.get('error') or data.get('message') or raw[:200]}")
    return data


# ------------------------------------------------------------------ 名单
def seed_roster(conn) -> None:
    with conn.cursor() as cur:
        for key, display, brand, miit, keyword, tier, priority in ROSTER:
            cur.execute(
                """
                insert into external_data.model_heat_model
                    (car_model_key, display_name, brand, miit_model_name, miit_aligned,
                     search_keyword, tier, priority, source)
                values (%s,%s,%s,%s,%s,%s,%s,%s,'roster-v1')
                on conflict (car_model_key) do update set
                    display_name = excluded.display_name,
                    brand = excluded.brand,
                    miit_model_name = excluded.miit_model_name,
                    miit_aligned = excluded.miit_aligned,
                    search_keyword = excluded.search_keyword,
                    tier = excluded.tier,
                    priority = excluded.priority,
                    updated_at = now()
                """,
                (key, display, brand, miit, bool(miit), keyword, tier, priority),
            )
    conn.commit()
    print(f"roster seeded: {len(ROSTER)} 款")


def load_roster(conn, tiers: set[str]) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select model_id, car_model_key, display_name, brand, search_keyword,
                   tier, priority, platforms, miit_aligned
            from external_data.model_heat_model
            where enabled and tier = any(%s)
            order by priority, model_id
            """,
            (list(tiers),),
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# ------------------------------------------------------------------ 配额
def quota_used(conn, capture_date: date) -> tuple[int, float]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*), coalesce(sum(charged_usd),0)
            from external_data.model_heat_call
            where capture_date = %s and status in ('success','failed')
            """,
            (capture_date,),
        )
        calls, usd = cur.fetchone()
        return int(calls), float(usd)


def already_done(conn, model_id: int, platform: str, capture_date: date) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            select 1 from external_data.model_heat_call
            where capture_date=%s and model_id=%s and platform=%s and status='success'
            limit 1
            """,
            (capture_date, model_id, platform),
        )
        return cur.fetchone() is not None


# ------------------------------------------------------------------ 落库
def record_call(conn, run_id: str, capture_date: date, model: dict | None, platform: str,
                status: str, *, charged: float | None = None, hits: int | None = None,
                total: int | None = None, duration_ms: int | None = None,
                error: str | None = None) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into external_data.model_heat_call
                (run_id, capture_date, model_id, car_model_key, platform, search_keyword,
                 priority, status, charged_usd, hits_returned, provider_returned_count,
                 duration_ms, error_text)
            values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (run_id, capture_date,
             model["model_id"] if model else None,
             model["car_model_key"] if model else None,
             platform, model["search_keyword"] if model else None,
             model["priority"] if model else None,
             status, charged, hits, total, duration_ms, error),
        )
    conn.commit()


def write_result(conn, run_id: str, capture_date: date, model: dict, platform: str,
                 data: dict, limit: int) -> dict:
    posts = data.get("posts") or []
    total = data.get("count")
    total = int(total) if isinstance(total, (int, float)) else None
    hits = len(posts)
    d0 = d1 = 0
    c0 = c1 = 0
    dated = 0
    for post in posts:
        dt = parse_dt(post.get("posted_at"))
        if dt is None:
            continue
        dated += 1
        pdate = dt.date()
        cc = post.get("comment_count")
        cc = int(cc) if isinstance(cc, (int, float)) else 0
        if pdate == capture_date:
            d0 += 1
            c0 += cc
        elif pdate == capture_date - timedelta(days=1):
            d1 += 1
            c1 += cc
    date_split = dated > 0
    is_truncated = bool(total is not None and total > hits)
    note_bits = [
        f"检索词={model['search_keyword']}",
        f"请求窗口={data.get('time_range')}",
        f"供应商返回={total}" if total is not None else "供应商返回=无",
        f"落库条数={hits}",
        PLATFORM_WINDOW_NOTE.get(platform, ""),
        "按关键词全文命中，含顺带提及与榜单汇总，不等于车型专属讨论",
    ]
    if total == 0:
        note_bits.append("供应商返回0条（可能确实无匹配，也可能是上游抽样为空）")
    if dated:
        note_bits.append("d0/d1 按作品发布时间（上海时区）分桶")
    else:
        note_bits.append("作品无发布时间，只能保留条数")
    caliber = "；".join([b for b in note_bits if b])
    w_start, w_end = window_bounds(platform, str(data.get("time_range") or ""), capture_date)

    with conn.cursor() as cur:
        cur.execute(
            """
            insert into external_data.model_heat_daily
                (model_id, car_model_key, platform, capture_date, window_start, window_end,
                 search_keyword, time_range, sort, provider_returned_count, hits_returned,
                 hits_d0, hits_d1, interaction_comment_d0, interaction_comment_d1,
                 interaction_fields, is_truncated, caliber_note, run_id)
            values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'comment_count_only',%s,%s,%s)
            on conflict (model_id, platform, capture_date) do update set
                window_start = excluded.window_start,
                window_end = excluded.window_end,
                search_keyword = excluded.search_keyword,
                time_range = excluded.time_range,
                sort = excluded.sort,
                provider_returned_count = excluded.provider_returned_count,
                hits_returned = excluded.hits_returned,
                hits_d0 = excluded.hits_d0,
                hits_d1 = excluded.hits_d1,
                interaction_comment_d0 = excluded.interaction_comment_d0,
                interaction_comment_d1 = excluded.interaction_comment_d1,
                is_truncated = excluded.is_truncated,
                caliber_note = excluded.caliber_note,
                run_id = excluded.run_id,
                collected_at = now()
            """,
            (model["model_id"], model["car_model_key"], platform, capture_date,
             w_start, w_end,
             model["search_keyword"], str(data.get("time_range") or ""),
             DEFAULT_SORT, total, hits,
             d0 if date_split else None, d1 if date_split else None,
             c0 if date_split else None, c1 if date_split else None,
             is_truncated, caliber, run_id),
        )
        for post in posts:
            dt = parse_dt(post.get("posted_at"))
            cc = post.get("comment_count")
            cur.execute(
                """
                insert into external_data.model_heat_post
                    (model_id, platform, capture_date, post_id, url, title, author,
                     posted_at, posted_date, comment_count, provider, run_id)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                on conflict (platform, post_id, capture_date) do update set
                    title = excluded.title,
                    comment_count = excluded.comment_count,
                    posted_at = excluded.posted_at,
                    posted_date = excluded.posted_date,
                    run_id = excluded.run_id,
                    collected_at = now()
                """,
                (model["model_id"], platform, capture_date,
                 str(post.get("post_id") or post.get("url") or ""),
                 post.get("url"), (post.get("title") or "")[:500],
                 post.get("author"), dt, dt.date() if dt else None,
                 int(cc) if isinstance(cc, (int, float)) else None,
                 post.get("provider"), run_id),
            )
    conn.commit()
    return {"hits": hits, "total": total, "d0": d0, "d1": d1,
            "c0": c0, "c1": c1, "date_split": date_split, "truncated": is_truncated}


# ------------------------------------------------------------------ 主流程
async def run_collect(args) -> int:
    load_env()
    tiers = {t.strip().upper() for t in args.tiers.split(",") if t.strip()}
    platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]
    bad = [p for p in platforms if p not in PLATFORMS]
    if bad:
        print(f"未知平台：{bad}")
        return 2

    conn = connect()
    cur = conn.cursor()
    cur.execute(DDL)
    conn.commit()
    cur.close()

    if args.ddl_only:
        print("DDL 完成")
        conn.close()
        return 0
    if args.seed_roster:
        seed_roster(conn)

    roster = load_roster(conn, tiers)
    if not roster:
        print("名单为空：先跑 --seed-roster 或检查 tiers")
        conn.close()
        return 2

    run_date = now_shanghai().date()
    run_id = new_run_id()
    started = now_shanghai()
    calls_planned = len(roster) * len(platforms)
    quota_cache: dict[date, tuple[int, float]] = {}
    dates_touched: set[date] = set()

    def used_for(day: date) -> tuple[int, float]:
        if day not in quota_cache:
            quota_cache[day] = quota_used(conn, day)
        return quota_cache[day]

    used_calls, used_usd = used_for(run_date)

    with conn.cursor() as cur:
        cur.execute(
            """
            insert into external_data.model_heat_run
                (run_id, started_at, capture_date, status, tiers, models_planned,
                 calls_planned, max_calls_per_day, max_usd_per_day)
            values (%s,%s,%s,'failed',%s,%s,%s,%s,%s)
            """,
            (run_id, started, run_date, ",".join(sorted(tiers)), len(roster),
             calls_planned, args.max_calls, args.max_usd),
        )
    conn.commit()

    print(f"run_id={run_id} 日期={run_date} 车型={len(roster)} 平台={platforms} "
          f"计划调用={calls_planned} 已用={used_calls}次/${used_usd:.4f}")

    from integrations.market_mcp_plugins import market_mcp_plugin_catalog

    plugin = [p for p in market_mcp_plugin_catalog({}) if p.plugin_id == "social"][0]
    client = plugin.build_client(plugin.resolve_token())
    tool = await client.get_tool("search_social_posts")

    executed = failed = skipped = 0
    spent = 0.0
    results = []

    for model in roster:
        for platform in platforms:
            # 每次调用单独取日期：跨零点时按调用日归面板，避免把 11-29 的窗口写到 11-30
            call_date = now_shanghai().date()
            dates_touched.add(call_date)
            used_calls, used_usd = used_for(call_date)
            if platform not in (model.get("platforms") or []):
                record_call(conn, run_id, call_date, model, platform, "skipped_disabled",
                            error="该车型未配置此平台")
                skipped += 1
                continue
            if not args.force and already_done(conn, model["model_id"], platform, call_date):
                record_call(conn, run_id, call_date, model, platform, "skipped_duplicate",
                            error="当日已成功采集，跳过以免重复扣费")
                skipped += 1
                continue
            est = EST_COST.get(platform, 0.005)
            if used_calls + 1 > args.max_calls or used_usd + est > args.max_usd:
                record_call(conn, run_id, call_date, model, platform, "skipped_quota",
                            error=f"超出每日上限（calls {used_calls}/{args.max_calls}，"
                                  f"usd {used_usd:.4f}/{args.max_usd:.2f}）")
                skipped += 1
                continue

            t0 = datetime.now()
            try:
                data = decode(await tool(platform=platform, keyword=model["search_keyword"],
                                         time_range=args.time_range, limit=args.limit,
                                         sort=args.sort))
                ms = int((datetime.now() - t0).total_seconds() * 1000)
                charged = float(data.get("charged_usd") or est)
                stat = write_result(conn, run_id, call_date, model, platform, data, args.limit)
                record_call(conn, run_id, call_date, model, platform, "success",
                            charged=charged, hits=stat["hits"], total=stat["total"],
                            duration_ms=ms)
                executed += 1
                quota_cache[call_date] = (used_calls + 1, used_usd + charged)
                spent += charged
                results.append((model["display_name"], platform, stat))
                print(f"  ok {model['display_name']:<16} {platform:<12} "
                      f"供应商返回={stat['total']} 落库={stat['hits']} "
                      f"d0={stat['d0']} d1={stat['d1']} ${charged:.4f}")
            except Exception as exc:
                ms = int((datetime.now() - t0).total_seconds() * 1000)
                record_call(conn, run_id, call_date, model, platform, "failed",
                            duration_ms=ms, error=f"{type(exc).__name__}: {exc}"[:500])
                failed += 1
                executed += 1
                quota_cache[call_date] = (used_calls + 1, used_usd)
                print(f"  ERR {model['display_name']:<16} {platform:<12} {type(exc).__name__}: {exc}")

    finished = now_shanghai()
    if executed == 0 and skipped > 0 and failed == 0:
        status = "truncated"
    elif executed == 0:
        status = "failed"
    elif failed and (executed - failed) > 0:
        status = "partial"
    elif failed:
        status = "failed"
    else:
        status = "success"
    with conn.cursor() as cur:
        cur.execute(
            """
            update external_data.model_heat_run
               set finished_at=%s, status=%s, calls_executed=%s, calls_failed=%s,
                   calls_skipped=%s, spent_usd=%s,
                   note=%s
             where run_id=%s
            """,
            (finished, status, executed, failed, skipped, round(spent, 6),
             f"tool=search_social_posts limit={args.limit} time_range={args.time_range} "
             f"sort={args.sort} 调用日期={','.join(str(d) for d in sorted(dates_touched))}",
             run_id),
        )
    conn.commit()

    print(f"\n完成：status={status} 执行={executed} 失败={failed} 跳过={skipped} "
          f"花费=${spent:.4f}")

    # 输出原始样例，便于写 manifest 与复核
    if results and args.output_run:
        out = OUTPUT_ROOT / args.output_run
        out.mkdir(parents=True, exist_ok=True)
        (out / "run_summary.json").write_text(json.dumps({
            "run_id": run_id, "capture_date": str(capture_date), "status": status,
            "executed": executed, "failed": failed, "skipped": skipped,
            "spent_usd": round(spent, 6),
            "results": [
                {"model": m, "platform": p, **st} for m, p, st in results
            ],
        }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"样例已写入 {out}")

    conn.close()
    return 0 if status in ("success", "partial", "truncated") else 1


# ------------------------------------------------------------------ 检查
def check(conn) -> None:
    cur = conn.cursor()
    print("== 表行数 ==")
    for t in ("model_heat_model", "model_heat_daily", "model_heat_post",
              "model_heat_call", "model_heat_run"):
        cur.execute(f"select count(*) from external_data.{t}")
        print(f"  {t:<20} {cur.fetchone()[0]}")

    print("\n== 最近 3 次运行 ==")
    cur.execute("""
        select run_id, capture_date, status, calls_executed, calls_failed,
               calls_skipped, spent_usd
        from external_data.model_heat_run order by started_at desc limit 3
    """)
    for row in cur.fetchall():
        print(" ", row)

    print("\n== 各平台最近一次成功采集 ==")
    cur.execute("""
        select platform, max(capture_date), count(distinct model_id)
        from external_data.model_heat_daily group by 1 order by 1
    """)
    for row in cur.fetchall():
        print(" ", row)

    print("\n== 近两日面板（P0，抖音/微博） ==")
    cur.execute("""
        select d.capture_date, m.display_name, d.platform,
               d.hits_d0, d.hits_d1, d.interaction_comment_d0, d.provider_returned_count
        from external_data.model_heat_daily d
        join external_data.model_heat_model m using (model_id)
        where m.tier='P0' and d.platform in ('douyin','weibo')
        order by d.capture_date desc, m.priority, d.platform
        limit 30
    """)
    for row in cur.fetchall():
        print(" ", row)

    print("\n== 断采检查 ==")
    cur.execute("select max(capture_date) from external_data.model_heat_daily")
    latest = cur.fetchone()[0]
    today = now_shanghai().date()
    if latest is None:
        print("  失败：面板无任何数据")
    elif (today - latest).days > 1:
        print(f"  失败：最新面板日期 {latest}，已断采 {(today - latest).days} 天")
    else:
        print(f"  正常：最新面板日期 {latest}（今天 {today}）")
    cur.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="车型热度面板采集")
    parser.add_argument("--ddl-only", action="store_true")
    parser.add_argument("--seed-roster", action="store_true")
    parser.add_argument("--tiers", default="P0,P1", help="P0,P1,P2 任意组合")
    parser.add_argument("--platforms", default="douyin,xiaohongshu,weibo")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--time-range", default=DEFAULT_TIME_RANGE, choices=("day", "week", "month"))
    parser.add_argument("--sort", default=DEFAULT_SORT, choices=("relevance", "newest"))
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    parser.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD)
    parser.add_argument("--force", action="store_true", help="忽略当日已成功采集，强制重跑（会重复扣费）")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--output-run", default="", help="输出样例目录名（outputs/model-heat/<name>）")
    args = parser.parse_args()

    if args.check:
        conn = connect()
        check(conn)
        conn.close()
        return 0
    if args.limit < 1 or args.limit > 50:
        print("limit 应在 1~50")
        return 2
    return asyncio.run(run_collect(args))


if __name__ == "__main__":
    sys.exit(main())
