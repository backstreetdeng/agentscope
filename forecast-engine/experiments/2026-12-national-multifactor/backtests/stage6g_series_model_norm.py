# -*- coding: utf-8 -*-
"""Item B-2：terminal 车系名 → xl16888 车型名归一映射（只读，不入库）。

用途：终端价表 `public.terminal_price_4d_landing.series` 与零售销量表
`xl16888_full_energy_tagged.csv` 的 `车型` 命名不一致（空格、4S店/最高等后缀、
进口/国产括号、车型年款变体）。本脚本生成可复用映射，供全国×月×四类加权
价格原型（Item C）与后续终端价评估使用。

匹配规则（按优先级，命中即停）：
  1. exact：NFKC + 去空格 + 大写后完全一致；
  2. exact_clean：去掉 4S店/最高/最低/(进口)/(国产) 等噪声后再精确匹配；
  3. model_prefix：xl 车型名是 terminal 车系名的前缀（取最长；同长多车型=歧义）；
  4. model_prefix_reverse：terminal 车系名是 xl 车型名的前缀（唯一才用，标近似）；
  能量词冲突（车系含新能源/EV/PHEV 而车型为燃油）不自动匹配，列入未命中。

产出（CHRONOS-016/outputs/）：
  series_model_norm_20261214.csv
  series_model_norm_20261214.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6g_series_model_norm.py
"""
import csv
import json
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve()
FE = SCRIPT.parents[3]
OUT = FE / "share-files" / "tasks" / "CHRONOS-016" / "outputs"
STEM = "series_model_norm_20261214"
TABLE = "public.terminal_price_4d_landing"
XL_PATH = Path(r"D:\work\2026\02_核心业务_智能体项目\11_外部采集信息\05_销量"
               r"\零售销量\xl16888_full_energy_tagged.csv")

NOISE_TAIL = ["4S店", "最高", "最低", "报价", "促销", "特价", "优惠"]
PAREN = re.compile(r"\((进口|国产|合资|平行进口)\)$")
NEV_WORDS = ["新能源", "EV", "PHEV", "DM", "DMI", "增程", "电动", "混动", "HEV",
             "双擎", "EREV", "PHEV", "智擎", "雷神"]

ENERGY_MAP = {
    "纯电动": "bev",
    "插电混动": "phev_incl_erev",
    "增程式": "phev_incl_erev",
    "燃油车(推断)": "ice",
    "混动(油电/插电未细分)": "hev_or_phev",
}


def norm(name):
    s = unicodedata.normalize("NFKC", str(name)).strip()
    s = s.replace(" ", "").replace("　", "").upper()
    return s


def clean(name):
    s = norm(name)
    changed = True
    while changed:
        changed = False
        for tail in NOISE_TAIL:
            if s.endswith(tail) and len(s) > len(tail):
                s = s[: -len(tail)]
                changed = True
        m = PAREN.search(s)
        if m and len(s) > len(m.group(0)):
            s = s[: m.start()]
            changed = True
    return s


def has_nev_word(name):
    up = norm(name)
    return any(w in up for w in NEV_WORDS)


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


def load_xl():
    rows = []
    with XL_PATH.open("r", encoding="utf-8-sig", newline="") as fh:
        for rec in csv.DictReader(fh):
            rows.append(rec)
    model_meta = {}
    for rec in rows:
        name = rec["车型"].strip()
        item = model_meta.setdefault(norm(name), {
            "model": name, "ids": set(), "energy_raw": set()})
        item["ids"].add(rec["车型ID"])
        item["energy_raw"].add(rec["能源类型"])
    return rows, model_meta


def pick_energy(energy_raw):
    vals = [v for v in energy_raw if v]
    if not vals:
        return "unknown"
    picked = sorted(vals, key=lambda v: (v not in ENERGY_MAP, v))
    return ENERGY_MAP.get(picked[0], "unknown")


def match_series(series, model_meta):
    n = clean(series)
    if n in model_meta:
        return "exact_clean", model_meta[n], n
    raw_n = norm(series)
    if raw_n in model_meta:
        return "exact", model_meta[raw_n], raw_n
    # model_prefix：xl 车型名是车系名的前缀，取最长
    cands = [m for m in model_meta if len(m) >= 2 and n.startswith(m)]
    if cands:
        best_len = max(len(m) for m in cands)
        best = [m for m in cands if len(m) == best_len]
        if len(best) == 1:
            meta = model_meta[best[0]]
            if has_nev_word(series) and pick_energy(meta["energy_raw"]) == "ice":
                return "energy_conflict", meta, best[0]
            return "model_prefix", meta, best[0]
        return "ambiguous", None, n
    # reverse：车系名是 xl 车型名的前缀（唯一）
    cands = [m for m in model_meta if len(n) >= 3 and m.startswith(n)]
    if len(cands) == 1:
        meta = model_meta[cands[0]]
        if has_nev_word(cands[0]) and not has_nev_word(series):
            return "model_prefix_reverse", meta, cands[0]
        return "model_prefix_reverse", meta, cands[0]
    return "no_match", None, n


