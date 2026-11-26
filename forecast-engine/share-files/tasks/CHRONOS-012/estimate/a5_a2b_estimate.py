# -*- coding: utf-8 -*-
"""
CHRONOS-012 A5 / A2b 估计（只读，不写库）
A5  2015-10 购置税减半：ITS + 2017/2019 安慰剂 + 分段回归
A2b 2019-06 广深增配：合成控制 + in-space 安慰剂
判据见 outputs/A5_A2b_protocol.md（跑数前冻结）
"""
import json
import os
import numpy as np
import pandas as pd
from scipy import stats
from scipy.optimize import minimize

HERE = os.path.dirname(os.path.abspath(__file__))
TASK = os.path.abspath(os.path.join(HERE, '..'))
ENGINE = os.path.abspath(os.path.join(TASK, '..', '..', '..'))
OUT = os.path.join(TASK, 'outputs')

RETAIL = pd.read_csv(os.path.join(ENGINE, 'data', 'retail_monthly.csv'))
PROV = pd.read_csv(os.path.join(ENGINE, 'data', 'province_monthly_real.csv'))
RETAIL['ym'] = pd.PeriodIndex(RETAIL['ym'], freq='M')
PROV['ym'] = pd.PeriodIndex(PROV['ym'], freq='M')
RETAIL = RETAIL.sort_values('ym').reset_index(drop=True)
PROV['total'] = PROV[['bev', 'phev', 'hev', 'ice']].sum(axis=1)


def ols_fit(y, X):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    return beta, y - X @ beta, np.linalg.pinv(X.T @ X)


def months(a, b):
    return list(pd.period_range(a, b, freq='M'))


def its_spec(ms, t0):
    cols = [np.ones(len(ms))]
    for mm in range(2, 13):
        cols.append(np.array([1.0 if x.month == mm else 0.0 for x in ms]))
    cols.append(np.array([float((x - t0).n) for x in ms]))
    return np.column_stack(cols)


# ================================================================ A5
def a5():
    d = RETAIL.set_index('ym')
    y_all = np.log(d['ice'].astype(float))
    t0 = pd.Period('2012-01', 'M')

    def its(ea, eb, fa, fb):
        ems, fms = months(ea, eb), months(fa, fb)
        y = y_all.loc[ems].values
        X = its_spec(ems, t0)
        beta, u, xtx = ols_fit(y, X)
        n, k = X.shape
        s2 = float(u @ u / (n - k))
        Xf = its_spec(fms, t0)
        act = y_all.loc[fms].values
        err = act - Xf @ beta
        xbar = Xf.mean(axis=0)
        se = float(np.sqrt(s2 * (1.0 / len(fms) + float(xbar @ xtx @ xbar))))
        eff = float(err.mean())
        tc = stats.t.ppf(0.975, n - k)
        return {'est': f'{ea}~{eb}', 'fc': f'{fa}~{fb}', 'n_est': n, 'n_fc': len(fms),
                'beta': eff, 'se': se, 'ci': [eff - tc * se, eff + tc * se], 't': eff / se,
                'df': int(n - k), 'rmse': float(np.sqrt(s2)),
                'detail': [{'ym': str(m), 'actual': float(a), 'pred': float(p)}
                           for m, a, p in zip(fms, act, Xf @ beta)]}

    out = {}
    out['main'] = its('2012-01', '2015-09', '2015-10', '2016-12')
    out['placebo_2017'] = its('2012-01', '2017-09', '2017-10', '2018-12')
    out['placebo_2019'] = its('2012-01', '2019-09', '2019-10', '2020-01')

    # R1 去抢装月
    det = [x for x in out['main']['detail'] if x['ym'] not in ('2015-12', '2016-12')]
    errs = np.array([x['actual'] - x['pred'] for x in det])
    out['R1_drop_dec'] = {'beta': float(errs.mean()), 'n': len(errs),
                          'drop': ['2015-12', '2016-12']}
    # R2 估计窗 2013 起
    out['R2_start2013'] = its('2013-01', '2015-09', '2015-10', '2016-12')

    # R3 分段回归（水平位移 + 到期后回落），样本 2012-01~2017-12
    ms = months('2012-01', '2017-12')
    y = y_all.loc[ms].values
    X = its_spec(ms, t0)
    p1 = np.array([1.0 if pd.Period('2015-10', 'M') <= m <= pd.Period('2016-12', 'M') else 0.0 for m in ms])
    p2 = np.array([1.0 if m >= pd.Period('2017-01', 'M') else 0.0 for m in ms])
    X2 = np.column_stack([X, p1, p2])
    beta2, u2, xtx2 = ols_fit(y, X2)
    n2, k2 = X2.shape
    s22 = float(u2 @ u2 / (n2 - k2))
    se2 = float(np.sqrt(s22 * np.linalg.pinv(X2.T @ X2)[-2, -2]))
    tc2 = stats.t.ppf(0.975, n2 - k2)
    out['R3_segmented'] = {'level_2015_10': float(beta2[-2]),
                           'se': se2, 'ci': [float(beta2[-2] - tc2 * se2), float(beta2[-2] + tc2 * se2)],
                           'level_2017_01': float(beta2[-1]), 'n': n2}

    # 判定
    m = out['main']
    f1 = abs(m['beta']) >= 0.05
    f2 = abs(out['placebo_2017']['t']) < 2 and abs(out['placebo_2019']['t']) < 2
    ci = m['ci']
    f3 = (ci[0] > 0 or ci[1] < 0) and (ci[1] - ci[0]) <= 2 * abs(m['beta'])
    signs = {np.sign(m['beta']), np.sign(out['R1_drop_dec']['beta']),
             np.sign(out['R2_start2013']['beta']), np.sign(out['R3_segmented']['level_2015_10'])}
    ratio = out['R3_segmented']['level_2015_10'] / m['beta'] if m['beta'] else np.nan
    f4 = len(signs) == 1 and 0.5 <= ratio <= 1.5
    out['gates'] = {'F1_amplitude': bool(f1), 'F2_placebo': bool(f2), 'F3_precision': bool(f3),
                    'F4_robust': bool(f4), 'F5_attribution': False,
                    'placebo_t_2017': out['placebo_2017']['t'],
                    'placebo_t_2019': out['placebo_2019']['t'],
                    'seg_ratio': float(ratio)}
    if not f2:
        out['verdict'] = 'no'
    elif f1 and f3 and f4:
        out['verdict'] = 'conditional'
    elif f3 and f4:
        out['verdict'] = 'conditional（情景）'
    else:
        out['verdict'] = 'no'

    # 迁移到 2022-06（算法先写死，仅条件执行）
    eta = m['beta'] / (-0.041)
    out['transfer_2022'] = {'eta_from_2015': float(eta), 'dlog_price': -0.041,
                            'effect_2022': float(m['beta']),
                            'ci_2022': m['ci'], 'label': '迁移（未标定）',
                            'caveat': '2015 NEV 占比<2%，2022 约 25%，弹性不必然同构；只作情景，不进 base'}
    return out


