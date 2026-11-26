# -*- coding: utf-8 -*-
"""
CHRONOS-012 A3/A4 估计（只读 CSV，不写库）

A3  2019-06 国补退坡 50% + 地补取消   全国 log(NEV) 分段 ITS，抢装段单列
A4  2023-01 国补退出（免征延续）      全国 log(NEV) 分段 ITS，缺口段单列

判据见 outputs/A3_protocol.md、A4_protocol.md（跑前冻结，跑后未改）。
"""
import json
import os

import numpy as np
import pandas as pd
from scipy import stats

HERE = os.path.dirname(os.path.abspath(__file__))
TASK = os.path.abspath(os.path.join(HERE, '..'))
ENGINE = os.path.abspath(os.path.join(TASK, '..', '..', '..'))
OUT = os.path.join(TASK, 'outputs')

RETAIL = pd.read_csv(os.path.join(ENGINE, 'data', 'retail_monthly.csv'))
PROV = pd.read_csv(os.path.join(ENGINE, 'data', 'province_monthly_real.csv'))
RETAIL['ym'] = pd.PeriodIndex(RETAIL['ym'], freq='M')
PROV['ym'] = pd.PeriodIndex(PROV['ym'], freq='M')
RETAIL['nev'] = RETAIL['bev'] + RETAIL['phev']
PROV['nev'] = PROV['bev'] + PROV['phev']

CNY = {2015: '2015-02-19', 2016: '2016-02-08', 2017: '2017-01-28', 2018: '2018-02-16',
       2019: '2019-02-05', 2020: '2020-01-25', 2021: '2021-02-12', 2022: '2022-02-01',
       2023: '2023-01-22', 2024: '2024-02-10'}
CNY_MS = set(pd.Period(v, 'M') for v in CNY.values())
CNYPREV_MS = set((pd.Period(v, 'M') - 1) for v in CNY.values())


def ols_fit(y, X):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    return beta, y - X @ beta


def nw_cov(X, u, lag=6):
    n, k = X.shape
    xtx_inv = np.linalg.pinv(X.T @ X)
    S = np.zeros((k, k))
    for t in range(n):
        S += np.outer(X[t], X[t]) * u[t] ** 2
    for l in range(1, lag + 1):
        w = 1.0 - l / (lag + 1.0)
        for t in range(l, n):
            g = np.outer(X[t], X[t - l]) * u[t] * u[t - l]
            S += w * (g + g.T)
    return xtx_inv @ S @ xtx_inv * (n / (n - k))


def lin(beta, V, c, df):
    est = float(c @ beta)
    se = float(np.sqrt(max(c @ V @ c, 0.0)))
    tc = stats.t.ppf(0.975, df)
    return {'beta': est, 'se': se, 'ci': [est - tc * se, est + tc * se],
            't': est / se if se > 0 else float('nan'), 'df': int(df)}


def f_joint(beta, V, idx, df):
    b = beta[idx]; VV = V[np.ix_(idx, idx)]; q = len(idx)
    F = float(b @ np.linalg.pinv(VV) @ b / q)
    return F, float(1 - stats.f.cdf(F, q, df)), q


def verdict_of(f1, f2, f3, f4):
    if not (f2 and f3 and f4):
        return 'no'
    if not f1:
        return 'conditional（情景）'
    return 'conditional'


def design(df, t0, post_sets):
    ms = list(df['ym'])
    cols = [np.ones(len(ms))]; names = ['const']
    for m in range(2, 13):
        cols.append(np.array([1.0 if x.month == m else 0.0 for x in ms])); names.append(f'M{m}')
    cols.append(np.array([float((x - t0).n) for x in ms])); names.append('trend')
    cols.append(np.array([1.0 if x in CNY_MS else 0.0 for x in ms])); names.append('CNY')
    cols.append(np.array([1.0 if x in CNYPREV_MS else 0.0 for x in ms])); names.append('CNYprev')
    for nm, S in post_sets:
        cols.append(np.array([1.0 if x in S else 0.0 for x in ms])); names.append(nm)
    return np.column_stack(cols), names


