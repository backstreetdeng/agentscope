"""
DeepSeek Search + Fetch 内网 FastAPI 服务
- 暴露 /search、/fetch、/balance 三个接口
- 自带 API Key 鉴权（内网 token，和 DeepSeek 的 key 分开）
- 每次调用落日志（时间、query/url、状态、是否计费、耗时），方便对账
- 复用 deepseek_search.py 的重试逻辑

启动：
    pip install fastapi uvicorn requests
    export DEEPSEEK_API_KEY="sk-你的deepseek key"
    export INTERNAL_TOKEN="内网访问token，自己设一个长随机串"
    uvicorn fastapi_search:app --host 0.0.0.0 --port 8000
"""

import os
import time
import logging
import threading
from collections import OrderedDict
from typing import Optional

from fastapi import FastAPI, HTTPException, Header, Query
from pydantic import BaseModel, Field

from deepseek_search import DeepSeekSearchClient, DeepSeekSearchError

# ---------- 配置 ----------
DEEPSEEK_API_KEY = os.environ["DEEPSEEK_API_KEY"]
INTERNAL_TOKEN = os.environ.get("INTERNAL_TOKEN", "")  # 内网调用方带的 token
# 相同 query/url 在 TTL 内直接返回缓存，不打上游、不计费（默认 30 分钟）。
CACHE_TTL = int(os.getenv("SEARCH_CACHE_TTL", "1800"))
# /health 的日志最小间隔，避免探活每几秒刷一行。
HEALTH_LOG_INTERVAL = int(os.getenv("HEALTH_LOG_INTERVAL", "60"))
# 防跑飞：所有真正打上游的 search/fetch 合计每分钟上限，超限 429。
MAX_CALLS_PER_MIN = int(os.getenv("SEARCH_MAX_CALLS_PER_MIN", "30"))

