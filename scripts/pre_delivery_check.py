# -*- coding: utf-8 -*-
"""交付前五项自查（把 2026-11-30 复盘清单变成可执行卡点）。

用法（从项目根执行，Python 用父环境）：
    ..\\Scripts\\python.exe scripts/pre_delivery_check.py consumer public.chunks
    ..\\Scripts\\python.exe scripts/pre_delivery_check.py distinct a.csv b.csv c.csv
    ..\\Scripts\\python.exe scripts/pre_delivery_check.py deps scripts/foo.py
    ..\\Scripts\\python.exe scripts/pre_delivery_check.py label --table public.x --expect-caliber 上险 --expect-month 2026-05
    ..\\Scripts\\python.exe scripts/pre_delivery_check.py attribution "docs/*.md"
    ..\\Scripts\\python.exe scripts/pre_delivery_check.py all --config temp/pre_delivery.json

退出码：任一项 FAIL 返回 1，否则 0。缺参数只打印用法，不抛异常。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path(__file__).with_suffix(".json")

# 消费方检查扫描范围（复盘口径：app.py + 六个代码目录）
CONSUMER_SCAN_PATHS = ("app.py", "agents", "tools", "integrations", "automation", "scripts", "forecast-engine")
CONSUMER_SUFFIXES = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html",
    ".sql", ".ps1", ".cmd", ".bat", ".sh", ".json", ".yml", ".yaml",
}
ATTRIBUTION_SUFFIXES = {
    ".md", ".txt", ".py", ".json", ".yml", ".yaml", ".html", ".sql",
    ".ps1", ".cmd", ".bat",
}
FILE_SUFFIXES = {
    ".csv", ".tsv", ".xlsx", ".xls", ".json", ".md", ".txt", ".py", ".sql",
    ".html", ".htm", ".js", ".css", ".parquet", ".zip", ".pptx", ".docx", ".pdf",
}
SKIP_DIR_NAMES = {
    "__pycache__", ".git", "node_modules", ".pytest_cache", ".venv", "venv",
    "outputs", "runtime", "temp", "backup", ".mypy_cache", ".ruff_cache",
}
MAX_TEXT_BYTES = 2 * 1024 * 1024

TABLE_RE = re.compile(r"^[A-Za-z_][\w$]*\.[A-Za-z_][\w$]*$")
BARE_TABLE_RE = re.compile(r"^[A-Za-z_][\w$]*$")

ABS_WIN_RE = re.compile(r"(?<![\w])([A-Za-z]:[\\/][^\s\"'`<>|\r\n]*)")
ABS_UNC_RE = re.compile(r"(?<![\w.\\])(\\\\[A-Za-z0-9_.-]+\\[^\s\"'`<>|\r\n]*)")

ATTRIBUTION_TRIGGER_RE = re.compile(
    r"用户要求|用户决定|用户口径|按用户指示|用户指定|用户明确要求|用户明确指定|用户确认"
)
CITATION_RE = re.compile(
    r"https?://"
    r"|\b20\d{2}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?"
    r"|\b20\d{6}\b"
    r"|[\u300c\u201c\"][^\u300d\u201d\"]{10,}[\u300d\u201d\"]"
    r"|\b[\w./-]+\.(?:md|py|txt|json|sql|docx?|xlsx?|csv|html?)\b(?::\d+)?"
    r"|第\s*\d+\s*行|原话|对话|会话|聊天记录|转述"
)

MONTH_COLUMNS = (
    "sales_month", "month", "ym", "period", "monitor_date", "publish_date",
    "fetched_at", "created_at", "collected_at", "updated_at", "stat_date",
    "month_start", "date",
)
DATE_TYPES = ("date", "timestamp", "timestamp with time zone", "timestamp without time zone")

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


@dataclass
class CheckResult:
    name: str
    status: str
    details: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _read_text(path: Path) -> str | None:
    """读文本；二进制/不可读返回 None。"""
    try:
        if path.stat().st_size > MAX_TEXT_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _iter_files(root: Path, entries: Iterable[str], suffixes: set[str]):
    for entry in entries:
        base = root / entry
        if base.is_file():
            if base.suffix.lower() in suffixes:
                yield base
            continue
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in suffixes:
                continue
            rel_parts = path.relative_to(root).parts[:-1]
            if any(part in SKIP_DIR_NAMES for part in rel_parts):
                continue
            try:
                if path.stat().st_size > MAX_TEXT_BYTES:
                    continue
            except OSError:
                continue
            yield path


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _merge(name: str, results: list[CheckResult]) -> CheckResult:
    if not results:
        return CheckResult(name, SKIP, ["未配置该项"])
    statuses = {r.status for r in results}
    status = FAIL if FAIL in statuses else (PASS if PASS in statuses else SKIP)
    details: list[str] = []
    for idx, item in enumerate(results, 1):
        text = "；".join(item.details) if item.details else ""
        details.append(f"第{idx}组｜{item.status}｜{text}")
    return CheckResult(name, status, details)


def _print_results(results: list[CheckResult]) -> int:
    fails = sum(1 for r in results if r.status == FAIL)
    passes = sum(1 for r in results if r.status == PASS)
    skips = sum(1 for r in results if r.status == SKIP)
    verdict = "不通过" if fails else "通过"
    print(f"=== 交付前自查结论：{verdict}（FAIL {fails} / PASS {passes} / SKIP {skips}） ===")
    for item in results:
        print(f"[{item.status}] {item.name}")
        for detail in item.details:
            print(f"    - {detail}")
    return 1 if fails else 0


# ---------------------------------------------------------------------------
# 1. 消费方检查
# ---------------------------------------------------------------------------

def _classify_spec(spec: str, root: Path) -> str:
    if Path(spec).suffix.lower() in FILE_SUFFIXES:
        return "file"
    if "/" in spec or "\\" in spec:
        return "file"
    if TABLE_RE.match(spec):
        return "table"
    if (root / spec).exists():
        return "file"
    if BARE_TABLE_RE.match(spec):
        return "table"
    return "file"


def _table_patterns(spec: str) -> list[re.Pattern]:
    if TABLE_RE.match(spec):
        bare = spec.split(".", 1)[1]
        return [
            re.compile(rf"(?<![\w.]){re.escape(spec)}(?![\w])", re.IGNORECASE),
            re.compile(
                rf"\b(?:from|join|into|update|table|truncate(?:\s+table)?)\s+"
                rf"(?:[\w]+\s*\.\s*)?\"?{re.escape(bare)}\"?\b",
                re.IGNORECASE,
            ),
        ]
    return [
        re.compile(
            rf"\b(?:from|join|into|update|table|truncate(?:\s+table)?)\s+"
            rf"(?:[\w]+\s*\.\s*)?\"?{re.escape(spec)}\"?\b",
            re.IGNORECASE,
        ),
        re.compile(rf"[\"']{re.escape(spec)}[\"']"),
    ]


def _file_needles(spec: str, root: Path) -> list[str]:
    path = Path(spec)
    abs_path = path if path.is_absolute() else (root / spec)
    try:
        rel = abs_path.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        rel = abs_path.as_posix()
    needles = {spec, rel, path.name, abs_path.as_posix()}
    return [n for n in needles if n]


def check_consumers(
    specs: list[str],
    root: Path = PROJECT_ROOT,
    scan_paths: Iterable[str] = CONSUMER_SCAN_PATHS,
) -> CheckResult:
    name = "1. 消费方检查"
    if not specs:
        return CheckResult(name, SKIP, ["缺少参数：至少给一个表名或文件路径"])

    table_specs: dict[str, list[re.Pattern]] = {}
    file_specs: dict[str, list[str]] = {}
    for spec in specs:
        if _classify_spec(spec, root) == "table":
            table_specs[spec] = _table_patterns(spec)
        else:
            file_specs[spec] = _file_needles(spec, root)

    hits: dict[str, list[str]] = {spec: [] for spec in specs}
    total: dict[str, int] = {spec: 0 for spec in specs}
    self_path = Path(__file__).resolve()

    for path in _iter_files(root, scan_paths, CONSUMER_SUFFIXES):
        if path.resolve() == self_path:
            continue
        text = _read_text(path)
        if text is None:
            continue
        rel = _relative(path, root)
        for lineno, line in enumerate(text.splitlines(), 1):
            for spec, patterns in table_specs.items():
                if any(p.search(line) for p in patterns):
                    total[spec] += 1
                    if len(hits[spec]) < 8:
                        hits[spec].append(f"{rel}:{lineno}")
            for spec, needles in file_specs.items():
                if any(needle in line for needle in needles):
                    total[spec] += 1
                    if len(hits[spec]) < 8:
                        hits[spec].append(f"{rel}:{lineno}")

    details: list[str] = []
    any_fail = False
    for spec in specs:
        if total[spec]:
            detail = f"{spec}：命中 {total[spec]} 处"
            if hits[spec]:
                detail += "，示例：" + "、".join(hits[spec])
            details.append(detail)
        else:
            any_fail = True
            kind = "表" if spec in table_specs else "文件"
            details.append(f"{spec}：0 处引用，{kind}没有任何代码在读/写，视为未接上")

    return CheckResult(name, FAIL if any_fail else PASS, details)


# ---------------------------------------------------------------------------
# 2. 产出区分度检查
# ---------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_distinct(paths: list[str], root: Path = PROJECT_ROOT) -> CheckResult:
    name = "2. 产出区分度检查"
    if len(paths) < 2:
        return CheckResult(name, SKIP, ["缺少参数：至少给两个文件路径"])

    resolved = [Path(p) if Path(p).is_absolute() else root / p for p in paths]
    missing = [str(p) for p in resolved if not p.is_file()]
    if missing:
        return CheckResult(name, FAIL, ["文件不存在，无法比对：" + "、".join(missing)])

    hashes: list[tuple[str, str]] = []
    for path in resolved:
        try:
            hashes.append((_relative(path, root), _sha256(path)))
        except OSError as exc:
            return CheckResult(name, FAIL, [f"读取失败：{_relative(path, root)}（{type(exc).__name__}）"])

    unique = {digest for _, digest in hashes}
    if len(unique) == 1:
        digest = next(iter(unique))
        details = [f"全部 {len(hashes)} 份文件 SHA256 相同：{digest[:16]}…，说明改动没生效"]
        details.extend(f"{rel}：{digest[:16]}…" for rel, digest in hashes)
        return CheckResult(name, FAIL, details)

    details = [f"{len(unique)} 个不同哈希，产出有区分度"]
    details.extend(f"{rel}：{digest[:16]}…" for rel, digest in hashes)
    return CheckResult(name, PASS, details)


# ---------------------------------------------------------------------------
# 3. 依赖封闭检查
# ---------------------------------------------------------------------------

def _norm(path_text: str) -> str:
    return os.path.normcase(os.path.normpath(path_text))


def check_deps(
    script: str,
    root: Path = PROJECT_ROOT,
    allow: Iterable[str] = (),
) -> CheckResult:
    name = "3. 依赖封闭检查"
    if not script:
        return CheckResult(name, SKIP, ["缺少参数：给一个 Python 脚本路径"])

    path = Path(script) if Path(script).is_absolute() else root / script
    if not path.is_file():
        return CheckResult(name, FAIL, [f"脚本不存在：{_relative(path, root)}"])

    text = _read_text(path)
    if text is None:
        return CheckResult(name, FAIL, [f"脚本不可读或为二进制：{_relative(path, root)}"])

    root_norm = _norm(str(root.resolve()))
    allow_list = [item.casefold() for item in allow if item]
    seen: set[str] = set()
    outside: list[str] = []
    inside: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for pattern in (ABS_WIN_RE, ABS_UNC_RE):
            for match in pattern.finditer(line):
                candidate = match.group(1).rstrip(").,;:]}'\"]}")
                if not candidate:
                    continue
                key = candidate.casefold()
                if key in seen:
                    continue
                seen.add(key)
                normalized = _norm(candidate)
                text_key = candidate.casefold()
                if any(token in text_key or token in normalized for token in allow_list):
                    continue
                if normalized == root_norm or normalized.startswith(root_norm + os.sep):
                    inside.append(f"{candidate}（第{lineno}行）")
                else:
                    outside.append(f"{candidate}（第{lineno}行）")

    if not seen:
        return CheckResult(name, PASS, ["未发现盘符/UNC 绝对路径，脚本依赖封闭"])
    if outside:
        details = [f"发现 {len(outside)} 处项目外绝对路径，换台机器会断："]
        details.extend(outside[:20])
        if len(outside) > 20:
            details.append(f"…其余 {len(outside) - 20} 处省略")
        return CheckResult(name, FAIL, details)

    details = [f"发现 {len(inside)} 处绝对路径，全部在项目根内"]
    details.extend(inside[:10])
    return CheckResult(name, PASS, details)


# ---------------------------------------------------------------------------
# 4. 标注一致性检查
# ---------------------------------------------------------------------------

def _normalize_month(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"(\d{4})[-/年.]?(\d{1,2})", text)
    if match:
        month = int(match.group(2))
        if 1 <= month <= 12:
            return f"{match.group(1)}-{month:02d}"
    if re.fullmatch(r"\d{6}", text):
        return f"{text[:4]}-{text[4:6]}"
    return text[:7]


def _probe_label_db(table: str, month_column: str | None = None) -> dict[str, Any]:
    """只读探测：数据源卡 + 表内实际最新月/行数。失败不抛异常。"""
    info: dict[str, Any] = {
        "connected": False, "error": None, "cards": [], "table_exists": None,
        "actual_month": None, "actual_rows": None, "month_column": None,
    }
    if not TABLE_RE.match(table):
        info["error"] = "不是 Postgres 表名（形如 schema.table）"
        return info

    try:
        sys.path.insert(0, str(PROJECT_ROOT / "forecast-engine"))
        from ingest import datacard  # noqa: WPS433 - 复用项目现有 .env 连接方式
        conn = datacard.connect(readonly=True)
    except Exception as exc:  # noqa: BLE001 - 连接失败按 SKIP 处理
        info["error"] = f"数据库不可用：{type(exc).__name__}"
        return info

    info["connected"] = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT card_id, status, caliber, latest_data_month
                   FROM external_data.data_source_card WHERE target_table=%s""",
                (table,),
            )
            info["cards"] = [
                {"card_id": row[0], "status": row[1], "caliber": row[2] or "", "latest_data_month": row[3]}
                for row in cur.fetchall()
            ]
            cur.execute("SELECT to_regclass(%s)", (table,))
            row = cur.fetchone()
            info["table_exists"] = bool(row and row[0])
            if not info["table_exists"]:
                return info

            schema, name = table.split(".", 1)
            cur.execute(
                """SELECT column_name, data_type FROM information_schema.columns
                   WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position""",
                (schema, name),
            )
            columns = [(row[0], (row[1] or "").lower()) for row in cur.fetchall()]
            picked = month_column if month_column else _pick_month_column(columns)
            if picked and picked not in {col for col, _ in columns}:
                info["error"] = f"指定的月份列不存在：{picked}"
                return info
            info["month_column"] = picked
            if picked:
                data_type = dict(columns).get(picked, "")
                if data_type in DATE_TYPES:
                    cur.execute(f'SELECT to_char(max("{picked}"), \'YYYY-MM\') FROM {table}')
                else:
                    cur.execute(f'SELECT max("{picked}"::text) FROM {table}')
                value = cur.fetchone()[0]
                info["actual_month"] = _normalize_month(value)
            cur.execute(f"SELECT count(*) FROM {table}")
            info["actual_rows"] = cur.fetchone()[0]
    except Exception as exc:  # noqa: BLE001 - 统计失败转 FAIL 证据
        info["error"] = f"表内实际值读取失败：{type(exc).__name__}: {exc}"
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return info


