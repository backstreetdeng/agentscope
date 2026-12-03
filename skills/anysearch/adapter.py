"""AnySearch 工程内适配器。

本文件把外部 AnySearch 能力包装成项目内稳定函数，供 tools/custom_tools.py 调用。
优先走 HTTP API（配置 ANYSEARCH_API_KEY 即可，无需本地 CLI）；CLI 作为后备路径。
如果外部 skill 目录移动，只需要修改 ANYSEARCH_CLI_PATH 环境变量或本文件默认路径。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path


DEFAULT_ANYSEARCH_CLI = (
    Path.home() / ".agents" / "skills" / "anysearch" / "scripts" / "anysearch_cli.py"
)

# 官方 Skill 用的变量名是 ANYSEARCH_API_BASE_URL；项目旧配置写的是
# ANYSEARCH_API_BASE。两个都认，避免「配了但读不到」。
DEFAULT_ANYSEARCH_API_BASE = "https://api.anysearch.com"


def resolve_api_base() -> str:
    """调用时解析 API 域名，避免模块导入早于 .env 加载导致读空。"""

    return (
        os.getenv("ANYSEARCH_API_BASE_URL", "").strip()
        or os.getenv("ANYSEARCH_API_BASE", "").strip()
        or DEFAULT_ANYSEARCH_API_BASE
    ).rstrip("/")


def resolve_cli_path() -> Path:
    """解析 AnySearch CLI 路径。"""

    configured = os.getenv("ANYSEARCH_CLI_PATH", "").strip()
    if configured:
        return Path(configured)
    return DEFAULT_ANYSEARCH_CLI


_CLI_ITEM_HEAD = re.compile(r"(?m)^###\s*\d+\.\s*")
_CLI_URL = re.compile(r"(?m)^\s*[-*]\s*\*\*URL\*\*:\s*(\S+)")


def normalize_cli_output(text: str) -> str:
    """把 CLI 的 Markdown 结果转成项目统一的 `N. 标题 / URL / 摘要`。

    CLI 输出是 `### N. 标题` + `- **URL**: ...`，下游 parse_numbered_text 与
    回执计数只认 `N. 标题` + `URL:` + `摘要:`；不转会被当成 0 条。
    """

    raw = str(text or "")
    if "###" not in raw:
        return raw
    blocks = _CLI_ITEM_HEAD.split(raw)[1:]
    items: list[str] = []
    for block in blocks:
        lines = block.strip().splitlines()
        if not lines:
            continue
        title = lines[0].strip()
        url_match = _CLI_URL.search(block)
        if not title or not url_match:
            continue
        snippet_lines = []
        for line in lines[1:]:
            if "**URL**" in line:
                continue
            cleaned = re.sub(r"^\s*[-*]\s*", "", line).strip()
            if cleaned:
                snippet_lines.append(cleaned)
        snippet = " ".join(snippet_lines)[:1200]
        items.append(f"{len(items) + 1}. {title}\nURL: {url_match.group(1)}\n摘要: {snippet}")
    return "\n\n".join(items) if items else raw


def search_http(query: str, max_results: int = 5, timeout: int = 30):
    """直连 AnySearch REST API。返回 (rc, stdout, stderr, marker)；无 key 返回 None。

    stdout 为与 CLI 输出兼容的格式化文本（编号 + URL + 摘要），供业务工具直接展示。
    """
    api_key = os.getenv("ANYSEARCH_API_KEY", "").strip()
    if not api_key:
        return None
    payload = {"query": query, "max_results": max(1, min(int(max_results), 20))}
    request = urllib.request.Request(
        resolve_api_base() + "/v1/search",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        obj = json.loads(response.read(1024 * 1024).decode("utf-8", errors="replace"))
    if obj.get("code") not in (0, "0"):
        raise RuntimeError(f"AnySearch API code={obj.get('code')}: {obj.get('message')}")
    results = (obj.get("data") or {}).get("results") or []
    lines = []
    for index, item in enumerate(results, start=1):
        lines.append(
            "\n".join(
                [
                    f"{index}. {item.get('title', '无标题')}",
                    f"URL: {item.get('url', '')}",
                    f"摘要: {item.get('snippet', '')}",
                ]
            )
        )
    output = "\n\n".join(lines) if lines else "AnySearch 未返回内容。"
    return 0, output, "", Path("http-rest")


def search(
    query: str,
    max_results: int = 5,
    freshness: str = "",
    content_types: str = "web,news",
    timeout: int = 45,
) -> tuple[int, str, str, Path]:
    """调用 AnySearch 执行通用搜索：HTTP API 优先，CLI 后备。

    返回值：
    - returncode
    - stdout
    - stderr
    - cli_path
    """

    try:
        http_result = search_http(query, max_results)
        if http_result is not None:
            return http_result
    except Exception as exc:
        # HTTP 通道被限流/握手失败时不能直接收摊：CLI 走的是独立请求栈，
        # 实测 HTTP 报 SSL EOF 时 CLI 仍能返回结果。留错误信息，落到 CLI 后备。
        http_error = f"AnySearch HTTP error: {exc}"
    else:
        http_error = ""

    cli_path = resolve_cli_path()
    if not cli_path.is_file():
        return 127, "", http_error or f"AnySearch CLI not found: {cli_path}", cli_path

    command = [sys.executable, str(cli_path)]
    api_key = os.getenv("ANYSEARCH_API_KEY")
    if api_key:
        command.extend(["--api_key", api_key])

    command.extend(
        [
            "search",
            query,
            "--max_results",
            str(max(1, min(int(max_results), 20))),
        ],
    )
    # 注意：CLI 的 search 子命令没有 --freshness / --content_types，
    # 传了会触发 argparse usage error（rc=2），后备通道等于没配上。
    # 这两个参数只对 HTTP 通道有意义，CLI 侧直接忽略。

    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    stderr = completed.stderr.strip()
    if completed.returncode != 0 and http_error:
        # 两个通道都失败时把 HTTP 侧原因一并带回，回执能看出是哪条通道出的问题。
        stderr = f"{http_error}; CLI error: {stderr}" if stderr else http_error
    stdout = completed.stdout.strip()
    if completed.returncode == 0 and stdout:
        stdout = normalize_cli_output(stdout)
    return completed.returncode, stdout, stderr, cli_path

