# 车主之家车型销量榜（xl16888）采集与入库

来源：`xl.16888.com` 车型销量排行榜。第三方整理，**不是乘联会官方直发**；自述不含进口车型，按车系聚合。
正式表：`external_data.xl16888_model_sales_monthly`，粒度=源站车型（车系）×自然月，唯一键 `(model_id, period)`。

## 采集

工具：`scripts/collect_xl16888_sales.py`

依赖：项目 Python 环境（`E:/AI/data/envs/helloagent/Scripts/python.exe`）+ `requests`、`beautifulsoup4`。
采集阶段只读公开网页，不连数据库。

```bat
:: 在项目根目录执行；月份区间必填
..\Scripts\python.exe scripts\collect_xl16888_sales.py --start 2026-09 --end 2026-10

:: 指定输出（默认 data/xl16888/xl16888_<起>_<止>.csv）
..\Scripts\python.exe scripts\collect_xl16888_sales.py --start 2022-01 --end 2026-10 ^
    --out data\xl16888\xl16888_202201_202610.csv
```

| 参数 | 说明 |
| --- | --- |
| `--start` / `--end` | 必填，`YYYY-MM`，含起止月 |
| `--out` | 输出 CSV；默认 `data/xl16888/xl16888_<start>_<end>.csv` |
| `--no-resume` | 默认续采：跳过输出 CSV 中已有月份；加此参数才重采 |
| `--delay` / `--timeout` / `--retries` | 翻页间隔 0.3s / 单页超时 20s / 重试 3 次 |
| `--max-pages` | 单月最大页数，默认 80 |

输出列固定：`月份,车型ID,车型,销量,厂商,指导价(万元)`，与入库脚本对齐。

失败与续采：任一月份失败会记录并继续其余月份，进程以退出码 1 结束；**重跑同一命令即可**，
已成功月份自动跳过。每次只在整月所有页抓取成功后追加，不会留下半截月份。

## 入库

工具：`ops/import_xl16888_sales.py`

```bat
:: 只校验并出统计（dry-run，默认）
..\Scripts\python.exe ops\import_xl16888_sales.py --input data\xl16888\xl16888_full_202201_202610.csv

:: 建表并入库（按输入覆盖月份整月替换）
..\Scripts\python.exe ops\import_xl16888_sales.py --input data\xl16888\xl16888_full_202201_202610.csv --apply
```

口径说明：来源未声明销量口径，表内 `sales_caliber=retail_inferred`（零售，推断），
依据是月度总量与乘联会零售差 0.26%~2.30%、与上险月度合计中位比值 1.0001；
能源类型来源无字段，仅按车型名明确后缀推断，未标注行不能当作完整能源分类。
详见 `outputs/DATA-001/xl16888-import-20261207/REPORT.md`。
