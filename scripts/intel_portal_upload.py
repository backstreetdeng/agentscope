# -*- coding: utf-8 -*-
"""知识门户批量入库（INTEL-001，按《知识门户-批量入库与九域分类规范》三步 API）。

支持线路：recall（召回）/ export（出海）/ intel（质量情报）。政策线只读 DB，不入门户。
输入：weknora-inbox/<date>/upload-ready/产业情报/<线路目录>/ 下清洗后 md
流程：登录 → limits → 建批次（按线路幂等）→ 逐个上传 → 轮询 → 回读校验
输出：weknora-inbox/<date>/portal-upload-receipt-<line>.json（召回另写兼容名）
边界：只做入库与回读；不改采集；不提交。
用法：
  python scripts/intel_portal_upload.py --date 20261206 --line export --wait 300
  python scripts/intel_portal_upload.py --date 20261207 --line intel --wait 600
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
INBOX_ROOT = ROOT / "forecast-engine" / "share-files" / "weknora-inbox"

LINE_DIRS = {
    "recall": "召回",
    "export": "出海",
    "intel": "质量情报",
    "quality": "质量情报",
}
LINE_LABELS = {
    "recall": "召回公告",
    "export": "出海召回",
    "intel": "质量情报",
    "quality": "质量情报",
}
# 仅召回线严格要求落在「质量召回」目录；出海/质量情报允许门户自动分类到其他目录。
STRICT_CATEGORY = {"recall": "质量召回"}


def read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


def login(base: str, timeout: float) -> tuple[requests.Session | None, str]:
    env = read_env()
    user, pwd = env.get("PORTAL_USERNAME", ""), env.get("PORTAL_PASSWORD", "")
    if not user or not pwd:
        return None, "缺 PORTAL_USERNAME / PORTAL_PASSWORD"
    s = requests.Session()
    r = s.post(f"{base}/api/auth/login", json={"username": user, "password": pwd},
               timeout=timeout)
    if r.status_code != 200:
        return None, f"登录失败 HTTP {r.status_code}: {r.text[:200]}"
    s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return s, ""


def _doc_ready(doc: dict) -> bool:
    return (doc.get("engine_status") == "ready"
            and doc.get("full_complete") is True
            and doc.get("core_searchable") is True
            and str(doc.get("classification_status") or "") == "auto_applied")


def upload_line(s: requests.Session, base: str, day_dir: Path, line: str,
                args, limits: dict) -> dict:
    label = LINE_LABELS[line]
    subdir = LINE_DIRS[line]
    root = day_dir / "upload-ready" / "产业情报" / subdir
    files = sorted(root.rglob("*.md")) if root.exists() else []
    if not files:
        print(f"[{line}] 无待上传 md（本轮无新增）：{root}")
        return {"line": line, "skipped": True, "total": 0, "archived": 0, "pass": 0}

    max_files = limits.get("max_files") or 100
    if len(files) > max_files:
        raise RuntimeError(f"[{line}] 文件数 {len(files)} 超限 {max_files}，需拆批")

    state_path = root / "portal-batch-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    manifest = [{"filename": f.name, "size_bytes": f.stat().st_size} for f in files]
    req_id = state.get("request_id")
    cur_sig = json.dumps(manifest, ensure_ascii=False)
    if not req_id or state.get("manifest_sig") != cur_sig:
        req_id = str(uuid.uuid4())
        state = {"request_id": req_id, "manifest_sig": cur_sig}
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    r = s.post(f"{base}/api/intake-batches",
               json={"request_id": req_id,
                     "title": f"{args.date[:4]}-{args.date[4:6]}-{args.date[6:]} 产业情报-{label}（INTEL-001）",
                     "files": manifest},
               timeout=args.timeout)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"[{line}] 建批次失败 HTTP {r.status_code}: {r.text[:300]}")
    batch = r.json()
    batch_id = batch.get("id") or batch.get("batch_id")
    items = {it.get("filename") or it.get("original_filename"): it for it in batch.get("items") or []}
    print(f"[{line}] 批次 {batch_id}（request_id={str(req_id)[:8]}…）登记 {len(items)} 项")

    upload_results = []
    for f in files:
        it = items.get(f.name)
        if not it:
            upload_results.append({"file": f.name, "status": "no_item", "note": "批次清单无此项"})
            continue
        if it.get("status") in ("archived", "duplicate"):
            upload_results.append({"file": f.name, "item_status": it.get("status"),
                                   "document_id": str(it.get("document_id") or ""),
                                   "status": "skipped_already", "note": "已入库，幂等跳过"})
            continue
        try:
            with f.open("rb") as fh:
                r2 = s.post(f"{base}/api/intake-batches/{batch_id}/items/{it['id']}/upload",
                            files={"file": (f.name, fh, "text/markdown")}, timeout=600)
            ok = r2.status_code in (200, 201)
            payload = r2.json() if ok else {}
            upload_results.append({
                "file": f.name, "http": r2.status_code,
                "item_status": payload.get("status") or it.get("status"),
                "document_id": str(payload.get("document_id") or it.get("document_id") or ""),
                "status": "uploaded" if ok else "failed",
                "note": "" if ok else r2.text[:200],
            })
        except requests.RequestException as exc:
            upload_results.append({"file": f.name, "status": "failed",
                                   "note": f"{type(exc).__name__}: {exc}"})
        time.sleep(0.4)
    ok_n = sum(1 for u in upload_results if u["status"] in ("uploaded", "skipped_already"))
    print(f"[{line}] 上传完成：{ok_n}/{len(files)}")

    deadline = time.time() + args.wait
    batch_snapshot = {}
    while True:
        rb = s.get(f"{base}/api/intake-batches/{batch_id}", timeout=args.timeout)
        if rb.status_code == 200:
            batch_snapshot = rb.json()
            sts = [it.get("status") for it in batch_snapshot.get("items") or []]
            if all(st in ("archived", "duplicate") for st in sts) and sts:
                break
        if time.time() > deadline:
            break
        time.sleep(10)
    item_docs = {it.get("filename") or it.get("original_filename"): it
                 for it in batch_snapshot.get("items") or []}

    # 5b) 文档解析/分类晚于 item=archived：继续轮询文档，直到可检索且分类完成。
    doc_ids = sorted({str(it.get("document_id") or "") for it in item_docs.values()} - {""})
    doc_payloads: dict[str, dict] = {}
    doc_deadline = time.time() + args.wait
    while True:
        pending = [d for d in doc_ids
                   if d not in doc_payloads or not _doc_ready(doc_payloads[d])]
        if not pending:
            break
        for doc_id in pending:
            rd = s.get(f"{base}/api/documents/{doc_id}", timeout=args.timeout)
            if rd.status_code == 200:
                doc_payloads[doc_id] = rd.json()
        if time.time() > doc_deadline:
            break
        time.sleep(10)

    strict = STRICT_CATEGORY.get(line)
    receipts = []
    for f in files:
        it = item_docs.get(f.name) or {}
        doc_id = str(it.get("document_id") or "")
        rec = {"file": f.name, "item_status": it.get("status", ""),
               "document_id": doc_id, "classification_status": "", "business_domain": "",
               "category_tree": "", "title": "", "body_check": "", "verify": ""}
        up = next((u for u in upload_results if u["file"] == f.name), {})
        if up.get("note") and not rec["item_status"]:
            rec["item_status"] = up["status"]
            rec["note"] = up["note"]
        if doc_id:
            d = doc_payloads.get(doc_id)
            if d is not None:
                rec["classification_status"] = str(d.get("classification_status") or "")
                rec["business_domain"] = str(d.get("business_domain") or "")
                cat = d.get("category") or {}
                rec["category_tree"] = (cat.get("slug") or cat.get("name")
                                        or "") if isinstance(cat, dict) else str(cat)
                rec["title"] = str(d.get("title") or "")
                cv = d.get("current_version") or {}
                raw = f.read_bytes()
                checks = {
                    "sha256一致": cv.get("sha256") == hashlib.sha256(raw).hexdigest(),
                    "字节数一致": cv.get("size_bytes") == len(raw),
                    "文件名一致": cv.get("original_filename") == f.name,
                    "解析完成": d.get("engine_status") == "ready"
                                and d.get("full_complete") is True,
                    "可检索": d.get("core_searchable") is True,
                    "分类auto_applied": rec["classification_status"] == "auto_applied",
                }
                if strict:
                    checks[f"目录{strict}"] = rec["category_tree"] == strict
                bad = [k for k, v in checks.items() if not v]
                rec["folder_path"] = str(d.get("folder_path") or "")
                rec["strict_category"] = strict or ""
                rec["verify"] = "PASS" if not bad else "FAIL:" + ",".join(bad)
                rec["body_check"] = rec["verify"]
            else:
                rec["body_check"] = "回读失败（文档不可读或轮询超时）"
                rec["verify"] = "FAIL:回读失败"
        receipts.append(rec)

    pass_n = sum(1 for x in receipts if x.get("verify") == "PASS")
    archived = sum(1 for x in receipts if x["item_status"] in ("archived", "duplicate"))
    receipt = {
        "date": args.date, "line": line, "directory": subdir,
        "batch_id": str(batch_id), "request_id": req_id,
        "base_url": base, "uploaded": ok_n, "total": len(files),
        "poll_waited": args.wait,
        "verify_summary": {"total": len(receipts), "pass": pass_n,
                           "fail": len(receipts) - pass_n},
        "results": receipts,
    }
    out = day_dir / f"portal-upload-receipt-{line}.json"
    out.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    if line == "recall":
        # 兼容旧路径与旧消费方。
        (day_dir / "portal-upload-receipt.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{line}] 回读：入库 {archived}/{len(files)}；校验 PASS {pass_n}/{len(files)}；回执 {out}")
    for x in receipts:
        if x.get("verify") not in ("PASS", "") or x.get("note"):
            print(f"  ! {x['file'][:50]} item={x['item_status']} verify={x.get('verify')} {x.get('note', '')}")
    if archived != len(files) or pass_n != len(files):
        raise RuntimeError(f"[{line}] 入库/回读未全部通过：归档 {archived}/{len(files)}，"
                           f"校验 PASS {pass_n}/{len(files)}")
    return {"line": line, "skipped": False, "total": len(files),
            "archived": archived, "pass": pass_n, "receipt": str(out)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--line", default="recall",
                    choices=["recall", "export", "intel", "quality", "all"])
    ap.add_argument("--wait", type=int, default=480, help="轮询入库/分类最长秒数")
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args()

    day_dir = INBOX_ROOT / args.date
    lines = ["recall", "export", "intel"] if args.line == "all" else [args.line]
    env = read_env()
    base = (env.get("PORTAL_BASE_URL") or "http://192.168.3.146:18981").rstrip("/")
    s, err = login(base, args.timeout)
    if s is None:
        print(err)
        return 1
    print(f"[1/5] 登录 OK（{base}）")
    r = s.get(f"{base}/api/intake-batches/limits", timeout=args.timeout)
    limits = r.json() if r.status_code == 200 else {}
    exts = limits.get("extensions") or []
    print(f"[2/5] limits：max_files={limits.get('max_files') or 100} "
          f"md_allowed={'.md' in exts} max_file_mb="
          f"{round((limits.get('max_file_bytes') or 0)/1048576, 1)}")
    if exts and ".md" not in exts:
        print("门户不接受 .md，中止")
        return 1

    results = []
    for line in lines:
        results.append(upload_line(s, base, day_dir, line, args, limits))

    total = sum(r["total"] for r in results)
    archived = sum(r["archived"] for r in results)
    passed = sum(r["pass"] for r in results)
    print(f"[5/5] 汇总：共 {total} 个文件，入库 {archived}/{total}，校验 PASS {passed}/{total}")
    return 0 if archived == total and passed == total else 2


if __name__ == "__main__":
    sys.exit(main())