def _pick_month_column(columns: list[tuple[str, str]]) -> str | None:
    names = {name for name, _ in columns}
    for candidate in MONTH_COLUMNS:
        if candidate in names:
            return candidate
    for name, data_type in columns:
        if data_type in DATE_TYPES:
            return name
    for name, _ in columns:
        lowered = name.lower()
        if any(token in lowered for token in ("month", "period", "date", "time")):
            return name
    return None


_CARD_PRIORITY = {"active": 0, "registered": 1, "legacy": 2, "deprecated": 3}


def check_labels(
    table: str,
    expect_caliber: str | None = None,
    expect_month: str | None = None,
    month_column: str | None = None,
    probe: Callable[[str, str | None], dict[str, Any]] | None = None,
) -> CheckResult:
    name = "4. 标注一致性检查"
    if not table:
        return CheckResult(name, SKIP, ["缺少参数：--table 表名"])

    info = (probe or _probe_label_db)(table, month_column)
    if not info.get("connected"):
        return CheckResult(name, SKIP, [f"{table}：{info.get('error') or '数据库不可用'}"])

    cards = info.get("cards") or []
    if not cards:
        return CheckResult(name, FAIL, [f"{table}：external_data.data_source_card 没有这张表的登记"])

    card = sorted(
        cards,
        key=lambda item: (_CARD_PRIORITY.get(item.get("status"), 9), item.get("card_id") or ""),
    )[0]
    caliber = card.get("caliber") or ""
    registered_month = card.get("latest_data_month")
    actual_month = info.get("actual_month")
    actual_rows = info.get("actual_rows")
    picked = info.get("month_column")

    details = [
        f"卡片：{card.get('card_id')}（status={card.get('status')}）",
        f"登记口径：{caliber or '（空）'}",
        f"登记最新月：{registered_month or '（空）'}",
        f"实际最新月：{actual_month or '（未探测到）'}"
        + (f"（列 {picked}）" if picked else "（未找到月份列）"),
        f"实际行数：{actual_rows if actual_rows is not None else '（未探测到）'}",
    ]
    if len(cards) > 1:
        others = "、".join(f"{c.get('card_id')}({c.get('status')})" for c in cards if c is not card)
        details.append(f"同表其它卡：{others}（按 active > registered > legacy > deprecated 取主卡）")

    if info.get("table_exists") is False:
        details.append(f"表不存在或当前账号无权访问：{table}")
        return CheckResult(name, FAIL, details)
    if info.get("error"):
        details.append(info["error"])
        return CheckResult(name, FAIL, details)

    fails: list[str] = []
    if expect_caliber:
        if expect_caliber.casefold() not in caliber.casefold():
            fails.append(f"登记口径不含期望值「{expect_caliber}」，标注与实际不符")
    if expect_month:
        normalized_expect = _normalize_month(expect_month)
        if normalized_expect and actual_month != normalized_expect:
            fails.append(f"实际最新月 {actual_month or '（未探测到）'} ≠ 期望 {normalized_expect}")
    if registered_month and actual_month and registered_month != actual_month:
        fails.append(f"卡片登记最新月 {registered_month} ≠ 表内实际 {actual_month}")
    if expect_month and not picked:
        fails.append("未找到月份列，无法验证最新月")

    if fails:
        details.extend(fails)
        return CheckResult(name, FAIL, details)
    details.append("卡片登记值与期望口径、表内实际内容一致")
    return CheckResult(name, PASS, details)


