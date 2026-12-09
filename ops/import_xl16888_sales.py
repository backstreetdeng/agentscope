# -*- coding: utf-8 -*-
"""把车主之家（xl.16888.com）车型销量 CSV 导入 external_data 自建表。

数据来源：第三方整理榜单（非乘联会官方直发；自述不含进口车型）。
表：external_data.xl16888_model_sales_monthly
唯一键：(model_id, period)，period 形如 YYYY-MM；一行=源站车型（车系）× 自然月。

口径标注（执行方设定，理由写在表内 caliber_note）：
- 销量口径来源未直接标注；按前期校验（月度总量与乘联会零售差 0.26%~2.30%、
  与上险月度合计中位比值 1.0001）判定为零售口径，机器值 retail_inferred，
  不写成来源声明。
- 能源类型来源无字段；仅按车型名中的明确动力后缀推断，energy_type_basis
  标明 model_name_suffix；名称无后缀时为“未标注”，不猜测。
- 单位固定为辆；指导价为源站区间文本，0.00 视为缺失，原始文本始终保留。

用法（项目根目录执行）：
  ..\\Scripts\\python.exe ops\\import_xl16888_sales.py            # 只校验并出统计，不写库
  ..\\Scripts\\python.exe ops\\import_xl16888_sales.py --apply    # 建表并整月替换入库
  ..\\Scripts\\python.exe ops\\import_xl16888_sales.py --ddl-only # 只建表

语义：按输入文件覆盖的月份整月替换（先 delete 再 insert，同一事务），
不跨批次累加；源站会小幅修订，整月替换才可复现。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "forecast-engine"))

DEFAULT_INPUT = PROJECT_ROOT / "data" / "xl16888" / "xl16888_full_202201_202610.csv"
TABLE = "external_data.xl16888_model_sales_monthly"
SOURCE_NAME = "车主之家 车型销量排行榜（xl.16888.com）"
SOURCE_URL = "https://xl.16888.com/style.html"
SOURCE_GRADE = "third_party_aggregator"
SALES_CALIBER = "retail_inferred"
CALIBER_NOTE = (
    "来源未标注销量口径；按月度总量与乘联会零售差 0.26%~2.30%、"
    "与上险月度合计中位比值 1.0001，执行方判定为零售口径，非来源声明。"
    "第三方整理、自述不含进口车型；按车系聚合，部分车系合并燃油/新能源/经典款。"
)
UNIT = "辆"
EXPECTED_FIELDS = ["月份", "车型ID", "车型", "销量", "厂商", "指导价(万元)"]
CST = timezone(timedelta(hours=8))

DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
  model_id          TEXT NOT NULL,
  period            TEXT NOT NULL CHECK (period ~ '^[0-9]{{4}}-[0-9]{{2}}$'),
  model_name        TEXT NOT NULL,
  sales_volume      INTEGER NOT NULL CHECK (sales_volume >= 0),
  maker_name        TEXT,
  price_text        TEXT,
  price_min_wan     NUMERIC(8,2),
  price_max_wan     NUMERIC(8,2),
  price_missing     BOOLEAN NOT NULL DEFAULT FALSE,
  sales_caliber     TEXT NOT NULL,
  caliber_note      TEXT NOT NULL,
  energy_type       TEXT NOT NULL,
  energy_type_basis TEXT NOT NULL,
  unit              TEXT NOT NULL DEFAULT '{UNIT}',
  source_grade      TEXT NOT NULL,
  source_name       TEXT NOT NULL,
  source_url        TEXT NOT NULL,
  source_collected_at TIMESTAMPTZ,
  source_file       TEXT NOT NULL,
  source_sha256     TEXT NOT NULL,
  import_batch      TEXT NOT NULL,
  imported_at       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (model_id, period)
);
CREATE INDEX IF NOT EXISTS idx_xl16888_sales_period ON {TABLE}(period);
CREATE INDEX IF NOT EXISTS idx_xl16888_sales_model ON {TABLE}(model_name);
CREATE INDEX IF NOT EXISTS idx_xl16888_sales_maker ON {TABLE}(maker_name);

COMMENT ON TABLE {TABLE} IS
'车主之家(xl.16888.com)车型销量榜，第三方整理，非乘联会官方直发。'
'粒度=源站车型(车系)×自然月，唯一键(model_id, period)。'
'销量单位辆，口径来源未标注，按校验判定为零售(retail_inferred)，详见 caliber_note。'
'能源类型仅按车型名明确后缀推断，无后缀为未标注；指导价为源站区间文本，0.00-0.00 视为缺失。'
'采集页规则 https://xl.16888.com/style-YYYYMM-YYYYMM-{{page}}.html，每页约50行。'
'整月替换入库，不跨批次累加。';
"""

