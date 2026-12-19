"""Structured JSON logging, Prometheus metrics, and the request-context middleware."""

import contextvars
import json
import logging
import sys
import time
import uuid
from datetime import UTC, datetime

from prometheus_client import Counter, Gauge, Histogram
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

# ---------------------------------------------------------------- metrics
HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
HTTP_IN_FLIGHT = Gauge("http_requests_in_flight", "In-flight HTTP requests")
LLM_LATENCY = Histogram(
    "llm_request_duration_seconds",
    "LLM call latency (including retries)",
    ["provider", "model"],
    buckets=(0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60),
)
LLM_TOKENS = Counter("llm_tokens_total", "LLM tokens", ["provider", "model", "direction"])
LLM_ERRORS = Counter("llm_errors_total", "LLM errors", ["provider", "kind"])
DOCS_INGESTED = Counter("documents_ingested_total", "Documents ingested")
CHUNKS_INGESTED = Counter("chunks_ingested_total", "Chunks embedded and stored")
INGEST_LATENCY = Histogram(
    "ingest_duration_seconds",
    "PDF ingest latency (extract+chunk+embed+store)",
    buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 120),
)
RETRIEVAL_LATENCY = Histogram(
    "retrieval_duration_seconds",
    "Vector search latency (embed query + ANN search)",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1),
)
RATE_LIMITED = Counter("rate_limited_total", "Requests rejected by the rate limiter", ["bucket"])

# Guest mode. Labels are fixed enums only: never session IDs, IPs, filenames or prompts.
GUEST_SESSIONS_CREATED = Counter("guest_sessions_created_total", "Guest sessions started")
GUEST_SESSIONS_ACTIVE = Gauge(
    "guest_sessions_active", "Live guest sessions (refreshed on start/end and every cleanup run)"
)
GUEST_SESSIONS_ENDED = Counter(
    "guest_sessions_ended_total",
    "Guest sessions ended",
    ["reason"],  # logout | expired
)
GUEST_UPLOADS = Counter(
    "guest_uploads_total",
    "Guest PDF uploads",
    ["result"],  # indexed | duplicate | rejected
)
GUEST_QUESTIONS = Counter(
    "guest_questions_total",
    "Guest questions answered or attempted",
    ["demo"],  # yes | no
)
GUEST_DEMO_ACTIVATIONS = Counter(
    "guest_demo_activations_total", "Guest sessions that opened the sample document"
)
GUEST_QUOTA_REJECTIONS = Counter(
    "guest_quota_rejections_total", "Guest requests refused by a quota", ["limit"]
)
GUEST_LLM_TOKENS = Counter("guest_llm_tokens_total", "LLM tokens used by guests", ["direction"])
GUEST_LLM_ERRORS = Counter("guest_llm_errors_total", "LLM failures on guest questions", ["kind"])
GUEST_CLEANUP_RUNS = Counter(
    "guest_cleanup_runs_total",
    "Guest cleanup runs",
    ["result"],  # success | skipped | failure
)
GUEST_CLEANUP_DELETED = Counter(
    "guest_cleanup_deleted_total",
    "Rows removed by guest cleanup",
    ["kind"],  # sessions | documents
)


# ---------------------------------------------------------------- logging
_STD_ATTRS = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        payload.update({k: v for k, v in record.__dict__.items() if k not in _STD_ATTRS})
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True
    # We emit our own structured access log; silence uvicorn's plain-text one.
    logging.getLogger("uvicorn.access").disabled = True
    for noisy in ("httpx", "httpcore", "alembic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


access_log = logging.getLogger("docchat.access")

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
_SKIP_ACCESS_LOG = {"/healthz", "/metrics"}


def _route_template(request: Request) -> str:
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    if path:
        return path
    return "/static" if request.url.path.startswith("/static") else "unmatched"


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Request id, early body-size rejection, metrics, JSON access log, security headers."""

    def __init__(self, app, max_body_bytes: int) -> None:
        super().__init__(app)
        self.max_body_bytes = max_body_bytes

    async def dispatch(self, request: Request, call_next) -> Response:
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        token = request_id_var.set(rid)
        start = time.perf_counter()
        HTTP_IN_FLIGHT.inc()
        status = 500
        try:
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > self.max_body_bytes:
                # Reject before Starlette spools a huge multipart body to disk.
                response: Response = JSONResponse(
                    {"detail": "Request body too large."}, status_code=413
                )
            else:
                response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = rid
            for k, v in SECURITY_HEADERS.items():
                response.headers.setdefault(k, v)
            return response
        finally:
            elapsed = time.perf_counter() - start
            route = _route_template(request)
            HTTP_IN_FLIGHT.dec()
            HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
            HTTP_LATENCY.labels(request.method, route).observe(elapsed)
            if request.url.path not in _SKIP_ACCESS_LOG:
                access_log.info(
                    "request",
                    extra={
                        "method": request.method,
                        "path": request.url.path,
                        "route": route,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 1),
                        "client": request.client.host if request.client else None,
                    },
                )
            request_id_var.reset(token)
