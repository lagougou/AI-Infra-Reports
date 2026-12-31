#!/usr/bin/env python3
"""Small FastAPI/SSE gateway in front of vLLM's OpenAI-compatible server.

Endpoints:
  POST /generate       prompt -> streamed or non-streamed text
  GET  /health         gateway + upstream health
  GET  /metrics        Prometheus text format
  POST /rag-generate   reserved for the RAG phase (501 until implemented)

Environment:
  UPSTREAM_URL           http://llm-api.llm.svc.cluster.local:8000
  MODEL_NAME             qwen2.5-3b
  GATEWAY_API_KEYS       key1:rpm1,key2:rpm2  (rpm optional)
  GATEWAY_RATE_LIMIT_RPM default RPM for a key without an explicit limit
  GATEWAY_HEALTH_TIMEOUT_S  upstream /health timeout (default 5s)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import NamedTuple

import aiohttp
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel, Field, field_validator

from rag import RagStore

logger = logging.getLogger("llm-gateway")
if not logger.handlers:
    logging.basicConfig(
        level=os.getenv("GATEWAY_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


# Prometheus metrics. Avoid request_id/prompt as labels (high cardinality / secret).
REQUESTS = Counter(
    "gateway_requests_total", "Gateway requests", ["endpoint", "status"]
)
REQUEST_SECONDS = Histogram(
    "gateway_request_duration_seconds", "Gateway request duration", ["endpoint", "stream"]
)
TTFT_SECONDS = Histogram(
    "gateway_time_to_first_token_seconds", "Client-observed TTFT", ["endpoint"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 30),
)
ACTIVE_STREAMS = Gauge(
    "gateway_streams_active", "In-flight streaming requests", ["endpoint"]
)
COMPLETION_TOKENS = Counter(
    "gateway_completion_tokens_total", "Completion tokens reported by upstream", ["endpoint"]
)
UPSTREAM_HEADERS_SECONDS = Histogram(
    "gateway_upstream_response_headers_seconds",
    "Time from sending the upstream request to receiving response headers",
    ["endpoint"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 30),
)
LOOP_LAG_SECONDS = Gauge(
    "gateway_event_loop_lag_seconds", "Event loop scheduling lag (0.05s heartbeat)"
)
LOOP_LAG_MAX_SECONDS = Gauge(
    "gateway_event_loop_lag_max_seconds", "Max event loop lag since process start"
)
UPSTREAM_FIRST_DELTA_SECONDS = Histogram(
    "gateway_upstream_first_delta_seconds",
    "Time from upstream response headers to first content delta",
    ["endpoint"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 30),
)


class Principal(NamedTuple):
    key_id: str
    rpm: int


def _key_id(raw: str) -> str:
    # Never put the raw API key in logs/labels.
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def parse_api_keys(raw: str, default_rpm: int) -> dict[str, Principal]:
    keys: dict[str, Principal] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        key, sep, rpm = item.rpartition(":")
        if not sep or not rpm.isdigit():
            key, rpm = item, str(default_rpm)
        keys[key] = Principal(_key_id(key), int(rpm))
    return keys


class RateLimiter:
    """Per-key sliding one-minute window (in-process; one gateway replica)."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check(self, key_id: str, limit: int) -> tuple[bool, int, int]:
        now = time.monotonic()
        async with self._lock:
            events = self._events[key_id]
            while events and events[0] <= now - 60:
                events.popleft()
            if limit > 0 and len(events) >= limit:
                retry = max(1, int(events[0] + 60 - now + 0.999))
                return False, retry, 0
            events.append(now)
            return True, 0, max(0, limit - len(events))


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=20000)
    max_tokens: int = Field(default=128, ge=1, le=4096)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    top_p: float = Field(default=1.0, gt=0.0, le=1.0)
    stream: bool = True

    @field_validator("prompt")
    @classmethod
    def prompt_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("prompt must not be blank")
        return value



class RagIngestRequest(BaseModel):
    doc_id: str = Field(min_length=1, max_length=200)
    title: str = Field(default="", max_length=300)
    text: str = Field(min_length=1, max_length=200000)


