# -*- coding: utf-8 -*-
"""产业情报清洗与入库链路（INTEL-001，2026-12-07 扩展三线）。

线路：
  - recall：召回中心 → upload-ready/产业情报/召回/<YYYY-MM>/*.md（原有逻辑不变）
  - export：NHTSA 出海 → upload-ready/产业情报/出海/<YYYY-MM>/*.md
  - intel ：质量情报线索 → upload-ready/产业情报/质量情报/<YYYY-MM>/*.md
  - policy：只读消费 WorkBuddy 政策库（policycrawlerdb），本脚本不清洗、不入库

输入：weknora-inbox/<date>/ 下对应 CSV（recall.csv / export.csv / leads.csv）
输出（同目录）：
  - upload-ready/产业情报/<线路>/<YYYY-MM>/*.md
  - clean-ledger[-<line>].csv / clean-report-<line>.json / clean-report.json（汇总）
  - 召回线保留 clean-samples.md

只读采集产物、不写数据库、不提交。
用法：
  python scripts/intel_clean_ingest.py --date 20261204 --line recall
  python scripts/intel_clean_ingest.py --date 20261206 --line export
  python scripts/intel_clean_ingest.py --date 20261207 --line intel
  python scripts/intel_clean_ingest.py --date 20261207 --line all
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

RECALL_SOURCE_ID = "samrdprc"
RECALL_SOURCE_NAME = "市场监管总局召回中心"
RECALL_CALIBER = "召回中心汽车召回栏目 jpaas 接口，可翻全量历史"
EXPORT_SOURCE_ID = "nhtsa"
EXPORT_SOURCE_NAME = "NHTSA（美国国家公路交通安全管理局）"
EXPORT_CALIBER = ("NHTSA Recalls API（api.nhtsa.gov），按车型/年款查询美国召回；"
                  "记录本身无详情页，来源链接为 API 查询地址")
QUALITY_CALIBER = "车质网投诉 / CnEVPost 线索，经质量情报采集器抓取"

TRACK_FIELDS = ["recall_no", "publish_time", "quantity", "producer", "defect", "measure"]
MIN_BODY_CHARS = 100
MIN_QUALITY_BODY_CHARS = 80
SAMPLE_COUNT = 3
MEDIA_SOURCES = {"12365auto", "cnevpost", "d1ev", "gasgoo", "ithome", "xchuxing"}


def log(msg: str) -> None:
    print(msg, flush=True)


def load_csv_rows(csv_path: Path) -> list[dict]:
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def norm_no(v: str) -> str:
    return re.sub(r"\s+", "", (v or "")).upper()


def norm_quantity(v: str) -> str:
    digits = re.sub(r"[,，\s]", "", v or "")
    return digits if digits.isdigit() else ""


def extract_producer(title: str) -> str:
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
    """召回线清洗（原规则 R1-R6，保持不变）。"""
    stats = {}
    text = raw or ""
    text, n = re.subn(r"你的位置[:：][\s\S]{0,60}?召回", "", text)
    stats["R1a_面包屑_samr"] = n
    text, n = re.subn(r"您当前所在的位置[:：][\s\S]{0,80}?汽车召回", "", text)
    stats["R1b_面包屑_samrdprc"] = n
    text, n = re.subn(r"【字体[：:][\s\S]{0,20}?打印本页", "", text)
    stats["R2a_字体打印_samr"] = n
    text, n = re.subn(r"字体大小[：:][\s\S]{0,20}?】", "", text)
    stats["R2b_字体_samrdprc"] = n
    text, n = re.subn(r"VIN码查询|浏览次数[：:]?|分享到[：:]?|打印本页", "", text)
    stats["R2c_功能挂件"] = n
    text, n = re.subn(r"信息来源[：:][^\n]{0,60}", "", text)
    stats["R3a_信息来源行"] = n
    text, n = re.subn(r"发布时间[：:]\s*\d{4}-\d{2}-\d{2}[^\n]{0,30}", "", text)
    stats["R3b_发布时间行"] = n
    text, n = re.subn(r"(此外，?也可登录[\s\S]*)$", "", text)
    stats["R4_尾部套话"] = n
    lines = [ln.strip() for ln in text.splitlines()]
    dropped = 0
    while lines and (not lines[0] or lines[0] in ("-->",) or lines[0] == title):
        lines.pop(0)
        dropped += 1
    stats["R5_重复标题与注释残留"] = dropped
    text = "\n".join(lines)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    stats["R6_空白收敛"] = 1
    return text, stats


def clean_generic_body(raw: str, title: str) -> tuple[str, dict]:
    """出海/质量通用清洗：去抓取提示、导航、图片/链接壳、重复标题。"""
    stats: dict[str, int] = {}
    text = raw or ""
    text, n = re.subn(r"^>\s*以下是网页抓取的参考内容[^\n]*\n?", "", text, flags=re.M)
    stats["G1_抓取提示"] = n
    text, n = re.subn(r"^!\[[^\]]*\]\([^)]*\)\s*$", "", text, flags=re.M)
    stats["G2_图片壳"] = n
    text, n = re.subn(r"^\s*\[[^\]]{0,20}\]\([^)]*\)\s*$", "", text, flags=re.M)
    stats["G3_链接壳"] = n
    text, n = re.subn(r"^\s*(登录|注册|微信|微博|QQ空间|分享|评论|首页|上一页|下一页|返回顶部)"
                      r"[\s|｜:：]?.*$", "", text, flags=re.M)
    stats["G4_导航功能件"] = n
    text, n = re.subn(r"^\s*https?://\S+\s*$", "", text, flags=re.M)
    stats["G5_裸链接"] = n
    lines = [ln.strip() for ln in text.splitlines()]
    dropped = 0
    while lines and (not lines[0] or lines[0] == title or lines[0] in ("-->",)):
        lines.pop(0)
        dropped += 1
    stats["G6_重复标题"] = dropped
    text = "\n".join(lines)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    stats["G7_空白收敛"] = 1
    return text, stats


def yaml_safe(v: str) -> str:
    v = (v or "").replace('"', "'")
    return f'"{v}"'


def slugify(title: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "", title)
    return s[:40] or "untitled"


def normalize_date(value: str) -> str:
    """把 DD/MM/YYYY 或 YYYY-MM-DD 统一成 YYYY-MM-DD。"""
    text = (value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2})", text)
    if m:
        return f"20{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return text[:10]


def split_front_matter(text: str) -> tuple[dict[str, str], str]:
    m = re.match(r"^---\n(.*?)\n---\n?", text, re.S)
    if not m:
        return {}, text
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"')
    return meta, text[m.end():]


def prior_md_keys(day: str, subdir: str, keys: tuple[str, ...]) -> set[str]:
    out: set[str] = set()
    root = INBOX_ROOT
    if not root.exists():
        return out
    for path in root.glob(f"*/upload-ready/产业情报/{subdir}/*/*.md"):
        if path.parts[-4] == day:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[:1200]
        except OSError:
            continue
        for key in keys:
            m = re.search(rf"^{key}:\s*(.+)$", text, re.M)
            if m:
                val = m.group(1).strip().strip('"')
                if val:
                    out.add(val)
    return out


def write_ledger(day_dir: Path, name: str, ledger: list[dict]) -> None:
    if not ledger:
        return
    with (day_dir / name).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ledger[0].keys()))
        w.writeheader()
        w.writerows(ledger)


# ---------------------------------------------------------------------------
# 召回线（原有逻辑，保持不变）
# ---------------------------------------------------------------------------
def run_recall(day_dir: Path, date: str) -> dict:
    csv_path = day_dir / "recall.csv"
    if not csv_path.exists():
        log(f"[recall] 缺采集产物：{csv_path}")
        return {"line": "recall", "before": 0, "kept": 0, "skipped": "无 recall.csv"}
    rows = load_csv_rows(csv_path)
    details = load_detail_by_url(day_dir)
    before = len(rows)
    out_root = day_dir / "upload-ready" / "产业情报" / "召回" / f"{date[:4]}-{date[4:6]}"
    out_root.mkdir(parents=True, exist_ok=True)

    ledger, manifest_files, report_removals, samples = [], [], [], []
    kept = 0
    field_hit = {k: 0 for k in TRACK_FIELDS}
    noise_stats: dict[str, int] = {}
    dup_no: set[str] = set()
    prior_nos = prior_recall_numbers(date)

    for i, row in enumerate(rows, 1):
        url = row.get("url", "")
        title = (row.get("title") or "").strip()
        detail = details.get(url)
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

        action, reason = "kept", ""
        if detail is None:
            action, reason = "dropped", "无详情原文（详情抓取失败且无历史留档）"
        elif len(body) < MIN_BODY_CHARS:
            action, reason = "dropped", f"清洗后正文不足{MIN_BODY_CHARS}字（噪声页/壳页面）"
        elif recall_no and recall_no in dup_no:
            action, reason = "dedup_removed", f"召回编号重复：{recall_no}"
        elif recall_no and recall_no in prior_nos:
            action, reason = "dedup_removed", f"跨日已入库：{recall_no}"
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
            md_name = f"{date}-{RECALL_SOURCE_ID}-{slugify(title or recall_no)}.md"
            md_path = out_root / md_name
            fm = [
                "---",
                f"source_id: {RECALL_SOURCE_ID}",
                f"source_name: {yaml_safe(RECALL_SOURCE_NAME)}",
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
                f"caliber: {yaml_safe(RECALL_CALIBER)}",
                f"suggested_tier: {row.get('suggested_tier', '')}",
                f"final_tier: {str(row.get('final_tier') or row.get('suggested_tier') or 'L3').strip().upper()}",
                f"tier_reason: {yaml_safe(row.get('tier_reason', ''))}",
                'reviewer_note: ""',
                "clean_status: kept",
                f"clean_date: {date}",
                "---",
                "",
                body,
                "",
            ]
            md_path.write_text("\n".join(fm), encoding="utf-8")
            manifest_files.append({
                "file": str(md_path.relative_to(day_dir)),
                "target": f"产业情报/召回/{date[:4]}-{date[4:6]}/{md_name}",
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

    write_ledger(day_dir, "clean-ledger.csv", ledger)
    manifest = {
        "dry_run": True,
        "note": "知识门户上传为写操作，未获用户放行，仅生成可上传产物与清单，未真传",
        "target_root": "<知识门户>/产业情报",
        "batch": f"召回/{date[:4]}-{date[4:6]}",
        "count": len(manifest_files),
        "files": manifest_files,
    }
    (day_dir / "upload-ready" / "dry-run-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    report = {
        "line": "recall", "date": date, "before": before, "kept": kept,
        "removed_or_dedup": len(report_removals), "removals": report_removals,
        "field_completeness": {k: f"{field_hit[k]}/{kept}" for k in TRACK_FIELDS},
        "noise_strip_counts": noise_stats,
        "samples": [{"recall_no": s["recall_no"], "title": s["title"]} for s in samples],
        "output_dir": str(out_root.relative_to(day_dir)),
    }
    (day_dir / "clean-report-recall.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    sample_lines = [f"# 清洗前后对照样本 · {date}（抽 {len(samples)} 条）", ""]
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
    log(f"[recall] 采集 {before} → 保留 {kept}，剔除/去重 {len(report_removals)}")
    return report


def load_detail_by_url(day_dir: Path) -> dict[str, dict]:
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


def prior_recall_numbers(current_date: str) -> set[str]:
    out: set[str] = set()
    root = INBOX_ROOT
    if not root.exists():
        return out
    for path in root.glob("*/upload-ready/产业情报/召回/*/*.md"):
        if path.name.startswith(current_date):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[:1200]
        except OSError:
            continue
        m = re.search(r"^recall_no:\s*(.+)$", text, re.M)
        if m:
            value = norm_no(m.group(1).strip().strip('"'))
            if value:
                out.add(value)
    return out


# ---------------------------------------------------------------------------
# 出海线（NHTSA）
# ---------------------------------------------------------------------------
def run_export(day_dir: Path, date: str) -> dict:
    csv_path = day_dir / "export.csv"
    if not csv_path.exists():
        log(f"[export] 无 export.csv，跳过（当日可能无新增）")
        return {"line": "export", "before": 0, "kept": 0, "skipped": "无 export.csv"}
    rows = load_csv_rows(csv_path)
    out_root = day_dir / "upload-ready" / "产业情报" / "出海" / f"{date[:4]}-{date[4:6]}"
    out_root.mkdir(parents=True, exist_ok=True)
    prior = prior_md_keys(date, "出海", ("campaign", "url"))
    ledger: list[dict] = []
    kept = 0
    dup: set[str] = set()
    field_hit = {"campaign": 0, "report_date": 0, "make": 0, "model": 0, "summary": 0, "component": 0}
    for i, row in enumerate(rows, 1):
        campaign = str(row.get("campaign") or "").strip()
        make = str(row.get("make") or "").strip()
        model = str(row.get("model") or "").strip()
        year = str(row.get("model_year") or "").strip()
        report_date = normalize_date(str(row.get("report_date") or ""))
        component = str(row.get("component") or "").strip()
        summary = str(row.get("summary") or "").strip()
        title = " ".join(x for x in (make, model, campaign) if x).strip() or campaign
        url = ("https://api.nhtsa.gov/recalls/recallsByVehicle"
               f"?make={make}&model={model}&modelYear={year}")
        action, reason = "kept", ""
        if not title:
            action, reason = "dropped", "缺标题/车型/召回编号"
        elif not report_date:
            action, reason = "dropped", "缺报告日期"
        elif campaign and campaign in dup:
            action, reason = "dedup_removed", f"当日重复 campaign：{campaign}"
        elif campaign and campaign in prior:
            action, reason = "dedup_removed", f"跨日已入库 campaign：{campaign}"
        if campaign:
            dup.add(campaign)
        if action == "kept":
            kept += 1
            for key, val in (("campaign", campaign), ("report_date", report_date), ("make", make),
                             ("model", model), ("summary", summary), ("component", component)):
                if val:
                    field_hit[key] += 1
            tier = str(row.get("final_tier") or row.get("suggested_tier") or "L2").strip().upper()
            body = "\n".join([
                f"- 车型：{make} {model}（{year}）",
                f"- 召回编号：{campaign}",
                f"- 部件：{component}",
                f"- 报告日期：{report_date}",
                f"- 摘要：{summary}",
                f"- 口径：{EXPORT_CALIBER}",
            ])
            md_name = f"{date}-{EXPORT_SOURCE_ID}-{campaign or slugify(title)}-{slugify(make + model)}.md"
            fm = [
                "---",
                f"source_id: {EXPORT_SOURCE_ID}",
                f"source_name: {yaml_safe(EXPORT_SOURCE_NAME)}",
                f"title: {yaml_safe(title)}",
                f"campaign: {yaml_safe(campaign)}",
                f"make: {yaml_safe(make)}",
                f"model: {yaml_safe(model)}",
                f"model_year: {yaml_safe(year)}",
                f"report_date: {yaml_safe(report_date)}",
                f"component: {yaml_safe(component)}",
                f"summary: {yaml_safe(summary[:300])}",
                f"url: {yaml_safe(url)}",
                f"caliber: {yaml_safe(EXPORT_CALIBER)}",
                f"suggested_tier: {row.get('suggested_tier', '')}",
                f"final_tier: {tier}",
                f"tier_reason: {yaml_safe(row.get('tier_reason', ''))}",
                'reviewer_note: ""',
                "clean_status: kept",
                f"clean_date: {date}",
                "---",
                "",
                body,
                "",
            ]
            (out_root / md_name).write_text("\n".join(fm), encoding="utf-8")
        ledger.append({
            "seq": i, "campaign": campaign, "title": title[:40], "report_date": report_date,
            "action": action, "reason": reason,
        })
    write_ledger(day_dir, "clean-ledger-export.csv", ledger)
    report = {
        "line": "export", "date": date, "before": len(rows), "kept": kept,
        "removed_or_dedup": len(rows) - kept,
        "field_completeness": {k: f"{v}/{kept}" for k, v in field_hit.items()},
        "output_dir": str(out_root.relative_to(day_dir)),
        "table": "知识库文档（无关系表）；来源 NHTSA Recalls API",
    }
    (day_dir / "clean-report-export.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"[export] 采集 {len(rows)} → 保留 {kept}，剔除/去重 {len(rows) - kept}")
    return report


# ---------------------------------------------------------------------------
# 质量情报线（leads.csv + 抓取 md）
# ---------------------------------------------------------------------------
def run_quality(day_dir: Path, date: str) -> dict:
    csv_path = day_dir / "leads.csv"
    if not csv_path.exists():
        log(f"[intel] 无 leads.csv，跳过")
        return {"line": "intel", "before": 0, "kept": 0, "skipped": "无 leads.csv"}
    rows = load_csv_rows(csv_path)
    out_root = day_dir / "upload-ready" / "产业情报" / "质量情报" / f"{date[:4]}-{date[4:6]}"
    out_root.mkdir(parents=True, exist_ok=True)
    prior = prior_md_keys(date, "质量情报", ("url",))
    ledger: list[dict] = []
    kept = 0
    dup: set[str] = set()
    noise_stats: dict[str, int] = {}
    field_hit = {"title": 0, "published_at": 0, "url": 0, "source_name": 0}
    for i, row in enumerate(rows, 1):
        title = str(row.get("title") or "").strip()
        url = str(row.get("url") or "").strip()
        published = str(row.get("published_at") or "").strip()[:10]
        source_id = str(row.get("source_id") or "").strip()
        source_name = str(row.get("source_name") or "").strip()
        original_file = str(row.get("file") or "").strip()
        src_path = day_dir / original_file if original_file else None
        action, reason = "kept", ""
        body = ""
        meta: dict[str, str] = {}
        if not title or not url:
            action, reason = "dropped", "缺标题或 URL"
        elif src_path is None or not src_path.exists():
            action, reason = "dropped", f"缺抓取正文文件：{original_file or '未登记'}"
        else:
            raw = src_path.read_text(encoding="utf-8", errors="replace")
            meta, raw_body = split_front_matter(raw)
            body, nstats = clean_generic_body(raw_body, title)
            for k, v in nstats.items():
                noise_stats[k] = noise_stats.get(k, 0) + v
            if len(body) < MIN_QUALITY_BODY_CHARS:
                action, reason = "dropped", f"清洗后正文不足{MIN_QUALITY_BODY_CHARS}字（噪声页/壳页面）"
        if action == "kept":
            if url in dup:
                action, reason = "dedup_removed", "当日 URL 重复"
            elif url in prior:
                action, reason = "dedup_removed", "跨日已入库 URL"
        dup.add(url)
        if action == "kept":
            kept += 1
            for key, val in (("title", title), ("published_at", published),
                             ("url", url), ("source_name", source_name)):
                if val:
                    field_hit[key] += 1
            suggested = str(row.get("suggested_tier") or meta.get("suggested_tier") or "").strip().upper()
            final = str(row.get("final_tier") or meta.get("final_tier") or suggested or "").strip().upper()
            tier_reason = str(row.get("tier_reason") or meta.get("tier_reason") or "").strip()
            if source_id in MEDIA_SOURCES and (final == "L1" or suggested == "L1"):
                final = "L2"
                tier_reason = (tier_reason + "；" if tier_reason else "") + "媒体转述按硬规则最高 L2"
            if final not in {"L1", "L2", "L3"}:
                final = "L2"
                tier_reason = (tier_reason + "；" if tier_reason else "") + "未定级，默认 L2"
            md_name = f"{date}-{source_id or 'intel'}-{slugify(title)}.md"
            if (out_root / md_name).exists():
                md_name = f"{date}-{source_id or 'intel'}-{slugify(title)}-{i}.md"
            fm = [
                "---",
                f"source_id: {source_id}",
                f"source_name: {yaml_safe(source_name)}",
                f"title: {yaml_safe(title)}",
                f"published_at: {yaml_safe(published)}",
                f"url: {yaml_safe(url)}",
                f"source_grade: {yaml_safe(meta.get('source_grade', ''))}",
                f"content_hash: {yaml_safe(meta.get('content_hash', ''))}",
                f"word_count: {yaml_safe(meta.get('word_count', ''))}",
                f"fetch_tier: {yaml_safe(meta.get('fetch_tier', row.get('fetch_tier', '')))}",
                f"suggested_tier: {suggested}",
                f"final_tier: {final}",
                f"tier_reason: {yaml_safe(tier_reason)}",
                f"reviewer_note: {yaml_safe(row.get('reviewer_note', ''))}",
                f"caliber: {yaml_safe(QUALITY_CALIBER)}",
                f"original_file: {yaml_safe(original_file)}",
                "clean_status: kept",
                f"clean_date: {date}",
                "---",
                "",
                body,
                "",
            ]
            (out_root / md_name).write_text("\n".join(fm), encoding="utf-8")
            ledger.append({"seq": i, "title": title[:40], "url": url,
                           "action": action, "reason": reason, "md": md_name})
        else:
            ledger.append({"seq": i, "title": title[:40], "url": url,
                           "action": action, "reason": reason, "md": ""})
    write_ledger(day_dir, "clean-ledger-intel.csv", ledger)
    report = {
        "line": "intel", "date": date, "before": len(rows), "kept": kept,
        "removed_or_dedup": len(rows) - kept,
        "field_completeness": {k: f"{v}/{kept}" for k, v in field_hit.items()},
        "noise_strip_counts": noise_stats,
        "output_dir": str(out_root.relative_to(day_dir)),
        "table": "知识库文档（无关系表）；来源车质网/CnEVPost 抓取线索",
    }
    (day_dir / "clean-report-intel.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"[intel] 采集 {len(rows)} → 保留 {kept}，剔除/去重 {len(rows) - kept}")
    return report


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="INTEL-001 产业情报清洗入库（三线）")
    ap.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--line", default="recall",
                    choices=["recall", "export", "intel", "quality", "policy", "all"])
    args = ap.parse_args()
    day_dir = INBOX_ROOT / args.date
    lines = ["recall", "export", "intel"] if args.line == "all" else [args.line]
    reports: dict[str, dict] = {}
    for line in lines:
        if line == "policy":
            log("[policy] 政策线只读 WorkBuddy 政策库（policycrawlerdb），本脚本不清洗、不入库")
            reports[line] = {"line": "policy", "before": 0, "kept": 0,
                             "skipped": "政策线只读 DB，不执行清洗入库"}
        elif line == "recall":
            reports[line] = run_recall(day_dir, args.date)
        elif line == "export":
            reports[line] = run_export(day_dir, args.date)
        else:
            reports[line] = run_quality(day_dir, args.date)
    total_before = sum(int(r.get("before") or 0) for r in reports.values())
    total_kept = sum(int(r.get("kept") or 0) for r in reports.values())
    combined = {
        "date": args.date,
        "lines": list(reports.keys()),
        "before": total_before,
        "kept": total_kept,
        "removed_or_dedup": total_before - total_kept,
        "by_line": reports,
    }
    (day_dir / "clean-report.json").write_text(
        json.dumps(combined, ensure_ascii=False, indent=2), encoding="utf-8")
    by_line = ", ".join(f"{k}:{v.get('kept')}" for k, v in reports.items())
    log(f"汇总：{args.date} 采集 {total_before} → 保留 {total_kept}；分线 {{{by_line}}}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
