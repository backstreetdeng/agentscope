#!/usr/bin/env python
"""离线矩阵运行器（T2.1）：fixtures → 判定表 → 报告 → 计数 → 门禁 → 里程碑断言。

用法：
    ..\\Scripts\\python.exe -B scripts/run_benchmark_offline.py \
        --fixtures <RUN>\\fixtures --out <RUN> --assert-milestone

真源开关（S3 波1，默认关闭）：``--source live --live-matrix <真源矩阵>`` 时，
矩阵改用 ``scripts/build_live_matrix.py`` 产出的真源版本，其余 fixtures
（阈值/价格回执/parity/来源索引）仍按快照读取；本脚本本身不连库。

0 DB / 0 联网：只读 fixtures 下的快照，串起来的都是生产脚本
（build_judgment_table.py → build_delivery_report.py → count_delivery_lines.py），
本脚本不重写任何判定规则、不降阈值。

输出（写进 --out）：
- benchmark-matrix.json        矩阵快照（矩阵重建的唯一写入口之外只读复制）
- judgments.json / .md         判定表
- REPORT.md / REPORT.html      交付报告（八板块）
- REPORT-LINES.json            J/S/F/非空白计数
- lead-matrix.json             判定矩阵（model/dimension/verdict/receipt）
- dimension-map.json           维度去重表（32 个维度名 → ≤28 个唯一 id，含同格去重报告）
- md-html-number-diff.json     MD/HTML 数字差集
- stage-validation.json        验收三项（断言对象 = REPORT.md，即交付产物本身）
- run-log.txt                  逐条命令与退出码（db_calls=0 net_calls=0）

注意：skill 阶段的 `benchmark-report.md`（七段落）是过程件，本运行器不再生成它的副本，
`--assert-milestone` 断言的始终是交付的 `REPORT.md`。

`--assert-milestone` 逐条断言 M1 的六个条件（C1–C5 + S1 契约 C6），任一不过退出码非 0。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES_REQUIRED = (
    "benchmark-matrix.json",
    "thresholds.json",
    "price-receipts.json",
    "parity-check.json",
    "source-index.json",
)
VERDICTS = ("领先", "落后")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(command: list[str], log: list[str]) -> int:
    proc = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    log.append("$ " + " ".join(command))
    log.append(f"exit={proc.returncode}")
    if proc.stdout.strip():
        log.append(proc.stdout.strip()[:4000])
    if proc.stderr.strip():
        log.append("stderr: " + proc.stderr.strip()[:2000])
    log.append("")
    return proc.returncode


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _receipt_index(out: Path, matrix: dict) -> dict[str, str]:
    """回执 → 可追溯文件位置的索引（证据台账 / 来源索引 / 回执文件三者之一）。"""

    index: dict[str, str] = {}
    for item in matrix.get("evidence") or []:
        if isinstance(item, dict) and item.get("id"):
            index[str(item["id"])] = "benchmark-matrix.json#evidence/" + str(item["id"])
    source_index = _load(out / "source-index.json")
    rows = source_index.get("rows") if isinstance(source_index, dict) else source_index
    for row in rows or []:
        if isinstance(row, dict):
            token = str(row.get("receipt_or_url") or "").strip()
            if token:
                index.setdefault(token, "source-index.json#" + token)
    receipts_dir = ROOT / "runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-receipts"
    if receipts_dir.is_dir():
        for path in receipts_dir.glob("*.txt"):
            index.setdefault(path.stem, str(path.relative_to(ROOT)))
    return index


def _lead_matrix(out: Path, matrix: dict) -> dict[str, Any]:
    judgments = _load(out / "judgments.json")
    index = _receipt_index(out, matrix)
    rows = []
    for row in judgments.get("rows") or []:
        receipt = str(row.get("回执") or "").strip()
        rows.append({
            "model": row.get("对象"),
            "dimension": row.get("维度"),
            "baseline": row.get("基准"),
            "verdict": row.get("判定词"),
            "magnitude": row.get("幅度"),
            "receipt": receipt,
            "as_of": row.get("时点"),
            "receipt_resolved_to": index.get(receipt, ""),
        })
    resolved = [row for row in rows
                if row["verdict"] in VERDICTS and row["receipt_resolved_to"]]
    return {
        "rule": "判定只来自生产判定表；回执必须能在证据台账/来源索引/回执文件三者之一定位",
        "count": len(rows),
        "traceable_lead_or_lag": len(resolved),
        "rows": rows,
    }


def _norm_value(value: Any) -> str:
    """去掉 ● 与换行等写法差异，只比内容。"""

    return str(value or "").replace("●", "").replace("\u3000", " ").strip()


def _contract_check(out: Path, fixtures: Path, matrix: dict) -> dict[str, Any]:
    """S1 契约门禁：维度去重表 36→≤32（波3 起 +4 价格维度），P0 锚点对矩阵零漂移。"""

    from utils.benchmark_dimension_map import build_payload, canonical_dimension, merge_cells, validate

    payload = build_payload(matrix, source=str(out / "benchmark-matrix.json"))
    _write_json(out / "dimension-map.json", payload)
    issues = validate(matrix, payload)

    known_good = fixtures / "known-good.json"
    anchors_checked = 0
    drift: list[str] = []
    note = ""
    if known_good.is_file():
        anchors = _load(known_good)
        merged, _ = merge_cells(matrix.get("cells") or [])
        for anchor in anchors if isinstance(anchors, list) else []:
            if not isinstance(anchor, dict):
                continue
            canonical = str(anchor.get("canonical") or canonical_dimension(anchor.get("dimension")))
            model = str(anchor.get("model") or "")
            anchors_checked += 1
            cell = merged.get((canonical, model))
            if cell is None:
                drift.append(f"{canonical}/{model}：矩阵已无该格")
            elif str(cell.get("status") or "") != str(anchor.get("status") or ""):
                drift.append(f"{canonical}/{model}：状态 {anchor.get('status')} → {cell.get('status')}")
            elif _norm_value(cell.get("value")) != _norm_value(anchor.get("value")):
                drift.append(f"{canonical}/{model}：值 {anchor.get('value')} → {cell.get('value')}")
        if not anchors_checked:
            drift.append("known-good.json 为空或不是锚点列表")
    else:
        note = "fixtures 无 known-good.json（非首跑池子未生成锚点），本轮只做维度去重断言"
    if drift:
        issues.append("known-good 锚点漂移：" + "；".join(drift[:5]))

    return {
        "passed": not issues,
        "issues": issues,
        "anchors_checked": anchors_checked,
        "known_good": str(known_good) if known_good.is_file() else "",
        "note": note,
        "dimension_count": payload.get("dimension_count"),
        "canonical_count": payload.get("canonical_count"),
        "groups": len(payload.get("groups") or []),
        "dedup": payload.get("cells"),
        "dimension_map": str(out / "dimension-map.json"),
    }


def _stage_validation(out: Path, matrix: dict, lines: dict, degraded: list,
                      delivery_lines: dict) -> dict[str, Any]:
    from utils.benchmark_report_harness import evaluate_report_draft
    from utils.benchmark_validation import check_report_judgment_gates, validate_matrix

    text = (out / "REPORT.md").read_text(encoding="utf-8")
    draft = evaluate_report_draft(text, matrix)
    matrix_issues = validate_matrix(matrix)
    judgment_gates = check_report_judgment_gates(text, matrix)
    payload = {
        "asserted_artifact": "REPORT.md（交付报告；skill 阶段的 benchmark-report.md 是过程件，不参与 M1 断言）",
        "report_passed": draft.get("passed"),
        "report_problems": draft.get("problems"),
        "conclusions_checked": (draft.get("conclusions") or {}).get("checked"),
        "missing_sections": draft.get("missing_sections"),
        "matrix_issues": matrix_issues[:20],
        "judgment_gates": judgment_gates[:20],
        "backfill_degraded": degraded,
        "delivery_lines": delivery_lines,
        "lines": {
            "judgments": lines["judgments"]["qualified"],
            "sources": lines["sources"]["qualified"],
            "figures": max(lines["figures"]["html_figures"], lines["figures"]["md_images"]),
            "nonspace": lines["chars"]["nonspace"],
        },
    }
    _write_json(out / "stage-validation.json", payload)
    return payload


def _gate(out: Path, fixtures: Path) -> dict[str, Any]:
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    from check_delivery_lines import evaluate

    counts = out / "REPORT-LINES.json"
    thresholds = out / "thresholds.json"
    code = _run([sys.executable, "-B", "scripts/check_delivery_lines.py",
                 "--counts", str(counts),
                 "--thresholds", str(fixtures / "thresholds.json"),
                 "--matrix", str(out / "benchmark-matrix.json")], [])
    payload = evaluate(str(counts), str(thresholds), str(out / "benchmark-matrix.json"))
    payload["exit_code"] = code
    payload["passed"] = code == 0 and bool(payload.get("passed"))
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixtures", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--assert-milestone", action="store_true")
    parser.add_argument("--source", choices=("fixtures", "live"), default="fixtures",
                        help="矩阵来源：fixtures=快照（默认，离线验收链路）；live=146 库真源矩阵")
    parser.add_argument("--live-matrix", default="",
                        help="--source live 时必填：scripts/build_live_matrix.py 产出的矩阵路径")
    parser.add_argument("--live-price-receipts", default="",
                        help="--source live 可选：波3 月内价格明细，覆盖 out/price-receipts.json（默认仍用 fixtures）")
    parser.add_argument("--pool", default="", help="对比池 JSON；缺省读 --out 下的 pool.json，再缺省回落四车默认池")
    args = parser.parse_args()

    fixtures = Path(args.fixtures)
    out = Path(args.out)
    from utils.pool_spec import missing_pool_hint

    hint = missing_pool_hint(fixtures)
    if hint:
        print(hint)
        return 2
    required = [name for name in FIXTURES_REQUIRED
                if not (args.source == "live" and name == "benchmark-matrix.json")]
    missing = [name for name in required if not (fixtures / name).is_file()]
    if missing:
        print(f"fixtures 缺文件：{missing}（路径 {fixtures}）")
        return 2
    if args.source == "live":
        live_matrix = Path(args.live_matrix)
        if not live_matrix.is_file():
            print(f"--source live 需要有效的 --live-matrix：{live_matrix}")
            return 2
    out.mkdir(parents=True, exist_ok=True)

    log: list[str] = ["# run_benchmark_offline 运行日志",
                      f"source={args.source} db_calls=0 net_calls=0", ""]
    snapshots = {}
    live_dir = Path(args.live_matrix).parent if args.source == "live" else None
    for name in required:
        if (live_dir is not None and name == "source-index.json"
                and (live_dir / "source-index.json").is_file()):
            continue
        source, target = fixtures / name, out / name
        if source.resolve() != target.resolve():
            shutil.copyfile(source, target)
        snapshots[name] = _sha256(target)
    # 池子必须与价格回执同源：fixtures 带 pool.json 时一并带入 out。
    # 否则生成器会回落 DEFAULT_POOL（老四车），与换池后的回执不匹配而抛 KeyError。
    if (fixtures / "pool.json").is_file():
        source, target = fixtures / "pool.json", out / "pool.json"
        if source.resolve() != target.resolve():
            shutil.copyfile(source, target)
        snapshots["pool.json"] = _sha256(target)
        log.append("pool=" + str(target))
    pool_path = args.pool or (str(out / "pool.json") if (out / "pool.json").is_file() else "")
    pool_args = ["--pool", pool_path] if pool_path else []
    if args.source == "live":
        source = Path(args.live_matrix)
        target = out / "benchmark-matrix.json"
        if source.resolve() != target.resolve():
            shutil.copyfile(source, target)
        snapshots["benchmark-matrix.json"] = _sha256(target)
        log.append("live_matrix=" + str(source))
        live_index = live_dir / "source-index.json" if live_dir else None
        if live_index is not None and live_index.is_file():
            index_target = out / "source-index.json"
            if live_index.resolve() != index_target.resolve():
                shutil.copyfile(live_index, index_target)
            snapshots["source-index.json"] = _sha256(index_target)
            log.append("live_source_index=" + str(live_index))
        override = getattr(args, "live_price_receipts", "")
        if override and Path(override).is_file():
            target = out / "price-receipts.json"
            if Path(override).resolve() != target.resolve():
                shutil.copyfile(override, target)
            snapshots["price-receipts.json"] = _sha256(target)
            log.append("live_price_receipts=" + str(override))
    log.append("fixtures_sha256=" + json.dumps(snapshots, ensure_ascii=False))
    log.append("")

    matrix_path = out / "benchmark-matrix.json"
    build = [sys.executable, "-B", "scripts/build_delivery_report.py",
             "--run", str(out), "--matrix", str(matrix_path), *pool_args]
    count = [sys.executable, "-B", "scripts/count_delivery_lines.py",
             "--report", str(out / "REPORT.md"), "--html", str(out / "REPORT.html"),
             "--json", str(out / "REPORT-LINES.json")]
    steps = [
        [sys.executable, "-B", "scripts/build_judgment_table.py",
         "--matrix", str(matrix_path),
         "--thresholds", str(out / "thresholds.json"),
         "--price-receipts", str(out / "price-receipts.json"),
         "--out", str(out), *pool_args],
        build,
        count,
    ]
    for command in steps:
        code = _run(command, log)
        if code != 0:
            (out / "run-log.txt").write_text("\n".join(log), encoding="utf-8")
            print(f"链路中断：{command[2]} 退出码 {code}，详见 {out / 'run-log.txt'}")
            return code or 1

    # 报告里的“复跑计数”要回填，回填会改变字数：迭代到不动点，避免报告数字落后一轮
    previous = _load(out / "REPORT-LINES.json")["chars"]["nonspace"]
    for _ in range(4):
        for command in (build + ["--counts", str(out / "REPORT-LINES.json")], count):
            code = _run(command, log)
            if code != 0:
                (out / "run-log.txt").write_text("\n".join(log), encoding="utf-8")
                print(f"链路中断：{command[2]} 退出码 {code}，详见 {out / 'run-log.txt'}")
                return code or 1
        current = _load(out / "REPORT-LINES.json")["chars"]["nonspace"]
        if current == previous:
            break
        previous = current

    matrix = _load(matrix_path)
    lines = _load(out / "REPORT-LINES.json")

    from utils.same_source_report import compare_rendered_with_figures

    diff = compare_rendered_with_figures(
        (out / "REPORT.md").read_text(encoding="utf-8"),
        (out / "REPORT.html").read_text(encoding="utf-8"),
    )
    _write_json(out / "md-html-number-diff.json", diff)

    lead = _lead_matrix(out, matrix)
    _write_json(out / "lead-matrix.json", lead)

    from utils.benchmark_s4 import write_s4

    thresholds = _load(out / "thresholds.json")
    price = _load(out / "price-receipts.json")
    s4 = write_s4(out, matrix=matrix, thresholds=thresholds, price=price, lead=lead)
    log.append("s4=" + json.dumps(s4, ensure_ascii=False))

    degraded = matrix.get("backfill_degraded") or []
    gate = _gate(out, fixtures)
    stage = _stage_validation(out, matrix, lines, degraded, gate)
    contract = _contract_check(out, fixtures, matrix)
    log.append("contract=" + json.dumps({k: v for k, v in contract.items() if k != "dedup"},
                                        ensure_ascii=False))
    log.append("gate=" + json.dumps(gate, ensure_ascii=False))
    (out / "run-log.txt").write_text("\n".join(log), encoding="utf-8")

    checks = [
        {
            "id": "C1 stage-validation 三项全绿",
            "passed": bool(stage.get("report_passed"))
            and not (stage.get("report_problems") or [])
            and not (stage.get("matrix_issues") or []),
            "actual": {
                "report_passed": stage.get("report_passed"),
                "report_problems": stage.get("report_problems"),
                "matrix_issues": stage.get("matrix_issues"),
                "judgment_gates(补充信息，不参与 M1 判定)": stage.get("judgment_gates"),
            },
        },
        {
            "id": "C2 MD/HTML 数字差集为空",
            "passed": bool(diff.get("passed")) and not diff.get("md_only") and not diff.get("html_only"),
            "actual": {
                "passed": diff.get("passed"),
                "md_total": diff.get("md_total"),
                "html_total": diff.get("html_total"),
                "md_only": diff.get("md_only"),
                "html_only": diff.get("html_only"),
            },
        },
        {
            "id": "C3 至少一条领先/落后可追到回执",
            "passed": lead["traceable_lead_or_lag"] >= 1,
            "actual": {
                "traceable_lead_or_lag": lead["traceable_lead_or_lag"],
                "rows": lead["count"],
            },
        },
        {
            "id": "C4 J≥19 / S≥48 / F≥5",
            "passed": (lines["judgments"]["qualified"] >= 19
                       and lines["sources"]["qualified"] >= 48
                       and max(lines["figures"]["html_figures"], lines["figures"]["md_images"]) >= 5),
            "actual": {
                "J": lines["judgments"]["qualified"],
                "S": lines["sources"]["qualified"],
                "F": max(lines["figures"]["html_figures"], lines["figures"]["md_images"]),
            },
        },
        {
            "id": "C5 非空白 ≥30,000",
            "passed": lines["chars"]["nonspace"] >= 30000,
            "actual": {"nonspace": lines["chars"]["nonspace"]},
        },
        {
            "id": "C6 S1 契约：维度去重 32→≤28、known-good 零漂移",
            "passed": bool(contract.get("passed")),
            "actual": {key: value for key, value in contract.items() if key != "dedup"},
        },
        {
            "id": "C7 交付线门禁（T5.2 接线，J/S/F + 回填降级 fail closed）",
            "passed": bool(gate.get("passed")) and bool((gate or {}).get("actual")),
            "actual": {key: gate.get(key) for key in
                       ("passed", "exit_code", "actual", "targets", "failures", "backfill_recorded")},
        },
    ]
    payload = {
        "run": str(out),
        "fixtures": str(fixtures),
        "checks": checks,
        "milestone_passed": all(check["passed"] for check in checks),
        "delivery_gate": gate,
        "stage_validation": str(out / "stage-validation.json"),
        "dimension_map": contract.get("dimension_map"),
    }
    _write_json(out / "milestone-m1.json", payload)

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.assert_milestone and not payload["milestone_passed"]:
        failed = [check["id"] for check in checks if not check["passed"]]
        print("M1 未达成：" + "；".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
