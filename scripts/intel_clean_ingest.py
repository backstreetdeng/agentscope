# -*- coding: utf-8 -*-
"""产业情报清洗与入库链路（INTEL-001，MVP执行方案 §5 实操）。

输入：weknora-inbox/<date>/ 的召回线采集产物（recall.csv + mvp-detail-recall-*.json）
输出（同目录下）：
  - upload-ready/产业情报/召回/<YYYY-MM>/YYYYMMDD-samrdprc-<slug>.md   待上传产物（元数据+清洗正文分层）
  - upload-ready/dry-run-manifest.json                                 上传 dry-run 清单（未获放行不真传）
  - clean-ledger.csv                                                   批次台账（逐条 action+reason+字段完整率）
  - clean-report.json                                                  清洗统计（前后条数/剔除明细/字段完整率）
  - clean-samples.md                                                   抽样清洗前后对照

只读采集产物、不写库、不执行真实上传、不提交。
用法：python scripts/intel_clean_ingest.py --date 20261204
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INBOX_ROOT = ROOT / "forecast-engine" / "share-files" / "weknora-inbox"

SOURCE_ID = "samrdprc"
SOURCE_NAME = "市场监管总局召回中心"
CALIBER = "召回中心汽车召回栏目 jpaas 接口，可翻全量历史"
# 字段完整率考察项（用户指定 6 项）
TRACK_FIELDS = ["recall_no", "publish_time", "quantity", "producer", "defect", "measure"]
# 整条剔除阈值：清洗后正文不足此长度视为噪声页（导航壳/广告页）
MIN_BODY_CHARS = 100
SAMPLE_COUNT = 3


def log(msg: str) -> None:
    print(msg, flush=True)


def load_csv_rows(csv_path: Path) -> list[dict]:
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_detail_by_url(day_dir: Path) -> dict[str, dict]:
    """URL → {url, text}；同名多文件时取最新（按 mtime），覆盖跨运行累积场景。"""
    best: dict[str, tuple[float, dict]] = {}
    for p in day_dir.glob("mvp-detail-recall-*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        url = d.get("url") or ""
        if not url:
            continue
        mtime = p.stat().st_mtime
        if url not in best or mtime > best[url][0]:
            best[url] = (mtime, d)
    return {u: d for u, (m, d) in best.items()}


def norm_no(v: str) -> str:
    return re.sub(r"\s+", "", (v or "")).upper()


def norm_quantity(v: str) -> str:
    digits = re.sub(r"[,，\s]", "", v or "")
    return digits if digits.isdigit() else ""


def extract_producer(title: str) -> str:
    # 标题句式「<生产者>召回部分…」；多主体以「、」连接
    head = re.split(r"扩大召回|召回", title or "", 1)[0].strip().rstrip("，,、；;")
    return head


def extract_defects(body: str) -> str:
    parts = re.findall(r"本次召回范围内的[^。]{0,10}车辆[，,]?([\s\S]{10,200}?[。])", body)
    out = []
    for p in parts[:3]:
        t = re.sub(r"\s+", "", p)
        if t and not t.startswith("（一）"):
            out.append(t)
    return "；".join(out)


def extract_measures(body: str) -> str:
    parts = re.findall(r"(?:免费|将)为?召回范围内的车辆[，,]?([\s\S]{8,160}?[。])", body)
    out = [re.sub(r"\s+", "", p) for p in parts[:3]]
    return "；".join(out)


def clean_body(raw: str, title: str) -> tuple[str, dict]:
    """返回 (清洗后正文, 噪声剔除计数)。判定规则见 MVP执行方案 §5.1。"""
    stats = {}
    text = raw or ""
    # R1 导航面包屑（samr.gov.cn 与 samrdprc.org.cn 两种形态）
    text, n = re.subn(r"你的位置[:：][\s\S]{0,60}?召回", "", text)
    stats["R1a_面包屑_samr"] = n
    text, n = re.subn(r"您当前所在的位置[:：][\s\S]{0,80}?汽车召回", "", text)
    stats["R1b_面包屑_samrdprc"] = n
    # R2 页面功能件（字体/打印/分享/统计/查询入口/注释残留）
    text, n = re.subn(r"【字体[：:][\s\S]{0,20}?打印本页", "", text)
    stats["R2a_字体打印_samr"] = n
    text, n = re.subn(r"字体大小[：:][\s\S]{0,20}?】", "", text)
    stats["R2b_字体_samrdprc"] = n
    text, n = re.subn(r"VIN码查询|浏览次数[：:]?|分享到[：:]?|打印本页", "", text)
    stats["R2c_功能挂件"] = n
    # R3 元数据行（已入 front matter，正文剔除）
    text, n = re.subn(r"信息来源[：:][^\n]{0,60}", "", text)
    stats["R3a_信息来源行"] = n
    text, n = re.subn(r"发布时间[：:]\s*\d{4}-\d{2}-\d{2}[^\n]{0,30}", "", text)
    stats["R3b_发布时间行"] = n
    # R4 尾部官样套话（登录网站/公众号/缺陷线索指引；客服热线属服务信息，保留）
    text, n = re.subn(r"(此外，?也可登录[\s\S]*)$", "", text)
    stats["R4_尾部套话"] = n
    # R5 正文开头的重复标题与残留注释行
    lines = [ln.strip() for ln in text.splitlines()]
    dropped = 0
    while lines and (not lines[0] or lines[0] in ("-->",) or lines[0] == title):
        lines.pop(0)
        dropped += 1
    stats["R5_重复标题与注释残留"] = dropped
    text = "\n".join(lines)
    # R6 空白收敛
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    stats["R6_空白收敛"] = 1
    return text, stats


def yaml_safe(v: str) -> str:
    v = (v or "").replace('"', "'")
    return f'"{v}"'


def slugify(title: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "", title)
    return s[:40] or "untitled"


def main() -> int:
    ap = argparse.ArgumentParser(description="INTEL-001 召回线清洗入库（dry-run）")
    ap.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    args = ap.parse_args()
    day_dir = INBOX_ROOT / args.date
    csv_path = day_dir / "recall.csv"
    if not csv_path.exists():
        log(f"缺采集产物：{csv_path}")
        return 1
    rows = load_csv_rows(csv_path)
    details = load_detail_by_url(day_dir)
    before = len(rows)

    out_root = day_dir / "upload-ready" / "产业情报" / "召回" / f"{args.date[:4]}-{args.date[4:6]}"
    out_root.mkdir(parents=True, exist_ok=True)

    ledger, manifest_files, report_removals, samples = [], [], [], []
    kept = 0
    field_hit = {k: 0 for k in TRACK_FIELDS}
    noise_stats: dict[str, int] = {}
    dup_no: set[str] = set()

    for i, row in enumerate(rows, 1):
        url = row.get("url", "")
        title = (row.get("title") or "").strip()
        detail = details.get(url)
        # --- 字段规范化：以详情原文回填 CSV 缺失字段 ---
        raw_text = (detail or {}).get("text", "")
        recall_no = norm_no(row.get("recall_no") or "")
        publish_time = (row.get("publish_time") or "").strip()
        quantity = norm_quantity(row.get("quantity") or "")
        prod_range = (row.get("prod_date_range") or "").strip()
        if raw_text:
            if not recall_no:
                m = re.search(r"召回编号[：:\s]*([A-Za-z0-9\-]+)", raw_text)
                recall_no = norm_no(m.group(1)) if m else ""
            if not publish_time:
                m = re.search(r"发布时间[：:\s]*(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?)", raw_text)
                publish_time = m.group(1) if m else ""
            if not quantity:
                m = re.search(r"共计[：:\s]*([0-9,，]+)\s*辆", raw_text)
                quantity = norm_quantity(m.group(1)) if m else ""
            if not prod_range:
                m = re.search(r"(\d{4}年\d{1,2}月\d{1,2}日)至(\d{4}年\d{1,2}月\d{1,2}日)", raw_text)
                prod_range = f"{m.group(1)}至{m.group(2)}" if m else ""
        producer = extract_producer(title)
        body, nstats = clean_body(raw_text, title)
        for k, v in nstats.items():
            noise_stats[k] = noise_stats.get(k, 0) + v
        defect = extract_defects(body)
        measure = extract_measures(body)

        # --- 剔除判定（台账逐条留痕） ---
        action, reason = "kept", ""
        if detail is None:
            action, reason = "dropped", "无详情原文（详情抓取失败且无历史留档）"
        elif len(body) < MIN_BODY_CHARS:
            action, reason = "dropped", f"清洗后正文不足{MIN_BODY_CHARS}字（噪声页/壳页面）"
        elif recall_no and recall_no in dup_no:
            action, reason = "dedup_removed", f"召回编号重复：{recall_no}"
        if recall_no:
            dup_no.add(recall_no)

        fields = {"recall_no": recall_no, "publish_time": publish_time,
                  "quantity": quantity, "producer": producer,
                  "defect": defect, "measure": measure}
        if action == "kept":
            kept += 1
            for k in TRACK_FIELDS:
                if fields[k]:
                    field_hit[k] += 1
            md_name = f"{args.date}-{SOURCE_ID}-{slugify(title or recall_no)}.md"
            md_path = out_root / md_name
            fm = [
                "---",
                f"source_id: {SOURCE_ID}",
                f"source_name: {yaml_safe(SOURCE_NAME)}",
                f"title: {yaml_safe(title)}",
                f"recall_no: {yaml_safe(recall_no)}",
                f"publish_date: {yaml_safe(publish_time[:10])}",
                f"publish_time: {yaml_safe(publish_time)}",
                f"quantity: {quantity or 0}",
                f"producer: {yaml_safe(producer)}",
                f"prod_date_range: {yaml_safe(prod_range)}",
                f"defect: {yaml_safe(defect[:120])}",
                f"measure: {yaml_safe(measure[:120])}",
                f"url: {yaml_safe(url)}",
                f"caliber: {yaml_safe(CALIBER)}",
                f"suggested_tier: {row.get('suggested_tier', '')}",
                'final_tier: ""',
                f"clean_status: kept",
                f"clean_date: {args.date}",
                "---",
                "",
                body,
                "",
            ]
            md_path.write_text("\n".join(fm), encoding="utf-8")
            manifest_files.append({
                "file": str(md_path.relative_to(day_dir)),
                "target": f"产业情报/召回/{args.date[:4]}-{args.date[4:6]}/{md_name}",
                "recall_no": recall_no, "status": "待放行（dry-run，不真传）",
            })
        ledger.append({
            "seq": i, "recall_no": recall_no, "title": title[:40], "url": url,
            "action": action, "reason": reason,
            "fields_ok": " ".join(k for k in TRACK_FIELDS if fields[k]),
            "fields_missing": " ".join(k for k in TRACK_FIELDS if not fields[k]),
        })
        if action != "kept":
            report_removals.append({"seq": i, "recall_no": recall_no,
                                    "title": title[:40], "action": action, "reason": reason})
        if len(samples) < SAMPLE_COUNT and action == "kept" and len(body) > 200:
            samples.append({"recall_no": recall_no, "title": title, "url": url,
                            "raw": raw_text, "clean": body, "fields": fields})

    # --- 台账 ---
    with (day_dir / "clean-ledger.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ledger[0].keys()))
        w.writeheader()
        w.writerows(ledger)
    # --- dry-run 清单 ---
    manifest = {
        "dry_run": True,
        "note": "知识门户上传为写操作，未获用户放行，仅生成可上传产物与清单，未真传",
        "target_root": "<知识门户>/产业情报",
        "batch": f"召回/{args.date[:4]}-{args.date[4:6]}",
        "count": len(manifest_files),
        "files": manifest_files,
    }
    (day_dir / "upload-ready" / "dry-run-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # --- 统计报告 ---
    report = {
        "date": args.date, "before": before, "kept": kept,
        "removed_or_dedup": len(report_removals), "removals": report_removals,
        "field_completeness": {k: f"{field_hit[k]}/{kept}" for k in TRACK_FIELDS},
        "noise_strip_counts": noise_stats,
        "samples": [{"recall_no": s["recall_no"], "title": s["title"]} for s in samples],
    }
    (day_dir / "clean-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    # --- 前后对照样本 ---
    sample_lines = [f"# 清洗前后对照样本 · {args.date}（抽 {len(samples)} 条）", ""]
    for s in samples:
        sample_lines += [
            f"## {s['recall_no']} {s['title'][:40]}",
            "", f"- URL：{s['url']}",
            f"- 字段：producer={s['fields']['producer'] or '（空）'}｜"
            f"defect={s['fields']['defect'][:60] or '（空）'}｜"
            f"measure={s['fields']['measure'][:60] or '（空）'}",
            "", "### 清洗前（详情原文节选 ≤600 字）", "", "```text",
            s["raw"][:600], "```", "", "### 清洗后（正文全量）", "", "```text",
            s["clean"], "```", "",
        ]
    (day_dir / "clean-samples.md").write_text("\n".join(sample_lines), encoding="utf-8")

    log(f"清洗完成：采集 {before} → 保留 {kept}，剔除/去重 {len(report_removals)}")
    log(f"字段完整率：{report['field_completeness']}")
    log(f"噪声剔除计数：{noise_stats}")
    log(f"产物：{out_root}（{len(manifest_files)} 个 md，dry-run 未真传）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
