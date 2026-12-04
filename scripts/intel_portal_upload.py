# -*- coding: utf-8 -*-
"""知识门户批量入库（INTEL-001，按《知识门户-批量入库与九域分类规范》三步 API）。

输入：weknora-inbox/<date>/upload-ready/ 下待上传 md（清洗产物）
流程：
  1. POST /api/auth/login 换 token
  2. GET  /api/intake-batches/limits 校验 .md 允许、数量/大小限制
  3. POST /api/intake-batches 建批次（request_id 持久化到 portal-batch-state.json，幂等续传）
  4. POST /api/intake-batches/{batch}/items/{item}/upload 逐个上传（文件名+字节数须与登记一致）
  5. GET  /api/intake-batches/{batch} 轮询 item 状态（archived/duplicate）
  6. GET  /api/documents/{id} 回读分类结果（九域/分类树/分类状态）
输出：weknora-inbox/<date>/portal-upload-receipt.json（逐条成败+原因+文档ID+分类）
边界：只做入库与回读；不改采集；不提交。
用法：python scripts/intel_portal_upload.py --date 20261204 [--wait 480]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
INBOX_ROOT = ROOT / "forecast-engine" / "share-files" / "weknora-inbox"
BATCH_TITLE = "2026-12-04 产业情报-召回公告（INTEL-001）"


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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--wait", type=int, default=480, help="轮询入库/分类最长秒数")
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args()

    day_dir = INBOX_ROOT / args.date
    up_dir = day_dir / "upload-ready"
    files = sorted(up_dir.rglob("*.md"))
    if not files:
        print(f"无待上传 md：{up_dir}")
        return 1

    env = read_env()
    base = (env.get("PORTAL_BASE_URL") or "http://192.168.3.146:18981").rstrip("/")
    user, pwd = env.get("PORTAL_USERNAME", ""), env.get("PORTAL_PASSWORD", "")
    if not user or not pwd:
        print("缺 PORTAL_USERNAME / PORTAL_PASSWORD")
        return 1
    s = requests.Session()

    # 1) 登录
    r = s.post(f"{base}/api/auth/login", json={"username": user, "password": pwd},
               timeout=args.timeout)
    if r.status_code != 200:
        print(f"登录失败 HTTP {r.status_code}: {r.text[:200]}")
        return 1
    s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    print(f"[1/5] 登录 OK（{base}）")

    # 2) limits
    r = s.get(f"{base}/api/intake-batches/limits", timeout=args.timeout)
    limits = r.json() if r.status_code == 200 else {}
    max_files = limits.get("max_files") or 100
    exts = limits.get("extensions") or []
    print(f"[2/5] limits：max_files={max_files} md_allowed={'.md' in exts} "
          f"max_file_mb={round((limits.get('max_file_bytes') or 0)/1048576, 1)}")
    if exts and ".md" not in exts:
        print("门户不接受 .md，中止")
        return 1
    if len(files) > max_files:
        print(f"文件数 {len(files)} 超限 {max_files}，需拆批")
        return 1

    # 3) 建批次（request_id 幂等）
    state_path = up_dir / "portal-batch-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    manifest = [{"filename": f.name, "size_bytes": f.stat().st_size} for f in files]
    req_id = state.get("request_id")
    cur_sig = json.dumps(manifest, ensure_ascii=False)
    if not req_id or state.get("manifest_sig") != cur_sig:
        req_id = str(uuid.uuid4())
        state = {"request_id": req_id, "manifest_sig": cur_sig}
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    r = s.post(f"{base}/api/intake-batches",
               json={"request_id": req_id, "title": BATCH_TITLE, "files": manifest},
               timeout=args.timeout)
    if r.status_code not in (200, 201):
        print(f"建批次失败 HTTP {r.status_code}: {r.text[:300]}")
        return 1
    batch = r.json()
    batch_id = batch.get("id") or batch.get("batch_id")
    items = {it.get("filename") or it.get("original_filename"): it for it in batch.get("items") or []}
    print(f"[3/5] 批次 {batch_id}（request_id={req_id[:8]}…）登记 {len(items)} 项")

    # 4) 逐个上传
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
                            files={"file": (f.name, fh, "text/markdown")},
                            timeout=600)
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
        time.sleep(0.5)
    ok_n = sum(1 for u in upload_results if u["status"] in ("uploaded", "skipped_already"))
    print(f"[4/5] 上传完成：{ok_n}/{len(files)}")

    # 5) 轮询批次 + 回读文档分类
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
        time.sleep(15)
    item_docs = {it.get("filename") or it.get("original_filename"): it
                 for it in batch_snapshot.get("items") or []}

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
            rd = s.get(f"{base}/api/documents/{doc_id}", timeout=args.timeout)
            if rd.status_code == 200:
                d = rd.json()
                rec["classification_status"] = str(d.get("classification_status") or "")
                rec["business_domain"] = str(d.get("business_domain") or "")
                cat = d.get("category") or {}
                rec["category_tree"] = (cat.get("slug") or cat.get("name")
                                        or "") if isinstance(cat, dict) else str(cat)
                rec["title"] = str(d.get("title") or "")
                # 回读校验：sha256/字节数/文件名/解析/可检索/分类/目录
                cv = d.get("current_version") or {}
                raw = f.read_bytes()
                import hashlib as _h
                checks = {
                    "sha256一致": cv.get("sha256") == _h.sha256(raw).hexdigest(),
                    "字节数一致": cv.get("size_bytes") == len(raw),
                    "文件名一致": cv.get("original_filename") == f.name,
                    "解析完成": d.get("engine_status") == "ready"
                                and d.get("full_complete") is True,
                    "可检索": d.get("core_searchable") is True,
                    "分类auto_applied": rec["classification_status"] == "auto_applied",
                    "目录质量召回": rec["category_tree"] == "质量召回",
                }
                bad = [k for k, v in checks.items() if not v]
                rec["folder_path"] = str(d.get("folder_path") or "")
                rec["verify"] = "PASS" if not bad else "FAIL:" + ",".join(bad)
                rec["body_check"] = rec["verify"]
            else:
                rec["body_check"] = f"回读失败 HTTP {rd.status_code}"
                rec["verify"] = "FAIL:回读失败"
        receipts.append(rec)

    pass_n = sum(1 for x in receipts if x.get("verify") == "PASS")
    receipt = {
        "date": args.date, "batch_id": str(batch_id), "request_id": req_id,
        "base_url": base, "uploaded": ok_n, "total": len(files),
        "poll_waited": args.wait,
        "verify_summary": {"total": len(receipts), "pass": pass_n,
                           "fail": len(receipts) - pass_n},
        "results": receipts,
    }
    out = day_dir / "portal-upload-receipt.json"
    out.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")

    archived = sum(1 for x in receipts if x["item_status"] in ("archived", "duplicate"))
    print(f"[5/5] 回读：入库 {archived}/{len(files)}；校验 PASS {pass_n}/{len(files)}；"
          f"回执 {out}")
    for x in receipts:
        if x.get("verify") not in ("PASS", "") or x.get("note"):
            print(f"  ! {x['file'][:50]} item={x['item_status']} verify={x.get('verify')} {x.get('note', '')}")
    return 0 if archived == len(files) else 2


if __name__ == "__main__":
    sys.exit(main())