def pretrend(df, ycol, t0, post_sets, lead_ms):
    X, names = design(df, t0, post_sets)
    b0, u0 = ols_fit(df[ycol].values, X)
    lead_cols = [np.array([1.0 if x == m else 0.0 for x in df['ym']]) for m in lead_ms]
    Xl = np.column_stack([X] + lead_cols)
    bl, ul = ols_fit(df[ycol].values, Xl)
    Vl = nw_cov(Xl, ul, lag=6)
    idx = list(range(X.shape[1], Xl.shape[1]))
    F, p, q = f_joint(bl, Vl, idx, Xl.shape[0] - Xl.shape[1])
    z = [float(bl[j] / np.sqrt(Vl[j, j])) if Vl[j, j] > 0 else float('nan') for j in idx]
    maxz = float(np.nanmax(np.abs(z))) if np.any(np.isfinite(z)) else float('nan')
    ok = bool(np.isfinite(F) and np.isfinite(p) and np.isfinite(maxz))
    return {'F': F, 'p': p, 'q': q, 'max_abs_z': maxz, 'ok': ok,
            'df': int(Xl.shape[0] - Xl.shape[1]),
            'leads': [{'ym': str(m), 'z': z[i]} for i, m in enumerate(lead_ms)]}


def _prep_retail(start, end):
    d = RETAIL[(RETAIL['ym'] >= pd.Period(start, 'M')) & (RETAIL['ym'] <= pd.Period(end, 'M'))].copy()
    d = d.sort_values('ym').reset_index(drop=True)
    d['lv'] = np.log(d['nev'].astype(float))
    d['s100'] = (d['nev'] / d['total'] * 100.0)
    return d


# ================================================================ A3
def a3():
    d = _prep_retail('2017-01', '2020-01')
    P = '2017-01'; T0 = pd.Period(P, 'M')
    HOARD = set(pd.period_range('2019-03', '2019-06', freq='M'))
    POST = set(pd.period_range('2019-07', '2020-01', freq='M'))
    X, names = design(d, T0, [('hoard', HOARD), ('post', POST)])
    b, u = ols_fit(d['lv'].values, X)
    V = nw_cov(X, u, lag=6)
    dfree = int(X.shape[0] - X.shape[1])
    ip, ih = names.index('post'), names.index('hoard')
    post = lin(b, V, np.eye(len(b))[ip], dfree)

    pt = pretrend(d, 'lv', T0, [('hoard', HOARD), ('post', POST)],
                  list(pd.period_range('2017-06', '2019-02', freq='M')))
    f2 = pt['ok'] and not (pt['p'] < 0.10 and pt['max_abs_z'] > 2.0)

    # F4① 剔除广东
    pv = PROV[(PROV['ym'] >= T0) & (PROV['ym'] <= pd.Period('2020-01', 'M'))].copy()
    gd = pv[pv['province'] != '广东'].groupby('ym', as_index=False)['nev'].sum()
    gd['lv'] = np.log(gd['nev'].astype(float)); gd = gd.sort_values('ym').reset_index(drop=True)
    Xg, _ = design(gd, T0, [('hoard', HOARD), ('post', POST)])
    bg, ug = ols_fit(gd['lv'].values, Xg); Vg = nw_cov(Xg, ug, lag=6)
    beta_no_gd = float(bg[names.index('post')])

    # F4② NEV 份额口径
    Xs, _ = design(d, T0, [('hoard', HOARD), ('post', POST)])
    bs, us = ols_fit(d['s100'].values, Xs); Vs = nw_cov(Xs, us, lag=6)
    beta_share = float(bs[names.index('post')])

    # F4③ 安慰剂 2018-01（样本 2017-01~2019-02 内）
    dp = _prep_retail('2017-01', '2019-02')
    Xp, npn = design(dp, T0, [('fhoard', set(pd.period_range('2018-01', '2018-04', freq='M'))),
                              ('fpost', set(pd.period_range('2018-05', '2019-02', freq='M')))])
    bp, up = ols_fit(dp['lv'].values, Xp); Vp = nw_cov(Xp, up, lag=6)
    jf = npn.index('fpost')
    t_placebo = float(bp[jf] / np.sqrt(Vp[jf, jf])) if Vp[jf, jf] > 0 else float('nan')
    placebo_ok = abs(t_placebo) < 2.0

    ci = post['ci']
    f1 = abs(post['beta']) >= 0.05
    f3 = (ci[0] > 0 or ci[1] < 0) and (ci[1] - ci[0]) <= 2 * abs(post['beta'])
    f4 = (np.sign(beta_no_gd) == np.sign(beta_share) == np.sign(post['beta'])) and placebo_ok
    # F5 抢装段
    hoard = lin(b, V, np.eye(len(b))[ih], dfree)
    f5_hoard_opposite = (hoard['beta'] > 0 and post['beta'] < 0 and abs(hoard['t']) > 2) or \
                        (hoard['beta'] < 0 and post['beta'] > 0 and abs(hoard['t']) > 2)

    v = verdict_of(f1, f2, f3, f4)
    if v == 'conditional' and f5_hoard_opposite:
        v = 'conditional（抢装回吐）'

    return {
        'event_id': 'a3_2019_nev_subsidy_cut',
        'P': '2019-03-26（公告）', 'E': '2019-06-26（生效）',
        'sample': {'start': '2017-01', 'end': '2020-01', 'n': int(len(d)),
                   'pre': 26, 'hoard': 4, 'post': 7},
        'post': post, 'hoard': hoard,
        'pretrend': pt,
        'robust': {'beta_no_guangdong': beta_no_gd, 'beta_nev_share_pp': beta_share,
                   'placebo_2018_01_t': t_placebo, 'placebo_ok': bool(placebo_ok)},
        'gates': {'F1_amplitude': bool(f1), 'F2_pretrend': bool(f2), 'F3_precision': bool(f3),
                  'F4_robust': bool(f4), 'F5_hoard_opposite': bool(f5_hoard_opposite),
                  'verdict': v},
    }


