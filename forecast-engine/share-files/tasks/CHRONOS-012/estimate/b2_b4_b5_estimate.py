# -*- coding: utf-8 -*-
"""
CHRONOS-012 B 批 B2/B4/B5 估计（只读 CSV，不写库）

B2  2026 以旧换新全国细则        全国分段 ITS（ln(ice+hev)），3/6/10 月窗
B4  北京 2026 增发 8 万新能源     非限购省捐赠池 合成控制（ln(BEV)）+ 置换
B5  2026 购置税减半「透支回落」   抢装段(2025Q4) 正向抬升检验（与 B1 拆分）

判据见 outputs/B245_protocol.md（跑数前冻结，跑后未改）。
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
PROV = PROV.sort_values(['province', 'ym']).reset_index(drop=True)
RETAIL['nev'] = RETAIL['bev'] + RETAIL['phev']
RETAIL['ice_hev'] = RETAIL['ice'] + RETAIL['hev']

CNY = {2022: '2022-02-01', 2023: '2023-01-22', 2024: '2024-02-10',
       2025: '2025-01-29', 2026: '2026-02-17'}
CNY_MS = set(pd.Period(v, 'M') for v in CNY.values())
CNYPREV_MS = set((pd.Period(v, 'M') - 1) for v in CNY.values())


# ---------------------------------------------------------------- 基础工具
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
    b = beta[idx]
    VV = V[np.ix_(idx, idx)]
    q = len(idx)
    F = float(b @ np.linalg.pinv(VV) @ b / q)
    p = float(1 - stats.f.cdf(F, q, df))
    return F, p, q


def verdict_of(f1, f2, f3, f4):
    if not (f2 and f3 and f4):
        return 'no'
    if not f1:
        return 'conditional（情景）'
    return 'conditional'


def its_design(df, t0, post_sets):
    """月FE + 线性趋势 + 春节时点 + 各 post 哑变量"""
    ms = list(df['ym'])
    cols = [np.ones(len(ms))]
    names = ['const']
    for m in range(2, 13):
        cols.append(np.array([1.0 if x.month == m else 0.0 for x in ms]))
        names.append(f'M{m}')
    cols.append(np.array([float((x - t0).n) for x in ms]))
    names.append('trend')
    cols.append(np.array([1.0 if x in CNY_MS else 0.0 for x in ms]))
    names.append('CNY')
    cols.append(np.array([1.0 if x in CNYPREV_MS else 0.0 for x in ms]))
    names.append('CNYprev')
    for nm, S in post_sets:
        cols.append(np.array([1.0 if x in S else 0.0 for x in ms]))
        names.append(nm)
    return np.column_stack(cols), names


# ================================================================ B2
def b2():
    d = RETAIL[RETAIL['ym'] >= pd.Period('2022-01', 'M')].copy()
    d['l_icehev'] = np.log(d['ice_hev'].astype(float))
    d['l_total'] = np.log(d['total'].astype(float))
    P3 = set(pd.period_range('2026-01', '2026-03', freq='M'))
    P46 = set(pd.period_range('2026-04', '2026-06', freq='M'))
    P710 = set(pd.period_range('2026-07', '2026-10', freq='M'))
    POST = [('post3', P3), ('post46', P46), ('post710', P710)]
    T0 = pd.Period('2022-01', 'M')

    def fit(df, ycol, t0=T0):
        X, names = its_design(df, t0, POST)
        b, u = ols_fit(df[ycol].values, X)
        V = nw_cov(X, u, lag=6)
        return b, V, names, int(X.shape[0] - X.shape[1])

    b, V, names, dfree = fit(d, 'l_icehev')
    i3, i46, i710 = names.index('post3'), names.index('post46'), names.index('post710')
    k = len(b)

    def comb(w3, w46, w710):
        c = np.zeros(k); c[i3], c[i46], c[i710] = w3, w46, w710; return c

    wins = {'3m': comb(1, 0, 0), '6m': comb(.5, .5, 0), '10m': comb(.3, .3, .4)}
    res = {w: lin(b, V, c, dfree) for w, c in wins.items()}

    # 副口径 ln(total)
    bt, Vt, nt, dft = fit(d, 'l_total')
    res_t = {w: lin(bt, Vt, c, dft) for w, c in wins.items()}

    # F2 前趋势：2024-10~2025-09 共 12 lead
    X0, names0 = its_design(d, T0, POST)
    b0, u0 = ols_fit(d['l_icehev'].values, X0)
    lead_ms = list(pd.period_range('2024-10', '2025-09', freq='M'))
    lead_cols = [np.array([1.0 if x == m else 0.0 for x in d['ym']]) for m in lead_ms]
    Xl = np.column_stack([X0] + lead_cols)
    bl, ul = ols_fit(d['l_icehev'].values, Xl)
    Vl = nw_cov(Xl, ul, lag=6)
    idx = list(range(X0.shape[1], Xl.shape[1]))
    F2, p2, q2 = f_joint(bl, Vl, idx, Xl.shape[0] - Xl.shape[1])
    zl = [float(bl[j] / np.sqrt(Vl[j, j])) for j in idx]
    maxz = float(max(abs(z) for z in zl))
    f2 = not (p2 < 0.10 and maxz > 2.0)

    # F4 稳健：趋势起点 2023-01；安慰剂假事件 2025-01
    T1 = pd.Period('2023-01', 'M')
    d1 = d[d['ym'] >= T1]
    b1, V1, n1, df1 = fit(d1, 'l_icehev', t0=T1)
    rob_start = {w: float(c @ b1) for w, c in wins.items()}
    # 安慰剂：假事件 2024-01（样本截至 2024-12，3 月窗）
    FAKE = [('fpost3', set(pd.period_range('2024-01', '2024-03', freq='M')))]
    base_pre = d[d['ym'] <= pd.Period('2024-12', 'M')]
    Xf, nf = its_design(base_pre, T0, FAKE)
    bf, uf = ols_fit(base_pre['l_icehev'].values, Xf)
    Vf = nw_cov(Xf, uf, lag=6)
    jf = nf.index('fpost3')
    tfake = float(bf[jf] / np.sqrt(Vf[jf, jf])) if Vf[jf, jf] > 0 else float('nan')
    placebo_ok = abs(tfake) < 2.0

    gates = {}
    for w in wins:
        m = res[w]
        f1 = abs(m['beta']) >= 0.05
        ci = m['ci']
        f3 = (ci[0] > 0 or ci[1] < 0) and (ci[1] - ci[0]) <= 2 * abs(m['beta'])
        f4 = (np.sign(m['beta']) == np.sign(res_t[w]['beta'])
              == np.sign(rob_start[w])) and placebo_ok
        gates[w] = {'F1_amplitude': bool(f1), 'F2_pretrend': bool(f2), 'F3_precision': bool(f3),
                    'F4_robust': bool(f4), 'sign_total': float(np.sign(res_t[w]['beta'])),
                    'sign_trend2023': float(np.sign(rob_start[w])),
                    'placebo_t_2024_01': tfake, 'placebo_ok': bool(placebo_ok),
                    'verdict': verdict_of(f1, f2, f3, f4)}

    return {
        'event_id': 'cn_trade_in_2026',
        'P': '2025-12（全国细则）', 'E': '2026-01-01',
        'ident': '无省间错时（本地未归档省细则日期，2026 基本同月起效）→ 单序列，无横截面',
        'sample': {'n_obs': int(X0.shape[0]), 'start': '2022-01', 'end': '2026-10'},
        'estimates_ln_icehev': res, 'estimates_ln_total': res_t,
        'pretrend': {'joint_F': F2, 'joint_p': p2, 'q': q2, 'max_abs_z_lead': maxz, 'pass': bool(f2),
                     'leads': [{'ym': str(m), 'coef': float(bl[idx[j]]), 'z': zl[j]}
                               for j, m in enumerate(lead_ms)]},
        'robust': {'trend_start_2023': rob_start,
                   'placebo_2024_01_t': tfake, 'placebo_ok': bool(placebo_ok)},
        'gates': gates,
    }


# ================================================================ B4 SCM
RESTRICT = ['北京', '上海', '天津', '浙江', '海南', '贵州']


def _scm_weights(y1_pre, Y0_pre):
    J = Y0_pre.shape[1]
    if J == 0:
        return np.array([])
    obj = lambda w: float(np.sum((y1_pre - Y0_pre @ w) ** 2))
    cons = ({'type': 'eq', 'fun': lambda w: float(np.sum(w) - 1.0)},)
    x0 = np.ones(J) / J
    r = minimize(obj, x0, method='SLSQP', bounds=[(0, 1)] * J,
                 constraints=cons, options={'maxiter': 800, 'ftol': 1e-12})
    w = np.clip(r.x, 0, None)
    return w / w.sum() if w.sum() > 0 else x0


def _scm_run(treated_pre, donor_pre, treated_all, donor_all, pre_mask_all, post_mask_all):
    w = _scm_weights(treated_pre, donor_pre)
    synth_all = donor_all @ w
    gap = treated_all - synth_all
    pre_rmse = float(np.sqrt(np.mean(gap[pre_mask_all] ** 2)))
    post_rmse = float(np.sqrt(np.mean(gap[post_mask_all] ** 2)))
    ratio = post_rmse / pre_rmse if pre_rmse > 0 else float('inf')
    return {'w': w, 'gap': gap, 'pre_rmse': pre_rmse, 'post_rmse': post_rmse,
            'ratio': ratio, 'post_mean_gap': float(np.mean(gap[post_mask_all]))}


def b4():
    d = PROV[PROV['ym'] >= pd.Period('2022-01', 'M')].copy()
    d['l_bev'] = np.log(d['bev'].astype(float) + 1.0)
    provs = sorted(d['province'].unique())
    donors = [p for p in provs if p != '北京' and p not in RESTRICT]

    def wide(col):
        return d.pivot(index='ym', columns='province', values=col).sort_index()

    W = wide('l_bev')
    y1 = W['北京'].values
    D = W[donors].values
    ym = list(W.index)
    pre = np.array([x <= pd.Period('2025-12', 'M') for x in ym])
    pm = np.array([pd.Period('2026-06', 'M') <= x <= pd.Period('2026-10', 'M') for x in ym])
    pr = np.array([pd.Period('2026-03', 'M') <= x <= pd.Period('2026-10', 'M') for x in ym])

    main = _scm_run(y1[pre], D[pre], y1, D, pre, pm)
    rob = _scm_run(y1[pre], D[pre], y1, D, pre, pr)

    # 水平口径（仅参考）
    Wh = wide('bev'); y1h = Wh['北京'].values; Dh = Wh[donors].values
    mh = _scm_run(y1h[pre], Dh[pre], y1h, Dh, pre, pm)
    level_sign = float(np.sign(mh['post_mean_gap']))

    # 置换：每个捐赠省当伪处理
    ratios, actual_ratio = [], main['ratio']
    for p in donors:
        sub = [q for q in donors if q != p]
        yy = W[p].values
        DD = W[sub].values
        r = _scm_run(yy[pre], DD[pre], yy, DD, pre, pm)
        ratios.append(r['ratio'])
    ratios = np.array(ratios)
    p_perm = float((1 + np.sum(ratios >= actual_ratio)) / (len(ratios) + 1))

    # 逐 post 月 gap
    idx_post = [str(x) for x in np.array(ym)[pm]]
    post_gap = {idx_post[j]: float(main['gap'][pm][j]) for j in range(len(idx_post))}

    f1 = abs(main['post_mean_gap']) >= 0.10
    f2 = main['pre_rmse'] <= 0.15
    f3 = p_perm < 0.10
    f4 = (np.sign(rob['post_mean_gap']) == np.sign(main['post_mean_gap'])
          and level_sign == np.sign(main['post_mean_gap']) and main['ratio'] < 3)
    g = {'F1_amplitude': bool(f1), 'F2_fit': bool(f2), 'F3_perm': bool(f3), 'F4_robust': bool(f4),
         'sign_post_rob': float(np.sign(rob['post_mean_gap'])), 'sign_level': level_sign,
         'ratio_lt3': bool(main['ratio'] < 3), 'verdict': verdict_of(f1, f2, f3, f4)}

    return {
        'event_id': 'bj_nev_extra_80k_2026',
        'P': '2026-02-15（通告）', 'E': '2026-06（8 万指标 2026-05-26 配置，注册滞后）',
        'donors': donors, 'n_donors': len(donors),
        'sample': {'start': '2022-01', 'end': '2026-10',
                   'n_pre': int(pre.sum()), 'n_post_main': int(pm.sum()), 'n_post_rob': int(pr.sum())},
        'main': {'pre_rmse': main['pre_rmse'], 'post_rmse': main['post_rmse'],
                 'ratio': main['ratio'], 'post_mean_gap': main['post_mean_gap'],
                 'post_gap': post_gap},
        'robust_post_2026_03_10': {'post_mean_gap': rob['post_mean_gap'], 'ratio': rob['ratio']},
        'level_check': {'post_mean_gap': mh['post_mean_gap']},
        'permutation': {'actual_ratio': actual_ratio, 'p_one_sided': p_perm,
                        'placebo_ratio_mean': float(ratios.mean()),
                        'placebo_ratio_max': float(ratios.max())},
        'gates': g,
    }


# ================================================================ B5
def b5():
    d = RETAIL[RETAIL['ym'] >= pd.Period('2022-01', 'M')].copy()
    d['s'] = d['nev'] / d['total']
    d['r'] = np.log(d['s'])
    d['s100'] = d['s'] * 100.0
    T0 = pd.Period('2022-01', 'M')
    BASE_END = pd.Period('2025-09', 'M')
    HOARD = set(pd.period_range('2025-10', '2025-12', freq='M'))
    POST = set(pd.period_range('2026-01', '2026-10', freq='M'))

    def baseline_resid(ycol, t0=T0, base_end=BASE_END):
        """用基线期拟合 月FE+趋势+春节，外推抢装段与回落段残差"""
        base = d[d['ym'] <= base_end]
        Xb, nb = its_design(base, t0, [])
        bb, ub = ols_fit(base[ycol].values, Xb)
        k = Xb.shape[1]
        n = Xb.shape[0]
        sigma2 = float(ub @ ub / max(n - k, 1))
        out = {}
        for lab, S in (('hoard', HOARD), ('post', POST)):
            seg = d[d['ym'].isin(S)]
            Xs, _ = its_design(seg, t0, [])
            res = seg[ycol].values - Xs @ bb
            out[lab] = {'mean': float(res.mean()), 'each': [float(x) for x in res],
                        'n': int(len(res)),
                        'se': float(np.sqrt(sigma2 * (1.0 / len(res) + 1e-9)))}
        return out

    def tt(m):
        return m['mean'] / m['se'] if m['se'] > 0 else float('nan')

    r_res = baseline_resid('r')
    pp_res = baseline_resid('s100')
    r23 = baseline_resid('r', t0=pd.Period('2023-01', 'M'))
    # 趋势起点 2023-01 时基线截至不变
    h = r_res['hoard']

    f1 = (h['mean'] > 0) and (tt(h) > 2.0)
    post = r_res['post']
    f2 = (post['mean'] < 0) and (0.5 * abs(h['mean']) <= abs(post['mean']) <= 2.0 * abs(h['mean'])) \
        if h['mean'] > 0 else False
    f3 = (np.sign(r23['hoard']['mean']) == np.sign(pp_res['hoard']['mean']) == np.sign(h['mean']))

    if not f1:
        verdict = 'no'
    elif not (f2 and f3):
        verdict = 'conditional（情景）'
    else:
        verdict = 'conditional'

    return {
        'event_id': 'cn_purchase_tax_nev_half_2026_depletion',
        'P': '2023-06-20（政策已知）', 'E': '2026-01-01（抢装段=2025-10~12；回落段=2026-01~10）',
        'sample': {'n_obs': int(len(d)), 'baseline': '2022-01~2025-09',
                   'hoard_months': sorted(str(x) for x in HOARD)},
        'hoarding_2025q4': {'mean': h['mean'], 'se': h['se'], 't': tt(h), 'each': h['each']},
        'post_2026': {'mean': post['mean'], 'se': post['se'], 't': tt(post)},
        'robust': {'hoard_trend2023': r23['hoard']['mean'], 'hoard_pp': pp_res['hoard']['mean']},
        'gates': {'F1_pre_pullforward_positive': bool(f1),
                  'F2_mirror_trough': bool(f2), 'F3_robust_sign': bool(f3),
                  'verdict': verdict},
        'note': 'H0=抢装段无正向前置抬升。若 F1 不过，则 2026 下跌不是透支回落，与 B1 一致。',
    }


if __name__ == '__main__':
    res = {'B2': b2(), 'B4': b4(), 'B5': b5()}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, 'B245_estimates.json'), 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=2, default=str)

    print('=' * 78)
    print('B2  2026 以旧换新全国细则（全国 ITS，ln(ice+hev)）')
    a = res['B2']
    for w in ('3m', '6m', '10m'):
        x = a['estimates_ln_icehev'][w]
        print(f"  {w:>3}: beta={x['beta']:+.4f} se={x['se']:.4f} "
              f"CI=[{x['ci'][0]:+.4f},{x['ci'][1]:+.4f}] t={x['t']:+.2f}")
    print(f"  F2 前趋势 F={a['pretrend']['joint_F']:.2f} p={a['pretrend']['joint_p']:.4f} "
          f"max|z|={a['pretrend']['max_abs_z_lead']:.2f} pass={a['pretrend']['pass']}")
    print(f"  安慰剂 2025-01 t={a['robust']['placebo_2024_01_t']:+.2f} ok={a['robust']['placebo_ok']}")
    for w in ('3m', '6m', '10m'):
        print(f"  gates[{w}]: {a['gates'][w]['verdict']}  {a['gates'][w]}")

    print('=' * 78)
    print('B4  北京 2026 增发 8 万新能源（SCM，ln(BEV)，25 非限购省捐赠）')
    b = res['B4']
    print(f"  pre RMSPE={b['main']['pre_rmse']:.4f} post RMSPE={b['main']['post_rmse']:.4f} "
          f"ratio={b['main']['ratio']:.2f}")
    print(f"  post 平均 gap(log)={b['main']['post_mean_gap']:+.4f} "
          f"逐月={b['main']['post_gap']}")
    print(f"  稳健 post 2026-03~10: gap={b['robust_post_2026_03_10']['post_mean_gap']:+.4f}")
    print(f"  水平口径 gap={b['level_check']['post_mean_gap']:+.1f}")
    print(f"  置换 p={b['permutation']['p_one_sided']:.4f} "
          f"placebo ratio mean={b['permutation']['placebo_ratio_mean']:.2f} "
          f"max={b['permutation']['placebo_ratio_max']:.2f}")
    print(f"  gates: {b['gates']}")

    print('=' * 78)
    print('B5  2026 购置税减半「透支回落」拆分（全国 NEV 份额 log）')
    c = res['B5']
    h = c['hoarding_2025q4']
    print(f"  抢装段(2025Q4) 抬升={h['mean']:+.4f} se={h['se']:.4f} t={h['t']:+.2f} "
          f"逐月={[round(x,4) for x in h['each']]}")
    p = c['post_2026']
    print(f"  回落段(2026) 均值={p['mean']:+.4f} se={p['se']:.4f} t={p['t']:+.2f}")
    print(f"  稳健 hoard_trend2023={c['robust']['hoard_trend2023']:+.4f} "
          f"hoard_pp={c['robust']['hoard_pp']:+.4f}")
    print(f"  gates: {c['gates']}")
