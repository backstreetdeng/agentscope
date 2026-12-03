# 数据落地区使用说明

本目录同时是项目共享状态入口，所以“放数据”不需要新建目录，直接把文件放在 **本目录根下** 即可。文件名不要求规范。

## 怎么放

1. 把 xlsx / csv 文件直接拖进 `forecast-engine/share-files/`（不要放进 `tasks/`、`deliverables/` 等子目录）。
2. 不用改名、不用加日期；系统按“表头结构”认数据源，不靠文件名。
3. 同一个月同一类数据有多份时，**修改时间最新的那份生效**，旧文件不会被累加，只记一次“替换”。
4. 放完通知执行方跑一次扫描与入库；或自行执行（见文末）。

## 会被识别和忽略的文件

- 只扫描本目录根下、扩展名为 `.xlsx / .xlsm / .xls / .csv / .tsv` 的文件。
- `.md / .docx / .pdf / .pptx / .html / 图片 / 脚本` 等文档、报告、任务文件一律忽略，不会当成待入库数据。
- 能解析出已登记表结构的文件 → 进入“可入库候选”。
- 认不出的表格 → 进入“待确认”清单，列出文件名、大小、修改时间和我判断的可能类型，由你一句话定性；不会静默跳过，也不会自动入库。
- 子目录不扫描。

## 入库前会发生什么

1. 按数据源卡校验字段与取值（缺字段、月份非法、数量为负等直接判无效）。
2. 与库内重叠月份逐格比对，容差为 0。
3. 完全一致才继续；任何不一致立即停止、不写库，并报警列出冲突样本。
4. 只在“新增月份”上增量写入，并生成新批次号 `YYYYMMDD-<文件sha256前12位>`。
5. 每次真正入库都写台账：文件、行数、新增行数、批次、时间、结果。

早于库内起始月的历史月份默认不写，需显式加 `--allow-history`。

## 命令

在项目根目录执行：

```powershell
..\Scripts\python.exe scripts\data_pipeline.py init        # 首次建元数据表并登记数据源卡
..\Scripts\python.exe scripts\data_pipeline.py scan        # 看哪些文件可入库、哪些待确认
..\Scripts\python.exe scripts\data_pipeline.py run         # 只校验+比对，不写库
..\Scripts\python.exe scripts\data_pipeline.py run --apply # 校验通过才增量入库
..\Scripts\python.exe scripts\data_pipeline.py freshness   # 哪些核心表过期、过期几个月
..\Scripts\python.exe scripts\data_pipeline.py ledger      # 最近入库台账
```

## 数据源卡

数据源卡存在业务库 `external_data.data_source_card`，记录名称、口径说明、字段清单、覆盖年月、提供人、提供日期、对应入库表、最新批次、最新数据月份，可直接用 SQL 或 `cards` 命令查询。