# ================================================================ A4
def a4():
    d = _prep_retail('2021-01', '2024-12')
    T0 = pd.Period('2021-01', 'M')
    HOARD = set(pd.period_range('2022-10', '2022-12', freq='M'))
    P23 = set(pd.period_range('2023-01', '2023-12', freq='M'))
    P24 = set(pd.period_range('2024-01', '2024-12', freq='M'))
    X, names = design(d, T0, [('hoard', HOARD), ('post23', P23), ('post24', P24)])
    b, u = ols_fit(d['lv'].values, X)
    V = nw_cov(X, u, lag=6)
    dfree = int(X.shape[0] - X.shape[1])
    i23, i24, ih = names.index('post23'), names.index('post24'), names.index('hoard')
    w = np.zeros(len(b)); w[i23] = 0.5; w[i24] = 0.5
    post = lin(b, V, w, dfree)
    p23 = lin(b, V, np.eye(len(b))[i23], dfree)
    p24 = lin(b, V, np.eye(len(b))[i24], dfree)

    pt = pretrend(d, 'lv', T0, [('hoard', HOARD), ('post23', P23), ('post24', P24)],
                  list(pd.period_range('2021-10', '2022-09', freq='M')))
    f2 = pt['ok'] and not (pt['p'] < 0.10 and pt['max_abs_z'] > 2.0)

    # F4① 剔除 2023-01~06（价格战高峰）
    drop = set(pd.period_range('2023-01', '2023-06', freq='M'))
    d2 = d[~d['ym'].isin(drop)].copy()
    X2, n2 = design(d2, T0, [('hoard', HOARD), ('post23', P23), ('post24', P24)])
    b2, u2 = ols_fit(d2['lv'].values, X2); V2 = nw_cov(X2, u2, lag=6)
    beta23_nodrop = float(b2[n2.index('post23')])

    # F4② NEV 份额口径
    Xs, _ = design(d, T0, [('hoard', HOARD), ('post23', P23), ('post24', P24)])
    bs, us = ols_fit(d['s100'].values, Xs); Vs = nw_cov(Xs, us, lag=6)
    beta_share = float(0.5 * bs[names.index('post23')] + 0.5 * bs[names.index('post24')])

    # F4③ 2023 段与 2024 段同号
    same_sign_2y = np.sign(p23['beta']) == np.sign(p24['beta'])

    # F4④ 安慰剂 2021-06（样本 2021-01~2022-12）
    dp = _prep_retail('2021-01', '2022-12')
    Xp, npn = design(dp, T0, [('fhoard', set(pd.period_range('2021-06', '2021-09', freq='M'))),
                              ('fpost', set(pd.period_range('2021-10', '2022-12', freq='M')))])
    bp, up = ols_fit(dp['lv'].values, Xp); Vp = nw_cov(Xp, up, lag=6)
    jf = npn.index('fpost')
    t_placebo = float(bp[jf] / np.sqrt(Vp[jf, jf])) if Vp[jf, jf] > 0 else float('nan')
    placebo_ok = abs(t_placebo) < 2.0

    ci = post['ci']
    f1 = abs(post['beta']) >= 0.05
    f3 = (ci[0] > 0 or ci[1] < 0) and (ci[1] - ci[0]) <= 2 * abs(post['beta'])
    f4 = (np.sign(beta23_nodrop) == np.sign(p23['beta'])) and \
         (np.sign(beta_share) == np.sign(post['beta'])) and same_sign_2y and placebo_ok
    hoard = lin(b, V, np.eye(len(b))[ih], dfree)
    f5 = (hoard['beta'] > 0 and post['beta'] < 0 and abs(hoard['t']) > 2)

    v = verdict_of(f1, f2, f3, f4)
    if v == 'conditional' and f5:
        v = 'conditional（抢装回吐）'

    return {
        'event_id': 'a4_2023_nev_subsidy_exit',
        'P': '2022-09-26（公告）', 'E': '2023-01-01（国补退出，免征延续）',
        'sample': {'start': '2021-01', 'end': '2024-12', 'n': int(len(d)),
                   'pre': 21, 'hoard': 3, 'post': 24},
        'post_weighted': post, 'post23': p23, 'post24': p24, 'hoard': hoard,
        'pretrend': pt,
        'robust': {'beta23_exclude_2023H1': beta23_nodrop, 'beta_nev_share_pp': beta_share,
                   'same_sign_2023_2024': bool(same_sign_2y),
                   'placebo_2021_06_t': t_placebo, 'placebo_ok': bool(placebo_ok)},
        'gates': {'F1_amplitude': bool(f1), 'F2_pretrend': bool(f2), 'F3_precision': bool(f3),
                  'F4_robust': bool(f4), 'F5_depletion': bool(f5), 'verdict': v},
    }


