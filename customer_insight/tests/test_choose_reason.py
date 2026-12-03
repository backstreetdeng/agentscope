"""单测：战胜原因矩阵（Q3_23）与权威题号标记（不连数据库）。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from customer_insight.insight_service import InsightService  # noqa: E402
from customer_insight.quant_service import authoritative_label  # noqa: E402


class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._conn.sqls.append((sql, params))
        self._rows = self._conn.handler(sql, params)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self, handler):
        self.handler = handler
        self.sqls = []

    def cursor(self, cursor_factory=None):
        return _FakeCursor(self)

    def close(self):
        pass


def _service_with(handler):
    conn = _FakeConn(handler)
    svc = InsightService()
    svc._connect = lambda: conn
    return svc, conn


def _q323_handler(total, rows):
    def handler(sql, params):
        if "count(*) AS n" in sql:
            return [{"n": total}]
        if "Q3_23__" in sql and "GROUP BY" in sql:
            return [
                {"question_id": qid, "question_text": text, "cnt": cnt}
                for qid, text, cnt in rows
            ]
        return []

    return handler


class TestChooseReasonMatrix(unittest.TestCase):
    def test_returns_q323_items_with_rates_and_isolated_metric(self):
        svc, _ = _service_with(
            _q323_handler(
                547,
                [
                    ("Q3_23__3", "Q3_23__3 动力性", 412),
                    ("Q3_23__10", "Q3_23__10 购车价格", 301),
                ],
            )
        )
        result = svc.choose_reason_matrix("purchase_model", "唐L")

        self.assertEqual(result["sample_count"], 547)
        self.assertEqual(result["question_prefix"], "Q3_23__")
        self.assertIn("Q3_13", result["note"])
        self.assertEqual(
            [item["question_id"] for item in result["items"]],
            ["Q3_23__3", "Q3_23__10"],
        )
        # 选项文案去掉题号前缀，比例按群体总样本口径
        self.assertEqual(result["items"][0]["option"], "动力性")
        self.assertEqual(result["items"][0]["choose_rate"], round(412 / 547, 4))
        self.assertEqual(result["items"][1]["option"], "购车价格")

    def test_cross_filter_expands_aggregate_purchase_type(self):
        svc, conn = _service_with(
            _q323_handler(320, [("Q3_23__1", "Q3_23__1 安全性", 201)])
        )
        available = ["首购", "换购，本人名下上一辆车卖掉了", "增购，增购一辆车"]
        with mock.patch(
            "customer_insight.insight_service.distinct_values",
            return_value=available,
        ):
            result = svc.choose_reason_matrix("purchase_type", "增换购")

        self.assertEqual(
            result["expanded_values"],
            ["换购，本人名下上一辆车卖掉了", "增购，增购一辆车"],
        )
        self.assertEqual(result["sample_count"], 320)
        # 交叉过滤条件必须用展开后的真实枚举，而不是聚合词本身
        count_params = next(p for sql, p in conn.sqls if "count(*) AS n" in sql)
        self.assertEqual(count_params[0], result["expanded_values"])
        self.assertNotIn("增换购", result["expanded_values"])

    def test_unknown_group_value_returns_empty_with_hint(self):
        svc, _ = _service_with(_q323_handler(0, []))
        available = ["首购", "换购", "增购"]
        with mock.patch(
            "customer_insight.insight_service.distinct_values",
            return_value=available,
        ):
            result = svc.choose_reason_matrix("purchase_type", "试驾车")

        self.assertEqual(result["sample_count"], 0)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["question_prefix"], "Q3_23__")
        self.assertEqual(result["available_values"], available)
        self.assertIn("试驾车", result["hint"])


class TestAuthoritativeLabel(unittest.TestCase):
    def test_labels_four_authoritative_groups_and_keeps_config_prefix_first(self):
        self.assertIn("具体配置项", authoritative_label("Q3_13_1__27"))
        self.assertIn("购车关注", authoritative_label("Q3_13__14"))
        self.assertIn("战胜原因", authoritative_label("Q3_23__16"))
        self.assertIn("满意度", authoritative_label("Q5_2__5"))
        self.assertEqual(authoritative_label("Q1_1"), "")
        self.assertEqual(authoritative_label("Q29"), "")


if __name__ == "__main__":
    unittest.main()
