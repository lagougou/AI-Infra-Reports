"""Locust SSE load test for the LLM gateway.

Run with:
  locust -f loadtest/locustfile.py --headless -u 50 -r 50 -t 90s \
    --host http://llm-gateway.llm.svc.cluster.local:8080 --csv=/tmp/gw_locust

Locust's normal HTTP row measures time-to-response-headers. Two extra rows are
fired through the request event:
  request_type=LLM_TTFT  name=ttft  (ms, first delta in the SSE body)
  request_type=LLM_TPOT  name=tpot  (ms per output token)
"""

import json
import os
import time
import uuid

from locust import HttpUser, constant, task


_BASE_PROMPT = (
    "在大模型推理服务中，Prefill 阶段负责一次性处理输入序列，Decode 阶段负责逐 token 生成。"
    "KV Cache 缓存注意力计算中的键值，避免重复计算；PagedAttention 用分页方式管理显存，"
    "Continuous Batching 让不同请求在同一个 batch 中动态进出。"
)


def _build_prompt(chars: int) -> str:
    text = _BASE_PROMPT
    while len(text) < chars:
        text += _BASE_PROMPT
    return text[:chars] + "\n请用三句话总结上面的内容。"


class GatewayUser(HttpUser):
    wait_time = constant(0)

    def on_start(self):
        self.api_key = os.getenv("GATEWAY_API_KEY", "local-demo-key")
        self.max_tokens = int(os.getenv("GATEWAY_MAX_TOKENS", "128"))
        self.prompt_chars = int(os.getenv("GATEWAY_PROMPT_CHARS", "800"))
        self.prompt = _build_prompt(self.prompt_chars)
        self.headers = {
            "Content-Type": "application/json",
            "X-API-Key": self.api_key,
        }

    def _fire(self, request_type: str, name: str, value_ms: float) -> None:
        self.environment.events.request.fire(
            request_type=request_type,
            name=name,
            response_time=value_ms,
            response_length=0,
            exception=None,
            context={},
        )

    @task
    def generate_stream(self):
        prompt = f"[req-{uuid.uuid4().hex[:8]}] " + self.prompt
        payload = {
            "prompt": prompt,
            "max_tokens": self.max_tokens,
            "temperature": 0.0,
            "stream": True,
        }
        started = time.perf_counter()
        first_delta = None
        completion_tokens = 0
        try:
            with self.client.post(
                "/generate",
                json=payload,
                headers=self.headers,
                stream=True,
                catch_response=True,
                timeout=300,
                name="POST /generate [SSE]",
            ) as response:
                if response.status_code != 200:
                    response.failure(f"HTTP {response.status_code}")
                    return
                for raw in response.iter_lines():
                    if not raw:
                        continue
                    line = raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else raw
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if event.get("type") == "delta":
                        if first_delta is None:
                            first_delta = time.perf_counter()
                            self._fire("LLM_TTFT", "ttft", (first_delta - started) * 1000)
                    elif event.get("type") == "usage":
                        completion_tokens = int(
                            (event.get("usage") or {}).get("completion_tokens") or 0
                        )
                    elif event.get("type") == "error":
                        response.failure(f"gateway error: {event.get('error')}")
                        return
                if first_delta is None:
                    response.failure("stream ended without any delta")
                else:
                    response.success()
        except Exception as exc:  # noqa: BLE001
            # Locust records request-level failures via the catch_response context.
            print(f"request failed: {exc}", flush=True)
            return

        if first_delta is not None and completion_tokens > 1:
            tpot_ms = (time.perf_counter() - first_delta) * 1000 / (completion_tokens - 1)
            self._fire("LLM_TPOT", "tpot", tpot_ms)
