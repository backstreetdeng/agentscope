# -*- coding: utf-8 -*-
"""INTEL-001 只读源探测（v2）：召回与出海源的可用路径验证。

v1 只用 requests；v2 增加 curl 引擎（可指定 TLS 版本），用于区分
「域名不可达 / TLS 握手失败 / 证书不受信 / HTTP 拦截 / 页面壳」。
只读：每源 1–2 个 GET（EU 接口为 GET），不登录、不绕验证码、不提交表单。

用法：
    python scripts/intel_source_probe.py
    python scripts/intel_source_probe.py --only samr_main
    python scripts/intel_source_probe.py --timeout 20
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "forecast-engine" / "share-files" / "tasks" / "INTEL-001" / "outputs"
TMP_DIR = ROOT / "temp" / "20261204-intel-001-sources"
TZ = timezone(timedelta(hours=8))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

SAMR_DETAIL = "https://www.samr.gov.cn/zw/zh/art/2026/art_cd1946c0413f44c9ae968ba2aa58b014.html"

SOURCES = [
    {"id": "dpac", "name": "召回中心 dpac.samr.gov.cn", "theme": "召回",
     "urls": ["https://dpac.samr.gov.cn/", "https://www.dpac.samr.gov.cn/"],
     "keywords": ["召回"]},
    {"id": "dpac_tls12", "name": "召回中心 dpac（强制 TLS1.2）", "theme": "召回",
     "urls": ["https://dpac.samr.gov.cn/"], "keywords": ["召回"],
     "extra": ["--tlsv1.2", "--tls-max", "1.2"]},
    {"id": "samr_main", "name": "市场监管总局主站（召回栏目入口）", "theme": "召回",
     "urls": ["https://www.samr.gov.cn/"], "mode": "links",
     "keywords": ["召回"], "min_links": 3,
     "link_re": r'href="([^"]*art_[^"]+)"[^>]*>([^<]*召回[^<]*)</a>'},
    {"id": "samr_recall_col", "name": "市场监管总局 召回栏目页", "theme": "召回",
     "urls": ["https://www.samr.gov.cn/zw/zh/index.html"], "mode": "links",
     "keywords": ["召回"], "min_links": 3,
     "link_re": r'href="([^"]*art_[^"]+)"[^>]*>([^<]*召回[^<]*)</a>'},
    {"id": "samr_recall_detail", "name": "市场监管总局 召回公告详情", "theme": "召回",
     "urls": [SAMR_DETAIL], "keywords": ["召回编号", "发布时间"],
     "patterns": {"recall_no": r"召回编号\s*([A-Za-z0-9]+)",
                  "publish": r"发布时间[：:]\s*([0-9]{4}-[0-9]{2}-[0-9]{2}[ 0-9:]*)",
                  "quantity": r"共计\s*([0-9]+)\s*辆"}},
    {"id": "samrdprc_home", "name": "召回中心新域名 samrdprc.org.cn", "theme": "召回",
     "urls": ["https://www.samrdprc.org.cn/"], "keywords": ["召回"]},
    {"id": "samrdprc_qczh", "name": "召回中心 汽车召回栏目", "theme": "召回",
     "urls": ["https://www.samrdprc.org.cn/qczh/index.html"], "mode": "manual",
     "manual_verdict": "不可用（无列表）",
     "manual_note": "页面为 VIN 查询 + 滑块验证码，无公开召回列表；不绕验证码"},
    {"id": "qxzh", "name": "缺陷产品召回查询 qxzh.samr.gov.cn", "theme": "召回",
     "urls": ["http://qxzh.samr.gov.cn/qxzh/qxxxcx/web.jsp"], "mode": "manual",
     "manual_verdict": "不可用（证书过期）",
     "manual_note": "HTTP 入口 301 跳转，HTTPS 目标证书已过期（curl 35 SEC_E_CERT_EXPIRED）；不忽略证书校验"},
    {"id": "caam", "name": "中汽协 caam.org.cn", "theme": "出海",
     "urls": ["http://www.caam.org.cn/", "https://www.caam.org.cn/"],
     "keywords": ["出口"]},
    {"id": "acea", "name": "ACEA 欧洲汽车制造商协会", "theme": "出海",
     "urls": ["https://www.acea.auto/", "https://www.acea.auto/fact/eu-car-exports/"],
     "keywords": ["export"]},
    {"id": "eafo", "name": "EAFO 欧洲替代燃料观察站", "theme": "出海",
     "urls": ["https://alternative-fuels-observatory.ec.europa.eu/",
              "https://alternative-fuels-observatory.ec.europa.eu/general-information/vehicle-types"],
     "mode": "manual", "manual_verdict": "页面可访问，结构化未验证",
     "manual_note": "200 且有数据栏目，但未发现 CSV/API 直链；数据在交互看板"},
    {"id": "eu_sg_page", "name": "EU Safety Gate 检索页", "theme": "出海",
     "urls": ["https://ec.europa.eu/safety-gate-alerts/screen/webReport"],
     "mode": "manual", "manual_verdict": "页面可访问，列表未取得",
     "manual_note": "200 但返回前端壳（约 2KB），未渲染出结构化列表"},
    {"id": "eu_sg_api", "name": "EU Safety Gate 公开接口", "theme": "出海",
     "urls": ["https://ec.europa.eu/safety-gate-alerts/public/api/notification/list",
              "https://ec.europa.eu/safety-gate-alerts/public/api/notification/search?page=0&size=5"],
     "keywords": ["notification"],
     "fail_note": "HTTP 460：接口存在但返回「This action is not authorized」，匿名不可取结构化列表"},
]


def now() -> datetime:
    return datetime.now(TZ)


def strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text)


def curl_get(url: str, extra: list[str], timeout: int, tag: str) -> dict:
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    out = TMP_DIR / f"probe-{tag}.body"
    cmd = ["curl.exe", "-sS", "-L", "--max-time", str(timeout), "-A", UA,
           "-o", str(out), "-w", "%{http_code}"] + extra + [url]
    proc = subprocess.run(cmd, capture_output=True)
    raw_code = proc.stdout.decode("utf-8", "replace").strip()
    code = int(raw_code) if raw_code.isdigit() else 0
    body = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
    err = proc.stderr.decode("utf-8", "replace").strip()
    return {"url": url, "status_code": code, "bytes": len(body.encode("utf-8")),
            "body": body, "error": err if code == 0 else ""}


def judge(src: dict, attempts: list[dict]) -> dict:
    result = {"id": src["id"], "name": src["name"], "theme": src["theme"],
              "verdict": "未验证/不可用", "note": "", "evidence": {},
              "attempts": [{k: v for k, v in a.items() if k != "body"} for a in attempts]}
    if src.get("mode") == "manual":
        result["verdict"] = src.get("manual_verdict", "未验证")
        result["note"] = src.get("manual_note", "")
        return result

    best = None
    for a in attempts:
        if a["status_code"] and a["status_code"] < 400:
            body = a["body"]
            if src.get("mode") == "links":
                n = len(re.findall(src["link_re"], body))
                result["evidence"][a["url"]] = {"matched_links": n}
                if n >= src.get("min_links", 1):
                    best = a
                    break
            else:
                hits = [k for k in src.get("keywords", []) if k.lower() in body.lower()]
                if hits:
                    result["evidence"][a["url"]] = {"keyword_hits": hits}
                    for name, pat in (src.get("patterns") or {}).items():
                        m = re.search(pat, strip_html(body))
                        result["evidence"][a["url"]][name] = m.group(1).strip() if m else ""
                    best = a
                    break

    if best:
        result["verdict"] = "可用（只读探测）"
        result["note"] = "可访问且命中判定条件；字段结构需人工确认后建采集"
    elif src.get("fail_note"):
        result["note"] = src["fail_note"]
    else:
        reachable = [a for a in attempts if a["status_code"] and a["status_code"] < 400]
        if reachable:
            result["note"] = "可访问但未命中判定条件（可能 JS 渲染或栏目变更）"
        else:
            errs = [a["error"] or (f"HTTP {a['status_code']}" if a["status_code"] else "无响应")
                    for a in attempts]
            result["note"] = "；".join(dict.fromkeys(errs)) or "未命中判定条件"
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="INTEL-001 只读源探测 v2")
    ap.add_argument("--timeout", type=int, default=20)
    ap.add_argument("--only", default="")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args()

    out_dir = Path(args.out_dir) if args.out_dir else OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    targets = [s for s in SOURCES if not args.only or s["id"] == args.only]
    run_id = now().strftime("%Y%m%dT%H%M%S")

    results = []
    for src in targets:
        attempts = [curl_get(u, src.get("extra", []), args.timeout,
                             f"{run_id}-{src['id']}-{i}")
                    for i, u in enumerate(src["urls"][:2])]
        res = judge(src, attempts)
        results.append(res)
        print(f"{src['id']}: {res['verdict']} — {res['note']}", flush=True)

    payload = {"run_id": run_id, "ran_at": now().strftime("%Y-%m-%d %H:%M:%S"),
               "kind": "read_only_probe", "engine": "curl.exe",
               "results": results}
    path = out_dir / f"probe-sources-{run_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"产物：{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
