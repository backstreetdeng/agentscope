# -*- coding: utf-8 -*-
"""Item B-1：城市→省字典（只读 DB，落 CSV；不入库）。

行政区划源：`CHRONOS-016/data/adcodes_cpca_0.5.5.csv`
（来自 cpca 0.5.5 `cpca/resources/adcodes.csv`，adcode 12 位 + 名称 + 经纬度；
 本文件仅作字典构建，不联网、不改环境）。

匹配规则（按优先级逐级尝试，唯一省才落字典）：
  1. 市级/县级名称与 terminal city 完全一致；
  2. 市级名称以 terminal city 开头（如 延边 → 延边朝鲜族自治州）；
  3. 县级名称以 terminal city 开头；
  4. 省级名称去后缀后一致（直辖市/省直辖）；
  5. 省级名称以 terminal city 开头。
歧义（多个省）与未命中列入报告，不猜测。

产出（CHRONOS-016/outputs/）：
  city_province_dict_20261214.csv
  city_province_match_20261214.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6f_city_province_dict.py
"""
import csv
import json
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve()
FE = SCRIPT.parents[3]
TASK_ROOT = FE / "share-files" / "tasks"
DATA = TASK_ROOT / "CHRONOS-016" / "data" / "adcodes_cpca_0.5.5.csv"
OUT = TASK_ROOT / "CHRONOS-016" / "outputs"
STEM = "city_province_match_20261214"
TABLE = "public.terminal_price_4d_landing"

SUFFIX = ["特别行政区", "维吾尔自治区", "壮族自治区", "回族自治区", "自治区",
          "自治州", "地区", "省", "市", "盟", "州", "县", "区"]


def connect():
    sys.path.insert(0, str(SCRIPT.parents[4]))
    import psycopg2  # noqa: E402
    from tools.miit_tools import _load_env  # noqa: E402
    cfg = _load_env()
    conn = psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("NEW_CAR_PG_USER", ""),
        password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
        connect_timeout=8,
    )
    conn.autocommit = True
    return conn


def strip_suffix(name):
    name = name.strip()
    for s in SUFFIX:  # 已按长度降序，命中一次即停止，避免“贵州省→贵”
        if name.endswith(s) and len(name) > len(s):
            return name[: -len(s)]
    return name


def load_adcodes():
    prov, city, county = {}, {}, {}
    rows = []
    with DATA.open("r", encoding="utf-8", newline="") as fh:
        for rec in csv.DictReader(fh):
            code6 = rec["adcode"][:6]
            name = rec["name"].strip()
            rows.append((code6, name))
            if code6.endswith("0000"):
                prov[code6[:2]] = name
    for code6, name in rows:
        if code6.endswith("0000"):
            continue
        entry = (name, code6, prov.get(code6[:2], ""))
        if code6.endswith("00"):
            city.setdefault(name, []).append(entry)
        else:
            county.setdefault(name, []).append(entry)
    return prov, city, county


def build_city_map(terminal_cities):
    prov, city, county = load_adcodes()
    prov_by_short = {}
    for code2, name in prov.items():
        prov_by_short.setdefault(strip_suffix(name), []).append((name, code2))

    results, unresolved = [], []
    for city_name, rows_all, rows_scale in terminal_cities:
        key = city_name.strip()
        tiers = [
            ("city_exact", city.get(key, [])),
            ("city_prefix", [e for n, v in city.items() if n.startswith(key) for e in v]),
            ("county_prefix", [e for n, v in county.items() if n.startswith(key) for e in v]),
            ("province_exact", prov_by_short.get(strip_suffix(key), [])),
            ("province_prefix", [(v[0][0], v[0][1], v[0][0])
                                 for n, v in prov_by_short.items() if n.startswith(key)]),
        ]
        chosen = None
        for method, cands in tiers:
            if not cands:
                continue
            provinces = sorted({c[2] for c in cands})
            if len(provinces) == 1:
                name, code6, province = cands[0]
                chosen = {"city": city_name, "province": strip_suffix(province),
                          "province_full": province, "matched_name": name,
                          "adcode": code6, "method": method,
                          "rows_all": rows_all, "rows_202607_11": rows_scale}
                break
            if len(provinces) > 1:
                unresolved.append({"city": city_name, "reason": "ambiguous", "tier": method,
                                   "candidates": "|".join(provinces),
                                   "rows_all": rows_all, "rows_202607_11": rows_scale})
                break
        if chosen:
            results.append(chosen)
        elif not any(u["city"] == city_name for u in unresolved):
            unresolved.append({"city": city_name, "reason": "no_match", "tier": "none",
                               "candidates": "", "rows_all": rows_all,
                               "rows_202607_11": rows_scale})
    return results, unresolved


