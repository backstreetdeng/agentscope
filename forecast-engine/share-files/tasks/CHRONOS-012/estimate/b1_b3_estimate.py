# -*- coding: utf-8 -*-
"""
CHRONOS-012 B 批 B1/B3 估计（只读 CSV，不写库）

B1  2026-01 NEV 购置税减半（0%->5%）  分段 ITS：月FE + 线性趋势 + 春节时点，3/6/10 月滚动窗
B3  广州 2026 增配 12 万个普通车指标   省×月双向FE DiD + 精确置换推断

判据见 outputs/B1_B3_protocol.md（跑数前冻结，跑后未改）。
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
RETAIL = RETAIL.sort_values('ym').reset_index(drop=True)
PROV = PROV.sort_values(['province', 'ym']).reset_index(drop=True)
RETAIL['nev'] = RETAIL['bev'] + RETAIL['phev']
PROV['total'] = PROV[['bev', 'phev', 'hev', 'ice']].sum(axis=1)
PROV['ice_hev'] = PROV['ice'] + PROV['hev']

CNY = {2022: '2022-02-01', 2023: '2023-01-22', 2024: '2024-02-10',
       2025: '2025-01-29', 2026: '2026-02-17'}


# ---------------------------------------------------------------- 基础工具
def ols_fit(y, X):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    u = y - X @ beta
    return beta, u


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


def cluster_cov(X, u, gid):
    n, k = X.shape
    xtx_inv = np.linalg.pinv(X.T @ X)
    S = np.zeros((k, k))
    for g in np.unique(gid):
        m = gid == g
        s = X[m].T @ u[m]
        S += np.outer(s, s)
    G = len(np.unique(gid))
    return xtx_inv @ S @ xtx_inv * (G / (G - 1.0)) * ((n - 1.0) / (n - k))


def lin(beta, V, c, df):
    est = float(c @ beta)
    se = float(np.sqrt(max(c @ V @ c, 0.0)))
    tc = stats.t.ppf(0.975, df)
    return {'beta': est, 'se': se, 'ci': [est - tc * se, est + tc * se],
            't': est / se if se > 0 else np.nan, 'df': int(df)}


def f_joint(beta, V, idx, df, q=None):
    b = beta[idx]
    VV = V[np.ix_(idx, idx)]
    q = len(idx) if q is None else q
    F = float(b @ np.linalg.pinv(VV) @ b / q)
    p = float(1 - stats.f.cdf(F, q, df))
    return F, p, q


def verdict_of(f1, f2, f3, f4):
    if not (f2 and f3 and f4):
        return 'no'
    if not f1:
        return 'conditional（情景）'
    return 'conditional'  # F5 恒不过（归因不纯）


# ================================================================ B1
def b1():
    d = RETAIL[RETAIL['ym'] >= pd.Period('2022-01', 'M')].copy()
    d['s'] = d['nev'] / d['total']
    d['r'] = np.log(d['s'])
    cny_ms = set(pd.Period(v, 'M') for v in CNY.values())
    cnyprev_ms = set((pd.Period(v, 'M') - 1) for v in CNY.values())

    HOARD = set(pd.period_range('2025-10', '2025-12', freq='M'))
    POST3 = set(pd.period_range('2026-01', '2026-03', freq='M'))
    POST46 = set(pd.period_range('2026-04', '2026-06', freq='M'))
    POST710 = set(pd.period_range('2026-07', '2026-10', freq='M'))

    def design(df, t0, y_col, with_post=True):
        ms = list(df['ym'])
        cols = [np.ones(len(ms))]
        for m in range(2, 13):
            cols.append(np.array([1.0 if x.month == m else 0.0 for x in ms]))
        cols.append(np.array([float((x - t0).n) for x in ms]))
        cols.append(np.array([1.0 if x in cny_ms else 0.0 for x in ms]))
        cols.append(np.array([1.0 if x in cnyprev_ms else 0.0 for x in ms]))
        names = (['const'] + [f'M{m}' for m in range(2, 13)] + ['trend', 'CNY', 'CNYprev'])
        if with_post:
            for nm, S in (('post3', POST3), ('post46', POST46), ('post710', POST710)):
                cols.append(np.array([1.0 if x in S else 0.0 for x in ms]))
                names.append(nm)
        return np.column_stack(cols), names, df[y_col].values

    def fit(df, t0, y_col='r', drop_hoard=True, with_post=True):
        df = df[~df['ym'].isin(HOARD)] if drop_hoard else df
        X, names, y = design(df, t0, y_col, with_post)
        beta, u = ols_fit(y, X)
        V = nw_cov(X, u, lag=6)
        return beta, V, names, int(X.shape[0] - X.shape[1])

    T0 = pd.Period('2022-01', 'M')
    beta, V, names, dfree = fit(d, T0, 'r')
    i3, i46, i710 = names.index('post3'), names.index('post46'), names.index('post710')
    k = len(beta)

    def combo(w3, w46, w710):
        c = np.zeros(k)
        c[i3], c[i46], c[i710] = w3, w46, w710
        return c

    windows = {
        '3m': combo(1.0, 0.0, 0.0),
        '6m': combo(0.5, 0.5, 0.0),
        '10m': combo(0.3, 0.3, 0.4),
    }
    res = {w: lin(beta, V, c, dfree) for w, c in windows.items()}

    # 副口径：百分点
    beta_pp, V_pp, _, df_pp = fit(d, T0, 's')
    beta_pp = beta_pp * 100.0
    V_pp = V_pp * 100.0 ** 2
    res_pp = {w: lin(beta_pp, V_pp, c, df_pp) for w, c in windows.items()}

    # F2 前趋势：加 2024-10~2025-09 共 12 个 lead
    base = d[~d['ym'].isin(HOARD)]
    X0, names0, y0 = design(base, T0, 'r')
    lead_ms = list(pd.period_range('2024-10', '2025-09', freq='M'))
    lead_cols = [np.array([1.0 if x == m else 0.0 for x in base['ym']]) for m in lead_ms]
    Xl = np.column_stack([X0] + lead_cols)
    bl, ul = ols_fit(y0, Xl)
    Vl = nw_cov(Xl, ul, lag=6)
    lead_idx = list(range(X0.shape[1], Xl.shape[1]))
    F2, p2, q2 = f_joint(bl, Vl, lead_idx, Xl.shape[0] - Xl.shape[1])
    zl = [float(bl[j] / np.sqrt(Vl[j, j])) for j in lead_idx]
    max_z = float(max(abs(z) for z in zl))
    f2 = not (p2 < 0.10 and max_z > 2.0)
    lead_detail = [{'ym': str(m), 'coef': float(bl[lead_idx[j]]), 'z': float(zl[j])}
                   for j, m in enumerate(lead_ms)]

    # F4 稳健 ② 趋势起点 2023-01；③ 不剔除抢装段
    T1 = pd.Period('2023-01', 'M')
    d1 = d[d['ym'] >= T1]
    b_r1, V_r1, n_r1, df_r1 = fit(d1, T1, 'r')
    rob_start = {w: float(c @ b_r1) for w, c in windows.items()}
    b_r2, V_r2, n_r2, df_r2 = fit(d, T0, 'r', drop_hoard=False)
    rob_hoard = {w: float(c @ b_r2) for w, c in windows.items()}

    gates = {}
    for w in windows:
        main = res[w]
        f1 = abs(main['beta']) >= 0.05
        ci = main['ci']
        f3 = (ci[0] > 0 or ci[1] < 0) and (ci[1] - ci[0]) <= 2 * abs(main['beta'])
        f4 = (np.sign(main['beta']) == np.sign(res_pp[w]['beta'])
              == np.sign(rob_start[w]) == np.sign(rob_hoard[w]))
        gates[w] = {'F1_amplitude': bool(f1), 'F2_pretrend': bool(f2), 'F3_precision': bool(f3),
                    'F4_robust': bool(f4),
                    'sign_pp': float(np.sign(res_pp[w]['beta'])),
                    'sign_trend2023': float(np.sign(rob_start[w])),
                    'sign_with_hoard': float(np.sign(rob_hoard[w])),
                    'verdict': verdict_of(f1, f2, f3, f4)}

    # 参考设计 R1：log(NEV/ICE)（受 ICE 断点污染，不进判定）
    d['r_ice'] = np.log(d['nev'] / d['ice'])
    b_i, V_i, n_i, df_i = fit(d, T0, 'r_ice')
    r1 = {w: lin(b_i, V_i, c, df_i) for w, c in windows.items()}
    ice_yoy = {}
    for m in range(1, 11):
        a = RETAIL[RETAIL['ym'] == pd.Period(f'2025-{m:02d}', 'M')]
        b = RETAIL[RETAIL['ym'] == pd.Period(f'2026-{m:02d}', 'M')]
        if len(a) and len(b):
            ice_yoy[f'{m:02d}'] = float(b['ice'].iloc[0] / a['ice'].iloc[0] - 1)
    early = np.mean([ice_yoy[f'{m:02d}'] for m in (1, 2)])
    late = np.mean([ice_yoy[f'{m:02d}'] for m in range(3, 11)])
    break_diag = {'ice_yoy': ice_yoy, 'mean_2026_01_02': float(early),
                  'mean_2026_03_10': float(late), 'gap_pp': float((late - early) * 100),
                  'break_confirmed': bool((late - early) * 100 < -10.0)}

    # 抢装段诊断：只用 2022-01~2025-09 拟合后外推 2025-10~12
    pre = d[d['ym'] <= pd.Period('2025-09', 'M')]
    Xp, np_, yp = design(pre, T0, 'r', with_post=False)
    bp, up = ols_fit(yp, Xp)
    ho = d[d['ym'].isin(HOARD)]
    Xh, _, yh = design(ho, T0, 'r', with_post=False)
    ho_res = yh - Xh @ bp
    hoarding = {'months': [str(x) for x in ho['ym']],
                'residual_mean': float(ho_res.mean()),
                'residual_each': [float(x) for x in ho_res],
                'nevs_share_mean_2025q4': float(ho['s'].mean())}

    return {
        'event_id': 'cn_purchase_tax_nev_half_2026',
        'P': '2023-06-20（财政部公告2023年第10号）',
        'E': '2026-01-01',
        'sample': {'n_pre': int((base['ym'] < pd.Period('2026-01', 'M')).sum()),
                   'n_post': int((base['ym'] >= pd.Period('2026-01', 'M')).sum()),
                   'dropped_hoarding': [str(x) for x in HOARD],
                   'n_obs': int(X0.shape[0])},
        'estimates_log_share': res,
        'estimates_pp': res_pp,
        'pretrend': {'joint_F': F2, 'joint_p': p2, 'q': q2, 'max_abs_z_lead': max_z,
                     'leads': lead_detail,
                     'pass': bool(f2)},
        'robust': {'trend_start_2023': rob_start, 'include_hoarding': rob_hoard},
        'gates': gates,
        'reference_ice_ctrl': r1,
        'ice_break_diag': break_diag,
        'hoarding_diag': hoarding,
        'note': '主设计不用 ICE 对照（2026-03 起断点）；2023-06 起政策已被知晓，基线含预期效应，估计偏负。',
    }


# ================================================================ B3
def b3():
    RESTRICT = ['北京', '上海', '天津', '浙江', '海南', '贵州']
    ctrl = sorted([p for p in PROV['province'].unique()
                   if p != '广东' and p not in RESTRICT])
    panel = PROV[(PROV['province'] == '广东') | (PROV['province'].isin(ctrl))].copy()
    panel = panel[(panel['ym'] >= pd.Period('2023-01', 'M')) &
                  (panel['ym'] <= pd.Period('2026-10', 'M'))].copy()
    panel.loc[panel['province'] == '广东', 'province'] = '广东'
    panel['ly'] = np.log(panel['total'].astype(float))
    panel['l_icehev'] = np.log(panel['ice_hev'].astype(float))
    POST = set(pd.period_range('2026-01', '2026-10', freq='M'))

    def fe_design(df, extra_cols=None, names_extra=None):
        provs = sorted(df['province'].unique())
        ms = sorted(df['ym'].unique())
        cols = [np.ones(len(df))]
        for p in provs[1:]:
            cols.append((df['province'] == p).astype(float).values)
        for m in ms[1:]:
            cols.append((df['ym'] == m).astype(float).values)
        names = ['const'] + [f'P:{p}' for p in provs[1:]] + [f'T:{m}' for m in ms[1:]]
        if extra_cols:
            for c, nm in zip(extra_cols, names_extra):
                cols.append(c)
                names.append(nm)
        return np.column_stack(cols), names

    def did(df, y_col, post_set, treat_prov='广东', cluster=True):
        df = df.copy()
        ex = ((df['province'] == treat_prov) & (df['ym'].isin(post_set))).astype(float).values
        X, names = fe_design(df, [ex], ['treat_post'])
        y = df[y_col].values
        beta, u = ols_fit(y, X)
        b = float(beta[-1])
        V = cluster_cov(X, u, df['province'].values)
        se = float(np.sqrt(V[-1, -1]))
        G = df['province'].nunique()
        tc = stats.t.ppf(0.975, G - 1)
        return {'beta': b, 'se_cluster': se, 'ci': [b - tc * se, b + tc * se],
                't': b / se if se > 0 else np.nan, 'n_obs': int(len(df)),
                'n_prov': int(G), 'n_pre': int(df['ym'].nunique() - len(post_set)),
                'n_post': int(len(post_set))}

    main = did(panel, 'ly', POST)
    sec = did(panel, 'l_icehev', POST)

    # 精确置换：逐个单位假设为处理省
    provs = sorted(panel['province'].unique())
    y = panel['ly'].values
    X0, _ = fe_design(panel)
    b0, u0 = ols_fit(y, X0)
    y_res = y - X0 @ b0
    zz = np.linalg.pinv(X0.T @ X0)
    betas = {}
    for p in provs:
        v = ((panel['province'] == p) & (panel['ym'].isin(POST))).astype(float).values
        vr = v - X0 @ (zz @ (X0.T @ v))
        betas[p] = float((vr @ y_res) / (vr @ vr))
    b_act = float(betas['广东'])
    ge = sum(1 for p, b in betas.items() if p != '广东' and abs(b) >= abs(b_act))
    p_perm = (1 + ge) / len(provs)
    perm = {'actual': b_act, 'p_two_sided': float(p_perm), 'n_units': len(provs),
            'rank': int(1 + ge), 'placebo': {p: float(b) for p, b in betas.items()}}

    # 事件研究：ref 2024-12，leads 2025-01~2025-12，lags 2026-01~10
    lead_ms = [str(m) for m in pd.period_range('2025-01', '2025-12', freq='M')]
    lag_ms = [str(m) for m in pd.period_range('2026-01', '2026-10', freq='M')]
    extra, en = [], []
    for m in lead_ms + lag_ms:
        extra.append(((panel['ym'] == pd.Period(m, 'M')) &
                      (panel['province'] == '广东')).astype(float).values)
        en.append(('lead_' if m in lead_ms else 'lag_') + m)
    Xe, ne = fe_design(panel, extra, en)
    be, ue = ols_fit(y, Xe)
    Ve = cluster_cov(Xe, ue, panel['province'].values)
    start = Xe.shape[1] - len(lead_ms) - len(lag_ms)
    lead_idx = list(range(start, start + len(lead_ms)))
    F2, p2, q2 = f_joint(be, Ve, lead_idx, panel['province'].nunique() - 1)
    ze = [float(be[j] / np.sqrt(Ve[j, j])) for j in lead_idx]
    max_z = float(max(abs(z) for z in ze))
    f2 = not (p2 < 0.10 and max_z > 2.0)

    # 假事件 2024-07（72 次直领），pre 2023-01~2024-06，post 2024-07~2025-06
    fk = panel[panel['ym'] <= pd.Period('2025-06', 'M')]
    POST_F = set(pd.period_range('2024-07', '2025-06', freq='M'))
    fake = did(fk, 'ly', POST_F)

    # 对照=上海（单省描述，不作判定）
    sh = PROV[(PROV['province'].isin(['广东', '上海'])) &
              (PROV['ym'] >= pd.Period('2023-01', 'M')) &
              (PROV['ym'] <= pd.Period('2026-10', 'M'))].copy()
    sh['ly'] = np.log(sh['total'].astype(float))
    sh_res = did(sh, 'ly', POST, cluster=False)

    # 规模
    gd = PROV[(PROV['province'] == '广东')]
    gd25 = float(gd[(gd['ym'] >= pd.Period('2025-01', 'M')) &
                    (gd['ym'] <= pd.Period('2025-12', 'M'))]['total'].sum())
    scale = {'gd_2025_total': gd25, 'increment': 120000.0,
             'pct_of_annual': float(120000.0 / gd25),
             'monthly_increment_share': float(10000.0 / (gd25 / 12.0)),
             'upper_bound_log': float(np.log1p(120000.0 / gd25))}

    f1 = abs(main['beta']) >= 0.015
    f3 = p_perm < 0.10
    f4_implausible = abs(main['beta']) > 3 * abs(scale['upper_bound_log'])
    f4 = (np.sign(main['beta']) == np.sign(sh_res['beta'])
          == np.sign(fake['beta']) == np.sign(sec['beta'])) and not f4_implausible
    gates = {'F1_amplitude': bool(f1), 'F2_pretrend': bool(f2), 'F3_precision_perm': bool(f3),
             'F4_robust': bool(f4),
             'F4_upper_bound_ok': bool(not f4_implausible),
             'sign_shanghai': float(np.sign(sh_res['beta'])),
             'sign_fake2024': float(np.sign(fake['beta'])),
             'sign_icehev': float(np.sign(sec['beta'])),
             'verdict': verdict_of(f1, f2, f3, f4)}

    return {
        'event_id': 'gz_quota_extra_120k_2026',
        'P': '2026-01-12（穗交运〔2026〕6号）', 'E': '2026-01（首次配置 2026-01-26）',
        'control': ctrl, 'n_control': len(ctrl),
        'main_total': main, 'secondary_icehev': sec,
        'permutation': perm,
        'pretrend': {'joint_F': F2, 'joint_p': p2, 'q': q2, 'max_abs_z_lead': max_z,
                     'pass': bool(f2),
                     'leads': [{'ym': m, 'coef': float(be[start + j]), 'z': ze[j]}
                               for j, m in enumerate(lead_ms)]},
        'fake_2024_07': fake, 'control_shanghai_desc': sh_res,
        'scale': scale, 'gates': gates,
    }


if __name__ == '__main__':
    res = {'B1': b1(), 'B3': b3()}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, 'B1B3_estimates.json'), 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=2, default=str)

    a = res['B1']
    print('=' * 78)
    print('B1  2026-01 NEV 购置税减半（主口径 log NEV 份额；括号内为百分点）')
    for w in ('3m', '6m', '10m'):
        x = a['estimates_log_share'][w]
        pp = a['estimates_pp'][w]
        print(f"  {w:>3}: log={x['beta']:+.4f} se={x['se']:.4f} CI=[{x['ci'][0]:+.4f},{x['ci'][1]:+.4f}] "
              f"t={x['t']:+.2f} | pp={pp['beta']:+.2f} CI=[{pp['ci'][0]:+.2f},{pp['ci'][1]:+.2f}]")
    print(f"  F2 前趋势: F={a['pretrend']['joint_F']:.2f} p={a['pretrend']['joint_p']:.4f} "
          f"max|z|={a['pretrend']['max_abs_z_lead']:.2f} pass={a['pretrend']['pass']}")
    print(f"  稳健: trend2023={a['robust']['trend_start_2023']} include_hoard={a['robust']['include_hoarding']}")
    print(f"  抢装段(2025Q4)残差均值: {a['hoarding_diag']['residual_mean']:+.4f} "
          f"(正=临期超前抬升)")
    print(f"  ICE 断点: 2026-01/02 均值 {a['ice_break_diag']['mean_2026_01_02']:+.3f} vs "
          f"03-10 均值 {a['ice_break_diag']['mean_2026_03_10']:+.3f} gap={a['ice_break_diag']['gap_pp']:+.1f}pp "
          f"confirmed={a['ice_break_diag']['break_confirmed']}")
    print(f"  R1(ICE对照,仅参考) 3m={a['reference_ice_ctrl']['3m']['beta']:+.4f}")
    for w in ('3m', '6m', '10m'):
        print(f"  gates[{w}]: {a['gates'][w]}")
    print()

    b = res['B3']
    print('=' * 78)
    print('B3  广州 2026 增配 12 万普通车指标（广东 vs 24 非限购省，省×月双向FE）')
    m = b['main_total']
    print(f"  主口径 ln(total): beta={m['beta']:+.4f} ({100*(np.exp(m['beta'])-1):+.1f}%) "
          f"cluster_se={m['se_cluster']:.4f} CI=[{m['ci'][0]:+.4f},{m['ci'][1]:+.4f}] "
          f"n_obs={m['n_obs']} n_prov={m['n_prov']}")
    print(f"  副口径 ln(ice+hev): beta={b['secondary_icehev']['beta']:+.4f} "
          f"({100*(np.exp(b['secondary_icehev']['beta'])-1):+.1f}%)")
    print(f"  置换: p={b['permutation']['p_two_sided']:.4f} rank={b['permutation']['rank']}/"
          f"{b['permutation']['n_units']} actual={b['permutation']['actual']:+.4f}")
    print(f"  前趋势: F={b['pretrend']['joint_F']:.2f} p={b['pretrend']['joint_p']:.4f} "
          f"max|z|={b['pretrend']['max_abs_z_lead']:.2f} pass={b['pretrend']['pass']}")
    print(f"  假事件 2024-07: {b['fake_2024_07']['beta']:+.4f} "
          f"({100*(np.exp(b['fake_2024_07']['beta'])-1):+.1f}%)")
    print(f"  对照=上海(描述): {b['control_shanghai_desc']['beta']:+.4f}")
    print(f"  规模: 12万/广东2025 = {100*b['scale']['pct_of_annual']:.2f}% "
          f"理论上限 ln={b['scale']['upper_bound_log']:+.4f} 月增量占月均 "
          f"{100*b['scale']['monthly_increment_share']:.1f}%")
    print(f"  gates: {b['gates']}")