class RagGenerateRequest(BaseModel):
    question: str = Field(min_length=1, max_length=20000)
    top_k: int = Field(default=3, ge=1, le=10)
    max_tokens: int = Field(default=256, ge=1, le=4096)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    top_p: float = Field(default=1.0, gt=0.0, le=1.0)
    stream: bool = True

    @field_validator("question")
    @classmethod
    def question_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question must not be blank")
        return value

def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _upstream_error_body(text: str) -> str:
    try:
        body = json.loads(text)
        return str(body.get("detail") or body.get("message") or body)[:1000]
    except Exception:  # noqa: BLE001
        return text[:1000]


def _payload(req: GenerateRequest, model_name: str) -> dict:
    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": req.prompt}],
        "max_tokens": req.max_tokens,
        "temperature": req.temperature,
        "top_p": req.top_p,
        "stream": req.stream,
    }
    if req.stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def create_app(
    *,
    upstream_url: str | None = None,
    model_name: str | None = None,
    api_keys_raw: str | None = None,
    default_rate_limit_rpm: int | None = None,
    upstream_timeout_s: float | None = None,
) -> FastAPI:
    upstream = (upstream_url or os.getenv(
        "UPSTREAM_URL", "http://llm-api.llm.svc.cluster.local:8000"
    )).rstrip("/")
    model = model_name or os.getenv("MODEL_NAME", "qwen2.5-3b")
    limit_rpm = default_rate_limit_rpm or int(os.getenv("GATEWAY_RATE_LIMIT_RPM", "60"))
    keys = parse_api_keys(
        api_keys_raw if api_keys_raw is not None else os.getenv("GATEWAY_API_KEYS", ""),
        limit_rpm,
    )
    timeout_s = upstream_timeout_s or float(os.getenv("UPSTREAM_TIMEOUT_S", "300"))
    health_timeout_s = float(os.getenv("GATEWAY_HEALTH_TIMEOUT_S", "5"))
    loop_lag_max = 0.0

    async def _loop_lag_monitor() -> None:
        nonlocal loop_lag_max
        while True:
            before = time.perf_counter()
            await asyncio.sleep(0.05)
            lag = max(0.0, time.perf_counter() - before - 0.05)
            LOOP_LAG_SECONDS.set(lag)
            if lag > loop_lag_max:
                loop_lag_max = lag
                LOOP_LAG_MAX_SECONDS.set(lag)
            if lag > 0.2:
                logger.warning("event loop blocked for %.3fs", lag)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.upstream_url = upstream
        app.state.model_name = model
        app.state.api_keys = keys
        app.state.limiter = RateLimiter()
        app.state.rag = RagStore()
        app.state.http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout_s)
        )
        lag_task = asyncio.create_task(_loop_lag_monitor())
        logger.info("gateway started: upstream=%s model=%s keys=%d",
                    upstream, model, len(keys))
        try:
            yield
        finally:
            lag_task.cancel()
            try:
                await lag_task
            except asyncio.CancelledError:
                pass
            await app.state.http.close()

    app = FastAPI(title="vLLM SRE Gateway", version="0.1.0", lifespan=lifespan)

    async def authorize(request: Request) -> Principal:
        key = request.headers.get("x-api-key")
        if not key:
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                key = auth[7:].strip()
        if not key:
            raise HTTPException(
                status_code=401,
                detail="missing API key (X-API-Key or Authorization: Bearer)",
                headers={"WWW-Authenticate": "Bearer"},
            )
        principal = request.app.state.api_keys.get(key)
        if principal is None:
            raise HTTPException(status_code=401, detail="invalid API key",
                                headers={"WWW-Authenticate": "Bearer"})
        allowed, retry, remaining = await request.app.state.limiter.check(
            principal.key_id, principal.rpm
        )
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="rate limit exceeded; retry later",
                headers={
                    "Retry-After": str(retry),
                    "X-RateLimit-Limit": str(principal.rpm),
                    "X-RateLimit-Remaining": "0",
                },
            )
        request.state.rate_limit_headers = {
            "X-RateLimit-Limit": str(principal.rpm),
            "X-RateLimit-Remaining": str(remaining),
        }
        return principal

    @app.get("/health")
    async def health(request: Request):
        try:
            async with request.app.state.http.get(
                f"{request.app.state.upstream_url}/health",
                timeout=aiohttp.ClientTimeout(total=health_timeout_s),
            ) as upstream_resp:
                if upstream_resp.status == 200:
                    return JSONResponse({"status": "ok", "upstream": "ok"})
        except Exception as exc:  # noqa: BLE001
            logger.warning("health upstream failed: %s: %s", type(exc).__name__, exc)
        return JSONResponse(
            {"status": "degraded", "upstream": "unreachable"}, status_code=503
        )

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    async def complete_chat(request: Request, payload: dict, endpoint: str) -> dict:
        started = time.perf_counter()
        try:
            async with request.app.state.http.post(
                f"{request.app.state.upstream_url}/v1/chat/completions",
                json=payload,
            ) as upstream_resp:
                raw = await upstream_resp.text()
                status = upstream_resp.status
        except aiohttp.ClientError as exc:
            REQUEST_SECONDS.labels(endpoint=endpoint, stream="false").observe(
                time.perf_counter() - started
            )
            REQUESTS.labels(endpoint=endpoint, status="error").inc()
            raise HTTPException(status_code=502, detail=f"upstream error: {exc}") from exc

        if status != 200:
            REQUESTS.labels(endpoint=endpoint, status="error").inc()
            REQUEST_SECONDS.labels(endpoint=endpoint, stream="false").observe(
                time.perf_counter() - started
            )
            raise HTTPException(status_code=502, detail=_upstream_error_body(raw))

        data = json.loads(raw)
        elapsed = time.perf_counter() - started
        REQUESTS.labels(endpoint=endpoint, status="ok").inc()
        REQUEST_SECONDS.labels(endpoint=endpoint, stream="false").observe(elapsed)
        usage = data.get("usage") or {}
        COMPLETION_TOKENS.labels(endpoint=endpoint).inc(
            int(usage.get("completion_tokens") or 0)
        )
        return data

    def stream_chat(request: Request, payload: dict, endpoint: str,
                    prelude: list[dict] | None = None) -> StreamingResponse:
        started = time.perf_counter()

        async def event_stream():
            first_token_at: float | None = None
            finish_reason: str | None = None
            usage: dict | None = None
            stream_status = "ok"
            ACTIVE_STREAMS.labels(endpoint=endpoint).inc()
            try:
                if prelude:
                    for event in prelude:
                        yield _sse(event)
                upstream_post_started = time.perf_counter()
                upstream_headers_at: float | None = None
                upstream_first_delta_at: float | None = None
                async with request.app.state.http.post(
                    f"{request.app.state.upstream_url}/v1/chat/completions",
                    json=payload,
                ) as upstream_resp:
                    upstream_headers_at = time.perf_counter()
                    UPSTREAM_HEADERS_SECONDS.labels(endpoint=endpoint).observe(
                        upstream_headers_at - upstream_post_started
                    )
                    if upstream_resp.status != 200:
                        raw = await upstream_resp.text()
                        stream_status = "error"
                        yield _sse({"type": "error",
                                    "error": _upstream_error_body(raw)})
                        return
                    async for raw_line in upstream_resp.content:
                        line = raw_line.decode("utf-8", "ignore").strip()
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        if chunk.get("usage"):
                            usage = chunk["usage"]
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            content = delta.get("content")
                            if content:
                                if (upstream_first_delta_at is None
                                        and upstream_headers_at is not None):
                                    upstream_first_delta_at = time.perf_counter()
                                    UPSTREAM_FIRST_DELTA_SECONDS.labels(
                                        endpoint=endpoint
                                    ).observe(upstream_first_delta_at - upstream_headers_at)
                                if first_token_at is None:
                                    first_token_at = time.perf_counter()
                                    TTFT_SECONDS.labels(endpoint=endpoint).observe(
                                        first_token_at - started
                                    )
                                yield _sse({"type": "delta", "text": content})
                            if choice.get("finish_reason"):
                                finish_reason = choice["finish_reason"]

                if usage:
                    yield _sse({"type": "usage", "usage": usage})
                    COMPLETION_TOKENS.labels(endpoint=endpoint).inc(
                        int(usage.get("completion_tokens") or 0)
                    )
                yield _sse({"type": "done", "finish_reason": finish_reason})
                yield "data: [DONE]\n\n"
            except asyncio.CancelledError:
                stream_status = "cancelled"
                # Do not swallow cancellation: exiting this context closes the
                # upstream response, which cancels vLLM's generation.
                raise
            except aiohttp.ClientError as exc:
                stream_status = "error"
                yield _sse({"type": "error", "error": f"upstream error: {exc}"})
            finally:
                ACTIVE_STREAMS.labels(endpoint=endpoint).dec()
                REQUESTS.labels(endpoint=endpoint, status=stream_status).inc()
                REQUEST_SECONDS.labels(endpoint=endpoint, stream="true").observe(
                    time.perf_counter() - started
                )

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                **request.state.rate_limit_headers,
            },
        )

    @app.post("/generate")
    async def generate(request: Request, body: GenerateRequest):
        await authorize(request)
        endpoint = "/generate"
        payload = _payload(body, request.app.state.model_name)
        if not body.stream:
            data = await complete_chat(request, payload, endpoint)
            choice = (data.get("choices") or [{}])[0]
            return JSONResponse(
                {
                    "text": (choice.get("message") or {}).get("content", ""),
                    "finish_reason": choice.get("finish_reason"),
                    "usage": data.get("usage") or {},
                    "model": data.get("model", request.app.state.model_name),
                },
                headers=request.state.rate_limit_headers,
            )
        return stream_chat(request, payload, endpoint)

    @app.post("/rag-ingest")
    async def rag_ingest(request: Request, body: RagIngestRequest):
        await authorize(request)
        ids = request.app.state.rag.add_document(body.doc_id, body.title, body.text)
        return JSONResponse(
            {"doc_id": body.doc_id, "chunks": len(ids), "chunk_ids": ids,
             "stats": request.app.state.rag.stats()},
            headers=request.state.rate_limit_headers,
        )

    @app.get("/rag/stats")
    async def rag_stats(request: Request):
        await authorize(request)
        return JSONResponse(request.app.state.rag.stats(),
                            headers=request.state.rate_limit_headers)

    @app.post("/rag-generate")
    async def rag_generate(request: Request, body: RagGenerateRequest):
        await authorize(request)
        endpoint = "/rag-generate"
        hits = request.app.state.rag.search(body.question, body.top_k)
        if not hits:
            raise HTTPException(status_code=400, detail="no documents retrieved")
        citations = [h.citation() for h in hits]
        context = "\n\n".join(
            f"[{i + 1}] {hit.chunk_id}: {hit.text}" for i, hit in enumerate(hits)
        )
        messages = [
            {"role": "system", "content": (
                "Answer the question using only the provided context. "
                "Cite sources with [n]. If the context is insufficient, say so."
            )},
            {"role": "user", "content":
                f"Context:\n{context}\n\nQuestion: {body.question}"},
        ]
        payload = {
            "model": request.app.state.model_name,
            "messages": messages,
            "max_tokens": body.max_tokens,
            "temperature": body.temperature,
            "top_p": body.top_p,
            "stream": body.stream,
        }
        if body.stream:
            payload["stream_options"] = {"include_usage": True}
            return stream_chat(request, payload, endpoint,
                               prelude=[{"type": "citations",
                                         "citations": citations}])
        data = await complete_chat(request, payload, endpoint)
        choice = (data.get("choices") or [{}])[0]
        return JSONResponse(
            {
                "answer": (choice.get("message") or {}).get("content", ""),
                "citations": citations,
                "usage": data.get("usage") or {},
                "finish_reason": choice.get("finish_reason"),
                "model": data.get("model", request.app.state.model_name),
            },
            headers=request.state.rate_limit_headers,
        )

    return app


app = create_app()
