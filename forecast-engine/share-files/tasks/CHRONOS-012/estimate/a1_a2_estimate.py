# -*- coding: utf-8 -*-
"""
CHRONOS-012 A 批首批两条估计（只读，不写库）

A1  2022-06 燃油车购置税减半   D1: ICE/NEV 对数 DiD   D1b: ITS（条件触发）
A2  2019-06 广深增配          D1: 省级 DiD（广东 vs 非限购省）+ 置换推断

判据见 outputs/A_batch_protocol.md（跑数前冻结）。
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


# ---------------------------------------------------------------- 基础工具
def ols_fit(y, X):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    u = y - X @ beta
    xtx_inv = np.linalg.pinv(X.T @ X)
    return beta, u, xtx_inv


def nw_cov(X, u, lag=1):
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
    V = xtx_inv @ S @ xtx_inv * (n / (n - k))
    return V


def cluster_cov(X, u, gid):
    n, k = X.shape
    xtx_inv = np.linalg.pinv(X.T @ X)
    S = np.zeros((k, k))
    for g in np.unique(gid):
        m = gid == g
        s = X[m].T @ u[m]
        S += np.outer(s, s)
    G = len(np.unique(gid))
    V = xtx_inv @ S @ xtx_inv * (G / (G - 1.0)) * ((n - 1.0) / (n - k))
    return V


def f_test(beta, V, idx, df_resid):
    b = beta[idx]
    VV = V[np.ix_(idx, idx)]
    q = len(idx)
    F = float(b @ np.linalg.pinv(VV) @ b / q)
    p = float(1 - stats.f.cdf(F, q, df_resid))
    return F, p, q


def months_between(a, b):
    return list(pd.period_range(a, b, freq='M'))


R = {}  # 结果汇总

# ================================================================ A1
def a1():
    d = RETAIL.set_index('ym')
    out = {}

    pre = months_between('2022-01', '2022-05')
    post = months_between('2022-06', '2022-12')
    dser = (np.log(d['ice']) - np.log(d['nev'])).astype(float)  # 差分序列（等价含月FE的两序列DiD）

    def did(pre_m, post_m, label):
        ms = pre_m + post_m
        y = dser.loc[ms].values
        post_d = np.array([1.0 if m in set(post_m) else 0.0 for m in ms])
        X = np.column_stack([np.ones(len(ms)), post_d])
        beta, u, _ = ols_fit(y, X)
        V = nw_cov(X, u, lag=1)
        se = float(np.sqrt(V[1, 1]))
        n, k = X.shape
        tc = stats.t.ppf(0.975, n - k)
        dl_ice = float(np.log(d.loc[post_m, 'ice']).mean() - np.log(d.loc[pre_m, 'ice']).mean())
        dl_nev = float(np.log(d.loc[post_m, 'nev']).mean() - np.log(d.loc[pre_m, 'nev']).mean())
        return {
            'label': label, 'n_pre': len(pre_m), 'n_post': len(post_m),
            'beta': float(beta[1]), 'se': se,
            'ci': [float(beta[1] - tc * se), float(beta[1] + tc * se)],
            't': float(beta[1] / se), 'df': int(n - k),
            'dlog_ice': dl_ice, 'dlog_nev': dl_nev,
        }

    out['D1'] = did(pre, post, 'D1 主设计 2022-01~05 vs 2022-06~12')
    out['D3'] = did(months_between('2022-01', '2022-03'), post, 'D3 去封控月 2022-01~03 vs 06~12')
    out['D4'] = did(pre, months_between('2022-06', '2023-03'), 'D4 post 延至 2023-03（仅诊断，含国补退出）')

    # 事件研究 D2：基线 2021-06~2021-12 + 2022-01 归零，leads 2022-02~05
    base = months_between('2021-06', '2021-12') + [pd.Period('2022-01', 'M')]
    lag_m = months_between('2022-02', '2022-12')
    ms = base + lag_m
    y = dser.loc[ms].values
    cols = [np.ones(len(ms))]
    for m in lag_m:
        cols.append(np.array([1.0 if x == m else 0.0 for x in ms]))
    X = np.column_stack(cols)
    beta, u, _ = ols_fit(y, X)
    V = nw_cov(X, u, lag=2)
    n, k = X.shape
    se = np.sqrt(np.diag(V))
    lead_idx = [1, 2, 3, 4]  # 2022-02~05
    F, p, q = f_test(beta, V, lead_idx, n - k)
    leads = []
    for j, m in enumerate(lag_m[:4]):
        leads.append({'ym': str(m), 'coef': float(beta[j + 1]), 'se': float(se[j + 1]),
                      'z': float(beta[j + 1] / se[j + 1])})
    lags = [{'ym': str(m), 'coef': float(beta[j + 1]), 'se': float(se[j + 1])}
            for j, m in enumerate(lag_m[4:])]
    out['D2'] = {'leads': leads, 'lags': lags, 'joint_F': F, 'joint_p': p, 'df': int(n - k),
                 'max_abs_z_lead': float(max(abs(l['z']) for l in leads))}

    # ---------------- D1b ITS（条件触发）
    def build_X(ms, t0, covid=True):
        cols = [np.ones(len(ms))]
        for mm in range(2, 13):
            cols.append(np.array([1.0 if x.month == mm else 0.0 for x in ms]))
        cols.append(np.array([float((x - t0).n) for x in ms]))
        if covid:
            cols.append(np.array([1.0 if str(x) in ('2020-02', '2020-03', '2020-04') else 0.0 for x in ms]))
        return np.column_stack(cols)

    def its(est_a, est_b, fc_a, fc_b, covid=True):
        est_ms = months_between(est_a, est_b)
        fc_ms = months_between(fc_a, fc_b)
        t0 = est_ms[0]
        y = np.log(d.loc[est_ms, 'ice']).values
        X = build_X(est_ms, t0, covid)
        beta, u, xtx_inv = ols_fit(y, X)
        n, k = X.shape
        sigma2 = float(u @ u / (n - k))
        Xf = build_X(fc_ms, t0, covid)
        pred = Xf @ beta
        act = np.log(d.loc[fc_ms, 'ice']).values
        err = act - pred
        eff = float(err.mean())
        xbar = Xf.mean(axis=0)
        var = sigma2 * (1.0 / len(fc_ms) + float(xbar @ xtx_inv @ xbar))
        se = float(np.sqrt(var))
        tc = stats.t.ppf(0.975, n - k)
        return {'est': f'{est_a}~{est_b}', 'fc': f'{fc_a}~{fc_b}', 'n_est': n, 'n_fc': len(fc_ms),
                'beta': eff, 'se': se, 'ci': [eff - tc * se, eff + tc * se],
                't': eff / se, 'df': int(n - k), 'sigma': float(np.sqrt(sigma2)),
                'detail': [{'ym': str(m), 'actual': float(a), 'pred': float(pp)}
                           for m, a, pp in zip(fc_ms, act, pred)]}

    out['D1b'] = its('2016-01', '2022-03', '2022-06', '2022-12', covid=True)
    out['D1b_placebo_2021'] = its('2016-01', '2020-12', '2021-06', '2021-12', covid=True)
    out['D1b_placebo_2019'] = its('2014-01', '2018-12', '2019-06', '2019-12', covid=True)
    out['D1b_rob1'] = its('2017-01', '2022-03', '2022-06', '2022-12', covid=True)
    out['D1b_rob2'] = its('2016-01', '2022-03', '2022-06', '2022-12', covid=False)

    # ---------------- 判定
    d1 = out['D1']
    f1 = abs(d1['beta']) >= 0.05
    f2 = not (out['D2']['joint_p'] < 0.10 and out['D2']['max_abs_z_lead'] > 2)
    ci = d1['ci']
    f3 = (ci[0] > 0 or ci[1] < 0) and (ci[1] - ci[0]) <= 2 * abs(d1['beta'])
    f4 = np.sign(d1['beta']) == np.sign(out['D3']['beta'])
    verdict_gates = {'F1_amplitude': bool(f1), 'F2_pretrend': bool(f2),
                     'F3_precision': bool(f3), 'F4_robust': bool(f4),
                     'F5_attribution': False,
                     'D1_pretrend_F': out['D2']['joint_F'], 'D1_pretrend_p': out['D2']['joint_p'],
                     'D1_max_abs_z_lead': out['D2']['max_abs_z_lead']}

    if not f2:
        # 触发备用设计
        p1 = out['D1b_placebo_2021']; p2 = out['D1b_placebo_2019']
        f2b = abs(p1['t']) < 2 and abs(p2['t']) < 2
        b = out['D1b']; ci_b = b['ci']
        f3b = (ci_b[0] > 0 or ci_b[1] < 0) and (ci_b[1] - ci_b[0]) <= 2 * abs(b['beta'])
        f4b = np.sign(b['beta']) == np.sign(out['D1b_rob1']['beta']) == np.sign(out['D1b_rob2']['beta'])
        f1b = abs(b['beta']) >= 0.05
        verdict_gates.update({'trigger': 'D1 F2 未过 → 启用 D1b',
                              'F1b_amplitude': bool(f1b), 'F2b_placebo': bool(f2b),
                              'F3b_precision': bool(f3b), 'F4b_robust': bool(f4b),
                              'placebo_2021_t': p1['t'], 'placebo_2019_t': p2['t']})
        if f2b and f3b and f4b:
            out['verdict'] = 'conditional（情景）' if not f1b else 'conditional'
            out['primary_estimate'] = b
        else:
            out['verdict'] = 'no'
            out['primary_estimate'] = None
    else:
        out['verdict'] = 'conditional' if (f1 and f3 and f4) else 'no'
        out['primary_estimate'] = d1

    out['gates'] = verdict_gates
    out['note'] = ('D1 用 NEV 作对照；NEV 2022 同比 +46%~+128%，ICE −5%~−36%，两组趋势不同步，'
                   'F2 大概率不过，故预设 D1b（ITS）备用设计。')
    return out


# ================================================================ A2
def a2():
    out = {}
    RESTRICTED = ['北京', '上海', '天津', '浙江', '海南', '贵州']
    pv = PROV[PROV['province'] != '广东'].copy()
    ctrl_provs = sorted([p for p in pv['province'].unique() if p not in RESTRICTED])
    panel = PROV[(PROV['province'] == '广东') | (PROV['province'].isin(ctrl_provs))].copy()
    panel['treat_prov'] = (panel['province'] == '广东').astype(float)
    panel['ly'] = np.log(panel['total'].astype(float))

    def design(panel_df, post_ms, fe_prov=True, fe_month=True, inter=None):
        provs = sorted(panel_df['province'].unique())
        mss = sorted(panel_df['ym'].unique())
        cols = [np.ones(len(panel_df))]
        if fe_prov:
            for p in provs[1:]:
                cols.append((panel_df['province'] == p).astype(float).values)
        if fe_month:
            for m in mss[1:]:
                cols.append((panel_df['ym'] == m).astype(float).values)
        if inter is not None:
            cols.append(inter)
        return np.column_stack(cols)

    def run_did(df_, post_ms, label, seed=None):
        df_ = df_.copy()
        postset = set(pd.Period(m, 'M') for m in post_ms)
        df_['exposed'] = ((df_['ym'].isin(postset)) & (df_['treat_prov'] == 1)).astype(float)
        y = df_['ly'].values
        X = design(df_, post_ms, inter=df_['exposed'].values)
        beta, u, _ = ols_fit(y, X)
        b = float(beta[-1])
        V = cluster_cov(X, u, df_['province'].values)
        se = float(np.sqrt(V[-1, -1]))
        n, k = X.shape
        tc = stats.t.ppf(0.975, len(df_['province'].unique()) - 1)
        return {'label': label, 'beta': b, 'se_cluster': se,
                'ci_cluster': [b - tc * se, b + tc * se],
                'n_obs': int(n), 'n_prov': int(df_['province'].nunique()),
                'n_pre': int(df_['ym'].nunique() - len(postset)),
                'n_post': int(len(postset)), 't': b / se}

    # D1 主设计
    p1 = panel[panel['ym'] <= pd.Period('2020-12', 'M')]
    p1 = p1[p1['ym'] >= pd.Period('2012-01', 'M')]
    post1 = [str(m) for m in pd.period_range('2019-06', '2020-12', freq='M')]
    out['D1'] = run_did(p1, post1, 'D1 2012-01~2020-12，广东 vs 25 非限购省')

    # D2 短窗
    p2 = panel[(panel['ym'] >= pd.Period('2017-01', 'M')) & (panel['ym'] <= pd.Period('2019-12', 'M'))]
    post2 = [str(m) for m in pd.period_range('2019-06', '2019-12', freq='M')]
    out['D2'] = run_did(p2, post2, 'D2 短窗 2017-01~2019-12')

    # D3 去疫情
    p3 = p1[~p1['ym'].isin([pd.Period('2020-02', 'M'), pd.Period('2020-03', 'M'), pd.Period('2020-04', 'M')])]
    out['D3'] = run_did(p3, post1, 'D3 去 2020-02~04')

    # D4 假事件 2015-06
    p4 = panel[(panel['ym'] >= pd.Period('2012-01', 'M')) & (panel['ym'] <= pd.Period('2016-12', 'M'))]
    post4 = [str(m) for m in pd.period_range('2015-06', '2016-12', freq='M')]
    out['D4'] = run_did(p4, post4, 'D4 假事件 2015-06')

    # 事件研究：2017-01~2020-12，ref 2019-05
    pe = panel[(panel['ym'] >= pd.Period('2017-01', 'M')) & (panel['ym'] <= pd.Period('2020-12', 'M'))].copy()
    lead_ms = [str(m) for m in pd.period_range('2018-06', '2019-04', freq='M')]
    lag_ms = [str(m) for m in pd.period_range('2019-06', '2020-12', freq='M')]
    Z0 = design(pe, [], fe_prov=True, fe_month=True)
    cols = [Z0[:, j] for j in range(Z0.shape[1])]
    for m in lead_ms + lag_ms:
        cols.append(((pe['ym'] == pd.Period(m, 'M')) & (pe['treat_prov'] == 1)).astype(float).values)
    X = np.column_stack(cols)
    beta, u, _ = ols_fit(pe['ly'].values, X)
    V = cluster_cov(X, u, pe['province'].values)
    se = np.sqrt(np.diag(V))
    start = X.shape[1] - len(lead_ms) - len(lag_ms)
    lead_idx = list(range(start, start + len(lead_ms)))
    F, p, q = f_test(beta, V, lead_idx, pe['province'].nunique() - 1)
    out['ES'] = {'leads': [{'ym': m, 'coef': float(beta[start + j]), 'se': float(se[start + j]),
                            'z': float(beta[start + j] / se[start + j])} for j, m in enumerate(lead_ms)],
                 'lags': [{'ym': m, 'coef': float(beta[start + len(lead_ms) + j]),
                           'se': float(se[start + len(lead_ms) + j])} for j, m in enumerate(lag_ms)],
                 'joint_F': F, 'joint_p': p,
                 'max_abs_z_lead': float(max(abs(beta[start + j] / se[start + j]) for j in range(len(lead_ms))))}

    # D5 置换：随机挑一个对照省当处理省
    rng = np.random.default_rng(20190602)
    y = p1['ly'].values
    Z = design(p1, post1)
    beta_z, u_z, _ = ols_fit(y, Z)
    y_res = y - Z @ beta_z
    zz_inv = np.linalg.pinv(Z.T @ Z)
    betas = []
    for _ in range(200):
        cand = rng.choice(ctrl_provs)
        v = ((p1['province'] == cand) & (p1['ym'].isin([pd.Period(m, 'M') for m in post1]))).astype(float).values
        vr = v - Z @ (zz_inv @ (Z.T @ v))
        betas.append(float((vr @ y_res) / (vr @ vr)))
    betas = np.array(betas)
    b_act = out['D1']['beta']
    p_perm = float((1 + np.sum(np.abs(betas) >= abs(b_act))) / (1 + len(betas)))
    out['D5'] = {'n_placebo': int(len(betas)), 'placebo_mean': float(betas.mean()),
                 'placebo_sd': float(betas.std(ddof=1)), 'placebo_q05': float(np.quantile(betas, 0.05)),
                 'placebo_q95': float(np.quantile(betas, 0.95)),
                 'p_two_sided': p_perm, 'actual': b_act}

    # 规模参考：政策增量 vs 广东年销量
    gd = PROV[PROV['province'] == '广东'].set_index('ym')['total']
    out['scale'] = {'gd_2019_total': float(gd.loc['2019-01':'2019-12'].sum()),
                    'gd_monthly_2019_mean': float(gd.loc['2019-01':'2019-12'].mean()),
                    'policy_increment_per_year': 140000.0,
                    'implied_pct_of_2019_annual': float(140000.0 / gd.loc['2019-01':'2019-12'].sum())}

    # 判定
    d1 = out['D1']; es = out['ES']
    f1 = abs(d1['beta']) >= 0.015
    f2 = not (es['joint_p'] < 0.10 and es['max_abs_z_lead'] > 2)
    f3 = es is not None and out['D5']['p_two_sided'] < 0.10
    ci = d1['ci_cluster']
    f4 = (np.sign(d1['beta']) == np.sign(out['D2']['beta']) == np.sign(out['D3']['beta'])
          and abs(out['D4']['beta']) < 2 * out['D4']['se_cluster'])
    out['gates'] = {'F1_amplitude': bool(f1), 'F2_pretrend': bool(f2), 'F3_precision_perm': bool(f3),
                    'F4_robust': bool(f4), 'F5_attribution': 'conditional-only',
                    'pretrend_p': es['joint_p'], 'max_abs_z_lead': es['max_abs_z_lead'],
                    'perm_p': out['D5']['p_two_sided']}
    if f2 and f3 and f4:
        out['verdict'] = 'conditional' if (f1 is False) else 'yes'
        if f1 is False:
            out['verdict'] = 'conditional（情景）'
        else:
            out['verdict'] = 'conditional'  # F5：同期国补退坡
    else:
        out['verdict'] = 'no'
    return out


if __name__ == '__main__':
    res = {'A1': a1(), 'A2': a2()}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, 'A_batch_estimates.json'), 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=2, default=str)

    print('=' * 70)
    print('A1  2022-06 燃油车购置税减半')
    a = res['A1']
    for k in ['D1', 'D3', 'D4']:
        x = a[k]
        print(f"  {x['label']}: beta={x['beta']:+.4f} se={x['se']:.4f} CI=[{x['ci'][0]:+.4f},{x['ci'][1]:+.4f}] "
              f"n_pre={x['n_pre']} n_post={x['n_post']} dlog_ice={x['dlog_ice']:+.3f} dlog_nev={x['dlog_nev']:+.3f}")
    print(f"  D2 事件研究: 前趋势联合F={a['D2']['joint_F']:.2f} p={a['D2']['joint_p']:.4f} "
          f"max|z|={a['D2']['max_abs_z_lead']:.2f}")
    for l in a['D2']['leads']:
        print(f"     lead {l['ym']}: {l['coef']:+.4f} (z={l['z']:+.2f})")
    b = a['D1b']
    print(f"  D1b ITS: effect={b['beta']:+.4f} se={b['se']:.4f} CI=[{b['ci'][0]:+.4f},{b['ci'][1]:+.4f}] "
          f"t={b['t']:+.2f} n_est={b['n_est']}")
    print(f"    placebo2021 t={a['D1b_placebo_2021']['t']:+.2f} ({a['D1b_placebo_2021']['beta']:+.4f})  "
          f"placebo2019 t={a['D1b_placebo_2019']['t']:+.2f} ({a['D1b_placebo_2019']['beta']:+.4f})")
    print(f"    rob1(2017起)={a['D1b_rob1']['beta']:+.4f}  rob2(无疫情哑变量)={a['D1b_rob2']['beta']:+.4f}")
    print(f"  gates: {a['gates']}")
    print(f"  >>> A1 verdict: {a['verdict']}")

    print('=' * 70)
    print('A2  2019-06 广深增配')
    c = res['A2']
    for k in ['D1', 'D2', 'D3', 'D4']:
        x = c[k]
        print(f"  {x['label']}: beta={x['beta']:+.4f} se={x['se_cluster']:.4f} "
              f"CI=[{x['ci_cluster'][0]:+.4f},{x['ci_cluster'][1]:+.4f}] n_obs={x['n_obs']} "
              f"n_pre={x['n_pre']} n_post={x['n_post']}")
    es = c['ES']
    print(f"  ES 前趋势联合F={es['joint_F']:.2f} p={es['joint_p']:.4f} max|z|={es['max_abs_z_lead']:.2f}")
    for l in es['leads'][-6:]:
        print(f"     lead {l['ym']}: {l['coef']:+.4f} (z={l['z']:+.2f})")
    print(f"  D5 置换: p={c['D5']['p_two_sided']:.4f} placebo_sd={c['D5']['placebo_sd']:.4f} "
          f"q05={c['D5']['placebo_q05']:+.4f} q95={c['D5']['placebo_q95']:+.4f}")
    print(f"  scale: {c['scale']}")
    print(f"  gates: {c['gates']}")
    print(f"  >>> A2 verdict: {c['verdict']}")
