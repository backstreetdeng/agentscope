# -*- coding: utf-8 -*-
"""价格权益只读查询工具（目标表：price_monitor.ledger）。

设计：
  表结构（SCHEMA） -> 查询参数（brand/model/date/activity_type）
  - mysql 模式：连接腾讯云 price_monitor.ledger，只读事务，参数化 SQL。
  - csv   模式：读全量导出 CSV，用同一套参数语义在内存过滤，用于无凭据时验证解析。

约束：
  - 只读：MySQL 侧 START TRANSACTION READ ONLY；CSV 侧只读文件。
  - 凭据只从环境变量/.env 取，不写进代码、不打印。
  - 不写库、不建表、不提交。

用法：
  python scripts/price_rights_query.py --show-schema
  python scripts/price_rights_query.py --status
  python scripts/price_rights_query.py --brand 零跑 --model 零跑B10 --json
  python scripts/price_rights_query.py --source csv --csv <导出.csv> --status
  python scripts/price_rights_query.py --source csv --csv <导出.csv> \
      --brand 铂智3X --date-from 2026-10-01 --date-to 2026-11-30 --activity-type 金融政策
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TABLE = "price_monitor.ledger"

# 真实列名来自 mcp/market_data/cloud_rights.py:21-23（已按真实库表核对过的 21 列契约）。
# 其中 article_publish_date / confidence / source_level / hit_keyword 四项为 CSV 有、
# 现有 21 列导出未展开的字段，列名待 SHOW COLUMNS 确认（见 --show-schema 的 confirmed 标记）。
SCHEMA = [
    # (canonical, mysql_column, csv_header, confirmed)
    ("record_no", "record_no", "记录编号", True),
    ("monitor_date", "monitor_date", "监测目标日期", True),
    ("publish_date", "article_publish_date", "文章发布日期", False),
    ("brand", "brand", "车企/品牌", True),
    ("model", "model_name", "车型", True),
    ("model_version", "model_version", "年款及版本", True),
    ("power_type", "power_type", "动力类型", True),
    ("activity_name", "activity_name", "活动名称", True),
    ("activity_start", "activity_start", "活动开始日期", True),
    ("activity_end", "activity_end", "活动结束日期", True),
    ("region_channel", "region_channel", "适用地区及渠道", True),
    ("target_customer", "target_customer", "适用客群", True),
    ("original_msrp", "original_msrp", "原指导价", True),
    ("current_msrp", "current_msrp", "现指导价", True),
    ("price_note", "current_price_note", "当前活动价及口径", True),
    ("cash_discount", "cash_discount", "现金优惠", True),
    ("trade_in_subsidy", "trade_in_subsidy", "置换及增购补贴", True),
    ("insurance_subsidy", "insurance_subsidy", "保险补贴", True),
    ("purchase_tax_subsidy", "purchase_tax_subsidy", "购置税补贴", True),
    ("finance_policy", "finance_policy", "金融政策", True),
    ("other_benefits", "other_benefits", "其他权益", True),
    ("stacking_conditions", "stacking_conditions", "叠加及限制条件", True),
    ("change_type", "change_type", "较上期变化类型", True),
    ("change_detail", "change_detail", "较上期变化详情", True),
    ("source_url", "source_url", "信息来源链接", True),
    ("crawl_date", "crawl_date", "采集日期", True),
    ("confidence", "confidence", "置信度", False),
    ("source_level", "source_level", "信源层级", False),
    ("hit_keyword", "hit_keyword", "命中检索词", False),
]

# 权益类型：中文标签 -> canonical 字段（与 cloud_rights.py:23 一致）
RIGHTS_TYPES = {
    "现金优惠": "cash_discount",
    "置换及增购补贴": "trade_in_subsidy",
    "保险补贴": "insurance_subsidy",
    "购置税补贴": "purchase_tax_subsidy",
    "金融政策": "finance_policy",
    "其他权益": "other_benefits",
}

COL = {c[0]: c[1] for c in SCHEMA}
CSV_COL = {c[0]: c[2] for c in SCHEMA}


def _load_dotenv() -> None:
    """只补齐环境变量，不覆盖已有值，不打印任何值。"""
    for name in (".env", ".env.local"):
        path = PROJECT_ROOT / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip("'\"")
            if key and key not in os.environ:
                os.environ[key] = value


def _mysql_creds() -> dict:
    prefix = "PRICE_MONITOR_MYSQL"
    return {
        "host": os.getenv(f"{prefix}_HOST", ""),
        "port": int(os.getenv(f"{prefix}_PORT", "3306") or 3306),
        "user": os.getenv(f"{prefix}_USER", ""),
        "password": os.getenv(f"{prefix}_PASSWORD", ""),
        "database": os.getenv(f"{prefix}_DATABASE", "price_monitor"),
    }


def _where(params: argparse.Namespace):
    """参数 -> (SQL 片段列表, 参数值列表)。SQL 片段只由白名单列拼接。"""
    parts, args = [], []
    for attr, key in (("brand", "brand"), ("model", "model"), ("region", "region_channel"),
                      ("power", "power_type")):
        value = getattr(params, attr, "") or ""
        if value:
            col = COL[key]
            if params.exact:
                parts.append(f"{col} = %s")
            else:
                parts.append(f"LOCATE(%s, COALESCE({col},'')) > 0")
            args.append(value)
    if params.keyword:
        fields = [c[1] for c in SCHEMA]
        parts.append("(" + " OR ".join(f"LOCATE(%s, COALESCE({c},'')) > 0" for c in fields) + ")")
        args.extend([params.keyword] * len(fields))
    unknown = [t for t in params.activity_type if t not in RIGHTS_TYPES]
    if unknown:
        raise ValueError("不支持的活动类型：%s（可用：%s）" % ("、".join(unknown), "、".join(RIGHTS_TYPES)))
    if params.activity_type:
        joiner = " OR " if params.activity_match == "any" else " AND "
        parts.append("(" + joiner.join(
            f"TRIM(COALESCE({RIGHTS_TYPES[t]},'')) <> ''" for t in params.activity_type) + ")")
    if params.date_from:
        parts.append("monitor_date >= %s")
        args.append(params.date_from)
    if params.date_to:
        parts.append("monitor_date <= %s")
        args.append(params.date_to)
    if params.date_from and params.date_to and params.date_from > params.date_to:
        raise ValueError("起始日期不能晚于截止日期")
    return parts, args


def _present_row(row: dict) -> dict:
    out = {}
    for canonical, _, _, _ in SCHEMA:
        value = row.get(canonical)
        out[canonical] = "" if value is None else value
    out["activity_types"] = [t for t, c in RIGHTS_TYPES.items() if str(row.get(c) or "").strip()]
    return out


def _query_csv(params: argparse.Namespace) -> dict:
    path = Path(params.csv)
    if not path.exists():
        raise FileNotFoundError("CSV 不存在：%s" % path)
    rows = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for raw in csv.DictReader(f):
            rows.append({canonical: raw.get(header, "") for canonical, _, header, _ in SCHEMA})
    parts, _ = _where(argparse.Namespace(**vars(params)))
    # CSV 侧复用同样的条件判断，但不拼 SQL：逐条按参数过滤
    def keep(row: dict) -> bool:
        for attr, key in (("brand", "brand"), ("model", "model"), ("region", "region_channel"),
                          ("power", "power_type")):
            value = getattr(params, attr, "") or ""
            if value:
                cell = str(row.get(key) or "")
                if (cell != value) if params.exact else (value not in cell):
                    return False
        if params.keyword:
            blob = " ".join(str(v) for v in row.values())
            if params.keyword not in blob:
                return False
        if params.activity_type:
            flags = [bool(str(row.get(RIGHTS_TYPES[t]) or "").strip()) for t in params.activity_type]
            if not (any(flags) if params.activity_match == "any" else all(flags)):
                return False
        if params.date_from and str(row.get("monitor_date") or "") < params.date_from:
            return False
        if params.date_to and str(row.get("monitor_date") or "") > params.date_to:
            return False
        return True

    matched = [r for r in rows if keep(r)]
    matched.sort(key=lambda r: (str(r.get("monitor_date") or ""), str(r.get("record_no") or "")), reverse=True)
    total = len(matched)
    page = matched[params.offset: params.offset + params.limit]
    return {
        "success": True,
        "backend": "csv",
        "source": str(path),
        "table": "CSV export of " + TABLE,
        "total_count": total,
        "count": len(page),
        "offset": params.offset,
        "has_more": params.offset + len(page) < total,
        "items": [_present_row(r) for r in page],
        "data_version": None,
        "as_of": max((str(r.get("monitor_date") or "") for r in rows), default=""),
        "latest_crawl_date": max((str(r.get("crawl_date") or "") for r in rows), default=""),
        "warnings": ["CSV 为离线全量导出，行号/版本不等于线上实时；上线查询以 MySQL 为准。"],
    }


def _query_mysql(params: argparse.Namespace) -> dict:
    creds = _mysql_creds()
    missing = [k for k in ("host", "user", "password") if not creds[k]]
    if missing:
        raise RuntimeError("未配置凭据：缺少 PRICE_MONITOR_MYSQL_%s" % "/".join(k.upper() for k in missing))
    try:
        import pymysql  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("未安装 MySQL 驱动 pymysql：%s" % exc)
    parts, args = _where(params)
    where = (" WHERE " + " AND ".join(parts)) if parts else ""
    conn = pymysql.connect(charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor, **creds)
    try:
        with conn.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute("SELECT COUNT(*) AS n FROM %s%s" % (TABLE, where), args)
            total = int(cur.fetchone()["n"])
            cur.execute(
                "SELECT * FROM %s%s ORDER BY monitor_date DESC, id DESC LIMIT %%s OFFSET %%s"
                % (TABLE, where), args + [params.limit, params.offset])
            rows = cur.fetchall()
            cur.execute("SELECT MAX(monitor_date) AS a, MAX(crawl_date) AS c FROM %s" % TABLE)
            stamp = cur.fetchone()
        return {
            "success": True,
            "backend": "mysql",
            "table": TABLE,
            "total_count": total,
            "count": len(rows),
            "offset": params.offset,
            "has_more": params.offset + len(rows) < total,
            "items": [_present_row(r) for r in rows],
            "data_version": None,
            "as_of": str(stamp.get("a") or ""),
            "latest_crawl_date": str(stamp.get("c") or ""),
            "warnings": ["累计监测台账；不是去重活动数，也不代表全部正在生效。"],
        }
    finally:
        conn.close()


def run(params: argparse.Namespace) -> dict:
    source = params.source
    if source == "auto":
        creds = _mysql_creds()
        source = "mysql" if creds["host"] and creds["user"] and creds["password"] else "csv"
    if source == "csv":
        if not params.csv:
            raise RuntimeError("csv 模式需要 --csv 指定导出文件，或设置 PRICE_RIGHTS_CSV")
        return _query_csv(params)
    return _query_mysql(params)


def _schema_doc() -> dict:
    return {
        "table": TABLE,
        "backend": "MySQL 8.0 (腾讯云 82.157.138.187:3306，库 price_monitor)",
        "queryable": ["brand", "model", "region", "power", "keyword",
                      "date_from(monitor_date>=", "date_to(monitor_date<=",
                      "activity_type(%s)" % "、".join(RIGHTS_TYPES), "exact", "limit", "offset"],
        "columns": [
            {"canonical": c, "mysql": m, "csv": h, "schema_confirmed": ok}
            for c, m, h, ok in SCHEMA
        ],
        "note": "schema_confirmed=false 的四列 CSV 有值但现有 21 列导出未展开；上线前用 "
                "SHOW COLUMNS FROM price_monitor.ledger 确认实际列名。",
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="price_monitor.ledger 只读查询（mysql/csv）")
    ap.add_argument("--source", choices=["auto", "mysql", "csv"], default="auto")
    ap.add_argument("--csv", default=os.getenv("PRICE_RIGHTS_CSV", ""))
    ap.add_argument("--brand", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--region", default="")
    ap.add_argument("--power", default="")
    ap.add_argument("--keyword", default="")
    ap.add_argument("--date-from", dest="date_from", default="")
    ap.add_argument("--date-to", dest="date_to", default="")
    ap.add_argument("--activity-type", dest="activity_type", action="append", default=[])
    ap.add_argument("--activity-match", choices=["any", "all"], default="any")
    ap.add_argument("--exact", action="store_true", help="品牌/车型/地区/动力用精确匹配")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--show-schema", action="store_true")
    return ap


def main() -> int:
    _load_dotenv()
    ap = build_parser()
    args = ap.parse_args()
    if args.show_schema:
        print(json.dumps(_schema_doc(), ensure_ascii=False, indent=2))
        return 0
    if args.status:
        args.limit = 1
    try:
        result = run(args)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"success": False, "error": "%s: %s" % (type(exc).__name__, exc)},
                         ensure_ascii=False))
        return 2
    if args.json or args.status:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("total=%s count=%s as_of=%s" % (result["total_count"], result["count"], result["as_of"]))
        for item in result["items"]:
            print("- %s | %s | %s | %s | %s" % (
                item["record_no"], item["monitor_date"], item["brand"],
                item["model"], "/".join(item["activity_types"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
