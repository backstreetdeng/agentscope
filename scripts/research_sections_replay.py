"""离线回放：验证章节驱动骨架与取证门禁（MKT-002，2026-12-07）。

不调模型、不联网、不查库；用假 tool_runner 与构造证据，证明：
  ①骨架阶段数≥8、每板块≥3次调用、内联来源率≥80%、矩阵可验收；
  ②索引类条目不进证据；③off-topic 证据被拦截；④证据薄时强制走联网；
  ⑤未核实数字移出结论；⑥置信度按层级封顶；
  ⑦能力路由命中参数/价格/销量；⑧计划 sub_questions ≥4 且标底座。

用法（项目根）：..\\Scripts\\python.exe -B scripts/research_sections_replay.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.research_pipeline import (  # noqa: E402
    Collector,
    _is_index_entry,
    _relevance,
    _should_run_web,
    confidence_cap,
)
from utils.research_numeric_audit import (  # noqa: E402
    check_unverified_in_conclusions,
    sanitize_unverified_numbers,
)
from utils.research_report_validation import enforce_confidence_cap  # noqa: E402
from utils.research_router import build_route, primary_query  # noqa: E402
from utils.research_semantic import extract_constraints  # noqa: E402
from utils.research_sections import run_skeleton  # noqa: E402
from utils.research_task_spec import parse_task_spec, plan_from_task_spec  # noqa: E402

QUESTION = "在 20–25 万价格带给方盒子找空位"


def _item(title, snippet, receipt, as_of, tier="P1", **extra):
    row = {"title": title, "snippet": snippet, "receipt": receipt,
           "as_of": as_of, "tier": tier}
    row.update(extra)
    return row


def fake_runner(tool: str, query: str) -> dict:
    """模拟四类底座返回；无需真实网络/数据库。"""
    if tool == "params" and "是什么车" in query:
        return {"status": "ambiguous", "ambiguous": True,
                "candidates": [{"id": "8757", "name": "方盒子SUV候选池", "brand": "多品牌"}]}
    if tool == "params" and "series_id" in query:
        return {"status": "hit", "items": [
            _item("哈弗猛龙", "车长 4800mm，轴距 2738mm，插混四驱", "RCPT-P-001", "2026-10",
                  "DB", guide_price="16.58万", wheelbase="2738", metric="车长", value="4800"),
            _item("捷途旅行者", "车长 4785mm，轴距 2800mm，增程/燃油", "RCPT-P-002", "2026-10",
                  "DB", guide_price="13.99万", wheelbase="2800", metric="轴距", value="2800"),
        ]}
    if tool == "params":
        return {"status": "hit", "items": [
            _item("坦克300", "指导价 21.99 万元，方盒子硬派 SUV", "RCPT-P-003", "2026-11",
                  "DB", guide_price="21.99万", wheelbase="2750", sales_12m="9.8万",
                  metric="指导价", value="21.99万"),
            _item("方程豹豹5", "指导价 23.98 万元，插混硬派", "RCPT-P-004", "2026-11",
                  "DB", guide_price="23.98万", wheelbase="2800", sales_12m="4.2万",
                  metric="指导价", value="19.99万"),
            _item("哈弗猛龙", "车长 4800mm，轴距 2738mm", "RCPT-P-005", "2026-10",
                  "DB", guide_price="16.58万", wheelbase="2738", sales_12m="6.1万",
                  metric="车长", value="4800"),
        ]}
    if tool == "sales":
        return {"status": "hit", "items": [
            _item("坦克300 近12月销量", "上险 9.8 万辆，月均 8167", "RCPT-S-001", "2026-10",
                  "DB", sales_12m="9.8万", metric="销量", value="9.8万"),
            _item("豹5 近12月销量", "上险 4.2 万辆，月均 3500", "RCPT-S-002", "2026-10",
                  "DB", sales_12m="4.2万", metric="销量", value="4.2万"),
        ]}
    if tool == "kb":
        return {"status": "hit", "items": [
            _item("20万级方盒子SUV车型梳理", "坦克300、豹5、猛龙在列，价格 16-24 万",
                  "RCPT-K-001", "2026-09", "KB", metric="价格带", value="16-24万"),
            _item("阿维塔06T ETC权益方案", "ETC 权益与价格带无关",
                  "RCPT-K-002", "2026-11", "KB"),
        ]}
    if tool == "web":
        return {"status": "hit", "items": [
            _item("2026 方盒子SUV新车型", "20-25万区间新增车型盘点", "RCPT-W-001",
                  "2026-11", "P1", metric="新车型", value="2款"),
        ]}
    return {"status": "empty", "items": []}


def main() -> int:
    outputs: list[str] = []

    def check(name: str, ok: bool, detail: object = "") -> None:
        outputs.append(f"- {'PASS' if ok else 'FAIL'} | {name} | {detail}")

    # ① 骨架验收
    constraints = extract_constraints(QUESTION)
    result = run_skeleton(QUESTION, constraints, fake_runner,
                          claims=[{"metric": "指导价", "value": "18.00万"}])
    validation = result["validation"]
    for item in validation["checks"]:
        check(f"骨架-{item['name']}", bool(item["ok"]), item["value"])
    check("实体消歧走候选+ID重查", bool(result["resolved_entity"].get("resolved_id")),
          result["resolved_entity"].get("resolved_id"))
    check("口径冲突卡已生成", bool(result["conflict_cards"]),
          [card["metric"] for card in result["conflict_cards"]])
    check("自我纠错留痕", bool(result["corrections"]), result["corrections"])

    # ② 索引类过滤
    check("索引类 KB INDEX.md 被识别", _is_index_entry("KB INDEX.md", ""), "KB INDEX.md")
    check("普通文档不误伤", not _is_index_entry("20万级方盒子SUV车型梳理", "正文"), "")

    # ③ off-topic 拦截
    ctx = {"understood": {"constraints": constraints}, "resolved": {"entities": []},
           "slots": [{"id": "price", "layers": ["db", "kb", "web"]}], "collector": Collector()}
    ok, reason = _relevance(ctx, "阿维塔06T ETC权益方案")
    check("off-topic 证据被拦截", not ok, reason)
    ok2, _ = _relevance(ctx, "20-25万 方盒子SUV 坦克300")
    check("相关证据放行", ok2, "")

    # ④ 证据薄时强制联网
    collector = ctx["collector"]
    collector.evidence = [{"layer": "kb", "accepted": True, "slot_ids": ["price"]}]
    ctx["unresolved_required_slots"] = []
    check("薄证据强制联网", _should_run_web(ctx), ctx.get("_cond_reasons"))
    collector.evidence += [{"layer": "db", "accepted": True, "slot_ids": ["price"]} for _ in range(3)]
    check("厚证据可跳过联网", not _should_run_web(ctx), ctx.get("_cond_reasons"))

    # ⑤ 未核实数字移出结论
    body = ("# 结论摘要\n- 20-25万仍有 21万 的空位可打。\n"
            "## 数值复核缺口与待核实\n- 21万：待核实\n")
    audit = {"inconsistent": [{"token": "21万"}]}
    cleaned, moved = sanitize_unverified_numbers(body, audit)
    check("未核实数字移出结论", "21万 的空位" not in cleaned and bool(moved), moved)
    check("待核实小节保留", "21万：待核实" in cleaned, "")
    check("结论区残留会被门禁拦", bool(check_unverified_in_conclusions(body, audit)), "预检")

    # ⑥ 置信度封顶
    check("仅KB置信度上限=低", confidence_cap([{"tier": "KB"}]) == "low", confidence_cap([{"tier": "KB"}]))
    capped, downgraded = enforce_confidence_cap("置信度：高", "low")
    check("高置信被压到低", capped == "置信度：低" and downgraded == 1, capped)

    # ⑦ 能力路由
    route = build_route([{"id": "price", "layers": ["db", "kb", "web"]}],
                        constraints, {"entities": []})
    roles = {candidate["role"] for candidate in route}
    check("路由含参数/价格/销量", {"params", "price", "sales"} <= roles, sorted(roles))
    check("路由查询词具体", bool(primary_query(constraints, QUESTION)), primary_query(constraints, QUESTION))

    # ⑧ 计划最小完备性
    task_spec = parse_task_spec(QUESTION, constraints, {"entities": []})
    plan = plan_from_task_spec(task_spec, constraints)
    check("计划 sub_questions≥4", len(plan["sub_questions"]) >= 4, len(plan["sub_questions"]))
    check("计划每步标底座", all(step.get("bases") for step in result["plan"]["steps"]),
          len(result["plan"]["steps"]))

    passed = all("| FAIL |" not in line for line in outputs) and validation["passed"]
    report = ["# 取证层修复离线回放报告", "",
              f"问题：{QUESTION}", "",
              "## 检查项", "", *outputs, "",
              "## 结论", "",
              f"- 总体：{'通过' if passed else '未通过'}",
              f"- 阶段数：{len(result['phases'])}；"
              f"内联来源率：{result['inline_source_rate']}；"
              f"冲突卡：{len(result['conflict_cards'])}；纠错：{len(result['corrections'])}"]
    out_dir = ROOT / "outputs" / "MKT-002" / "20261207-evidence-fixes"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text("\n".join(report), encoding="utf-8")
    (out_dir / "manifest.json").write_text(json.dumps({
        "purpose": "取证层修复离线回放：骨架验收 + 五项门禁",
        "generated_by": "scripts/research_sections_replay.py",
        "no_network": True, "no_model": True, "passed": passed,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(outputs))
    print(f"\nPASSED={passed} -> {out_dir / 'report.md'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
