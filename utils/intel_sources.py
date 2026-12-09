# -*- coding: utf-8 -*-
"""产业情报线路注册表（INTEL-001，2026-12-06）。

单一来源：线路 → 产物文件 / 字段映射 / 分级规则 / 采集命令 / 门户目录。
DAG 节点只从这里取适配器，不硬编码文件名，也不自建第二套采集器。

产物目录：forecast-engine/share-files/weknora-inbox/<YYYYMMDD>/
  - recall.csv / recall 清洗后的 upload-ready/产业情报/召回/<YYYY-MM>/*.md
  - leads.csv（情报线索）
  - export.csv（NHTSA 出海）
  - policy-review.csv（政策，可能不存在）
回读回执：weknora-inbox/<YYYYMMDD>/portal-upload-receipt.json（当前仅召回线入库）
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INBOX_ROOT = ROOT / "forecast-engine" / "share-files" / "weknora-inbox"
MVP_SCRIPT = ROOT / "scripts" / "industry_intel_mvp.py"

MEDIA_SOURCES = {"12365auto", "cnevpost", "d1ev", "gasgoo", "ithome", "xchuxing"}
LINES = ("recall", "policy", "export", "quality")
# 政策线不再自采：只读消费 146 vectordb 的 WorkBuddy 政策库（policycrawlerdb）。
DB_LINES = frozenset({"policy"})
LINE_LABELS = {
    "recall": "召回",
    "policy": "政策",
    "export": "出海",
    "quality": "质量情报",
}
# 采集命令：只开对应线路，复用已有脚本；不新建采集器。
COLLECT_FLAGS = {
    "recall": ["--skip-policy", "--skip-intel", "--skip-export"],
    "quality": ["--skip-policy", "--skip-recall", "--skip-export"],
    "policy": ["--skip-intel", "--skip-recall", "--skip-export"],
    "export": ["--skip-policy", "--skip-intel", "--skip-recall"],
}
ARTIFACT_FILES = {
    "recall": "recall.csv",
    "quality": "leads.csv",
    "policy": "policy-review.csv",
    "export": "export.csv",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def _rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [dict(row) for row in csv.DictReader(f)]


def _read_front_matter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    meta: dict[str, Any] = {}
    if not m:
        return meta
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        value = value.strip().strip('"')
        meta[key.strip()] = value
    return meta


def available_days() -> list[str]:
    if not INBOX_ROOT.exists():
        return []
    return sorted([p.name for p in INBOX_ROOT.iterdir()
                   if p.is_dir() and re.fullmatch(r"\d{8}", p.name)])


def latest_day(prefer: str | None = None) -> str:
    days = available_days()
    if prefer and prefer in days:
        return prefer
    return days[-1] if days else ""


def artifact_path(line: str, day: str) -> Path:
    return INBOX_ROOT / day / ARTIFACT_FILES[line]


def artifact_exists(line: str, day: str) -> bool:
    return artifact_path(line, day).exists()


def queryable_artifact_exists(line: str, day: str) -> bool:
    """查询用产物：召回必须有清洗后 md（否则无法做 sha256 回读），其余看 CSV。"""
    if line in DB_LINES:
        return True
    if line == "recall":
        return bool(_recall_md(day))
    return artifact_exists(line, day)


def collect_command(lines: list[str]) -> list[str] | None:
    """把线路集合翻译成一次 industry_intel_mvp 调用；无共同命令时返回 None。"""
    if not lines:
        return None
    if len(lines) == 1:
        return COLLECT_FLAGS[lines[0]]
    if set(lines) == set(LINES):
        return []
    # 多条线路：保留全部线路（不传 skip），避免多次抓取。
    return []


def _within(value: str, window: dict[str, str]) -> bool:
    text = str(value or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return True  # 无日期不丢，交给门禁标注缺字段
    start, end = window.get("start", ""), window.get("end", "")
    if start and text < start:
        return False
    if end and text > end:
        return False
    return True


def _tier(row: dict[str, Any], *, media: bool = False) -> tuple[str, str]:
    final = str(row.get("final_tier") or "").strip().upper()
    if final in {"L1", "L2", "L3"}:
        return final, "final"
    suggested = str(row.get("suggested_tier") or row.get("tier") or "").strip().upper()
    if suggested in {"L1", "L2", "L3"}:
        if media and suggested == "L1":
            return "L2", "suggested_cap_L2"
        return suggested, "suggested"
    return "", "missing"


def _receipt_map(day: str) -> dict[str, dict[str, Any]]:
    """合并当日全部回执（含重传回执）；同名文件以最新回执为准。"""
    root = INBOX_ROOT / day
    if not root.exists():
        return {}
    merged: dict[str, dict[str, Any]] = {}
    for path in sorted(root.glob("portal-upload-receipt*.json"), key=lambda p: p.stat().st_mtime):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for row in data.get("results") or []:
            name = str(row.get("file") or "")
            if name:
                merged[name] = row
    return merged


def _recall_md(day: str) -> dict[str, tuple[Path, dict[str, Any]]]:
    """recall_no / url → (md 路径, front matter)。"""
    out: dict[str, tuple[Path, dict[str, Any]]] = {}
    root = INBOX_ROOT / day / "upload-ready" / "产业情报" / "召回"
    if not root.exists():
        return out
    for path in sorted(root.rglob("*.md")):
        meta = _read_front_matter(path)
        for key in (str(meta.get("recall_no") or ""), str(meta.get("url") or "")):
            if key:
                out[key] = (path, meta)
    return out


def _item(*, line: str, title: str, url: str, published: str, row: dict[str, Any],
          sha: str, readback: str, readback_detail: str, source: str,
          extra: dict[str, Any] | None = None) -> dict[str, Any]:
    tier, tier_source = _tier(row, media=line == "quality")
    return {
        "line": line,
        "line_label": LINE_LABELS[line],
        "title": str(title or "").strip(),
        "url": str(url or "").strip(),
        "published_at": str(published or "").strip(),
        "sha256": sha,
        "tier": tier,
        "tier_source": tier_source,
        "tier_reason": str(row.get("tier_reason") or ""),
        "tier_judge": str(row.get("tier_judge") or ""),
        "readback": readback,
        "readback_detail": readback_detail,
        "source": source,
        "final_tier": str(row.get("final_tier") or ""),
        "suggested_tier": str(row.get("suggested_tier") or row.get("tier") or ""),
        **(extra or {}),
    }


def _line_md_index(line: str, day: str) -> dict[str, tuple[Path, dict[str, Any]]]:
    """出海/质量：清洗后 md 的多键索引（url / campaign / original_file / title）。"""
    subdir = {"export": ("出海",), "quality": ("质量情报",)}.get(line)
    if not subdir:
        return {}
    out: dict[str, tuple[Path, dict[str, Any]]] = {}
    root = INBOX_ROOT / day / "upload-ready" / "产业情报" / subdir[0]
    if not root.exists():
        return out
    for path in sorted(root.rglob("*.md")):
        meta = _read_front_matter(path)
        for key in (str(meta.get("url") or ""), str(meta.get("campaign") or ""),
                    str(meta.get("original_file") or ""), str(meta.get("title") or "")):
            if key:
                out.setdefault(key, (path, meta))
    return out


def _readback_for(md: tuple[Path, dict[str, Any]] | None,
                  receipt: dict[str, dict[str, Any]]) -> tuple[str, str, dict[str, Any], str]:
    """返回 (readback, detail, front matter, md 文件名)。"""
    if md is None:
        return "not_ingested", "无清洗后 md，未回读", {}, ""
    path, meta = md
    rec = receipt.get(path.name)
    if rec is None:
        return "not_ingested", "门户回执无此文件", meta, path.name
    if rec.get("verify") == "PASS":
        cls = str(rec.get("classification_status") or "").strip()
        folder = str(rec.get("folder_path") or "").strip()
        detail = "回执 verify=PASS" + (f"；分类 {cls}" if cls else "") + (f"；目录 {folder}" if folder else "")
        return "PASS", detail, meta, path.name
    return "FAIL", str(rec.get("verify") or rec.get("body_check") or "回读失败"), meta, path.name


def _load_policy(window: dict[str, str]) -> dict[str, Any]:
    """政策线：只读查询 146 vectordb policycrawlerdb。"""
    try:
        from utils import policy_db  # 延迟导入，避免非政策查询依赖 DB 驱动
        res = policy_db.query(date_from=window.get("start", ""), date_to=window.get("end", ""),
                              limit=200)
    except Exception as exc:  # noqa: BLE001 - DB 不可达如实记录
        return {"items": [], "skipped_reason": f"政策库只读查询失败：{type(exc).__name__}: {exc}",
                "field_gaps": ["policy:db_unreachable"]}
    items: list[dict[str, Any]] = []
    for raw in res.get("items") or []:
        row = {"final_tier": raw.get("tier"), "tier_reason": raw.get("tier_reason"),
               "tier_judge": raw.get("tier_judge")}
        items.append(_item(
            line="policy", title=raw.get("title", ""), url=raw.get("url", ""),
            published=raw.get("published_at", ""), row=row, sha=raw.get("sha256", ""),
            readback=raw.get("readback", "not_ingested"),
            readback_detail=raw.get("readback_detail", ""),
            source=str(raw.get("issuer") or raw.get("source_table") or ""),
            extra={"id": raw.get("id", ""), "doc_no": raw.get("doc_no", ""),
                   "region": raw.get("region", ""), "level": raw.get("level", ""),
                   "source_table": raw.get("source_table", "")},
        ))
    gaps = res.get("field_gaps") or {}
    field_gaps = [f"policy:{k}={v}" for k, v in gaps.items() if v]
    field_gaps.append("policy:doc_no=结构化库当前 0/475，无文号列数据")
    return {"items": items, "skipped_reason": "",
            "field_gaps": field_gaps, "date_range": res.get("date_range", "")}


def load_line(line: str, day: str, window: dict[str, str]) -> dict[str, Any]:
    """读取某线路当日产物，返回 {items, skipped_reason, field_gaps}。"""
    if line in DB_LINES:
        return _load_policy(window)
    path = artifact_path(line, day)
    if not path.exists():
        return {"items": [], "skipped_reason": f"无产物：{path.name}", "field_gaps": []}

    if line == "recall":
        return _load_recall(day, window)
    rows = _rows(path)
    receipt = _receipt_map(day)
    md_index = _line_md_index(line, day)
    items: list[dict[str, Any]] = []
    field_gaps: list[str] = []
    for row in rows:
        if line == "quality":
            url = row.get("url", "")
            published = row.get("published_at", "")
            if not _within(published, window):
                continue
            md = (md_index.get(str(row.get("file") or "")) or md_index.get(url)
                  or md_index.get(str(row.get("title") or "")))
            readback, detail, meta, md_name = _readback_for(md, receipt)
            if md is not None:
                sha = sha256_file(md[0])
            else:
                sha = sha256_bytes(json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            items.append(_item(
                line=line, title=row.get("title", ""), url=url, published=published,
                row={**row, **({"final_tier": meta.get("final_tier")} if meta.get("final_tier") else {})},
                sha=sha, readback=readback, readback_detail=detail,
                source=str(row.get("source_name") or row.get("source_id") or ""),
                extra={"id": str(row.get("file") or ""), "md_file": md_name},
            ))
        elif line == "export":
            published = str(row.get("report_date") or "")
            if not _within(published, window):
                continue
            # NHTSA 记录本身无详情 URL；用查询接口作来源 URL，并标明类型。
            url = ("https://api.nhtsa.gov/recalls/recallsByVehicle"
                   f"?make={row.get('make', '')}&model={row.get('model', '')}"
                   f"&modelYear={row.get('model_year', '')}")
            md = md_index.get(str(row.get("campaign") or "")) or md_index.get(
                f"{row.get('make','')} {row.get('model','')} {row.get('campaign','')}".strip())
            readback, detail, meta, md_name = _readback_for(md, receipt)
            if md is not None:
                sha = sha256_file(md[0])
            else:
                sha = sha256_bytes(json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            items.append(_item(
                line=line, title=f"{row.get('make','')} {row.get('model','')} {row.get('campaign','')}".strip(),
                url=url, published=published,
                row={**row, **({"final_tier": meta.get("final_tier")} if meta.get("final_tier") else {})},
                sha=sha, readback=readback, readback_detail=detail,
                source=str(row.get("source") or ""),
                extra={"id": str(row.get("campaign") or ""), "url_type": "api_query",
                       "model_year": str(row.get("model_year") or ""), "md_file": md_name},
            ))
        gap_fields = ("campaign", "report_date") if line == "export" else ("url", "title")
        for field in gap_fields:
            value = str(row.get(field) or "").strip()
            if not value:
                field_gaps.append(f"{line}:{row.get('file') or row.get('recall_no') or row.get('campaign') or '?'}:{field}=空")
    return {"items": items, "skipped_reason": "", "field_gaps": field_gaps}


def _load_recall(day: str, window: dict[str, str]) -> dict[str, Any]:
    rows = _rows(artifact_path("recall", day))
    receipt = _receipt_map(day)
    md_index = _recall_md(day)
    items: list[dict[str, Any]] = []
    field_gaps: list[str] = []
    for row in rows:
        recall_no = str(row.get("recall_no") or "")
        url = str(row.get("url") or "")
        md = md_index.get(recall_no) or md_index.get(url)
        md_path, meta = md if md else (None, {})
        # CSV 可能因详情页不可达缺日期/编号，清洗 md 里已从历史留档回填，优先补齐。
        recall_no = recall_no or str(meta.get("recall_no") or "")
        title = str(row.get("title") or meta.get("title") or "")
        published = str(row.get("publish_time") or meta.get("publish_date")
                        or meta.get("publish_time") or "")
        if not _within(published, window):
            continue
        if md_path is not None:
            sha = sha256_file(md_path)
            rec = receipt.get(md_path.name)
            if rec is None:
                readback, detail = "not_ingested", "门户回执无此文件"
            elif rec.get("verify") == "PASS":
                readback = "PASS"
                cls = str(rec.get("classification_status") or "").strip()
                detail = "回执 verify=PASS" + (f"；分类 {cls}" if cls else "")
            else:
                readback = "FAIL"
                detail = str(rec.get("verify") or rec.get("body_check") or "回读失败")
        else:
            sha = sha256_bytes(json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            readback, detail = "not_ingested", "无清洗后 md，未回读"
        items.append(_item(
            line="recall", title=title, url=url, published=published, row=row, sha=sha,
            readback=readback, readback_detail=detail,
            source=str(row.get("source") or ""),
            extra={"id": recall_no, "quantity": str(row.get("quantity") or ""),
                   "md_file": md_path.name if md_path else ""},
        ))
        for field, value in (("url", url), ("title", title), ("recall_no", recall_no),
                             ("publish_time", published)):
            if not str(value or "").strip():
                field_gaps.append(f"recall:{recall_no or '?'}:{field}=空")
    return {"items": items, "skipped_reason": "", "field_gaps": field_gaps}


def line_freshness(day: str) -> dict[str, Any]:
    """产物新鲜度：日期与距今天数。"""
    if not day:
        return {"day": "", "age_days": None}
    try:
        d = datetime.strptime(day, "%Y%m%d").date()
    except ValueError:
        return {"day": day, "age_days": None}
    return {"day": day, "age_days": (date.today() - d).days}