def main():
    _, model_meta = load_xl()
    conn = connect()
    with conn.cursor() as cur:
        cur.execute(
            "select series, count(*) from %s where month between '2026-07' and '2026-11' "
            "group by 1" % TABLE)
        scale = dict(cur.fetchall())
        cur.execute("select series, count(*) from %s group by 1" % TABLE)
        all_counts = dict(cur.fetchall())
    conn.close()

    rows = []
    for series in sorted(all_counts):
        method, meta, key = match_series(series, model_meta)
        item = {
            "series": series,
            "series_norm": clean(series),
            "xl_model": meta["model"] if meta else "",
            "xl_model_id": sorted(meta["ids"])[0] if meta and meta["ids"] else "",
            "match_method": method,
            "xl_energy_raw": "|".join(sorted(v for v in meta["energy_raw"] if v)) if meta else "",
            "energy_class4": pick_energy(meta["energy_raw"]) if meta else "unknown",
            "rows_all": all_counts.get(series, 0),
            "rows_202607_11": scale.get(series, 0),
            "note": "reverse 为近似映射，销量权重可能含同名衍生款" if method == "model_prefix_reverse" else "",
        }
        rows.append(item)

    OUT.mkdir(parents=True, exist_ok=True)
    header = list(rows[0].keys())
    with (OUT / (STEM + ".csv")).open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)

    def summarize(scope_series, scope_label):
        subset = [r for r in rows if r["series"] in scope_series]
        total = len(subset)
        matched = [r for r in subset if r["match_method"] not in ("no_match", "ambiguous",
                                                                  "energy_conflict")]
        row_total = sum(scope_series[r["series"]] for r in subset)
        row_matched = sum(scope_series[r["series"]] for r in matched)
        by_method = {}
        for r in subset:
            by_method[r["match_method"]] = by_method.get(r["match_method"], 0) + 1
        return {
            "scope": scope_label, "series_total": total, "series_matched": len(matched),
            "series_rate": round(100.0 * len(matched) / max(1, total), 2),
            "rows_total": row_total, "rows_matched": row_matched,
            "rows_rate": round(100.0 * row_matched / max(1, row_total), 2),
            "by_method": by_method,
        }

    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": {
            "terminal_table": TABLE,
            "xl_file": str(XL_PATH),
            "xl_models": len(model_meta),
        },
        "rules": {
            "normalize": "NFKC + 去空格 + 大写",
            "noise_tail": NOISE_TAIL,
            "paren": "(进口|国产|合资|平行进口) 尾缀剥离",
            "priority": "exact > exact_clean > model_prefix(最长) > model_prefix_reverse(唯一)",
            "energy_guard": "车系含新能源词而车型为燃油 → energy_conflict 不匹配",
            "energy_class4": ENERGY_MAP,
        },
        "coverage": {
            "scale_202607_11": summarize(scale, "2026-07~11"),
            "all": summarize(all_counts, "全表"),
        },
        "limitations": [
            "xl 销量表只含乘用车零售；皮卡/微卡/商用车（乐福、金刚炮、长安星卡等）无权重，计入未命中。",
            "model_prefix_reverse 为近似映射（如 哈弗猛龙 → 哈弗猛龙新能源），权重可能偏大。",
            "混动(油电/插电未细分) 无法拆 hev/phev，四类计算时单列或排除。",
            "映射基于命名规则，未逐车型人工复核；关键车型可回查 CSV。",
        ],
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    sc = payload["coverage"]["scale_202607_11"]
    al = payload["coverage"]["all"]
    top_unmatched = sorted(
        [r for r in rows if r["match_method"] in ("no_match", "ambiguous", "energy_conflict")],
        key=lambda r: -r["rows_202607_11"])[:20]
    lines = [
        "# 车系名归一命中报告（2026-12-14，只读，不入库）", "",
        "- 销量权重源：`xl16888_full_energy_tagged.csv`（%d 个车型名）；终端表 `%s`。" % (
            len(model_meta), TABLE),
        "- 2026-07~11：车系 %d 个，命中 **%d**（%.2f%%）；行数 %d/%d（%.2f%%）。" % (
            sc["series_total"], sc["series_matched"], sc["series_rate"],
            sc["rows_matched"], sc["rows_total"], sc["rows_rate"]),
        "- 全表：车系 %d 个，命中 **%d**（%.2f%%）；行数 %d/%d（%.2f%%）。" % (
            al["series_total"], al["series_matched"], al["series_rate"],
            al["rows_matched"], al["rows_total"], al["rows_rate"]),
        "- 方法分布（07-11）：%s。" % json.dumps(sc["by_method"], ensure_ascii=False),
        "", "## 规则", "",
        "- 归一：NFKC + 去空格 + 大写；剥离 `4S店/最高/最低/报价/促销/特价/优惠` 与 `(进口|国产|合资|平行进口)`。",
        "- 匹配优先级：exact > exact_clean > model_prefix（最长唯一）> model_prefix_reverse（唯一，标近似）。",
        "- 能量词冲突（车系含新能源而车型为燃油）不自动匹配。",
        "- 四类映射：纯电动→bev；插电混动/增程式→phev_incl_erev；燃油车(推断)→ice；混动未细分→hev_or_phev。",
        "", "## 未命中最多的车系（2026-07~11 行数）", "",
        "| series | 原因 | 行数 |", "|---|---|---:|",
    ]
    for r in top_unmatched:
        lines.append("| %s | %s | %d |" % (r["series"], r["match_method"], r["rows_202607_11"]))
    lines += ["", "- 产物字段：series/series_norm/xl_model/xl_model_id/match_method/xl_energy_raw/"
              "energy_class4/rows_all/rows_202607_11/note。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps(payload["coverage"], ensure_ascii=False))
    print("series rows:", len(rows))
    for r in top_unmatched[:12]:
        print("MISS", r["series"], r["match_method"], r["rows_202607_11"])


if __name__ == "__main__":
    main()
