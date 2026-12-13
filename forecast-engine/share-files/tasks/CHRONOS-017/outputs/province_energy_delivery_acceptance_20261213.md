# 省级四类交付切换验收清单（CHRONOS-017-BU，2026-12-13）

- 切换日期：2026-12-13（交付口径生效月 2026-12，视界 h1/3/6/12）。
- 任务来源：2026-12-13 交接记录（HANDOFF/上一会话）记载的用户 Agent Inbox 指令；
  原话未随本产物保存，引用以交接记录为准。
- 切换内容：省级四类交付由固定份额 TD_A 改为 BU_recon；省级总量维持 A_share 不动；
  无样本/不可用格回退滚动 12 月份额（share_fallback）。
- 边界：只读数据、未写库、未改 Chronos-2 参数、未重启 7860/8808、未推送。

## 复现命令

```
cd forecast-engine
../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage7d_province_energy_delivery.py
cd ..
E:\AI\data\envs\helloagent\Scripts\python.exe -B -m unittest tests.test_forecast_results_api
E:\AI\data\envs\helloagent\Scripts\python.exe -B temp/20261213-energy-delivery/verify_energy_7861.py check
```

## 验收项

| # | 验收项 | 结果 | 证据 |
|---|---|---|---|
| 1 | 四类加总精确等于该省 A_share 总量锚 | 通过 | 496 格逐省最大差 0；API 31 省逐省四类和=锚 |
| 2 | 逐格标注方法 bu_recon / share_fallback | 通过 | 496 格：bu_recon 464、share_fallback 32 |
| 3 | 回退格确为无样本/不可用格 | 通过 | 8 格×4 视界：内蒙古纯电、北京混动、吉林纯电、山西纯电、西藏纯电/混动、贵州纯电、黑龙江纯电（P2 判不可用） |
| 4 | 保留 TD_A 对照 | 通过 | 每格 `td_a_value`；`province_energy_switch_20261213.csv` |
| 5 | 逐层×逐视界 WAPE 差 | 通过 | 大/中/小/受限 × h1/3/6/12 全部 BU_recon 优于 TD_A（−0.87~−6.32pp） |
| 6 | 逐省改善/变差 | 通过 | h1 改善 30 省/变差 1 省；h3 29/2；h6 21/10；h12 24/7 |
| 7 | API 返回新值与每格方法 | 通过 | `/forecast/v1/province/energy` 200，124 格，method_summary 116/8 |
| 8 | API 多视界与过滤 | 通过 | horizon=3→2027-02；energy=bev→31；province=广东→4；非法参数 400 |
| 9 | 页面同步并注明混合口径 | 通过 | 7861 渲染：折叠区展开、方法列含 BU_recon/份额回退、无「暂不可用」 |
| 10 | 契约测试 | 通过 | `tests/test_forecast_results_api.py` 23/23 |
| 11 | JS 语法 | 通过 | `node --check assets/forecast-engine.js` |
| 12 | 7861 临时实例 | 通过 | 7/7 请求通过后关闭，7860/8808 未占用未重启 |
| 13 | 产物区分度 | 通过 | 5 份产物 SHA256 互不相同 |

## 逐层×视界 WAPE（类级，24 起点 2023-12~2025-11）

| 层 | h1 | h3 | h6 | h12 |
|---|---:|---:|---:|---:|
| 大 TD_A → BU_recon | 17.54→13.41（−4.13） | 21.40→18.56（−2.84） | 24.73→22.40（−2.33） | 32.20→25.88（−6.32） |
| 中 TD_A → BU_recon | 20.58→15.62（−4.96） | 24.00→20.11（−3.89） | 28.00→24.32（−3.68） | 36.79→30.92（−5.87） |
| 小 TD_A → BU_recon | 23.54→18.87（−4.67） | 27.67→24.51（−3.16） | 29.77→27.09（−2.68） | 36.38→35.51（−0.87） |
| 受限 TD_A → BU_recon | 23.25→19.56（−3.69） | 23.94→20.57（−3.37） | 26.89→24.48（−2.41） | 32.74→27.40（−5.34） |

## 产物与哈希（SHA256）

| 文件 | SHA256 |
|---|---|
| province_energy_delivery_20261213.csv | B9503882F90F45D084B8ABCC95AEF82D599070E69A2AD8A8F1A2358F78997CA7 |
| province_energy_delivery_20261213.json | 49C47D9748773CAA47E0671513454CF88205182C5D0B33F9793ACC57D218911E |
| province_energy_delivery_20261213.md | F604B3C5F3483986AEAEC410B550A72CF87A8DD73AC151DC38F20A666F449A59 |
| province_energy_switch_20261213.csv | 86048ED83969190B4F696EE65490746DAC35B9E893E5738EE34A4102F115FC4E |
| province_energy_switch_20261213.md | 5C961A38301D90AEDBF575435159CE2230C98CC7499E549137591F3446A18D5A |

## 已知边界

- 全国加总：逐省锚取整后，h3 省加总比全国锚少 1 辆、h6 多 1 辆（h1/h12 一致），
  属整数取整，不是模型分歧；省级逐省恒等为 0 差。
- 回测对照来自 stage7c 24 起点；切换后交付值为 2026-12 起，二者不混作同一评估窗。
- 受限省仍按 cell tier 标注，仅参考；页面与接口均标 `production=false`，不作业务承诺。
- 7860 未重启（新页面/接口需重启才在线上生效）；本轮只在 7861 临时实例验收。
