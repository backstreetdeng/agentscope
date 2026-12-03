# -*- coding: utf-8 -*-
"""数据源与入库管道 CLI。

用法（在项目根目录执行）：
  ..\Scripts\python.exe scripts\data_pipeline.py init
  ..\Scripts\python.exe scripts\data_pipeline.py cards
  ..\Scripts\python.exe scripts\data_pipeline.py scan
  ..\Scripts\python.exe scripts\data_pipeline.py run              # 只校验+比对，不写库
  ..\Scripts\python.exe scripts\data_pipeline.py run --apply      # 通过才增量入库
  ..\Scripts\python.exe scripts\data_pipeline.py sync --apply     # 零售明细→重点车型总量派生同步
  ..\Scripts\python.exe scripts\data_pipeline.py refresh          # 上面三步一条命令跑完
  ..\Scripts\python.exe scripts\data_pipeline.py freshness
  ..\Scripts\python.exe scripts\data_pipeline.py ledger
  ..\Scripts\python.exe scripts\data_pipeline.py status --write      # 生成 DATA-STATUS.md
  ..\Scripts\python.exe scripts\data_pipeline.py check-consumers     # 三方对账校验

默认只读；只有 run --apply 会写业务表，且必须先通过重叠月逐格比对。
run --apply 与 refresh 结束后会自动重写 DATA-STATUS.md。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "forecast-engine"))

from ingest import card_seed, datacard, detail, freshness, landing, pipeline, status  # noqa: E402


def _cards(conn):
    return datacard.list_cards(conn)


def _write_status(conn) -> Path:
    """入库后重写 DATA-STATUS.md；失败不阻断入库主流程。"""
    try:
        rows = status.status_rows(conn, _cards(conn))
        gaps = status.wiring_gaps(_cards(conn))
        path = status.write_markdown(None, rows, gaps)
        print(f"\n数据源状态已重写：{path}")
        return path
    except Exception as exc:  # noqa: BLE001 - 状态文件失败不能回滚已入库数据
        print(f"\n数据源状态重写失败（不影响入库结果）：{type(exc).__name__}: {exc}",
              file=sys.stderr)
        return Path("")


def _describe_candidate(path: Path, card: dict) -> dict:
    """扫描回音用：按卡片的解析器实际读一遍，告诉人这份文件是什么。"""
    parser = card.get("parser")
    try:
        if parser == "insurance_detail_full":
            parsed = detail.parse_detail(path)
        elif parser in pipeline.PARSERS:
            parsed = pipeline.PARSERS[parser](path)
        else:
            return {"note": "该卡未接自动解析，只登记结构"}
    except Exception as exc:  # noqa: BLE001 - 单文件解析失败只影响回音
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    return {
        "records": len(parsed.get("records") or []),
        "models": parsed.get("model_count"),
        "months": [parsed.get("first_month"), parsed.get("last_month")],
        "total": parsed.get("total"),
        "tiers": parsed.get("tier_counts"),
    }


def cmd_init(args) -> int:
    conn = datacard.connect()
    try:
        datacard.ensure_schema(conn)
        problems = status.validate_cards(card_seed.CARDS)
        if problems:
            for problem in problems:
                print(f"卡登记不合规：{problem}", file=sys.stderr)
            return 2
        count = datacard.upsert_cards(conn, card_seed.CARDS)
        commented = datacard.apply_table_comments(conn)
        print(f"已建表并登记数据源卡 {count} 张。")
        if commented:
            print(f"已写弃用注释：{', '.join(commented)}")
        _write_status(conn)
    finally:
        conn.close()
    return 0


def cmd_cards(args) -> int:
    conn = datacard.connect(readonly=True)
    try:
        cards = _cards(conn)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(cards, ensure_ascii=False, indent=2, default=str))
        return 0
    print(f"{'card_id':<24}{'状态':<11}{'频率':<9}{'最新数据月':<12}入库表")
    for card in cards:
        print(f"{card['card_id']:<24}{card['status']:<11}{card['cadence']:<9}"
              f"{str(card['latest_data_month'] or '-'):<12}{card['target_table']}")
    return 0


def cmd_scan(args) -> int:
    conn = datacard.connect(readonly=True)
    try:
        cards = _cards(conn)
    finally:
        conn.close()
    landing_dir = Path(args.landing) if args.landing else datacard.LANDING_DIR
    result = landing.scan(landing_dir, cards)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    by_id = {card["card_id"]: card for card in cards}
    print(f"落地区：{result['landing_dir']}")
    print(f"识别到 {len(result['candidates'])} 个可入库文件，{len(result['pending'])} 个待确认，"
          f"{len(result['superseded'])} 个被同卡新文件替换，忽略文档 {result['ignored_count']} 个。")
    for item in result["candidates"]:
        card = by_id[item["card_id"]]
        described = _describe_candidate(Path(item["path"]), card)
        print(f"\n[可入库] {item['file_name']}")
        print(f"  结构：{card['name']}（卡 {card['card_id']}）")
        if described.get("error"):
            print(f"  内容读取失败：{described['error']}")
        elif described.get("records") is not None:
            months = described.get("months") or [None, None]
            tiers = described.get("tiers") or {}
            tier_text = f"，层级 {tiers}" if tiers else ""
            print(f"  实际内容：{described['models']} 款车型，{described['records']:,} 行，"
                  f"{months[0]}~{months[1]}，合计 {described.get('total'):,} 辆{tier_text}")
        else:
            print(f"  实际内容：{described.get('note')}")
        print(f"  将入表：{card['target_table']}")
        consumers_list = [x.get("consumer") for x in (card.get("consumed_by") or [])]
        print(f"  当前消费方：{len(consumers_list)} 个"
              + (f"（{'、'.join(consumers_list)}）" if consumers_list else "（暂无，入库后没人读）"))
        print("  下一步：run --apply 先过重叠月逐格比对，通过才写库")
    for item in result["superseded"]:
        print(f"\n[替换] {item['file_name']}：{item['guess']}")
    for item in result["pending"]:
        print(f"\n[待确认] {item['file_name']}")
        print(f"  {item['size']:,} 字节　修改 {item['mtime']}　{item['guess']}")
        if item.get("card_id"):
            print(f"  结构已命中卡 {item['card_id']}，但卡状态为 {item.get('card_status')}，"
                  "未启用自动入库；确认口径后把卡状态改为 active 再跑 run --apply。")
        else:
            print("  未命中任何已登记结构，不自动入库；确认口径后再登记数据源卡。")
    return 0


def cmd_run(args) -> int:
    readonly = not args.apply
    conn = datacard.connect(readonly=readonly)
    try:
        cards = _cards(conn)
        by_id = {card["card_id"]: card for card in cards}
        reports = []
        if args.file:
            if not args.card:
                print("指定 --file 时必须同时指定 --card。", file=sys.stderr)
                return 2
            card = by_id.get(args.card)
            if not card:
                print(f"未找到数据源卡：{args.card}", file=sys.stderr)
                return 2
            reports.append(pipeline.run_card(conn, card, Path(args.file), apply=args.apply,
                                             allow_history=args.allow_history))
        else:
            landing_dir = Path(args.landing) if args.landing else datacard.LANDING_DIR
            scan = landing.scan(landing_dir, cards)
            if args.card:
                scan["candidates"] = [c for c in scan["candidates"] if c["card_id"] == args.card]
            if not scan["candidates"]:
                print("没有可入库候选。先跑 scan 查看待确认文件。")
                return 0
            for item in scan["candidates"]:
                reports.append(pipeline.run_card(conn, by_id[item["card_id"]], Path(item["path"]),
                                                 apply=args.apply, allow_history=args.allow_history))
            if args.apply and scan["superseded"]:
                pipeline.log_superseded(conn, scan["superseded"])
        if args.apply:
            _write_status(conn)
    finally:
        conn.close()

    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2, default=str))
        return 0
    for report in reports:
        _print_report(report)
    return 0 if all(r.get("result") in {"ingested", "unchanged", "ready", "skipped"} for r in reports) else 1


def _print_report(report: dict) -> None:
    print(f"\n== {report.get('card_id')} / {report.get('file_name')}")
    print(f"   结果：{report.get('result')}")
    if report.get("error"):
        print(f"   错误：{report['error']}")
    if report.get("month_range"):
        print(f"   文件 {report['month_range'][0]}~{report['month_range'][1]}；"
              f"{report.get('records')} 行 / {report.get('models')} 车型；"
              f"层级 {report.get('tier_counts')}")
    if report.get("skipped_before_2022"):
        print(f"   跳过 2022 前 {report['skipped_before_2022']} 行")
    if report.get("missing_columns"):
        print(f"   文件缺列：{report['missing_columns']}")
    if report.get("compare"):
        cmp = report["compare"]
        if "energy_matched" in cmp:
            print(f"   能源表比对：一致 {cmp['energy_matched']} 格，冲突 {cmp['energy_conflicts']}，"
                  f"库缺 {cmp['energy_missing']}，新增月 {cmp['energy_new_months'] or '无'}")
            print(f"   总量表比对：一致 {cmp['legacy_matched']} 格，冲突 {cmp['legacy_conflicts']}，"
                  f"库缺 {cmp['legacy_missing']}，新增月 {cmp['legacy_new_months'] or '无'}")
            if cmp.get("no_energy_months"):
                print(f"   缺能源月份（只进总量表）：{cmp['no_energy_months']}")
        else:
            print(f"   库内区间 {cmp['db_range'][0]}~{cmp['db_range'][1]}；重叠 {cmp['overlap_months']} 月，"
                  f"一致 {cmp['matched_keys']} 格，冲突 {cmp['conflicts']}，库缺 {cmp['missing_in_db']}")
            print(f"   新增月份：{cmp['new_months'] or '无'}；历史月份：{cmp['history_months'] or '无'}")
    if report.get("conflict_samples"):
        for sample in report["conflict_samples"][:5]:
            print(f"   冲突样本：{sample}")
    if report.get("batch"):
        print(f"   批次：{report['batch']}；写入 {report.get('rows_added', 0)} 行")
    if report.get("message"):
        print(f"   {report['message']}")


def _print_aggregate(report: dict) -> None:
    print(f"\n== 明细派生聚合 {report.get('card_id')}")
    print(f"   结果：{report.get('result')}")
    if report.get("error"):
        print(f"   错误：{report['error']}")
    energy = report.get("energy") or {}
    legacy = report.get("legacy") or {}
    print(f"   能源表：一致 {energy.get('matched', 0)} 格，冲突 {len(energy.get('conflicts') or [])}，"
          f"缺口 {len(energy.get('missing') or [])}，新增月 {energy.get('new_months') or '无'}")
    print(f"   总量表：一致 {legacy.get('matched', 0)} 格，冲突 {len(legacy.get('conflicts') or [])}，"
          f"缺口 {len(legacy.get('missing') or [])}，新增月 {legacy.get('new_months') or '无'}")
    if report.get("no_energy_months"):
        print(f"   缺能源月份（不进能源表）：{report['no_energy_months']}")
    for sample in (energy.get("conflicts") or [])[:3] + (legacy.get("conflicts") or [])[:3]:
        print(f"   冲突样本：{sample}")
    if report.get("batch"):
        print(f"   批次：{report['batch']}；写入 {report.get('rows_added', 0)} 行")


def _print_sync(report: dict) -> None:
    print(f"\n== 派生同步 {report.get('card_id')}")
    print(f"   结果：{report.get('result')}")
    if report.get("error"):
        print(f"   错误：{report['error']}")
    print(f"   目标车型 {len(report.get('models') or [])} 个；源表 {report.get('retail_cells')} 格；"
          f"库内区间 {report.get('db_range')}")
    print(f"   重叠一致 {report.get('matched')} 格，冲突 {len(report.get('conflicts') or [])}，"
          f"区间缺口 {len(report.get('missing_in_db') or [])}，历史月忽略 {report.get('history_ignored')}，"
          f"上市前月份忽略 {report.get('pre_tracking_ignored')}")
    if report.get("new_months"):
        print(f"   新增月份：{report['new_months']}；写入 {report.get('rows_added', report.get('rows_to_add'))} 行")
    for sample in (report.get("conflicts") or [])[:5]:
        print(f"   冲突样本：{sample}")


def cmd_sync(args) -> int:
    conn = datacard.connect(readonly=not args.apply)
    try:
        report = detail.sync_aggregates_from_detail(conn, apply=args.apply)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        _print_aggregate(report)
    return 0 if report.get("result") in {"ingested", "unchanged", "ready", "skipped"} else 1


def cmd_refresh(args) -> int:
    """一条命令：扫描→增量入库→明细派生聚合→新鲜度快照。"""
    conn = datacard.connect()
    try:
        cards = _cards(conn)
        by_id = {card["card_id"]: card for card in cards}
        scan = landing.scan(datacard.LANDING_DIR, cards)
        reports = [
            pipeline.run_card(conn, by_id[item["card_id"]], Path(item["path"]), apply=True)
            for item in scan["candidates"]
        ]
        if scan["superseded"]:
            pipeline.log_superseded(conn, scan["superseded"])
        try:
            sync = detail.sync_aggregates_from_detail(conn, apply=True)
        except Exception as exc:  # noqa: BLE001 - 明细表不可用时回退旧派生
            sync = pipeline.sync_legacy_from_energy(conn, apply=True)
            sync["fallback_reason"] = f"{type(exc).__name__}: {exc}"
        rows = freshness.compute_freshness(conn, _cards(conn))
        datacard.write_freshness(conn, rows)
        _write_status(conn)
    finally:
        conn.close()
    if args.json:
        print(json.dumps({"ingest": reports, "sync": sync, "freshness": rows},
                         ensure_ascii=False, indent=2, default=str))
        return 0
    for report in reports:
        _print_report(report)
    if sync.get("card_id") == "sales_model_detail_aggregate":
        _print_aggregate(sync)
    else:
        _print_sync(sync)
    stale = [row for row in rows if row["is_stale"]]
    print(f"\n新鲜度：过期 {len(stale)} 张，正常 {sum(1 for row in rows if row['is_stale'] is False)} 张。")
    return 0


def cmd_freshness(args) -> int:
    conn = datacard.connect()
    try:
        cards = _cards(conn)
        rows = freshness.compute_freshness(conn, cards, refresh=not args.no_refresh)
        if args.apply_snapshot:
            datacard.write_freshness(conn, rows)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
        return 0
    print(f"{'入库表':<52}{'频率':<9}{'最新数据月':<12}{'应到月':<10}{'落后':<6}状态")
    for row in rows:
        state = "过期" if row["is_stale"] else ("正常" if row["is_stale"] is False else "不判定")
        lag = "-" if row["lag_months"] is None else str(row["lag_months"])
        print(f"{row['table_name']:<52}{row['cadence']:<9}"
              f"{str(row['latest_data_month'] or '-'):<12}{str(row['expected_month'] or '-'):<10}"
              f"{lag:<6}{state}")
    stale = [r for r in rows if r["is_stale"]]
    print(f"\n过期 {len(stale)} 张，正常 {sum(1 for r in rows if r['is_stale'] is False)} 张。")
    return 0


def _matrix_labels() -> list[tuple[str, str]]:
    return [(key, name) for key, name in detail.FIELDS if key not in ("year", "month")]


def _availability_runs(rows: list[dict], key: str) -> list[dict]:
    runs: list[dict] = []
    for row in rows:
        total = row["rows"]
        count = row["available"].get(key, 0)
        status = "full" if count == total else ("missing" if count == 0 else "partial")
        ratio = (count / total) if total else 0.0
        if runs and runs[-1]["status"] == status:
            runs[-1]["end"] = row["month"]
            runs[-1]["ratios"].append(ratio)
        else:
            runs.append({"start": row["month"], "end": row["month"],
                         "status": status, "ratios": [ratio]})
    return runs


def _write_matrix_csv(path: Path, rows: list[dict]) -> None:
    import csv

    labels = _matrix_labels()
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["month", "rows", "full", "core", "core_total"]
                        + [key for key, _ in labels])
        for row in rows:
            total = row["rows"] or 1
            writer.writerow(
                [row["month"], row["rows"], row["tiers"]["full"], row["tiers"]["core"],
                 row["tiers"]["core_total"]]
                + [f"{row['available'].get(key, 0) / total:.4f}" for key, _ in labels]
            )


def _write_matrix_md(path: Path, rows: list[dict]) -> None:
    labels = _matrix_labels()
    status_cn = {"full": "可用", "partial": "部分可用", "missing": "缺失"}
    lines = [
        "# 车型级明细字段可用性矩阵（2026-11-30）",
        "",
        "对象：`public.new_car_monthly_sales_detail`（上险/零售口径，单位辆）。",
        "口径固定：核心字段=年/月/车型/数量；能源=新能源类型；属性=其余字段。",
        "本表由 `scripts/data_pipeline.py matrix` 生成，数据来源为明细表实际入库结果。",
        "",
        "## 一、按月层级分布",
        "",
        "| 月份 | 行数 | full | core | core_total |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(f"| {row['month']} | {row['rows']} | {row['tiers']['full']} | "
                     f"{row['tiers']['core']} | {row['tiers']['core_total']} |")
    lines += [
        "",
        "## 二、字段可用性区间",
        "",
        "| 字段 | 区间 | 状态 | 非空率 |",
        "| --- | --- | --- | --- |",
    ]
    for key, name in labels:
        for run in _availability_runs(rows, key):
            low, high = min(run["ratios"]), max(run["ratios"])
            ratio_text = f"{low:.1%}" if low == high else f"{low:.1%}~{high:.1%}"
            lines.append(f"| {name} | {run['start']}~{run['end']} | "
                         f"{status_cn[run['status']]} | {ratio_text} |")
    lines += [
        "",
        "## 三、结论与分段说明",
        "",
        f"- 明细表实际覆盖 {rows[0]['month']}~{rows[-1]['month']}，共 {len(rows)} 个月；"
        "文件本身只到 2026-05。",
        "- 2026-06 及以后：文件未提供，**无数据**；按已定规则，新一批文件只要"
        "年/月/车型/数量齐即入库，有能源属性则同时更新能源表，属性缺失只进 `missing_fields`，不丢月份。",
        "- `电动汽车续驶里程` 对传统燃料车天然为空，属预期缺失，不代表数据质量问题。",
        "- 聚合派生只用 2025-01 起：2022-2024 停留在明细表，不回填聚合表，避免静默扩大历史覆盖。",
        "- 盖世 `external_data.car_model_sales` 为批发口径，批发仅作渠道先行指标，"
        "不得作为销量口径使用；不得用它填充本矩阵或替换零售/上险数据。",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def cmd_matrix(args) -> int:
    conn = datacard.connect(readonly=True)
    try:
        rows = detail.field_availability(conn)
    finally:
        conn.close()
    if not rows:
        print("明细表为空，先跑 run --card sales_model_detail --apply。", file=sys.stderr)
        return 1
    out_dir = Path(args.out_dir) if args.out_dir else PROJECT / "outputs" / "data-pipeline" / "20261130"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "field_availability_by_month.csv"
    md_path = out_dir / "字段可用性矩阵.md"
    _write_matrix_csv(csv_path, rows)
    _write_matrix_md(md_path, rows)
    print(f"明细覆盖 {rows[0]['month']}~{rows[-1]['month']}，共 {len(rows)} 个月。")
    print(f"已生成：{csv_path}")
    print(f"已生成：{md_path}")
    return 0


def cmd_status(args) -> int:
    conn = datacard.connect(readonly=not args.write)
    try:
        data = status.payload(conn)
        path = None
        if args.write:
            path = status.write_markdown(None, data["rows"], data["wiring_gaps"])
    finally:
        conn.close()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return 0
    print(f"生成时间 {data['generated_at']}；判表看口径与覆盖，不看时间戳新旧。")
    print(f"{'名称':<26}{'口径':<10}{'车型':<7}{'最新月':<9}{'应到月':<9}{'落后':<5}{'状态':<7}消费方")
    for row in data["rows"]:
        name = row["name"][:24]
        print(f"{name:<26}{row['caliber']:<10}{str(row['models'] or '-'):<7}"
              f"{str(row['latest_data_month'] or '-'):<9}{str(row['expected_month'] or '-'):<9}"
              f"{str(row['lag_months'] if row['lag_months'] is not None else '-'):<5}"
              f"{row['state']:<7}{row['consumer_count']}")
    summary = data["summary"]
    print(f"\n健康 {summary[status.HEALTHY]} 张，过期 {summary[status.STALE]} 张，"
          f"归属待定 {summary[status.UNDETERMINED]} 张，无人使用 {summary[status.UNUSED]} 张。")
    for row in data["rows"]:
        if row["state"] != status.HEALTHY:
            print(f"  [{row['state']}] {row['name']}：{row['state_reason'] or '需人工确认'}")
    if data["wiring_gaps"]:
        print("\n卡与消费方声明不一致：")
        for gap in data["wiring_gaps"]:
            print(f"  - {gap['card_id'] or '无卡'}｜{gap['consumer'] or '空'}：{gap['problem']}")
    if path:
        print(f"\n已写入：{path}")
    return 0


def cmd_check_consumers(args) -> int:
    conn = datacard.connect(readonly=True)
    try:
        results = status.verify_all(conn)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    code = 0
    for result in results:
        if not args.json:
            print(f"\n== {result['consumer']}　结论 {result['status']}")
        for check in result.get("checks") or []:
            if not args.json:
                print(f"   表 {check['table']}｜卡 {check['card_id'] or '-'}｜"
                      f"要求口径 {check['required_caliber']}｜声明下限 "
                      f"{check['min_latest_month'] or '-'}｜实际最新 "
                      f"{check['actual_latest_month'] or '-'}")
            for problem in check.get("problems") or []:
                if not args.json:
                    print(f"   错误：{problem}")
        for warning in result.get("warnings") or []:
            if not args.json:
                print(f"   告警：{warning['message']}")
        if result["status"] == "error":
            code = 1
    if not args.json:
        errors = sum(1 for r in results if r["status"] == "error")
        warnings = sum(1 for r in results if r["status"] == "warn")
        print(f"\n共 {len(results)} 组消费方声明：错误 {errors}，仅告警 {warnings}，"
              f"通过 {sum(1 for r in results if r['status'] == 'ok')}。")
    return code


def cmd_ledger(args) -> int:
    conn = datacard.connect(readonly=True)
    try:
        rows = datacard.list_ledger(conn, args.limit)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
        return 0
    for row in rows:
        print(f"{str(row['run_at'])[:19]}  {row['card_id']:<22}{row['result']:<11}"
              f"批次={row['batch'] or '-'}  行+{row['rows_added']}  文件={row['file_name']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="数据源卡 / 入库管道 / 新鲜度账")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="建元数据表并登记初始数据源卡")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("cards", help="查询数据源卡")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_cards)

    p = sub.add_parser("scan", help="扫描落地区，列出可入库候选与待确认文件")
    p.add_argument("--landing")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("run", help="校验、比对并按需入库")
    p.add_argument("--card")
    p.add_argument("--file")
    p.add_argument("--landing")
    p.add_argument("--apply", action="store_true", help="通过校验后真正写入并记台账")
    p.add_argument("--allow-history", action="store_true", help="允许写入早于库内起始月的历史月份")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("sync", help="明细表 → 能源表/重点车型总量表派生同步")
    p.add_argument("--apply", action="store_true", help="通过逐格比对后真正写入")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("sync-aggregates", help="同 sync：由明细派生聚合表")
    p.add_argument("--apply", action="store_true", help="通过逐格比对后真正写入")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("matrix", help="生成字段可用性矩阵（CSV+Markdown）")
    p.add_argument("--out-dir", help="输出目录，默认 outputs/data-pipeline/20261130")
    p.set_defaults(func=cmd_matrix)

    p = sub.add_parser("refresh", help="扫描→增量入库→派生同步→新鲜度快照（一条命令）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_refresh)

    p = sub.add_parser("freshness", help="新鲜度账")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-refresh", action="store_true", help="不重新探测库内最新月，直接用卡片登记值")
    p.add_argument("--apply", "--apply-snapshot", dest="apply_snapshot", action="store_true",
                   help="把本次结果写入 external_data.data_freshness")
    p.set_defaults(func=cmd_freshness)

    p = sub.add_parser("status", help="数据源状态（DATA-STATUS.md 同源）")
    p.add_argument("--write", action="store_true", help="重写根目录 DATA-STATUS.md")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("check-consumers", help="消费方三方校验：卡登记/实际表/声明期望")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_check_consumers)

    p = sub.add_parser("ledger", help="查看入库台账")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ledger)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
