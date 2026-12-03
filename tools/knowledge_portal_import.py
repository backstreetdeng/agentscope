"""知识门户批量导入工具（联网采集文档 → 门户知识库）。

用途
----
把每轮竞品情报采集下来的文档（单篇或整个目录）批量导入知识门户
（默认 http://192.168.3.146:18981），自动打机器来源/抓取时间标签，
逐篇记录文档ID、版本ID、任务ID、解析提交状态，并生成回执。

链路（2026-12-02 已验证）
------------------------
1. POST /api/auth/login            换取 Bearer token
2. POST /api/documents             上传原件（multipart；上传 ≠ 入库）
3. POST /api/documents/{id}/submit-processing?version_id=...
                                   触发解析/索引；202 返回 job_id
4. GET  /api/documents/{id}        可选轮询 engine_status 到 ready

约定
----
- intake_mode 仅 legacy / auto；默认 legacy（可手动触发解析）。
- 上传固定 send_to_engine=false，解析由本工具显式提交。
- 重名（409）与其他错误分开统计，单篇失败不影响整批。
- 凭据从环境变量或项目根 .env 读取：PORTAL_BASE_URL / PORTAL_USERNAME /
  PORTAL_PASSWORD；也可用 --username / --password 临时覆盖。
- 回执默认写到 outputs/knowledge-portal-import/<时间戳>/ 下（CSV + MD）。

用法
----
    python tools/knowledge_portal_import.py --dir <目录> --recursive
    python tools/knowledge_portal_import.py --file a.md --file b.pdf
    python tools/knowledge_portal_import.py --dir <目录> --dry-run

注意：--dry-run 只做本地清单与标签预览，不登录、不写门户。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import mimetypes
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE_URL = "http://192.168.3.146:18981"
DEFAULT_TAGS = ("机器抓取", "自动采集", "待人工审阅")
SUPPORTED_EXTENSIONS = {
    ".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xls", ".xlsx",
    ".txt", ".md", ".csv", ".json", ".html", ".htm",
}
MAX_FILENAME_CHARS = 240

SUCCESS = "success"
DUPLICATE = "duplicate"
UPLOAD_FAILED = "upload_failed"
PARSE_FAILED = "parse_failed"
PARSE_SKIPPED = "parse_skipped"

STATUS_LABELS = {
    SUCCESS: "成功",
    DUPLICATE: "重名",
    UPLOAD_FAILED: "上传失败",
    PARSE_FAILED: "解析提交失败",
    PARSE_SKIPPED: "解析未提交",
}


@dataclass
class Record:
    index: int
    path: Path
    filename: str
    title: str
    tags: str
    source_site: str = ""
    source_url: str = ""
    published_at: str = ""
    fetched_at: str = ""
    sha256: str = ""
    upload_http: str = ""
    document_id: str = ""
    version_id: str = ""
    submit_http: str = ""
    job_id: str = ""
    intake_mode: str = "legacy"
    category: str = ""
    engine_status: str = ""
    core_searchable: str = ""
    full_complete: str = ""
    status: str = ""
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == SUCCESS


# ---------------------------------------------------------------- 配置与鉴权

def _read_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    path = PROJECT_ROOT / ".env"
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return values


def _pick(key: str, default: str = "") -> str:
    return (os.getenv(key) or _read_env_file().get(key) or default).strip()


def _base_url(cli_value: str | None) -> str:
    return (cli_value or _pick("PORTAL_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")


class AuthError(RuntimeError):
    pass


def login(base_url: str, username: str, password: str, timeout: float) -> str:
    if not username or not password:
        raise AuthError("缺少门户账号或密码（PORTAL_USERNAME / PORTAL_PASSWORD）")
    resp = requests.post(
        f"{base_url}/api/auth/login",
        json={"username": username, "password": password},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise AuthError(f"登录失败 HTTP {resp.status_code}：{resp.text[:200]}")
    token = (resp.json() or {}).get("access_token") or ""
    if not token:
        raise AuthError("登录响应缺少 access_token")
    return token


# ---------------------------------------------------------------- 文件与元数据

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


def parse_frontmatter(text: str) -> dict[str, str]:
    """解析 YAML frontmatter 的顶层标量字段（够用即可，不引入依赖）。"""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}
    meta: dict[str, str] = {}
    for raw in match.group(1).splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        value = value.strip().strip('"').strip("'")
        meta[key.strip()] = value
    return meta


def read_meta(path: Path) -> dict[str, str]:
    if path.suffix.lower() not in {".md", ".txt", ".html", ".htm"}:
        return {}
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")[:8192]
    except OSError:
        return {}
    return parse_frontmatter(text)


def _host(url: str) -> str:
    match = re.match(r"https?://([^/]+)", url)
    return match.group(1).lower() if match else ""


def _date_part(value: str) -> str:
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", value or "")
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}" if match else ""


def collect_files(args: argparse.Namespace) -> tuple[list[Path], list[str]]:
    paths: list[Path] = []
    problems: list[str] = []
    inputs: list[Path] = []
    for name in args.file or []:
        inputs.append(Path(name))
    if args.dir:
        base = Path(args.dir)
        if not base.is_dir():
            problems.append(f"目录不存在：{base}")
        else:
            pattern = "**/*" if args.recursive else "*"
            inputs.extend(sorted(p for p in base.glob(pattern) if p.is_file()))
    if not inputs:
        problems.append("没有输入文件；请用 --file 或 --dir 指定")
        return [], problems

    exclude = [pat.lower() for pat in (args.exclude or [])]
    seen: set[Path] = set()
    for path in inputs:
        path = path.resolve()
        if path in seen:
            continue
        seen.add(path)
        if not path.is_file():
            problems.append(f"文件不存在：{path}")
            continue
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            problems.append(f"扩展名不支持，已跳过：{path.name}")
            continue
        if any(fnmatch_simple(path.name.lower(), pat) for pat in exclude):
            continue
        if len(path.name) > MAX_FILENAME_CHARS:
            problems.append(f"文件名超过 {MAX_FILENAME_CHARS} 字符，跳过：{path.name}")
            continue
        if path.stat().st_size <= 0:
            problems.append(f"空文件，跳过：{path.name}")
            continue
        paths.append(path)
    return paths, problems


def fnmatch_simple(name: str, pattern: str) -> bool:
    from fnmatch import fnmatch
    return fnmatch(name, pattern)


def build_record(index: int, path: Path, base_tags: list[str], now: datetime) -> Record:
    meta = read_meta(path)
    title = (meta.get("title") or path.stem).strip()
    source_url = (meta.get("url") or meta.get("source_url")
                  or meta.get("canonical_url") or "").strip()
    source_site = (meta.get("source_name") or meta.get("source") or "").strip()
    if not source_site:
        source_site = _host(source_url)
    published_at = _date_part(meta.get("published_at") or "")
    fetched_raw = meta.get("fetched_at") or ""
    fetched_at = _date_part(fetched_raw) or now.strftime("%Y-%m-%d")

    tags = list(base_tags)
    fetch_tag = f"抓取时间-{fetched_at}"
    if fetch_tag not in tags:
        tags.append(fetch_tag)
    if source_site:
        source_tag = f"来源-{source_site}"
        if source_tag not in tags:
            tags.append(source_tag)

    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    return Record(
        index=index,
        path=path,
        filename=path.name,
        title=title,
        tags=",".join(tags),
        source_site=source_site,
        source_url=source_url,
        published_at=published_at,
        fetched_at=fetched_at,
        sha256=sha256,
    )


# ---------------------------------------------------------------- 门户调用

def _detail(resp: requests.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        return resp.text[:300]
    if isinstance(data, dict):
        detail = data.get("detail") or data.get("message") or data.get("error")
        if detail is not None:
            return str(detail)[:300]
    return json.dumps(data, ensure_ascii=False)[:300]


def _deep_find(payload: Any, keys: tuple[str, ...]) -> str:
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
        for value in payload.values():
            found = _deep_find(value, keys)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _deep_find(item, keys)
            if found:
                return found
    return ""


def extract_ids(payload: dict[str, Any]) -> tuple[str, str]:
    """从上传响应取当前文档/版本 ID（优先顶层，避免误取 duplicate_source）。"""
    root: Any = payload
    document = payload.get("document") if isinstance(payload, dict) else None
    if isinstance(document, dict) and not payload.get("id"):
        root = document
    if not isinstance(root, dict):
        return "", ""
    document_id = str(root.get("id") or root.get("document_id") or "")
    current = root.get("current_version") or root.get("latest_version") or {}
    version_id = str(root.get("version_id") or "")
    if not version_id and isinstance(current, dict):
        version_id = str(current.get("id") or "")
    if not version_id:
        found = _deep_find(root.get("versions") or [], ("version_id", "id"))
        version_id = found
    return document_id, version_id


def is_duplicate(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    return (str(payload.get("source_status") or "") == "duplicate"
            or str(payload.get("engine_status") or "") == "duplicate")


def find_document(session: requests.Session, base_url: str, rec: Record,
                  timeout: float) -> tuple[str, str]:
    """上传成功但响应未给 ID 时，按标题/文件名回查。"""
    try:
        resp = session.get(f"{base_url}/api/documents",
                           params={"q": rec.title or rec.filename, "page": 1, "page_size": 20},
                           timeout=timeout)
        if resp.status_code != 200:
            return "", ""
        for item in resp.json().get("items") or []:
            current = item.get("current_version") or {}
            if (current.get("original_filename") == rec.filename
                    or item.get("title") == rec.title):
                return str(item.get("id") or ""), str(current.get("id") or "")
    except (requests.RequestException, ValueError):
        pass
    return "", ""


def upload_one(session: requests.Session, base_url: str, rec: Record,
               args: argparse.Namespace, timeout: float) -> None:
    mime = mimetypes.guess_type(rec.filename)[0] or "application/octet-stream"
    data = {
        "title": rec.title,
        "tags": rec.tags,
        "intake_mode": rec.intake_mode,
        "send_to_engine": "false",
    }
    try:
        with rec.path.open("rb") as handle:
            resp = session.post(
                f"{base_url}/api/documents",
                data=data,
                files={"file": (rec.filename, handle, mime)},
                timeout=timeout,
            )
    except requests.RequestException as exc:
        rec.status = UPLOAD_FAILED
        rec.upload_http = "ERR"
        rec.note = f"上传异常：{exc.__class__.__name__}: {exc}"
        return

    rec.upload_http = str(resp.status_code)
    if resp.status_code == 409:
        rec.status = DUPLICATE
        rec.note = f"重名，已跳过：{_detail(resp)}"
        return
    if resp.status_code not in (200, 201):
        rec.status = UPLOAD_FAILED
        rec.note = _detail(resp)
        return

    try:
        payload = resp.json()
    except ValueError:
        payload = {}
    rec.document_id, rec.version_id = extract_ids(payload)
    if is_duplicate(payload):
        dup_src = payload.get("duplicate_source") or {}
        rec.status = DUPLICATE
        rec.engine_status = "duplicate"
        rec.note = (
            "内容已存在，未提交解析；"
            f"原文档ID={dup_src.get('document_id') or '未知'}；"
            f"本条为重复登记（不可检索）"
        )
        return
    if not rec.document_id:
        rec.document_id, rec.version_id = find_document(session, base_url, rec, timeout)
    if not rec.document_id:
        rec.status = UPLOAD_FAILED
        rec.note = "上传返回成功但未解析出文档ID"
        return

    submit_processing(session, base_url, rec, timeout)


def submit_processing(session: requests.Session, base_url: str, rec: Record,
                      timeout: float) -> None:
    params = {"version_id": rec.version_id} if rec.version_id else {}
    try:
        resp = session.post(
            f"{base_url}/api/documents/{rec.document_id}/submit-processing",
            params=params, timeout=timeout,
        )
    except requests.RequestException as exc:
        rec.status = PARSE_FAILED
        rec.note = f"上传成功，解析提交异常：{exc.__class__.__name__}: {exc}"
        return

    rec.submit_http = str(resp.status_code)
    try:
        payload = resp.json()
    except ValueError:
        payload = {}
    rec.job_id = _deep_find(payload, ("job_id", "task_id"))
    if rec.submit_http in ("200", "201", "202"):
        rec.status = SUCCESS
        rec.note = ""
        return
    if resp.status_code == 409:
        rec.status = PARSE_SKIPPED
        rec.note = f"上传成功，解析未提交（409）：{_detail(resp)}"
        return
    rec.status = PARSE_FAILED
    rec.note = f"上传成功，解析提交失败 HTTP {resp.status_code}：{_detail(resp)}"


def poll_until_done(session: requests.Session, base_url: str, rec: Record,
                    wait_seconds: float, timeout: float) -> None:
    if not rec.document_id or wait_seconds <= 0:
        return
    deadline = time.time() + wait_seconds
    delay = 2.0
    while time.time() < deadline:
        try:
            resp = session.get(f"{base_url}/api/documents/{rec.document_id}",
                               timeout=timeout)
            if resp.status_code == 200:
                doc = resp.json() or {}
                rec.engine_status = str(doc.get("engine_status") or "")
                rec.core_searchable = str(doc.get("core_searchable")).lower()
                rec.full_complete = str(doc.get("full_complete")).lower()
                category = doc.get("category")
                if isinstance(category, dict):
                    rec.category = str(category.get("name") or "")
                elif isinstance(category, str):
                    rec.category = category
                if rec.engine_status in ("ready", "failed"):
                    return
        except (requests.RequestException, ValueError):
            pass
        time.sleep(delay)
        delay = min(delay * 1.5, 10.0)
    if not rec.note:
        rec.note = (f"已上传并提交解析；轮询 {int(wait_seconds)}s 未到 ready"
                    f"（最后状态 {rec.engine_status or '未知'}）")


# ---------------------------------------------------------------- 回执

CSV_FIELDS = [
    "序号", "文件名", "标题", "上传HTTP", "文档ID", "版本ID", "提交HTTP", "任务ID",
    "入库方式", "标签", "分类", "引擎状态", "可检索", "完整完成",
    "来源站点", "来源URL", "发布时间", "抓取时间", "SHA256", "状态", "备注",
]


def write_receipts(records: list[Record], problems: list[str],
                   output_dir: Path, meta: dict[str, Any]) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "导入回执.csv"
    md_path = output_dir / "导入回执.md"

    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for rec in records:
            writer.writerow({
                "序号": rec.index,
                "文件名": rec.filename,
                "标题": rec.title,
                "上传HTTP": rec.upload_http,
                "文档ID": rec.document_id,
                "版本ID": rec.version_id,
                "提交HTTP": rec.submit_http,
                "任务ID": rec.job_id,
                "入库方式": rec.intake_mode,
                "标签": rec.tags,
                "分类": rec.category,
                "引擎状态": rec.engine_status,
                "可检索": rec.core_searchable,
                "完整完成": rec.full_complete,
                "来源站点": rec.source_site,
                "来源URL": rec.source_url,
                "发布时间": rec.published_at,
                "抓取时间": rec.fetched_at,
                "SHA256": rec.sha256,
                "状态": STATUS_LABELS.get(rec.status, rec.status),
                "备注": rec.note,
            })

    counts = {status: sum(1 for r in records if r.status == status)
              for status in (SUCCESS, DUPLICATE, UPLOAD_FAILED, PARSE_FAILED, PARSE_SKIPPED)}
    dup = [r for r in records if r.status == DUPLICATE]
    failed = [r for r in records if r.status in (UPLOAD_FAILED, PARSE_FAILED)]
    skipped = [r for r in records if r.status == PARSE_SKIPPED]
    done = [r for r in records if r.status == SUCCESS]

    def esc(value: str) -> str:
        return (value or "").replace("|", "\\|").replace("\n", " ")

    lines = [
        f"# 知识门户导入回执（{meta['run_at']}）",
        "",
        "## 结论",
        "",
        f"- 输入 {len(records)} 篇，成功 {counts[SUCCESS]} 篇，重名 {counts[DUPLICATE]} 篇，"
        f"上传失败 {counts[UPLOAD_FAILED]} 篇，解析提交失败 {counts[PARSE_FAILED]} 篇，"
        f"解析未提交 {counts[PARSE_SKIPPED]} 篇。",
        f"- 目标门户：{meta['base_url']}；入库模式：{meta['intake_mode']}；"
        f"机器标签：{meta['base_tags']}",
        f"- 逐条结果见同目录 [导入回执.csv](导入回执.csv)。",
        "",
        "## 成功清单",
        "",
        "| # | 文件名 | 文档ID | 版本ID | 任务ID | 引擎状态 | 可检索 |",
        "|---:|---|---|---|---|---|---|",
    ]
    for rec in done:
        lines.append(
            f"| {rec.index} | {esc(rec.filename)} | {rec.document_id} | {rec.version_id} | "
            f"{rec.job_id or '-'} | {rec.engine_status or '未轮询'} | {rec.core_searchable or '-'} |"
        )
    if not done:
        lines.append("| - | 无 | - | - | - | - | - |")

    lines += ["", "## 重名 / 内容重复清单（未新建有效资料）", ""]
    if dup:
        lines += ["| # | 文件名 | 备注 |", "|---:|---|---|"]
        for rec in dup:
            lines.append(f"| {rec.index} | {esc(rec.filename)} | {esc(rec.note)} |")
    else:
        lines.append("无。")

    lines += ["", "## 失败清单", ""]
    if failed:
        lines += ["| # | 文件名 | 阶段 | 备注 |", "|---:|---|---|---|"]
        for rec in failed:
            stage = "上传" if rec.status == UPLOAD_FAILED else "解析提交"
            lines.append(f"| {rec.index} | {esc(rec.filename)} | {stage} | {esc(rec.note)} |")
    else:
        lines.append("无。")

    if skipped:
        lines += ["", "## 解析未提交（上传成功，需人工跟进）", ""]
        lines += ["| # | 文件名 | 文档ID | 备注 |", "|---:|---|---|---|"]
        for rec in skipped:
            lines.append(f"| {rec.index} | {esc(rec.filename)} | {rec.document_id} | {esc(rec.note)} |")

    if problems:
        lines += ["", "## 本地跳过项", ""]
        lines += [f"- {esc(item)}" for item in problems]

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return csv_path, md_path


# ---------------------------------------------------------------- 主流程

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="把联网采集文档批量导入知识门户并触发解析",
    )
    parser.add_argument("--file", action="append", help="单个文件，可重复")
    parser.add_argument("--dir", help="目录")
    parser.add_argument("--recursive", action="store_true", help="递归子目录")
    parser.add_argument("--exclude", action="append", default=[],
                        help="按文件名通配排除，如 INDEX.md；可重复")
    parser.add_argument("--tags", default=",".join(DEFAULT_TAGS),
                        help="基础机器标签，逗号分隔（默认：机器抓取,自动采集,待人工审阅）")
    parser.add_argument("--intake-mode", choices=("legacy", "auto"), default="legacy")
    parser.add_argument("--base-url", help=f"门户地址（默认 {DEFAULT_BASE_URL}）")
    parser.add_argument("--username", help="门户账号（默认读 PORTAL_USERNAME）")
    parser.add_argument("--password", help="门户密码（默认读 PORTAL_PASSWORD）")
    parser.add_argument("--timeout", type=float, default=60.0, help="单请求超时秒")
    parser.add_argument("--upload-timeout", type=float, default=660.0,
                        help="上传超时秒（门户前端为 660s）")
    parser.add_argument("--wait-seconds", type=float, default=0.0,
                        help="每篇上传后轮询解析状态的最长秒数，0 表示不等待")
    parser.add_argument("--output-dir", help="回执目录（默认 outputs/knowledge-portal-import/<时间戳>）")
    parser.add_argument("--dry-run", action="store_true", help="只预览清单与标签，不写门户")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    now = datetime.now()
    base_tags = [tag.strip() for tag in (args.tags or "").split(",") if tag.strip()]
    if not base_tags:
        base_tags = list(DEFAULT_TAGS)

    paths, problems = collect_files(args)
    records = [build_record(i, path, base_tags, now) for i, path in enumerate(paths, 1)]

    if args.dry_run:
        print(f"[dry-run] 待导入 {len(records)} 篇")
        for rec in records:
            print(f"  {rec.index:>3}. {rec.filename} | 标题={rec.title} | 标签={rec.tags}")
        for item in problems:
            print(f"  ! {item}")
        return 0

    if not records:
        print("没有可导入的文件。")
        for item in problems:
            print(f"  ! {item}")
        return 2

    base_url = _base_url(args.base_url)
    username = args.username or _pick("PORTAL_USERNAME")
    password = args.password or _pick("PORTAL_PASSWORD")
    session = requests.Session()
    try:
        token = login(base_url, username, password, args.timeout)
    except (AuthError, requests.RequestException) as exc:
        print(f"登录失败，整批中止：{exc}")
        return 1
    session.headers.update({"Authorization": f"Bearer {token}"})

    for rec in records:
        rec.intake_mode = args.intake_mode
        upload_one(session, base_url, rec, args, args.upload_timeout)
        if rec.status == SUCCESS:
            poll_until_done(session, base_url, rec, args.wait_seconds, args.timeout)
        print(f"[{STATUS_LABELS.get(rec.status, rec.status)}] {rec.index:>3}. {rec.filename}"
              + (f" -> {rec.document_id}" if rec.document_id else "")
              + (f" | {rec.note}" if rec.note else ""))

    output_dir = Path(args.output_dir) if args.output_dir else (
        PROJECT_ROOT / "outputs" / "knowledge-portal-import" / now.strftime("%Y%m%d-%H%M%S")
    )
    csv_path, md_path = write_receipts(records, problems, output_dir, {
        "run_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "base_url": base_url,
        "intake_mode": args.intake_mode,
        "base_tags": ",".join(base_tags),
    })

    counts = {status: sum(1 for r in records if r.status == status)
              for status in (SUCCESS, DUPLICATE, UPLOAD_FAILED, PARSE_FAILED, PARSE_SKIPPED)}
    print(
        f"完成：成功 {counts[SUCCESS]}，重名 {counts[DUPLICATE]}，"
        f"上传失败 {counts[UPLOAD_FAILED]}，解析提交失败 {counts[PARSE_FAILED]}，"
        f"解析未提交 {counts[PARSE_SKIPPED]}。"
    )
    print(f"回执：{csv_path}")
    print(f"      {md_path}")
    return 0 if counts[UPLOAD_FAILED] == 0 and counts[PARSE_FAILED] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
