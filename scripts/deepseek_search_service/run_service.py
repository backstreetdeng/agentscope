"""DeepSeek Search 服务启动器：读取项目 .env，注入环境变量后拉起 uvicorn。

用途：让服务可以脱离启动它的 shell 进程存活（Windows 下用 WMI/独立进程拉起时，
环境变量不会被继承）。本文件不含任何密钥，只从 .env 读取：

- DEEPSEEK_API_KEY（缺失时回退 DASHSCOPE_API_KEY）
- INTERNAL_TOKEN（缺失时回退 DEEPSEEK_SEARCH_TOKEN）
- DEEPSEEK_SEARCH_PORT（默认 8000）

接口实现见同目录 fastapi_search.py（按交付源码原样部署）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SERVICE_DIR.parents[1]
ENV_FILE = PROJECT_ROOT / ".env"


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def main() -> None:
    values = load_env_file(ENV_FILE)
    for key, value in values.items():
        os.environ.setdefault(key, value)

    if not os.getenv("DEEPSEEK_API_KEY") and os.getenv("DASHSCOPE_API_KEY"):
        os.environ["DEEPSEEK_API_KEY"] = os.environ["DASHSCOPE_API_KEY"]
    if not os.getenv("INTERNAL_TOKEN") and os.getenv("DEEPSEEK_SEARCH_TOKEN"):
        os.environ["INTERNAL_TOKEN"] = os.environ["DEEPSEEK_SEARCH_TOKEN"]

    if not os.getenv("DEEPSEEK_API_KEY"):
        raise SystemExit("缺少 DEEPSEEK_API_KEY（或 .env 的 DASHSCOPE_API_KEY）")
    if not os.getenv("INTERNAL_TOKEN"):
        raise SystemExit("缺少 INTERNAL_TOKEN（或 .env 的 DEEPSEEK_SEARCH_TOKEN）")

    port = int(os.getenv("DEEPSEEK_SEARCH_PORT", "8000"))
    # fastapi_search.py 的 search_calls.log 写在当前工作目录，统一落到 logs/。
    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    # WMI/后台启动没有控制台，uvicorn 的 stdout/stderr 统一落到日志文件。
    log_file = (log_dir / "deepseek_search.out.log").open("a", encoding="utf-8", buffering=1)
    sys.stdout = log_file
    sys.stderr = log_file
    os.chdir(log_dir)
    sys.path.insert(0, str(SERVICE_DIR))

    import uvicorn

    # access_log=False：/health 探活不再每请求写一行；业务调用由 search_calls.log 记录。
    uvicorn.run("fastapi_search:app", host="0.0.0.0", port=port,
                log_level="info", access_log=False)


if __name__ == "__main__":
    main()