def main():
    conn = connect()
    with conn.cursor() as cur:
        cur.execute("select city, count(*) from %s group by 1 order by 2 desc" % TABLE)
        all_counts = cur.fetchall()
        cur.execute(
            "select city, count(*) from %s where month between '2026-07' and '2026-11' group by 1"
            % TABLE)
        scale_counts = dict(cur.fetchall())
    conn.close()

    terminal = [(c, n, scale_counts.get(c, 0)) for c, n in all_counts]
    results, unresolved = build_city_map(terminal)

    header = ["city", "province", "province_full", "matched_name", "adcode", "method",
              "rows_all", "rows_202607_11"]
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "city_province_dict_20261214.csv").open("w", encoding="utf-8-sig",
                                                        newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=header)
        writer.writeheader()
        writer.writerows(sorted(results, key=lambda r: r["city"]))

    total_all = sum(n for _, n, _ in terminal)
    total_scale = sum(n for _, _, n in terminal)
    matched_all = sum(r["rows_all"] for r in results)
    matched_scale = sum(r["rows_202607_11"] for r in results)
    payload = {
        "source": {
            "admin": "CHRONOS-016/data/adcodes_cpca_0.5.5.csv（cpca 0.5.5 行政区划，"
                     "adcode 12 位；首次生成需 temp 安装 cpca，字典本身可独立复用）",
            "table": TABLE,
            "read_only": True,
        },
        "target_cities": len(terminal),
        "matched_cities": len(results),
        "unresolved": unresolved,
        "coverage": {
            "cities": {"matched": len(results), "total": len(terminal),
                       "rate": round(100.0 * len(results) / len(terminal), 2)},
            "rows_all": {"matched": matched_all, "total": total_all,
                         "rate": round(100.0 * matched_all / total_all, 2)},
            "rows_202607_11": {"matched": matched_scale, "total": total_scale,
                               "rate": round(100.0 * matched_scale / total_scale, 2)},
        },
        "method_counts": {m: sum(1 for r in results if r["method"] == m)
                          for m in sorted({r["method"] for r in results})},
        "rules": {
            "priority": "city_exact > city_prefix > county_prefix > province_exact > province_prefix",
            "suffix_strip": SUFFIX,
            "ambiguity": "同层多省 = 歧义，不落字典",
            "special_case": "海南 → 青海海南藏族自治州（city_prefix 优先于省名精确）；"
                            "terminal 该城市 186 行，量级与果洛/玉树等州一致，按州处理",
        },
        "limitations": [
            "未逐城人工复核；地名歧义（如海南）按量级与州名规则判定，已在 special_case 标注。",
            "adcode 源为 cpca 0.5.5 快照，行政区划调整后需更新数据文件并重跑。",
        ],
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    cov = payload["coverage"]
    lines = [
        "# 城市→省字典命中报告（2026-12-14，只读，不入库）", "",
        "- 行政区划源：`%s`（cpca 0.5.5）。" % payload["source"]["admin"],
        "- 目标：`%s` 的 %d 个 city；命中 **%d**（%.2f%%），未解析 **%d**。" % (
            TABLE, len(terminal), len(results), cov["cities"]["rate"], len(unresolved)),
        "- 行覆盖：全表 %d/%d（%.2f%%）；2026-07~11 %d/%d（%.2f%%）。" % (
            matched_all, total_all, cov["rows_all"]["rate"],
            matched_scale, total_scale, cov["rows_202607_11"]["rate"]),
        "- 匹配方法分布：%s。" % json.dumps(payload["method_counts"], ensure_ascii=False),
        "", "## 规则", "",
        "优先级 city_exact > city_prefix > county_prefix > province_exact > province_prefix；",
        "后缀剥离：%s。" % "、".join(SUFFIX),
        "同层多省视为歧义不落字典；规则与特殊判定见 JSON `rules`。",
        "",
        "## 未解析清单", "",
        "| city | 原因 | 层 | 候选省 | 行数(全表) | 行数(07-11) |",
        "|---|---|---|---|---:|---:|",
    ]
    for u in sorted(unresolved, key=lambda x: -x["rows_all"]):
        lines.append("| %s | %s | %s | %s | %d | %d |" % (
            u["city"], u["reason"], u["tier"], u["candidates"] or "—",
            u["rows_all"], u["rows_202607_11"]))
    lines += ["", "- 产物字段：city/province/province_full/matched_name/adcode/method/rows_all/rows_202607_11；",
              "  province 已去后缀，与 `province_monthly_five_class.csv` 的省名口径一致。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps(payload["coverage"], ensure_ascii=False))
    print("methods", payload["method_counts"], "unresolved", len(unresolved))
    for u in sorted(unresolved, key=lambda x: -x["rows_all"])[:10]:
        print("MISS", u["city"], u["reason"], u["tier"], u["candidates"])


if __name__ == "__main__":
    main()