# 调用日志（落文件 + 控制台），用于按次对账
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler("search_calls.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
call_logger = logging.getLogger("search_calls")

app = FastAPI(title="DeepSeek Search & Fetch 内网服务", version="1.0")
client = DeepSeekSearchClient(api_key=DEEPSEEK_API_KEY)

# 进程内缓存：key -> (expires_at, payload)。service 侧兜底，
# 防止调用方绕过智能体缓存后对同一 query/url 反复计费。
_cache: "OrderedDict[tuple, tuple[float, dict]]" = OrderedDict()
_cache_lock = threading.Lock()
_call_times: list[float] = []
_last_health_log = 0.0


def _search_key(req: "SearchReq") -> tuple:
    return (
        "search",
        " ".join(str(req.query or "").split()).strip(),
        int(req.count),
        bool(req.need_content),
        (req.ori_question or "").strip(),
        (req.localization or "").strip(),
    )


def _cache_get(key: tuple) -> Optional[dict]:
    now = time.time()
    with _cache_lock:
        item = _cache.get(key)
        if not item:
            return None
        expires_at, payload = item
        if expires_at <= now:
            _cache.pop(key, None)
            return None
        return dict(payload)


def _cache_set(key: tuple, payload: dict) -> None:
    if CACHE_TTL <= 0:
        return
    with _cache_lock:
        _cache[key] = (time.time() + CACHE_TTL, dict(payload))
        _cache.move_to_end(key)
        while len(_cache) > 500:
            _cache.popitem(last=False)


def _rate_limit_upstream() -> None:
    """限制真正打上游的频率；缓存命中不进入此函数。"""
    if MAX_CALLS_PER_MIN <= 0:
        return
    now = time.time()
    with _cache_lock:
        while _call_times and now - _call_times[0] >= 60:
            _call_times.pop(0)
        if len(_call_times) >= MAX_CALLS_PER_MIN:
            raise HTTPException(
                status_code=429,
                detail=f"上游调用超过 {MAX_CALLS_PER_MIN} 次/分钟，已拒绝以防跑飞",
                headers={"Retry-After": "60"},
            )
        _call_times.append(now)


# ---------- 鉴权 ----------
def check_token(authorization: Optional[str]):
    if not INTERNAL_TOKEN:
        return  # 未配置 token 则不校验（仅用于本机调试，生产必须配）
    if not authorization or authorization != f"Bearer {INTERNAL_TOKEN}":
        raise HTTPException(status_code=401, detail="内网 token 无效或缺失")


# ---------- 请求体 ----------
class SearchReq(BaseModel):
    query: str = Field(..., min_length=1, max_length=128, description="搜索词，支持 site:/lang:/after: 等语法")
    count: int = Field(10, ge=1, le=50, description="返回条数 1~50，不影响单价")
    need_content: bool = Field(False, description="是否返回网页正文")
    ori_question: Optional[str] = Field(None, max_length=128)
    localization: str = ""


class FetchReq(BaseModel):
    url: str = Field(..., max_length=8192, description="HTTP/HTTPS 完整 URL")


# ---------- 接口 ----------
@app.post("/search")
def search(req: SearchReq, authorization: Optional[str] = Header(None)):
    check_token(authorization)
    key = _search_key(req)
    cached = _cache_get(key)
    if cached is not None:
        call_logger.debug("search 缓存命中 | query=%s", req.query)
        cached.update({"cached": True, "billed": False, "elapsed_ms": 0,
                       "original_billed": bool(cached.get("billed"))})
        return cached

    _rate_limit_upstream()
    t0 = time.time()
    try:
        results = client.search(
            query=req.query,
            count=req.count,
            need_content=req.need_content,
            ori_question=req.ori_question,
            localization=req.localization,
        )
        cost = len(results) > 0  # 有结果才会被 DeepSeek 计费
        call_logger.info(
            "search | query=%s | hits=%d | billed=%s | %.2fs",
            req.query, len(results), cost, time.time() - t0,
        )
        payload = {"results": results, "billed": cost,
                   "elapsed_ms": int((time.time() - t0) * 1000), "cached": False}
        if results:
            _cache_set(key, payload)
        return payload
    except DeepSeekSearchError as e:
        call_logger.warning("search 失败 | query=%s | %s", req.query, e)
        raise HTTPException(status_code=502, detail=str(e))


@app.post("/fetch")
def fetch(req: FetchReq, authorization: Optional[str] = Header(None)):
    check_token(authorization)
    key = ("fetch", str(req.url or "").strip())
    cached = _cache_get(key)
    if cached is not None:
        call_logger.debug("fetch 缓存命中 | url=%s", req.url)
        cached.update({"cached": True, "billed": False, "elapsed_ms": 0,
                       "original_billed": bool(cached.get("billed"))})
        return cached

    _rate_limit_upstream()
    t0 = time.time()
    try:
        page = client.fetch(req.url)
        billed = bool(page.get("content"))
        call_logger.info(
            "fetch | url=%s | billed=%s | %.2fs",
            req.url, billed, time.time() - t0,
        )
        payload = {"title": page.get("title", ""), "content": page.get("content", ""),
                   "billed": billed, "elapsed_ms": int((time.time() - t0) * 1000), "cached": False}
        if billed:
            _cache_set(key, payload)
        return payload
    except DeepSeekSearchError as e:
        call_logger.warning("fetch 失败 | url=%s | %s", req.url, e)
        raise HTTPException(status_code=502, detail=str(e))


@app.get("/balance")
def balance(authorization: Optional[str] = Header(None)):
    check_token(authorization)
    try:
        return client.balance()
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))


@app.get("/health")
def health():
    global _last_health_log
    now = time.time()
    if now - _last_health_log >= HEALTH_LOG_INTERVAL:
        _last_health_log = now
        call_logger.info("health | ok | 日志已限频为每 %ds 最多一次", HEALTH_LOG_INTERVAL)
    return {"status": "ok"}
#（注：内容由AI生成）