INSERT_COLUMNS = (
    "model_id", "period", "model_name", "sales_volume", "maker_name",
    "price_text", "price_min_wan", "price_max_wan", "price_missing",
    "sales_caliber", "caliber_note", "energy_type", "energy_type_basis", "unit",
    "source_grade", "source_name", "source_url", "source_collected_at",
    "source_file", "source_sha256", "import_batch",
)

# 能源后缀规则：顺序敏感，先匹配更具体的前缀（PHEV 内含 HEV/EV）。
ENERGY_RULES: list[tuple[str, str]] = [
    (r"增程|(?<![A-Za-z])EREV(?![A-Za-z])", "增程"),
    (r"插电混动|插混|(?<![A-Za-z])PHEV(?![A-Za-z])|(?<![A-Za-z])DM(?:-?[ip])?(?![A-Za-z])", "插电混动"),
    (r"油电混动|(?<![A-Za-z])HEV(?![A-Za-z])|双擎|混动", "油电混动"),
    (r"轻混|(?<![A-Za-z])MHEV(?![A-Za-z])|48V", "轻混"),
    (r"纯电|电动|(?<![A-Za-z])BEV(?![A-Za-z])|(?<![A-Za-z])EV(?![A-Za-z])|MINIEV", "纯电"),
    (r"新能源", "新能源(未细分)"),
]
ENERGY_PATTERNS = [(re.compile(pattern, re.I), label) for pattern, label in ENERGY_RULES]


def classify_energy(model_name: str) -> tuple[str, str]:
    for pattern, label in ENERGY_PATTERNS:
        if pattern.search(model_name):
            return label, "model_name_suffix"
    return "未标注", "source_absent"


def parse_price(text: str) -> tuple[float | None, float | None, bool]:
    """返回 (最低价, 最高价, 是否缺失)；0.00 视为该侧缺失。"""
    parts = [p.strip() for p in re.split(r"\s*-\s*", text or "") if p.strip()]
    values: list[float] = []
    for part in parts:
        try:
            values.append(float(part))
        except ValueError:
            return None, None, True
    if not values:
        return None, None, True
    positive = [v for v in values if v > 0]
    if not positive:
        return None, None, True
    return min(positive), max(positive), False


def read_rows(path: Path) -> tuple[list[dict], dict]:
    raw = path.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(text.splitlines())
    if reader.fieldnames != EXPECTED_FIELDS:
        raise ValueError(f"输入表头不符合预期：{reader.fieldnames}，期望 {EXPECTED_FIELDS}")

    invalid: list[str] = []
    seen: dict[tuple[str, str], tuple] = {}
    conflicts: list[str] = []
    rows: list[dict] = []
    duplicates = 0
    for line_no, row in enumerate(reader, start=2):
        period = (row["月份"] or "").strip()
        model_id = (row["车型ID"] or "").strip()
        model_name = (row["车型"] or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}", period) or not model_id or not model_name:
            invalid.append(f"第 {line_no} 行缺月份/车型ID/车型")
            continue
        try:
            sales = int(str(row["销量"]).replace(",", "").strip())
        except ValueError:
            invalid.append(f"第 {line_no} 行销量非整数：{row['销量']!r}")
            continue
        if sales < 0:
            invalid.append(f"第 {line_no} 行销量为负：{sales}")
            continue
        maker = (row["厂商"] or "").strip()
        price_text = re.sub(r"\s+", " ", (row["指导价(万元)"] or "").strip())
        price_min, price_max, price_missing = parse_price(price_text)
        energy_type, energy_basis = classify_energy(model_name)
        item = {
            "model_id": model_id,
            "period": period,
            "model_name": model_name,
            "sales_volume": sales,
            "maker_name": maker,
            "price_text": price_text,
            "price_min_wan": price_min,
            "price_max_wan": price_max,
            "price_missing": price_missing,
            "sales_caliber": SALES_CALIBER,
            "caliber_note": CALIBER_NOTE,
            "energy_type": energy_type,
            "energy_type_basis": energy_basis,
            "unit": UNIT,
            "source_grade": SOURCE_GRADE,
            "source_name": SOURCE_NAME,
            "source_url": SOURCE_URL,
        }
        key = (model_id, period)
        signature = (model_name, sales, maker, price_text)
        if key in seen:
            duplicates += 1
            if seen[key] != signature:
                conflicts.append(f"{model_id}/{period} 重复键但值不同：{seen[key]} vs {signature}")
            continue
        seen[key] = signature
        rows.append(item)

    if invalid:
        raise ValueError(f"发现 {len(invalid)} 行非法数据，首条：{invalid[0]}")
    if conflicts:
        raise ValueError(f"发现 {len(conflicts)} 个重复键冲突，首条：{conflicts[0]}")

    months = Counter(r["period"] for r in rows)
    stats = {
        "input": str(path),
        "source_sha256": sha256,
        "rows_total": len(rows) + duplicates,
        "duplicates_removed": duplicates,
        "rows_unique": len(rows),
        "models": len({r["model_id"] for r in rows}),
        "months": len(months),
        "first_month": min(months),
        "last_month": max(months),
        "total_units": sum(r["sales_volume"] for r in rows),
        "per_month_rows": dict(sorted(months.items())),
        "energy_distribution": dict(Counter(r["energy_type"] for r in rows).most_common()),
        "price_missing_rows": sum(1 for r in rows if r["price_missing"]),
        "price_parse_missing_rows": sum(
            1 for r in rows if r["price_missing"] and r["price_text"] not in {"0.00 - 0.00", ""}),
        "source_collected_at": datetime.fromtimestamp(path.stat().st_mtime, CST).isoformat(timespec="seconds"),
    }
    return rows, stats


