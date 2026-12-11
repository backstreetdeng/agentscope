"""多品牌专题 L0 样张：单一数据字典渲染 Markdown + 同源 HTML。

用法：
    ..\\Scripts\\python.exe -B scripts/build_multibrand_sample.py
    ..\\Scripts\\python.exe -B scripts/build_multibrand_sample.py --check-only

输入：outputs/competitor-capability-upgrade/20261210-multibrand/sample-data.json
输出：同目录 l0-sample.md 与 l0-sample.html（HTML 由 Markdown 机械转换，禁止手改）
失败：MD/HTML 可见数字不一致时退出码 1，供 assemble 门禁复用。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.same_source_report import (  # noqa: E402
    SameSourceError,
    assert_same_source,
    compare_rendered,
    markdown_to_html,
)

DEFAULT_DATA = ROOT / "outputs/competitor-capability-upgrade/20261210-multibrand/sample-data.json"
DEFAULT_OUT = DEFAULT_DATA.parent


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return lines


def _join_positive(rows: list[dict[str, Any]], label: str = "") -> str:
    items = [f"{row['model']} n={row['n']} 中位 {row['median']}" for row in rows if int(row["n"]) > 0]
    return "、".join(items) + ("；" if items else "")


def render_markdown(data: dict[str, Any]) -> str:
    meta = data["meta"]
    guides = data["guide_prices"]
    dongchedi = data["dongchedi_owner"]
    user = data["user_submitted"]
    editor = data["editor_16888"]
    policy = data["policy_rows"]
    landing = data["landing"]
    landing_params = data["landing_params"]
    config = data["config"]
    stats = data["label_stats"]
    total_labels = stats["comparable"] + stats["pending"] + stats["incomparable"]

    def pct(value: int) -> str:
        return f"{value / total_labels * 100:.1f}%"

    guide_line = (
        f"指导价：Ray7 {guides[0]['trim']} 万，银河TT/A06 {guides[1]['trim']} 万；"
        f"N7 款型价无 P0 回执。"
    )
    invoice_line = "懂车帝用户自报（dongchedi_owner_price）：" + _join_positive(dongchedi) + "Ray7 n=0。"
    user_line = "用户自报（汽车之家）：" + _join_positive(user) + "Ray7 n=0。"
    gap_line = (
        f"同车两源差异明显（银河TT {dongchedi[1]['median']} vs {user[1]['median']}），"
        "证明旧口径跨源合并中位数不可用；本期起分列。"
    )
    landing_line = (
        "落地价：四车均补估算值（estimate=true）；A06/N7 用 16888 源内公式，"
        "Ray7/银河TT 按指导价推算，低/中/高三档见 2.5。"
    )
    attribution_line = "归因：产品差距（仪表/HUD/语音）成立；价格差因 Ray7 无成交样本，标“待核”。"

    lines: list[str] = [
        f"# {meta['title']}（{meta['date']}）",
        "",
        f"> 单一数据字典：`sample-data.json`（cells={meta['fingerprint']['cells']} / "
        f"evidence={meta['fingerprint']['evidence']}）。Markdown 与 HTML 由 "
        "`scripts/build_multibrand_sample.py` 同一路径生成；HTML 不得手改。",
        "",
        "## 0. 摘要",
        "",
        f"- {guide_line}",
        f"- {invoice_line}",
        f"- {user_line}",
        f"- {gap_line}",
        f"- {landing_line}",
        f"- {attribution_line}",
        "",
        "## 1. 口径与样本",
        "",
    ]
    lines += _table(
        ["项目", "取值"],
        [
            ["价格三列", meta["price_columns"]],
            ["统计规则", "分位数只在同一列、同一来源内计算；跨列只并列展示"],
            ["配置口径", "库内 P0；车机系统名为 P2 单源"],
            ["样本规则", "n<30 只给区间，不给均值结论"],
            ["数据指纹", f"cells={meta['fingerprint']['cells']} / "
             f"evidence={meta['fingerprint']['evidence']}"],
        ],
    )
    lines += ["", "## 2. 价格带", "", "### 2.1 指导价（车系区间 + 款型价）", ""]
    lines += _table(
        ["车型", "车系指导价区间（万）", "款型指导价（万）"],
        [[row["model"], row["range"], row["trim"]] for row in guides],
    )
    lines += ["", "### 2.2 懂车帝用户自报提车价（dongchedi_owner_price）", ""]
    lines += _table(
        ["车型", "n", "中位", "P25–P75", "购车时间", "城市数", "配置数"],
        [[row["model"], row["n"], row["median"], row["p25_p75"],
          row["window"], row["cities"], row["trims"]] for row in dongchedi],
    )
    lines += ["", "### 2.3 用户自报花费（汽车之家 user_submitted_price）", ""]
    lines += _table(
        ["车型", "n", "中位", "P25–P75", "购车时间", "城市数", "配置数"],
        [[row["model"], row["n"], row["median"], row["p25_p75"],
          row["window"], row["cities"], row["trims"]] for row in user],
    )
    lines += [
        "",
        "### 2.4 编辑行情价（车主之家 16888 / 政策监测 / 权益台账）",
        "",
        "**16888 子源**（`price_basis=editor_market`、`confidence=C`、`p0_eligible=false`，"
        "`collected_at` 取 `imported_at`）",
        "",
    ]
    lines += _table(
        ["车型", "可用行", "月份", "城市", "款型", "成交中位", "成交区间"],
        [[row["model"], row["rows"], row["months"], row["cities"],
          row["trims"], row["median"], row["range"]] for row in editor],
    )
    lines += ["", "**政策监测 / 权益台账**", ""]
    lines += _table(
        ["车型", "来源", "报价n", "报价区间", "优惠n", "优惠中位", "活动文本"],
        [[row["model"], row["source"], row["quote_n"], row["quote_range"],
          row["discount_n"], row["discount_median"], row["text"]] for row in policy],
    )
    lines += [
        "",
        "> 16888 只在本子源内算分位数，不与懂车帝、汽车之家合并；A06 仅 2026-12 单月，"
        "不给月度趋势；N7 三个月仅列样本数（2026-09/10/12）。",
        "",
        "### 2.5 估算落地价（landing_price，全部 estimate=true）",
        "",
    ]
    lines += _table(
        ["车型", "估算依据", "n", "低档", "中档", "高档", "中档税费/保险/上牌"],
        [[row["model"], row["basis"], row["n"], row["low"], row["mid"],
          row["high"], row["fees"]] for row in landing],
    )
    lines += [
        "",
        "参数入口：`model_config/landing_price_params.json`（购置税、保险比例、上牌费均可改）。",
        "",
    ]
    lines += _table(
        ["档位", "购置税税率", "保险比例", "上牌费", "假设"],
        [[row["tier"], row["tax"], row["insurance"], row["license"], row["assumption"]]
         for row in landing_params],
    )
    lines += [
        "",
        "> A06/N7 的低/中/高取 16888 源内样本 P25/中位/P75，税费明细取源内中位；"
        "Ray7/银河TT 无成交样本，按款型指导价套用上表参数推算。本地未检索到购置税政策回执，"
        "税率为假设值。不同 estimate_basis 之间不做直接排名。",
        "",
        "> 三列不合并：同一车型的懂车帝自报、汽车之家自报、编辑行情价分别呈现；"
        "跨列差异只做说明，不算总中位数。",
        "",
        "## 3. 智能化配置",
        "",
    ]
    lines += _table(
        ["车型", "座舱芯片", "车机系统", "仪表屏", "HUD", "语音"],
        [[row["model"], row["chip"], row["os"], row["cluster"], row["hud"], row["voice"]]
         for row in config],
    )
    lines += ["", "## 4. 差距归因", "", "### 4.1 同价位带比配置（14.99–15.38 万）", ""]
    lines += [f"- {item}" for item in data["attribution"]["same_band"]]
    lines += ["", "### 4.2 同配置比落地价", ""]
    lines += [f"- {item}" for item in data["attribution"]["price"]]
    lines += ["", "## 5. 对 Ray7 的决策含义", ""]
    lines += [f"{index}. {item}" for index, item in enumerate(data["decisions"], start=1)]
    lines += ["", "## 6. 三档标签统计", ""]
    lines += _table(
        ["维度", "子指标", "标签", "判定依据", "回执"],
        [[row["dimension"], row["metric"], row["tag"], row["basis"], row["receipt"]]
         for row in data["labels"]],
    )
    lines += [
        "",
        f"占比：可比 {stats['comparable']}/{total_labels}（{pct(stats['comparable'])}）、"
        f"待核 {stats['pending']}/{total_labels}（{pct(stats['pending'])}）、"
        f"不可比 {stats['incomparable']}/{total_labels}（{pct(stats['incomparable'])}）。",
        "",
        "## 7. 证据索引",
        "",
    ]
    lines += _table(
        ["回执/来源", "说明"],
        [[item, "见矩阵 evidence / 源表"] for item in data["evidence"]],
    )
    lines += ["", "## 8. 边界声明", ""]
    lines += [f"- {item}" for item in data["boundary"]]
    lines.append("")
    return "\n".join(lines)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="多品牌专题样张同源渲染")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--check-only", action="store_true",
                        help="只校验已有 MD/HTML，不重新生成")
    args = parser.parse_args(argv)

    md_path = args.out_dir / "l0-sample.md"
    html_path = args.out_dir / "l0-sample.html"
    if args.check_only:
        if not md_path.is_file() or not html_path.is_file():
            print(json.dumps({"passed": False, "reason": "缺 l0-sample.md 或 l0-sample.html"},
                             ensure_ascii=False))
            return 2
        markdown = md_path.read_text(encoding="utf-8")
        html = html_path.read_text(encoding="utf-8")
    else:
        data = json.loads(args.data.read_text(encoding="utf-8"))
        markdown = render_markdown(data)
        html = markdown_to_html(markdown, title=data["meta"]["title"])
        args.out_dir.mkdir(parents=True, exist_ok=True)
        md_path.write_text(markdown, encoding="utf-8")
        html_path.write_text(html, encoding="utf-8")

    try:
        result = assert_same_source(markdown, html)
        passed = True
        reason = ""
    except SameSourceError as exc:
        result = compare_rendered(markdown, html)
        passed = False
        reason = str(exc)

    print(json.dumps({
        "passed": passed,
        "reason": reason,
        "md": str(md_path),
        "html": str(html_path),
        "md_sha256": _sha256(markdown),
        "html_sha256": _sha256(html),
        "md_total": result.get("md_total"),
        "html_total": result.get("html_total"),
        "md_only": result.get("md_only"),
        "html_only": result.get("html_only"),
    }, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