# ================================================================ A2b
def a2b():
    RESTRICTED = ['北京', '上海', '天津', '浙江', '海南', '贵州']
    donors = sorted([p for p in PROV['province'].unique() if p != '广东' and p not in RESTRICTED])
    wide = PROV.pivot(index='ym', columns='province', values='total').astype(float)
    lw = np.log(wide)
    pre = months('2016-01', '2019-05')
    post = months('2019-06', '2019-12')
    y1 = lw.loc[pre, '广东'].values

    def fit_w(X0, x1):
        k = X0.shape[1]

        def obj(w):
            return float(np.sum((X0 @ w - x1) ** 2))
        cons = [{'type': 'eq', 'fun': lambda w: float(w.sum() - 1.0)}]
        r = minimize(obj, np.ones(k) / k, method='SLSQP', bounds=[(0.0, 1.0)] * k,
                     constraints=cons, options={'maxiter': 800, 'ftol': 1e-14})
        return r.x

    def scm(pool, unit):
        X0 = lw.loc[pre, pool].values
        w = fit_w(X0, lw.loc[pre, unit].values)
        synth = lw.loc[months('2016-01', '2019-12'), pool].values @ w
        actual = lw.loc[months('2016-01', '2019-12'), unit].values
        gap = actual - synth
        gap_s = pd.Series(gap, index=months('2016-01', '2019-12'))
        gpre = gap_s.loc[pre].values
        gpost = gap_s.loc[post].values
        rmse_pre = float(np.sqrt(np.mean(gpre ** 2)))
        rmse_post = float(np.sqrt(np.mean(gpost ** 2)))
        return {'unit': unit, 'w': w, 'pool': pool, 'rmse_pre': rmse_pre,
                'rmse_post': rmse_post, 'ratio': rmse_post / rmse_pre if rmse_pre > 0 else np.inf,
                'effect': float(gpost.mean()),
                'gap_pre': gpre.tolist(), 'gap_post': gpost.tolist(), 'gap_all': gap.tolist()}

    main = scm(donors, '广东')
    order = np.argsort(-main['w'])
    out = {'main': {k: main[k] for k in ('unit', 'rmse_pre', 'rmse_post', 'ratio', 'effect')},
           'weights': [{'province': donors[j], 'w': float(main['w'][j])} for j in order if main['w'][j] > 0.005],
           'gap_post': [{'ym': str(m), 'gap': float(g)} for m, g in zip(post, main['gap_post'])],
           'gap_pre_last12': [{'ym': str(m), 'gap': float(g)} for m, g in
                              zip(pre[-12:], main['gap_pre'][-12:])]}

    # in-space placebo
    plac = []
    for u in donors:
        pool = [p for p in donors if p != u]
        r = scm(pool, u)
        plac.append({'unit': u, 'ratio': r['ratio'], 'rmse_pre': r['rmse_pre'],
                     'rmse_post': r['rmse_post'], 'effect': r['effect']})
    ratios = np.array([p['ratio'] for p in plac])
    rank = int(1 + np.sum(ratios >= main['ratio']))
    pval = rank / (1 + len(donors))
    out['placebo'] = {'n': len(plac), 'p': float(pval), 'rank': rank,
                      'median_ratio': float(np.median(ratios)),
                      'q90_ratio': float(np.quantile(ratios, 0.90)),
                      'top5': sorted(plac, key=lambda x: -x['ratio'])[:5]}

    # 稳健
    pool_no3 = [p for p in donors if p not in ('江苏', '浙江', '山东')]
    r1 = scm(pool_no3, '广东')
    out['R1_no_top3'] = {'effect': r1['effect'], 'rmse_pre': r1['rmse_pre'], 'ratio': r1['ratio']}
    gpost = pd.Series(main['gap_post'], index=post)
    out['R2_drop_2019_06'] = {'effect': float(gpost.drop(pd.Period('2019-06', 'M')).mean())}
    out['R3_drop_jun_jul'] = {'effect': float(gpost.drop([pd.Period('2019-06', 'M'),
                                                          pd.Period('2019-07', 'M')]).mean())}

    f1 = abs(main['effect']) >= 0.015
    f2 = main['rmse_pre'] <= 0.04
    f3 = pval < 0.10 and rank <= 2
    f4 = (np.sign(main['effect']) == np.sign(out['R1_no_top3']['effect'])
          == np.sign(out['R2_drop_2019_06']['effect'])
          == np.sign(out['R3_drop_jun_jul']['effect']))
    out['gates'] = {'F1_amplitude': bool(f1), 'F2_fit': bool(f2), 'F3_placebo': bool(f3),
                    'F4_robust': bool(f4), 'F5_attribution': False,
                    'pre_rmse': main['rmse_pre'], 'placebo_p': float(pval), 'rank': rank}
    if not (f2 and f3 and f4):
        out['verdict'] = 'no'
    elif f1:
        out['verdict'] = 'conditional'
    else:
        out['verdict'] = 'conditional（情景）'
    return out