def make_batch(sha256: str, now: datetime) -> str:
    return f"xl16888-{now:%Y%m%d}-{sha256[:12]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导入车主之家车型销量 CSV 到 external_data")
    parser.add_argument("--input", default=str(DEFAULT_INPUT), help="输入 CSV")
    parser.add_argument("--apply", action="store_true", help="建表并入库；缺省只校验")
    parser.add_argument("--ddl-only", action="store_true", help="只建表，不导入")
    parser.add_argument("--report-out", help="统计/回执 JSON 输出路径")
    parser.add_argument("--batch", help="覆盖默认批次号")
    args = parser.parse_args(argv)

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"输入文件不存在：{input_path}", file=sys.stderr)
        return 2

    from ingest import datacard

    if args.ddl_only:
        conn = datacard.connect()
        try:
            with conn.cursor() as cur:
                cur.execute(DDL)
            conn.commit()
        finally:
            conn.close()
        print(f"已建表/补索引：{TABLE}")
        return 0

    rows, stats = read_rows(input_path)
    now = datetime.now(CST)
    batch = args.batch or make_batch(stats["source_sha256"], now)
    stats["table"] = TABLE
    stats["batch"] = batch
    stats["applied"] = False

    collected_at = datetime.fromisoformat(stats["source_collected_at"])
    for row in rows:
        row["source_collected_at"] = collected_at
        row["source_file"] = input_path.name
        row["source_sha256"] = stats["source_sha256"]
        row["import_batch"] = batch

    print(f"输入 {stats['input']}")
    print(f"原始 {stats['rows_total']:,} 行；完全重复键 {stats['duplicates_removed']} 行已去重；"
          f"唯一 {stats['rows_unique']:,} 行 / {stats['models']:,} 车型 / {stats['months']} 个月"
          f"（{stats['first_month']}~{stats['last_month']}），合计 {stats['total_units']:,} 辆")
    print(f"能源标注分布：{stats['energy_distribution']}")
    print(f"指导价缺失（0.00-0.00）{stats['price_missing_rows']:,} 行；"
          f"其中非 0.00 解析失败 {stats['price_parse_missing_rows']} 行")

    if not args.apply:
        print("未写库（dry-run）。确认后加 --apply。")
    else:
        conn = datacard.connect()
        try:
            with conn.cursor() as cur:
                cur.execute(DDL)
                months = sorted(stats["per_month_rows"])
                cur.execute(f"DELETE FROM {TABLE} WHERE period = ANY(%s)", (months,))
                records = [tuple(r[col] for col in INSERT_COLUMNS) for r in rows]
                from psycopg2.extras import execute_values
                execute_values(
                    cur,
                    f"INSERT INTO {TABLE} ({', '.join(INSERT_COLUMNS)}) VALUES %s",
                    records,
                    page_size=1000,
                )
                cur.execute(
                    f"""SELECT count(*), count(DISTINCT period), min(period), max(period),
                               sum(sales_volume)
                        FROM {TABLE} WHERE period = ANY(%s)""",
                    (months,),
                )
                count, month_count, first_month, last_month, total = cur.fetchone()
            conn.commit()

            expected = (stats["rows_unique"], stats["months"], stats["first_month"],
                        stats["last_month"], stats["total_units"])
            actual = (count, month_count, first_month, last_month, int(total or 0))
            if actual != expected:
                raise RuntimeError(f"入库核对失败：期望 {expected}，实际 {actual}")
            stats.update(applied=True, rows_in_db=count, months_in_db=month_count,
                         first_month_in_db=first_month, last_month_in_db=last_month,
                         total_units_in_db=actual[4])
            print(f"已入库：{count:,} 行 / {month_count} 个月（{first_month}~{last_month}），"
                  f"合计 {actual[4]:,} 辆；批次 {batch}")
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    if args.report_out:
        out = Path(args.report_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"回执：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
