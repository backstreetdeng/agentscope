"""MKT-001 Phase 2：竞品对标常驻知识库。

只做三件事：礼貌采集、结构化入库、只读检索。
主存为 PostgreSQL `knowledge` schema（B-01 已授权）；DB 不可用时回退本地文件并显式标注 db_skipped。
"""

VERSION = "mkt001-knowledge-v1"