if __name__ == '__main__':
    res = {'A5': a5(), 'A2b': a2b()}
    with open(os.path.join(OUT, 'A5_A2b_estimates.json'), 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=2, default=str)

    a = res['A5']
    print('=' * 72)
    print('A5 2015-10 购置税减半（ITS）')
    m = a['main']
    print(f"  main: beta={m['beta']:+.4f} se={m['se']:.4f} CI=[{m['ci'][0]:+.4f},{m['ci'][1]:+.4f}] "
          f"t={m['t']:+.2f} rmse={m['rmse']:.4f} n_est={m['n_est']} n_fc={m['n_fc']}")
    print(f"  placebo 2017: {a['placebo_2017']['beta']:+.4f} t={a['placebo_2017']['t']:+.2f}   "
          f"placebo 2019: {a['placebo_2019']['beta']:+.4f} t={a['placebo_2019']['t']:+.2f}")
    print(f"  R1(drop Dec)={a['R1_drop_dec']['beta']:+.4f}  R2(2013起)={a['R2_start2013']['beta']:+.4f}  "
          f"R3(segmented)={a['R3_segmented']['level_2015_10']:+.4f} (se={a['R3_segmented']['se']:.4f})")
    print(f"  transfer2022: eta={a['transfer_2022']['eta_from_2015']:+.2f} effect={a['transfer_2022']['effect_2022']:+.3f}")
    print(f"  gates: {a['gates']}")
    print(f"  >>> A5 verdict: {a['verdict']}")

    b = res['A2b']
    print('=' * 72)
    print('A2b 2019-06 广深增配（合成控制）')
    print(f"  main: effect={b['main']['effect']:+.4f} pre_rmse={b['main']['rmse_pre']:.4f} "
          f"post_rmse={b['main']['rmse_post']:.4f} ratio={b['main']['ratio']:.2f}")
    print('  weights>0.5%:', [(w['province'], round(w['w'], 3)) for w in b['weights'][:8]])
    print(f"  placebo: p={b['placebo']['p']:.4f} rank={b['placebo']['rank']}/{b['placebo']['n']+1} "
          f"median={b['placebo']['median_ratio']:.2f} q90={b['placebo']['q90_ratio']:.2f}")
    print(f"  R1(no 苏浙鲁)={b['R1_no_top3']['effect']:+.4f}  R2(drop Jun)={b['R2_drop_2019_06']['effect']:+.4f}  "
          f"R3(drop Jun-Jul)={b['R3_drop_jun_jul']['effect']:+.4f}")
    print(f"  gates: {b['gates']}")
    print(f"  >>> A2b verdict: {b['verdict']}")
