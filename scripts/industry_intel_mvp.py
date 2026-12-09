# -*- coding: utf-8 -*-
"""产业情报数据底座 MVP 串联脚本（INTEL-001）。

只做一件事：把已有的两条线串成一次可复核的运行，并产出当日 INDEX / 台账 / run json。
  - 政策线：复用 CHRONOS-007 `policy_collect.py --since 7d --database off`（只落 CSV，不写库）
  - 情报线：复用 `scripts/collect_weknora_intel.py --sources 12365auto,cnevpost`
  - 召回线：市场监管总局召回中心汽车召回栏目 jpaas 接口（可翻全量历史；总局首页仅交叉验证）
  - 出海线：仅 NHTSA 公开接口（美国召回，非中国出口量）
  - 分级：按 docs/industry-intel-mvp-plan-20261204.md §2 给「建议等级」，并由系统自动写定 final_tier（AI 判定，MVP 不设人工填）

不新建采集器、不写数据库、不做门户导入、不改两条线自身逻辑。

用法：
    python scripts/industry_intel_mvp.py
    python scripts/industry_intel_mvp.py --days 2 --policy-since 7d
    python scripts/industry_intel_mvp.py --skip-policy
    python scripts/industry_intel_mvp.py --skip-intel
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests

ROOT = Path(__file__).resolve().parents[1]
POLICY_SCRIPT = (ROOT / "forecast-engine" / "share-files" / "tasks" / "CHRONOS-007"
                 / "policy" / "collect" / "policy_collect.py")
POLICY_OUT = POLICY_SCRIPT.parents[1] / "outputs" / "weekly"
INTEL_SCRIPT = ROOT / "scripts" / "collect_weknora_intel.py"
INTEL_STATE = ROOT / "forecast-engine" / "temp" / "weknora-intel"
INBOX_ROOT = ROOT / "forecast-engine" / "share-files" / "weknora-inbox"
TZ = timezone(timedelta(hours=8))

DEFAULT_SOURCES = "12365auto,cnevpost"
# 媒体/投诉源：永远最高只到 L2（§2 硬规则：媒体转述不得进 L1）
MEDIA_SOURCES = {"12365auto", "cnevpost", "d1ev", "gasgoo", "ithome", "xchuxing"}

# 召回主路径：召回中心汽车召回栏目 jpaas 接口（可翻全量历史；2026-12-04 验证可用）
SAMRDPRC_BASE = "https://www.samrdprc.org.cn"
SAMRDPRC_API = SAMRDPRC_BASE + "/api-gateway/jpaas-publish-server/front/page/build/unit"
SAMRDPRC_PARAMS = {"parseType": "bulidstatic", "webId": "VCswhVy4jx8aJOSwL9vnk",
                   "tagId": "分页列表", "pageType": "column",
                   "pageId": "NsQ28ZyGzCeIEovTNfLkj", "tplSetId": "EUiBCTIffX3miw82HR5TP"}
# 只取乘用车召回公告正文链接，天然滤掉 /fzlm/ 侧栏导航
SAMRDPRC_LINK_RE = re.compile(
    r'href="([^"]*/zhxx/jdczh/jdczh/art/[^"]+)"[^>]*>([^<]+)<')
# 交叉验证：总局主站首页召回模块（仅约 5 条，仅比对不作为数据源）
SAMR_HOME = "https://www.samr.gov.cn/"
SAMR_LINK_RE = re.compile(r'href="([^"]*art_[^"]+)"[^>]*>([^<]*召回[^<]*)</a>')
NHTSA_API = "https://api.nhtsa.gov/recalls/recallsByVehicle"
# 出海只落已实测可用的 NHTSA 接口；查询对象为中国资本/中国生产背景的在美车型。
# 口径=美国 NHTSA 召回记录，不是中国出口量；EAFO/ACEA/海关仍未验证，不替代。
EXPORT_QUERIES = [("Polestar", "Polestar 2", 2024),
                  ("Volvo", "XC40", 2024),
                  ("Lotus", "Eletre", 2024)]
HTTP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def now() -> datetime:
    return datetime.now(TZ)


def log(msg: str) -> None:
    print(f"[{now().strftime('%H:%M:%S')}] {msg}", flush=True)


def read_front_matter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    meta: dict = {"file": path.name}
    if not m:
        return meta
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        v = v.strip()
        if v.startswith('"') or v.startswith("["):
            try:
                v = json.loads(v)
            except Exception:  # noqa: BLE001
                v = v.strip('"')
        meta[k.strip()] = v
    return meta


def run_cmd(cmd: list[str], log_path: Path, timeout: int) -> tuple[int, str]:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    log(f"执行：{' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, env=env,
                          timeout=timeout)
    out = proc.stdout.decode("utf-8", "replace") + "\n" + proc.stderr.decode("utf-8", "replace")
    log_path.write_text(out, encoding="utf-8")
    return proc.returncode, out


# ------------------------------------------------------------------ 政策线
def suggest_policy_tier(row: dict) -> tuple[str, str]:
    status = (row.get("status") or "").strip()
    url = (row.get("url") or "").strip()
    pub = (row.get("publish_date") or "").strip()
    doc_no = (row.get("doc_no") or "").strip()
    if not url or not pub:
        return "L3", "缺原文链接或发布日期"
    if status == "ready":
        return "L1", "官方原文、链接+发布日齐全" + ("、有文号" if doc_no else "、无文号待人工确认")
    if status == "pending":
        return "L2", "官方来源但待补字段（见 pending_problems）"
    return "L2", f"未识别状态：{status or '空'}"


def run_policy(args, run_dir: Path, log_path: Path) -> dict:
    before = {p.name for p in POLICY_OUT.iterdir()} if POLICY_OUT.exists() else set()
    code, _ = run_cmd(
        [sys.executable, "-B", str(POLICY_SCRIPT), "--since", args.policy_since,
         "--database", "off"],
        log_path, args.timeout)
    after = [p for p in POLICY_OUT.iterdir() if p.is_dir()] if POLICY_OUT.exists() else []
    new_dirs = sorted([p for p in after if p.name not in before],
                      key=lambda p: p.stat().st_mtime)
    result = {"returncode": code, "out_dir": "", "summary": {},
              "review_rows": [], "error": ""}
    if code != 0:
        result["error"] = f"policy_collect 退出码 {code}，见 {log_path.name}"
        return result
    if not new_dirs:
        result["error"] = "未发现新输出目录（模块级异常或窗口内无候选）"
        return result
    out_dir = new_dirs[-1]
    result["out_dir"] = str(out_dir)
    summary_path = out_dir / "summary.json"
    if summary_path.exists():
        result["summary"] = json.loads(summary_path.read_text(encoding="utf-8"))

    queue = out_dir / "review_queue.csv"
    rows = []
    if queue.exists():
        with queue.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                tier, reason = suggest_policy_tier(row)
                rows.append({
                    "suggested_tier": tier,
                    "tier_reason": reason,
                    "final_tier": tier,
                    "reviewer_note": "",
                    **{k: row.get(k, "") for k in (
                        "event_id", "status", "tier", "title", "doc_no", "issuer",
                        "publish_date", "url", "geo_level", "powertrain_scope",
                        "direction", "effective_start", "source_id",
                        "pending_problems")},
                })
    result["review_rows"] = rows
    if rows:
        with (run_dir / "policy-review.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return result


# ------------------------------------------------------------------ 情报线
def suggest_intel_tier(meta: dict) -> tuple[str, str]:
    sid = str(meta.get("source_id") or "")
    url = str(meta.get("url") or "")
    pub = str(meta.get("published_at") or "")
    try:
        words = int(meta.get("word_count") or 0)
    except (TypeError, ValueError):
        words = 0
    if not url or not pub:
        return "L3", "缺原文链接或发布日期"
    if words and words < 200:
        return "L3", f"正文过短（{words} 字）"
    if sid in MEDIA_SOURCES:
        return "L2", "媒体/投诉源，按 §2 硬规则最高 L2"
    return "L2", "非官方源，留线索"


def run_intel(args, run_dir: Path, log_path: Path) -> dict:
    today_dir = INBOX_ROOT / now().strftime("%Y%m%d")
    before = {p.name for p in today_dir.glob("*.md")} if today_dir.exists() else set()
    code, _ = run_cmd(
        [sys.executable, "-B", str(INTEL_SCRIPT), "--days", str(args.days),
         "--sources", args.sources, "--run-kind", "mvp"],
        log_path, args.timeout)
    result = {"returncode": code, "run_json": "", "stats": {}, "leads": [], "error": ""}
    if code != 0:
        result["error"] = f"collect_weknora_intel 退出码 {code}，见 {log_path.name}"
        return result

    runs = sorted(INTEL_STATE.glob("run-*.json"), key=lambda p: p.stat().st_mtime)
    if runs:
        result["run_json"] = str(runs[-1])
        result["stats"] = json.loads(runs[-1].read_text(encoding="utf-8"))

    after = [p for p in today_dir.glob("*.md") if p.name != "INDEX.md"] if today_dir.exists() else []
    new_files = sorted([p for p in after if p.name not in before])
    leads = []
    for path in new_files:
        meta = read_front_matter(path)
        tier, reason = suggest_intel_tier(meta)
        leads.append({
            "suggested_tier": tier,
            "tier_reason": reason,
            "final_tier": tier,
            "reviewer_note": "",
            "file": path.name,
            "source_id": meta.get("source_id", ""),
            "source_name": meta.get("source_name", ""),
            "title": meta.get("title", ""),
            "published_at": meta.get("published_at", ""),
            "url": meta.get("url", ""),
            "word_count": meta.get("word_count", ""),
            "fetch_tier": meta.get("fetch_tier", ""),
        })
    result["leads"] = leads
    if leads:
        with (run_dir / "leads.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(leads[0].keys()))
            w.writeheader()
            w.writerows(leads)
    return result


def http_get(url: str, timeout: int, params: dict | None = None) -> tuple[int | None, str]:
    # 单次只读 HTTP；失败返回 (None, 错误描述)，不重试
    try:
        resp = requests.get(url, params=params, timeout=timeout,
                            headers={"User-Agent": HTTP_UA})
        resp.raise_for_status()
        resp.encoding = resp.apparent_encoding or resp.encoding
        return resp.status_code, resp.text
    except requests.HTTPError as exc:
        resp = exc.response
        if resp is None:
            return None, f"HTTPError: {exc}"
        body = resp.text or ""
        # 保留状态码与短 body（NHTSA 对无召回车型返回 400+合法 JSON），超长截断
        return resp.status_code, body if len(body) <= 2000 else body[:2000]
    except requests.RequestException as exc:
        return None, f"{type(exc).__name__}: {exc}"


def strip_tags(html: str) -> str:
    text = re.sub(r"<script\b[\s\S]*?</script>", " ", html, flags=re.I)
    text = re.sub(r"<style\b[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
            .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"'))
    return re.sub(r"[ \t\r\f\v]+", " ", text)


def parse_recall_detail(html: str, url: str) -> dict:
    text = strip_tags(html)
    title_m = re.search(r"<title>([^<]+)</title>", html, re.I)
    title = re.split(r"[_|｜]", title_m.group(1) if title_m else "")[0].strip()
    no_m = re.search(r"召回编号[：:\s]*([A-Za-z0-9\-]+)", text)
    time_m = re.search(r"发布时间[：:\s]*(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?)", text)
    qty_m = re.search(r"共计[：:\s]*([0-9,，]+)\s*辆|(?:涉及|数量)[：:\s]*([0-9,，]+)\s*辆", text)
    range_m = re.search(r"(\d{4}年\d{1,2}月\d{1,2}日)至(\d{4}年\d{1,2}月\d{1,2}日)", text)
    subj_m = re.search(r"生产者[：:\s]*([^\s，。;；]{2,60})", text)
    defect_m = re.search(r"缺陷(?:描述|情况)[：:\s]*([^\s。]{6,300})", text)
    measure_m = re.search(r"(?:召回|处理|解决)措施[：:\s]*([^\s。]{6,300})", text)
    return {
        "recall_no": no_m.group(1) if no_m else "",
        "publish_time": time_m.group(1) if time_m else "",
        "title": title,
        "subject": subj_m.group(1) if subj_m else "",
        "quantity": (qty_m.group(1) or qty_m.group(2)) if qty_m else "",
        "prod_date_range": f"{range_m.group(1)}至{range_m.group(2)}" if range_m else "",
        "defect": defect_m.group(1) if defect_m else "",
        "measure": measure_m.group(1) if measure_m else "",
        "url": url,
    }


# ------------------------------------------------------------------ 召回线
RECALL_SOURCE = "市场监管总局召回中心（samrdprc.org.cn）"
RECALL_CALIBER = "召回中心汽车召回栏目 jpaas 接口，可翻全量历史"


def _recall_page_params(page: int) -> dict:
    # 翻页参数必须打包进 paramJson（直接传 pageNo 会每页都返回第 1 页）
    p = dict(SAMRDPRC_PARAMS)
    p["paramJson"] = json.dumps({"pageNo": page, "pageSize": 15})
    return p


def run_recall(args, run_dir: Path) -> dict:
    result = {"status": "", "pages": [], "matched": 0, "items": [],
              "cross_check": "", "error": ""}
    # 1) 列表：前 N 页，URL 去重
    entries, seen = [], set()
    for page in range(1, max(1, args.recall_pages) + 1):
        code, body = http_get(SAMRDPRC_API, args.http_timeout,
                              params=_recall_page_params(page))
        if code != 200:
            result["pages"].append({"page": page, "status": f"失败：{body}", "new": 0})
            continue
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            result["pages"].append({"page": page, "status": f"非 JSON：{exc}", "new": 0})
            continue
        html = (data.get("data") or {}).get("html", "") if data.get("success") else ""
        new = 0
        for href, label in SAMRDPRC_LINK_RE.findall(html):
            link = urljoin(SAMRDPRC_BASE, href)
            if link not in seen:
                seen.add(link)
                entries.append((link, label.strip()))
                new += 1
        result["pages"].append({"page": page, "status": "OK", "new": new})
    if not entries:
        result["error"] = "接口可达但未解析到召回条目"
        return result
    result["status"] = ("接口 OK，" + "；".join(
        f"第{p['page']}页新增{p['new']}条" for p in result["pages"]))
    result["matched"] = len(entries)
    # 2) 交叉验证：总局主站首页召回模块条目按标题比对（两站域名不同，URL 不可直接比对）
    code_h, home = http_get(SAMR_HOME, args.http_timeout)
    if code_h == 200:
        home_labels = [t.strip() for _, t in SAMR_LINK_RE.findall(home)]
        entry_labels = [lab for _, lab in entries]
        miss = [lab for lab in home_labels
                if not any(lab in e or e in lab for e in entry_labels)]
        result["cross_check"] = (f"首页 {len(home_labels)} 条，标题比对未覆盖 "
                                 f"{len(miss)} 条" + (f"：{miss[0]}" if miss else ""))
    else:
        result["cross_check"] = f"首页不可达，跳过交叉验证：{code_h}"
    # 3) 详情：逐条抓取解析（间隔 ≥0.8s）
    rows = []
    for i, (link, label) in enumerate(entries, 1):
        log(f"召回详情 {i}/{len(entries)}：{label[:40]}")
        time.sleep(0.8)
        code2, html2 = http_get(link, args.http_timeout)
        if code2 != 200:
            rows.append({
                "recall_no": "", "publish_time": "", "title": label, "subject": "",
                "quantity": "", "defect": "", "measure": "", "url": link,
                "source": RECALL_SOURCE, "caliber": RECALL_CALIBER,
                "suggested_tier": "L2", "tier_reason": f"详情页不可达：{html2}",
                "final_tier": "L2", "reviewer_note": "",
            })
            continue
        info = parse_recall_detail(html2, link)
        if not info["title"]:
            info["title"] = label
        info["source"] = RECALL_SOURCE
        info["caliber"] = RECALL_CALIBER
        if info["recall_no"] and info["publish_time"]:
            info["suggested_tier"] = "L1"
            info["tier_reason"] = "官方原文，召回编号+发布时间齐全"
        else:
            info["suggested_tier"] = "L2"
            info["tier_reason"] = "官方来源但编号/发布时间不全，待人工核"
        info["final_tier"] = info["suggested_tier"]
        info["reviewer_note"] = ""
        rows.append(info)
        safe = re.sub(r"[^0-9A-Za-z]+", "_", info["recall_no"])[:40].strip("_")
        detail_path = run_dir / f"mvp-detail-recall-{safe or f'item{i:02d}'}.json"
        if detail_path.exists():  # 同召回编号的多条公告（如扩大召回）防覆盖
            detail_path = run_dir / f"mvp-detail-recall-{safe or 'item'}_{i:02d}.json"
        detail_path.write_text(
            json.dumps({"url": link, "text": strip_tags(html2)[:6000]},
                       ensure_ascii=False, indent=2), encoding="utf-8")
    result["items"] = rows
    if rows:
        with (run_dir / "recall.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return result


# ------------------------------------------------------------------ 出海线（仅 NHTSA）
EXPORT_SOURCE = "NHTSA api.nhtsa.gov"
EXPORT_CALIBER = "美国 NHTSA 召回记录，非中国出口量"


def run_export(args, run_dir: Path) -> dict:
    result = {"queries": [], "records": 0, "items": [], "error": ""}
    rows = []
    for make, model, year in EXPORT_QUERIES:
        code, body = http_get(NHTSA_API, args.http_timeout,
                              params={"make": make, "model": model, "modelYear": year})
        # NHTSA 对无召回记录的车型返回 HTTP 400，但 body 仍为合法 JSON（Count:0）
        if code not in (200, 400):
            result["queries"].append({"query": f"{make} {model} {year}",
                                      "status": f"失败：{body}", "count": 0})
            continue
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            result["queries"].append({"query": f"{make} {model} {year}",
                                      "status": f"非 JSON（HTTP {code}）：{exc}", "count": 0})
            continue
        results = data.get("results") or []
        result["queries"].append({"query": f"{make} {model} {year}",
                                  "status": "OK", "count": len(results)})
        for r in results:
            rows.append({
                "make": make, "model": model, "model_year": year,
                "campaign": r.get("NHTSACampaignNumber", ""),
                "report_date": r.get("ReportReceivedDate", ""),
                "component": r.get("Component", ""),
                "summary": (r.get("Summary") or "")[:500],
                "url": "",
                "source": EXPORT_SOURCE, "caliber": EXPORT_CALIBER,
                "suggested_tier": "L2",
                "tier_reason": "海外监管口径、单源线索，最高 L2",
                "final_tier": "L2", "reviewer_note": "",
            })
    result["records"] = len(rows)
    result["items"] = rows
    if rows:
        with (run_dir / "export.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return result


# ------------------------------------------------------------------ 汇总
def write_index(run_dir: Path, run_id: str, policy: dict, intel: dict,
                recall: dict, export: dict) -> None:
    def count(rows, tier):
        return sum(1 for r in rows
                   if (r.get("final_tier") or r.get("suggested_tier")) == tier)

    lines = [
        f"# 产业情报 MVP · {now().strftime('%Y-%m-%d')}",
        "",
        f"> run_id: `{run_id}`｜生成：`scripts/industry_intel_mvp.py`｜政策线 `--database off`（未写库）",
        "",
        "## 政策线（原文 → `external_data.policy_document` 供竞品对标；事件仅落盘待评审，不进预测）",
        "",
    ]
    if policy.get("error"):
        lines.append(f"- 失败：{policy['error']}")
    else:
        s = policy.get("summary") or {}
        rows = policy.get("review_rows") or []
        rejects = "、".join(f"{k} {v}" for k, v in
                           sorted((s.get("by_reject_reason") or {}).items(),
                                  key=lambda x: -x[1])) or "-"
        lines += [
            f"- 窗口：{s.get('window_start', '')} ~ {s.get('window_end', '')}；数据库：{s.get('database', '')}",
            f"- 抓取 {s.get('fetched', 0)}｜通过 {s.get('accepted', 0)}"
            f"（ready {s.get('ready', 0)} / pending {s.get('pending', 0)}）"
            f"｜过滤 {s.get('rejected', 0)}｜失败 {s.get('failures', 0)}",
            f"- 过滤原因：{rejects}",
            f"- 等级（AI 判定）：L1 {count(rows, 'L1')}｜L2 {count(rows, 'L2')}｜L3 {count(rows, 'L3')}（判据见 tier_reason 字段）",
        ]
        if rows:
            lines.append("- 逐条：`policy-review.csv`")
    lines += ["", "## 情报线（投诉/竞品线索，最高 L2）", ""]
    if intel.get("error"):
        lines.append(f"- 失败：{intel['error']}")
    else:
        st = intel.get("stats") or {}
        leads = intel.get("leads") or []
        lines += [
            f"- 候选 {st.get('candidates', 0)}｜抓取 {st.get('fetched', 0)}"
            f"｜合格 {st.get('qualified', 0)}｜窗口 {st.get('window_days', 0)} 天",
            f"- 等级（AI 判定）：L1 {count(leads, 'L1')}｜L2 {count(leads, 'L2')}｜L3 {count(leads, 'L3')}（判据见 tier_reason 字段）",
        ]
        for sid, s in (st.get("stats") or {}).items():
            reasons = "、".join(f"{k}:{v}" for k, v in sorted(
                (s.get("rejected") or {}).items(), key=lambda x: -x[1])) or "-"
            lines.append(f"  - `{sid}`：发现 {s.get('discovered', 0)} / 合格 {s.get('qualified', 0)}；不合格 {reasons}")
        lines.append("- 逐条：`leads.csv`")
    lines += ["", "## 召回线（市场监管总局召回中心·汽车召回栏目接口）", ""]
    if recall.get("error"):
        lines.append(f"- 失败/跳过：{recall['error']}")
    else:
        items = recall.get("items") or []
        lines += [
            f"- 接口状态：{recall.get('status', '')}｜去重后抓取 {recall.get('matched', 0)} 条",
        ]
        if recall.get("cross_check"):
            lines.append(f"- 交叉验证（总局首页）：{recall['cross_check']}")
        lines += [
            f"- 等级（AI 判定）：L1 {count(items, 'L1')}｜L2 {count(items, 'L2')}"
            f"｜L3 {count(items, 'L3')}（判据见 tier_reason 字段）",
            f"- 口径：{RECALL_CALIBER}",
        ]
        if items:
            lines.append("- 逐条：`recall.csv`（详情原文摘录见 `mvp-detail-recall-*.json`）")
    lines += ["", "## 出海线（仅 NHTSA，美国召回）", ""]
    if export.get("error"):
        lines.append(f"- 失败/跳过：{export['error']}")
    else:
        lines += [
            f"- 查询 {len(export.get('queries') or [])} 组｜记录 {export.get('records', 0)} 条",
            f"- 口径：{EXPORT_CALIBER}；EAFO/ACEA/海关总署仍未验证，不替代、不估算",
        ]
        for q in export.get("queries") or []:
            lines.append(f"  - `{q['query']}`：{q['status']}，{q['count']} 条")
        if export.get("items"):
            lines.append("- 逐条：`export.csv`")
    lines += [
        "",
        "## 口径提醒",
        "",
        "- 政策事件表 `external_data.policy_event` 目前无生产读者，政策**不会自动进预测**；",
        "  预测读的是 `external_data.exo_event_multiplier`，需人工评审后另行维护。",
        "- 召回中心 DPAC 与出海源为必做只读探测，结果见"
        "`forecast-engine/share-files/tasks/INTEL-001/outputs/probe-*.json`"
        "（未验证的一律按「未验证」记录）。",
        "",
    ]
    (run_dir / "mvp-index.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="INTEL-001 产业情报 MVP 串联")
    ap.add_argument("--days", type=int, default=7, help="情报线时间窗（默认 7 天）")
    ap.add_argument("--policy-since", default="7d", help="政策线增量窗口（默认 7d）")
    ap.add_argument("--sources", default=DEFAULT_SOURCES, help="情报线源，逗号分隔")
    ap.add_argument("--skip-policy", action="store_true")
    ap.add_argument("--skip-intel", action="store_true")
    ap.add_argument("--timeout", type=int, default=1800, help="复用子命令超时秒数")
    ap.add_argument("--skip-recall", action="store_true")
    ap.add_argument("--skip-export", action="store_true")
    ap.add_argument("--recall-pages", type=int, default=2,
                    help="召回列表抓取页数（每页15条，默认2）")
    ap.add_argument("--http-timeout", type=int, default=20, help="单次 HTTP 超时秒数")
    ap.add_argument("--no-index", action="store_true", help="只产出数据，不重写 mvp-index.md")
    args = ap.parse_args()

    run_id = now().strftime("%Y%m%dT%H%M%S")  # run id
    run_dir = INBOX_ROOT / now().strftime("%Y%m%d")
    run_dir.mkdir(parents=True, exist_ok=True)
    INTEL_STATE.mkdir(parents=True, exist_ok=True)

    policy = {"error": "已跳过（--skip-policy）"} if args.skip_policy else {}
    intel = {"error": "已跳过（--skip-intel）"} if args.skip_intel else {}
    recall = {"error": "已跳过（--skip-recall）"} if args.skip_recall else {}
    export = {"error": "已跳过（--skip-export）"} if args.skip_export else {}

    if not args.skip_policy:
        log("=== 政策线 ===")
        try:
            policy = run_policy(args, run_dir, INTEL_STATE / f"mvp-policy-{run_id}.log")
        except subprocess.TimeoutExpired:
            policy = {"error": f"政策线超时（>{args.timeout}s）"}
        except Exception as exc:  # noqa: BLE001
            policy = {"error": f"政策线异常：{type(exc).__name__}: {exc}"}

    if not args.skip_intel:
        log("=== 情报线 ===")
        try:
            intel = run_intel(args, run_dir, INTEL_STATE / f"mvp-intel-{run_id}.log")
        except subprocess.TimeoutExpired:
            intel = {"error": f"情报线超时（>{args.timeout}s）"}
        except Exception as exc:  # noqa: BLE001
            intel = {"error": f"情报线异常：{type(exc).__name__}: {exc}"}

    if not args.skip_recall:
        log("=== 召回线 ===")
        try:
            recall = run_recall(args, run_dir)
        except Exception as exc:  # noqa: BLE001
            recall = {"error": f"召回线异常：{type(exc).__name__}: {exc}"}

    if not args.skip_export:
        log("=== 出海线 ===")
        try:
            export = run_export(args, run_dir)
        except Exception as exc:  # noqa: BLE001
            export = {"error": f"出海线异常：{type(exc).__name__}: {exc}"}

    if not args.no_index:
        write_index(run_dir, run_id, policy, intel, recall, export)
    payload = {
        "run_id": run_id,
        "source": "scripts/industry_intel_mvp.py",
        "policy": {k: v for k, v in policy.items() if k != "review_rows"},
        "policy_rows": len(policy.get("review_rows") or []),
        "intel": {k: v for k, v in intel.items() if k != "leads"},
        "intel_leads": len(intel.get("leads") or []),
        "recall": {k: v for k, v in recall.items() if k != "items"},
        "recall_rows": len(recall.get("items") or []),
        "export": {k: v for k, v in export.items() if k != "items"},
        "export_rows": len(export.get("items") or []),
        "outputs": {
            "index": str(run_dir / "mvp-index.md") if not args.no_index else "",
            "policy_review": str(run_dir / "policy-review.csv") if policy.get("review_rows") else "",
            "leads": str(run_dir / "leads.csv") if intel.get("leads") else "",
            "recall": str(run_dir / "recall.csv") if recall.get("items") else "",
            "export": str(run_dir / "export.csv") if export.get("items") else "",
        },
    }
    (run_dir / f"mvp-run-{run_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"产物目录：{run_dir}")
    print(json.dumps({k: payload[k] for k in (
        "run_id", "policy_rows", "intel_leads", "recall_rows", "export_rows")},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
