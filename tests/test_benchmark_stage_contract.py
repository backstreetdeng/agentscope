"""阶段契约注册表：契约字段、前置/产物校验与 CLI 输出（离线，不调模型）。"""
from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from utils import benchmark_stage_cli as cli
from utils.benchmark_stage_contract import (
    CONTRACT_VERSION,
    ContractError,
    all_contracts,
    check_inputs,
    check_outputs,
    contract_for,
    contracts_document,
)


class ContractLookupTests(unittest.TestCase):
    def test_stage_label_maps_to_contract(self) -> None:
        contract = contract_for("board:price")
        self.assertEqual(contract.stage_id, "s4")
        self.assertEqual(contract.parallel_key, "board")
        self.assertEqual(
            contract.produces,
            ("outputs/stage-board-price.json", "outputs/board-runs/price/benchmark-dag.json"),
        )

    def test_stage_code_is_accepted_as_alias(self) -> None:
        self.assertEqual(contract_for("s5").name, contract_for("evidence").name)

    def test_unknown_stage_is_rejected(self) -> None:
        with self.assertRaises(ContractError):
            contract_for("board:")
        with self.assertRaises(ContractError):
            contract_for("s11")

    def test_contract_carries_failure_policy_and_budget(self) -> None:
        contract = contract_for("parse")
        self.assertEqual(contract.failure_policy, "fallback")
        self.assertGreater(contract.token_budget, 0)
        self.assertGreater(contract.timeout_seconds, 0)
        self.assertFalse(contract.human_intervention)

    def test_validate_stage_allows_human_intervention(self) -> None:
        contract = contract_for("validate")
        self.assertTrue(contract.human_intervention)
        self.assertEqual(contract.failure_policy, "abort")


class ContractsDocumentTests(unittest.TestCase):
    def test_document_covers_nine_stages_and_is_json_ready(self) -> None:
        doc = contracts_document()
        self.assertEqual(doc["version"], CONTRACT_VERSION)
        stages = {item["stage_id"] for item in doc["contracts"]}
        self.assertEqual(stages, {f"s{index}" for index in range(1, 10)})
        json.dumps(doc, ensure_ascii=False)

    def test_every_contract_declares_inputs_and_outputs(self) -> None:
        for contract in all_contracts():
            self.assertTrue(contract.requires, contract.stage_id)
            self.assertTrue(contract.criteria, contract.stage_id)
            if contract.parallel_key in {"board", "report"}:
                # s4/s7 是并行容器，产物随板块/章节展开（board:<key>、report:<part>）。
                self.assertEqual(contract.produces, ())
            else:
                self.assertTrue(contract.produces, contract.stage_id)


class ContractCheckTests(unittest.TestCase):
    def test_check_inputs_lists_missing_upstream(self) -> None:
        with TemporaryDirectory() as tmp:
            missing = check_inputs("validate", Path(tmp))
        self.assertIn("outputs/benchmark-report.md", missing)
        self.assertIn("outputs/benchmark-matrix.json", missing)

    def test_check_inputs_passes_when_upstream_exists(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "outputs").mkdir()
            (root / "outputs" / "benchmark-report.md").write_text("# 报告\n", encoding="utf-8")
            (root / "outputs" / "benchmark-matrix.json").write_text("{}", encoding="utf-8")
            self.assertEqual(check_inputs("validate", root), [])

    def test_check_outputs_ignores_missing_only(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "outputs").mkdir()
            self.assertEqual(check_outputs("plan", root), ["outputs/boards.json"])
            (root / "outputs" / "boards.json").write_text("{}", encoding="utf-8")
            self.assertEqual(check_outputs("plan", root), [])

    def test_report_contract_accepts_chapter_output(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "working" / "report-parts").mkdir(parents=True)
            part = root / "working" / "report-parts" / "02-结论先行.md"
            part.write_text("正文\n", encoding="utf-8")
            contract = contract_for("report:02-结论先行")
            self.assertEqual(contract.stage_id, "s7")
            self.assertIn("working/report-parts/02-结论先行.md", contract.produces)
            self.assertEqual(check_outputs("report:02-结论先行", root), [])


class ContractCliTests(unittest.TestCase):
    def test_cli_contract_command_prints_json_without_run(self) -> None:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["contract", "--json"])
        self.assertEqual(code, 0)
        doc = json.loads(buffer.getvalue())
        self.assertEqual(doc["version"], CONTRACT_VERSION)
        self.assertEqual(len(doc["contracts"]), 9)


if __name__ == "__main__":
    unittest.main()
