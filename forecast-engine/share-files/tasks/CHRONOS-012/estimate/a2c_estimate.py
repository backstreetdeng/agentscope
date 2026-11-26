# -*- coding: utf-8 -*-
"""CHRONOS-012 A2c 指数化合成控制（只读，不写库）。判据见 outputs/A2c_protocol.md"""
import json
import os
import numpy as np
import pandas as pd
from scipy.optimize import minimize

HERE = os.path.dirname(os.path.abspath(__file__))
TASK = os.path.abspath(os.path.join(HERE, '..'))
ENGINE = os.path.abspath(os.path.join(TASK, '..', '..', '..'))
OUT = os.path.join(TASK, 'outputs')

P = pd.read_csv(os.path.join(ENGINE, 'data', 'province_monthly_real.csv'))
P['ym'] = pd.PeriodIndex(P['ym'], freq='M')
P['total'] = P[['bev', 'phev', 'hev', 'ice']].sum(axis=1)


def months(a, b):
    return list(pd.period_range(a, b, freq='M'))


RESTRICTED = ['北京', '上海', '天津', '浙江', '海南', '贵州']
donors = sorted([p for p in P['province'].unique() if p != '广东' and p not in RESTRICTED])
wide = P.pivot(index='ym', columns='province', values='total').astype(float)
base = wide.loc['2016-01':'2018-12'].mean()
idx = np.log(wide / base)          # 指数化：除以自身 2016-2018 均值
pre = months('2016-01', '2019-05')
post = months('2019-06', '2019-12')
allm = months('2016-01', '2019-12')


def fit_w(X0, x1):
    k = X0.shape[1]

    def obj(w):
        return float(np.sum((X0 @ w - x1) ** 2))
    r = minimize(obj, np.ones(k) / k, method='SLSQP', bounds=[(0.0, 1.0)] * k,
                 constraints=[{'type': 'eq', 'fun': lambda w: float(w.sum() - 1.0)}],
                 options={'maxiter': 800, 'ftol': 1e-14})
    return r.x


def scm(pool, unit):
    w = fit_w(idx.loc[pre, pool].values, idx.loc[pre, unit].values)
    gap = idx.loc[allm, unit].values - idx.loc[allm, pool].values @ w
    s = pd.Series(gap, index=allm)
    rp = float(np.sqrt(np.mean(s.loc[pre].values ** 2)))
    rq = float(np.sqrt(np.mean(s.loc[post].values ** 2)))
    return {'unit': unit, 'w': w, 'pool': pool, 'rmse_pre': rp, 'rmse_post': rq,
            'ratio': rq / rp if rp > 0 else np.inf, 'effect': float(s.loc[post].mean()),
            'gap_post': s.loc[post].tolist()}


main = scm(donors, '广东')
out = {'main': {k: main[k] for k in ('rmse_pre', 'rmse_post', 'ratio', 'effect')},
       'weights': [{'province': donors[j], 'w': float(main['w'][j])}
                   for j in np.argsort(-main['w']) if main['w'][j] > 0.005],
       'gap_post': [{'ym': str(m), 'gap': float(g)} for m, g in zip(post, main['gap_post'])]}

plac = []
for u in donors:
    r = scm([p for p in donors if p != u], u)
    plac.append({'unit': u, 'ratio': r['ratio'], 'rmse_pre': r['rmse_pre'], 'effect': r['effect']})
ratios = np.array([p['ratio'] for p in plac])
rank = int(1 + np.sum(ratios >= main['ratio']))
pval = rank / (1 + len(donors))
out['placebo'] = {'n': len(plac), 'p': float(pval), 'rank': rank,
                  'median_ratio': float(np.median(ratios)),
                  'top5': sorted(plac, key=lambda x: -x['ratio'])[:5]}

r1 = scm([p for p in donors if p not in ('江苏', '浙江', '山东')], '广东')
out['R1_no_top3'] = {'effect': r1['effect'], 'rmse_pre': r1['rmse_pre']}
g = pd.Series(main['gap_post'], index=post)
out['R2_drop_2019_06'] = {'effect': float(g.drop(pd.Period('2019-06', 'M')).mean())}
out['R3_drop_jun_jul'] = {'effect': float(g.drop([pd.Period('2019-06', 'M'),
                                                  pd.Period('2019-07', 'M')]).mean())}

f1 = abs(main['effect']) >= 0.015
f2 = main['rmse_pre'] <= 0.04
f3 = pval < 0.10 and rank <= 2
f4 = len({np.sign(main['effect']), np.sign(r1['effect']),
          np.sign(out['R2_drop_2019_06']['effect']), np.sign(out['R3_drop_jun_jul']['effect'])}) == 1
out['gates'] = {'F1_amplitude': bool(f1), 'F2_fit': bool(f2), 'F3_placebo': bool(f3),
                'F4_robust': bool(f4), 'F5_attribution': False,
                'pre_rmse': main['rmse_pre'], 'placebo_p': float(pval), 'rank': rank}
if not (f2 and f3 and f4):
    out['verdict'] = 'no'
elif f1:
    out['verdict'] = 'conditional'
else:
    out['verdict'] = 'conditional（情景）'

with open(os.path.join(OUT, 'A2c_estimates.json'), 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2, default=str)

print(f"A2c 主效应={main['effect']:+.4f}  pre_RMSE={main['rmse_pre']:.4f}  "
      f"post_RMSE={main['rmse_post']:.4f}  ratio={main['ratio']:.2f}")
print('权重:', [(w['province'], round(w['w'], 3)) for w in out['weights'][:8]])
print(f"安慰剂: p={pval:.4f} rank={rank}/{len(donors)+1} median_ratio={out['placebo']['median_ratio']:.2f}")
print('安慰剂前5:', [(x['unit'], round(x['ratio'], 2), round(x['effect'], 3)) for x in out['placebo']['top5']])
print(f"R1={r1['effect']:+.4f} R2={out['R2_drop_2019_06']['effect']:+.4f} "
      f"R3={out['R3_drop_jun_jul']['effect']:+.4f}")
print('gates:', out['gates'])
print('>>> verdict:', out['verdict'])