# ---------------------------------------------------------------------------
# 5. 归因可追溯检查
# ---------------------------------------------------------------------------

def _expand_paths(specs: Iterable[str], root: Path) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    missing: list[str] = []
    for spec in specs:
        pattern = spec if Path(spec).is_absolute() else str(root / spec)
        pattern = pattern.replace("\\", "/")
        matched = [Path(item) for item in glob.glob(pattern, recursive=True)]
        if not matched:
            missing.append(spec)
            continue
        for item in matched:
            if item.is_file():
                if item.suffix.lower() in ATTRIBUTION_SUFFIXES:
                    files.append(item)
            elif item.is_dir():
                for child in item.rglob("*"):
                    if child.is_file() and child.suffix.lower() in ATTRIBUTION_SUFFIXES:
                        if not any(part in SKIP_DIR_NAMES for part in child.relative_to(root).parts[:-1]):
                            files.append(child)
    unique = sorted({p.resolve() for p in files})
    return unique, missing


def check_attribution(
    specs: list[str],
    root: Path = PROJECT_ROOT,
    max_details: int = 30,
) -> CheckResult:
    name = "5. 归因可追溯检查"
    if not specs:
        return CheckResult(name, SKIP, ["缺少参数：至少给一个文件或 glob"])

    files, missing = _expand_paths(specs, root)
    details: list[str] = []
    if missing:
        details.append("未匹配到文件：" + "、".join(missing))
    if not files:
        details.append("没有可扫描的文本文件")
        return CheckResult(name, SKIP if missing else PASS, details)

    failures: list[tuple[str, int, str]] = []
    triggers = 0
    for path in files:
        text = _read_text(path)
        if text is None:
            continue
        lines = text.splitlines()
        rel = _relative(path, root)
        for index, line in enumerate(lines):
            if not ATTRIBUTION_TRIGGER_RE.search(line):
                continue
            triggers += 1
            window = lines[max(0, index - 1): index + 2]
            if any(CITATION_RE.search(item) for item in window):
                continue
            failures.append((rel, index + 1, line.strip()[:160]))

    if failures:
        details.append(f"发现 {len(failures)} 处用户归属表述缺原话/时间戳/链接：")
        for rel, lineno, text in failures[:max_details]:
            details.append(f"{rel}:{lineno}　{text}")
        if len(failures) > max_details:
            details.append(f"…其余 {len(failures) - max_details} 处省略")
        return CheckResult(name, FAIL, details)

    details.append(f"扫描 {len(files)} 个文件，{triggers} 处用户归属表述均可追溯")
    return CheckResult(name, PASS, details)


