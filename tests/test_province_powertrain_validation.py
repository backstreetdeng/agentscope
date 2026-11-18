# -*- coding: utf-8 -*-
"""CHRONOS-005 T001：七列验收脚本（合成 fixture，不依赖业务文件）。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from scripts import validate_province_powertrain_file as validator  # noqa: E402

ENERGIES = ("纯电动", "插电式混合动力", "常规混合动力", "传统燃料")
KINDS = dict(zip(ENERGIES, ("bev", "phev", "hev", "ice")))
_CACHE = {}


def months(count):
    return validator._month_grid(validator.START_YM, "2026-09")[:count]


def fixture(count=3):
    key = ("frame", count)
    if key not in _CACHE:
        rows = []
        for mi, ym in enumerate(months(count)):
            year, month = ym.split("-")
            for pi, province in enumerate(validator.load_provinces()):
                for ei, energy in enumerate(ENERGIES):
                    rows.append({"年": int(year), "月": int(month), "省份": province,
                                 "新能源类型": energy, "进口国产": "国产",
                                 "车型系别": "系别%d" % (ei % 3),
                                 "数量": (pi + 1) * 10 + (ei + 1) + mi % 7})
        _CACHE[key] = pd.DataFrame(rows)
    return _CACHE[key].copy()


def national(frame):
    known = frame[frame["新能源类型"].isin(KINDS)].copy()
    known["kind"] = known["新能源类型"].map(KINDS)
    known["ym"] = (known["年"].astype(str) + "-"
                   + known["月"].astype(str).str.zfill(2))
    pivot = known.groupby(["ym", "kind"])["数量"].sum().unstack("kind")
    pivot["total"] = pivot[list(KINDS.values())].sum(axis=1)
    return pivot


def check(report, name):
    return next(item for item in report["checks"] if item["name"] == name)


class ProvincePowertrainValidationTests(unittest.TestCase):
    def test_valid_grid_passes(self):
        frame = fixture()
        report = validator.validate(frame, national=national(frame))
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["summary"]["months"], 3)
        self.assertEqual(report["summary"]["province_count"], 31)
        self.assertEqual(report["summary"]["missing_combinations"], 0)
        self.assertEqual(report["summary"]["month_end"], "2012-03")

    def test_full_history_window_passes(self):
        count = len(validator._month_grid(validator.START_YM, "2026-09"))
        frame = fixture(count)
        report = validator.validate(frame, national=national(frame))
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["summary"]["months"], 177)

    def test_missing_column_fails(self):
        report = validator.validate(fixture().drop(columns=["数量"]),
                                    national=national(fixture()))
        self.assertEqual(report["status"], "fail")
        self.assertIn("数量", check(report, "columns")["details"])

    def test_missing_month_fails(self):
        frame = fixture()
        frame = frame[~((frame["年"] == 2012) & (frame["月"] == 2))]
        report = validator.validate(frame, national=national(fixture()))
        self.assertEqual(report["status"], "fail")
        self.assertIn("2012-02", check(report, "months")["details"])

    def test_total_mismatch_fails_with_ym(self):
        frame = fixture()
        frame.loc[0, "数量"] += 5
        report = validator.validate(frame, national=national(fixture()))
        self.assertEqual(report["status"], "fail")
        detail = check(report, "national_totals")["details"][0]
        self.assertEqual(detail["ym"], "2012-01")
        self.assertEqual(detail["diff"], 5.0)

    def test_duplicate_rows_fail(self):
        frame = fixture()
        frame = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
        report = validator.validate(frame, national=national(fixture()))
        self.assertEqual(report["status"], "fail")
        self.assertEqual(check(report, "duplicates")["status"], "fail")

    def test_unknown_origin_fails(self):
        frame = fixture()
        frame.loc[0, "进口国产"] = "合资"
        report = validator.validate(frame, national=national(fixture()))
        self.assertEqual(report["status"], "fail")
        self.assertIn("合资", check(report, "origin_enum")["details"])

    def test_segment_window_ignores_history(self):
        frame = fixture()
        report = validator.validate(frame, national=national(frame), start_ym="2012-02")
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["summary"]["months"], 2)
        self.assertEqual(report["summary"]["month_start"], "2012-02")

    def test_cli_pass_and_fail(self):
        frame = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            input_csv = tmp / "seven.csv"
            national_csv = tmp / "national.csv"
            report_path = tmp / "report.json"
            frame.to_csv(input_csv, index=False, encoding="utf-8-sig")
            national(frame).to_csv(national_csv, encoding="utf-8-sig")
            code = validator.main(["--input", str(input_csv), "--national", str(national_csv),
                                   "--json-out", str(report_path)])
            self.assertEqual(code, 0)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "pass")
            self.assertEqual(len(report["sha256"]), 64)

            broken = frame[~((frame["年"] == 2012) & (frame["月"] == 2))]
            broken.to_csv(input_csv, index=False, encoding="utf-8-sig")
            self.assertEqual(validator.main(["--input", str(input_csv),
                                             "--national", str(national_csv)]), 2)

    def test_missing_input_exits_three(self):
        self.assertEqual(validator.main([]), 3)
        self.assertEqual(validator.main(["--input", "no-such-file.csv"]), 3)


if __name__ == "__main__":
    unittest.main()
