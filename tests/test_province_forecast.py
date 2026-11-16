import unittest

from integrations.province_forecast import province_shares


class ProvinceSharesTest(unittest.TestCase):
    def test_shares_add_up_to_national(self):
        data = province_shares(20133100)
        self.assertEqual(data['province_count'], 31)
        self.assertEqual(len(data['rows']), 31)
        self.assertAlmostEqual(sum(row['share_pct'] for row in data['rows']), 100.0, delta=0.5)
        self.assertEqual(sum(row['forecast_p50'] for row in data['rows']), 20133100)
        self.assertEqual(data['forecast_total'], 20133100)
        self.assertEqual(data['rows'][0]['province'], '广东')

    def test_rejects_non_positive_national(self):
        with self.assertRaises(ValueError):
            province_shares(0)


if __name__ == '__main__':
    unittest.main()
