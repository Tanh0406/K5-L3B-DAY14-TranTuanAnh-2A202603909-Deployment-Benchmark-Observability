"""
Production AI Agent — Part 6 Final Project

Kết hợp Part 1–5:
  • Config từ biến môi trường (app/config.py)
  • Log JSON có cấu trúc — mỗi dòng 1 JSON object
  • GET /health (liveness) và GET /ready (readiness, kiểm tra Redis)
  • POST /ask: API key → rate limit (Redis) → cost guard (Redis) → LLM → ghi cost
  • Graceful shutdown: uvicorn bắt SIGTERM, ngừng nhận request mới, chờ request đang chạy
    rồi gọi lifespan shutdown → process thoát với exit code 0

Chạy:  uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 2
Kiểm tra: python check_production_ready.py
"""
import json
import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth import verify_api_key
from app.config import settings
from app.cost_guard import check_budget, record_cost
from app.rate_limiter import check_rate_limit
from app.redis_client import redis_healthy
from utils.mock_llm import ask as llm_ask


# ─────────────────────────────────────────────────────────
# Structured logging (tiêu chí 10) — mỗi dòng log là 1 JSON object
# ─────────────────────────────────────────────────────────
_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "lvl": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # Các field truyền qua extra={...}
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                entry[key] = value
        if record.exc_info:
            entry["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(entry, ensure_ascii=False, default=str)


def _setup_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(settings.log_level)
    return logging.getLogger("agent")


logger = _setup_logging()

START_TIME = time.time()
_state = {"shutting_down": False, "in_flight": 0}


# ─────────────────────────────────────────────────────────
# Lifespan — startup / graceful shutdown (tiêu chí 11)
# ─────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("startup", extra={"event": "startup", "environment": settings.environment,
                                  "port": settings.port, "redis_ok": redis_healthy()})
    yield
    # uvicorn chỉ gọi tới đây SAU KHI đã nhận SIGTERM, ngừng nhận kết nối mới
    # và chờ các request đang chạy xử lý xong.
    _state["shutting_down"] = True
    logger.info("shutdown", extra={"event": "shutdown", "in_flight": _state["in_flight"]})


app = FastAPI(title="Production AI Agent", version="1.0.0", lifespan=lifespan,
              docs_url=None if settings.environment == "production" else "/docs")


@app.middleware("http")
async def log_requests(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    start = time.perf_counter()
    _state["in_flight"] += 1
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        _state["in_flight"] -= 1
        logger.info("request", extra={
            "event": "request", "request_id": request_id, "method": request.method,
            "path": request.url.path, "status": status,
            "ms": round((time.perf_counter() - start) * 1000, 1)})


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    """Lỗi không lường trước → 500 với thông báo chung, không lộ stack trace ra client."""
    logger.error("unhandled_error", exc_info=exc,
                 extra={"event": "unhandled_error", "path": request.url.path})
    return JSONResponse(status_code=500, content={"error": "Internal server error"})


# ─────────────────────────────────────────────────────────
# Models
# ─────────────────────────────────────────────────────────
class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    user_id: str | None = Field(default=None, max_length=128)


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)   # ~4 ký tự / token


# ─────────────────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────────────────
@app.get("/")
def root():
    return {"app": "Production AI Agent", "environment": settings.environment,
            "endpoints": ["GET /health", "GET /ready", "POST /ask"]}


@app.get("/health")
def health():
    """Liveness (tiêu chí 4): luôn 200 khi process còn chạy, không phụ thuộc Redis."""
    return {"status": "ok", "uptime_seconds": round(time.time() - START_TIME, 1),
            "environment": settings.environment,
            "timestamp": datetime.now(timezone.utc).isoformat()}


@app.get("/ready")
def ready():
    """Readiness (tiêu chí 5): 200 khi nhận được traffic, 503 khi Redis không kết nối được."""
    if _state["shutting_down"]:
        raise HTTPException(status_code=503, detail="Shutting down")
    if not redis_healthy():
        raise HTTPException(status_code=503, detail="Redis not reachable")
    return {"ready": True}


@app.post("/ask")
def ask(body: AskRequest, api_key: str = Depends(verify_api_key)):
    check_rate_limit(api_key)          # tiêu chí 7 → 429
    check_budget()                     # tiêu chí 8 → 402 (trước khi gọi LLM)

    answer = llm_ask(body.question)

    input_tokens = _estimate_tokens(body.question)
    output_tokens = _estimate_tokens(answer)
    cost = record_cost(input_tokens, output_tokens)
    logger.info("llm_call", extra={"event": "llm_call", "input_tokens": input_tokens,
                                   "output_tokens": output_tokens, "cost_usd": round(cost, 8)})
    return {
        "question": body.question,
        "answer": answer,
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens,
                  "cost_usd": round(cost, 8)},
    }
