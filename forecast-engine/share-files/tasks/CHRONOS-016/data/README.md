# CHRONOS-016/data 说明

| 文件 | 用途 | 来源 | 重建 |
|---|---|---|---|
| `adcodes_cpca_0.5.5.csv` | 城市→省字典的行政区划底表（adcode 12 位 + 名称 + 经纬度） | cpca 0.5.5 `cpca/resources/adcodes.csv`（MIT；数据为民政部行政区划代码快照） | 无需重建；行政区划调整后替换本文件并重跑 `stage6f_city_province_dict.py` |

- 仅作离线字典构建，不联网、不入库、不供生产请求直接读取。
- 字典产物在 `../outputs/city_province_dict_20261214.csv`（city/province/province_full/matched_name/adcode/method/rows_all/rows_202607_11）。
- 原始包安装位置 `forecast-engine/temp/20261214-city-map/pkgs` 属一次性环境，可清理；清理后本 CSV 仍可支撑重跑。