if __name__ == '__main__':
    res = {'A3': a3(), 'A4': a4()}
    os.makedirs(OUT, exist_ok=True)
    for k in ('A3', 'A4'):
        with open(os.path.join(OUT, f'{k}_estimates.json'), 'w', encoding='utf-8') as f:
            json.dump(res[k], f, ensure_ascii=False, indent=2, default=str)

    print('=' * 76)
    print('A3  2019-06 国补退坡 50% + 地补取消（全国 log NEV ITS）')
    a = res['A3']
    p = a['post']; h = a['hoard']
    print(f"  post: beta={p['beta']:+.4f} ({(np.exp(p['beta'])-1)*100:+.1f}%) se={p['se']:.4f} "
          f"CI=[{p['ci'][0]:+.4f},{p['ci'][1]:+.4f}] t={p['t']:+.2f}")
    print(f"  hoard: beta={h['beta']:+.4f} t={h['t']:+.2f}")
    print(f"  pretrend F={a['pretrend']['F']:.2f} p={a['pretrend']['p']:.4f} "
          f"max|z|={a['pretrend']['max_abs_z']:.2f}")
    print(f"  稳健 去广东={a['robust']['beta_no_guangdong']:+.4f} "
          f"份额pp={a['robust']['beta_nev_share_pp']:+.4f} 安慰剂t={a['robust']['placebo_2018_01_t']:+.2f}")
    print(f"  gates: {a['gates']}")

    print('=' * 76)
    print('A4  2023-01 国补退出（全国 log NEV ITS）')
    c = res['A4']
    p = c['post_weighted']
    print(f"  post(23+24): beta={p['beta']:+.4f} ({(np.exp(p['beta'])-1)*100:+.1f}%) se={p['se']:.4f} "
          f"CI=[{p['ci'][0]:+.4f},{p['ci'][1]:+.4f}] t={p['t']:+.2f}")
    print(f"  post23={c['post23']['beta']:+.4f}  post24={c['post24']['beta']:+.4f}  "
          f"hoard={c['hoard']['beta']:+.4f} (t={c['hoard']['t']:+.2f})")
    print(f"  pretrend F={c['pretrend']['F']:.2f} p={c['pretrend']['p']:.4f} "
          f"max|z|={c['pretrend']['max_abs_z']:.2f}")
    print(f"  稳健 去2023H1={c['robust']['beta23_exclude_2023H1']:+.4f} "
          f"份额pp={c['robust']['beta_nev_share_pp']:+.4f} 安慰剂t={c['robust']['placebo_2021_06_t']:+.2f}")
    print(f"  gates: {c['gates']}")
