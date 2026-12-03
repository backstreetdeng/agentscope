"""Local retrospective oil/sales association, not causal or predictive validation.

Reads existing verified-arithmetic snapshots without modifying source data.
Writes only an internal summary in a unique CHRONOS-003 evidence directory.
Does not select a winning lag or change any model, forecast or API.
"""
from pathlib import Path
import json
import math
from statistics import correlation
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from integrations.chronos2_data import read_workbook
    from integrations.chronos2_forecast import next_month
    from integrations.gd_oil import load
    workbook = read_workbook()
    sales = dict(workbook.series('广东', '插电式混合动力'))
    oil = load()
    prices = {r['period']: r['value'] for r in oil['monthly']}
    rows = []
    for lag in (0, 1, 3):
        pairs = []
        months = []
        for month, value in sorted(sales.items()):
            old_sales = sales.get(next_month(month, -12))
            xmonth = next_month(month, -lag)
            price, old_price = prices.get(xmonth), prices.get(next_month(xmonth, -12))
            if old_sales is None or old_sales <= 0 or price is None or old_price is None or old_price <= 0:
                continue
            pairs.append((price / old_price - 1, value / old_sales - 1))
            months.append(month)
        coefficient = correlation([p[0] for p in pairs], [p[1] for p in pairs])
        assert len(pairs) >= 24 and math.isfinite(coefficient)
        rows.append(dict(lag_months=lag, observations=len(pairs), start=months[0],
                         end=months[-1], pearson_yoy=coefficient))
    report = dict(status='completed_descriptive_only', source_sha256=workbook.source_hash,
                  oil_hashes=oil['hashes'], region='广东', energy='插电式混合动力（含增程）',
                  calculation='油价同比变化与销量同比变化Pearson相关；滞后0/1/3月预先列举，不选优、不调参。',
                  rows=rows, external_calls=False, causal_claim_allowed=False,
                  predictive_improvement_proven=False, historical_vintage_verified=False,
                  limitations=['同一历史窗口的事后描述，不是独立留出或预测增益证明。',
                               '同比处理不消除价格、政策、供给和其他共同因素混杂。',
                               '不能把相关方向或量级解释为每元油价导致多少辆销量变化。',
                               '当前快照不证明历史当时可用版本，不输入严格历史时点模型。'],
                  rebuild='../Scripts/python.exe -B scripts/analyze_oil_relationship.py',
                  retention='内部研究证据，非对外精度宣传；清理前确认引用。')
    out = ROOT / 'outputs' / 'chronos-003' / ('oil-relationship-' + uuid4().hex)
    out.mkdir(parents=True)
    (out / 'manifest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    print(str(out / 'manifest.json'))
    for row in rows:
        print(f"lag={row['lag_months']} n={row['observations']} r={row['pearson_yoy']:.4f}")


if __name__ == '__main__':
    main()