# ---------------------------------------------------------------------------
# --all 配置
# ---------------------------------------------------------------------------

def run_all(config_path: str, root: Path = PROJECT_ROOT) -> list[CheckResult]:
    try:
        config = json.loads(Path(config_path).read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001 - 配置坏了按 SKIP 返回，不崩
        return [CheckResult("全部检查", SKIP, [f"配置读取失败：{type(exc).__name__}: {exc}"])]

    results: list[CheckResult] = []

    consumer_specs = config.get("consumers") or []
    results.append(check_consumers(consumer_specs, root=root))

    distinct_groups = config.get("distinct") or []
    results.append(_merge(
        "2. 产出区分度检查",
        [check_distinct(group, root=root) for group in distinct_groups],
    ))

    deps = config.get("deps") or []
    allow = config.get("deps_allow") or []
    results.append(_merge(
        "3. 依赖封闭检查",
        [check_deps(script, root=root, allow=allow) for script in deps],
    ))

    labels = config.get("labels") or []
    results.append(_merge(
        "4. 标注一致性检查",
        [
            check_labels(
                item.get("table", ""),
                expect_caliber=item.get("expect_caliber"),
                expect_month=item.get("expect_month"),
                month_column=item.get("month_column"),
            )
            for item in labels
        ],
    ))

    attribution = config.get("attribution") or []
    results.append(check_attribution(attribution, root=root))

    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

USAGE = """用法（从项目根执行）：
  ..\\Scripts\\python.exe scripts/pre_delivery_check.py consumer public.chunks outputs/foo.csv
  ..\\Scripts\\python.exe scripts/pre_delivery_check.py distinct a.csv b.csv c.csv
  ..\\Scripts\\python.exe scripts/pre_delivery_check.py deps scripts/foo.py [--allow 片段]
  ..\\Scripts\\python.exe scripts/pre_delivery_check.py label --table public.x --expect-caliber 上险 --expect-month 2026-05
  ..\\Scripts\\python.exe scripts/pre_delivery_check.py attribution "docs/*.md" "forecast-engine/share-files/tasks/**/*.md"
  ..\\Scripts\\python.exe scripts/pre_delivery_check.py all --config temp/pre_delivery.json
  ..\\Scripts\\python.exe scripts/pre_delivery_check.py --all --config temp/pre_delivery.json
说明：任一项 FAIL 退出码为 1；缺参数时只打印本提示并返回 0。"""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=True, description="交付前五项自查")
    parser.add_argument("--all", action="store_true", help="按配置一次跑完五项")
    parser.add_argument("--config", default="", help="配合 --all 使用的 JSON 配置路径")
    sub = parser.add_subparsers(dest="command")

    p_consumer = sub.add_parser("consumer", help="1. 消费方检查")
    p_consumer.add_argument("specs", nargs="*", help="表名或文件路径，可多个")

    p_distinct = sub.add_parser("distinct", help="2. 产出区分度检查")
    p_distinct.add_argument("paths", nargs="*", help="至少两个文件路径")

    p_deps = sub.add_parser("deps", help="3. 依赖封闭检查")
    p_deps.add_argument("script", nargs="?", default="", help="待检查的 Python 脚本")
    p_deps.add_argument("--allow", action="append", default=[], help="白名单片段，可重复")

    p_label = sub.add_parser("label", help="4. 标注一致性检查")
    p_label.add_argument("--table", default="", help="Postgres 表名 schema.table")
    p_label.add_argument("--expect-caliber", default="", help="期望口径关键字")
    p_label.add_argument("--expect-month", default="", help="期望最新月 YYYY-MM")
    p_label.add_argument("--month-column", default="", help="月份列名（默认自动探测）")

    p_attr = sub.add_parser("attribution", help="5. 归因可追溯检查")
    p_attr.add_argument("paths", nargs="*", help="文件或 glob，可多个")

    p_all = sub.add_parser("all", help="按配置一次跑完五项")
    p_all.add_argument("--config", default="", help="JSON 配置路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001
        pass

    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.all and not args.command:
        config_path = args.config
        if not config_path and DEFAULT_CONFIG.exists():
            config_path = str(DEFAULT_CONFIG)
        if not config_path:
            print(USAGE)
            print("[SKIP] 全部检查：缺少 --config，且 scripts/pre_delivery_check.json 不存在")
            return 0
        return _print_results(run_all(config_path))
    if not args.command:
        print(USAGE)
        return 0

    if args.command == "consumer":
        if not args.specs:
            print(USAGE)
            return _print_results([check_consumers([])])
        return _print_results([check_consumers(args.specs)])

    if args.command == "distinct":
        if len(args.paths) < 2:
            print(USAGE)
            return _print_results([check_distinct(args.paths)])
        return _print_results([check_distinct(args.paths)])

    if args.command == "deps":
        if not args.script:
            print(USAGE)
            return _print_results([check_deps("")])
        return _print_results([check_deps(args.script, allow=args.allow)])

    if args.command == "label":
        if not args.table:
            print(USAGE)
            return _print_results([check_labels("")])
        return _print_results([check_labels(
            args.table,
            expect_caliber=args.expect_caliber or None,
            expect_month=args.expect_month or None,
            month_column=args.month_column or None,
        )])

    if args.command == "attribution":
        if not args.paths:
            print(USAGE)
            return _print_results([check_attribution([])])
        return _print_results([check_attribution(args.paths)])

    if args.command == "all":
        config_path = args.config
        if not config_path and DEFAULT_CONFIG.exists():
            config_path = str(DEFAULT_CONFIG)
        if not config_path:
            print(USAGE)
            print("[SKIP] 全部检查：缺少 --config，且 scripts/pre_delivery_check.json 不存在")
            return 0
        return _print_results(run_all(config_path))

    print(USAGE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
