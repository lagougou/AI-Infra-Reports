import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))
import app as gateway  # noqa: E402


class FakeUpstream(BaseHTTPRequestHandler):
    def log_message(self, *_args):  # keep test output quiet
        return

    def _json(self, status, obj):
        raw = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"detail": "not found"})

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self._json(404, {"detail": "not found"})
            return
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n))
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            chunks = [
                {"choices": [{"delta": {"role": "assistant"}, "finish_reason": None}]},
                {"choices": [{"delta": {"content": "Hello"}, "finish_reason": None}]},
                {"choices": [{"delta": {"content": " world"}, "finish_reason": None}]},
                {
                    "choices": [{"delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2,
                              "total_tokens": 5},
                },
            ]
            for chunk in chunks:
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        else:
            self._json(200, {
                "model": "test-model",
                "choices": [{
                    "message": {"content": "Hello world"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2,
                          "total_tokens": 5},
            })


@pytest.fixture(scope="module")
def upstream_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def client_for(upstream_url, key_spec="testkey:1000"):
    app = gateway.create_app(
        upstream_url=upstream_url,
        model_name="test-model",
        api_keys_raw=key_spec,
        default_rate_limit_rpm=1000,
    )
    return TestClient(app)


def test_health_checks_upstream(upstream_url):
    with client_for(upstream_url) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"


def test_missing_and_invalid_api_key(upstream_url):
    with client_for(upstream_url) as client:
        payload = {"prompt": "hi", "max_tokens": 8, "stream": False}
        assert client.post("/generate", json=payload).status_code == 401
        assert client.post(
            "/generate", json=payload, headers={"X-API-Key": "bad"}
        ).status_code == 401


def test_non_stream_generate(upstream_url):
    with client_for(upstream_url) as client:
        response = client.post(
            "/generate",
            json={"prompt": "hi", "max_tokens": 8, "stream": False},
            headers={"Authorization": "Bearer testkey"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["text"] == "Hello world"
        assert body["finish_reason"] == "stop"
        assert body["usage"]["completion_tokens"] == 2


def test_stream_generate_events(upstream_url):
    with client_for(upstream_url) as client:
        response = client.post(
            "/generate",
            json={"prompt": "hi", "max_tokens": 8, "stream": True},
            headers={"X-API-Key": "testkey"},
        )
        assert response.status_code == 200
        events = [
            json.loads(line[5:].strip())
            for line in response.text.splitlines()
            if line.startswith("data: ") and line.strip() != "data: [DONE]"
        ]
        assert [e["type"] for e in events] == ["delta", "delta", "usage", "done"]
        assert "".join(e["text"] for e in events if e["type"] == "delta") == "Hello world"
        assert events[-1]["finish_reason"] == "stop"
        assert "data: [DONE]" in response.text
        assert "gateway_time_to_first_token_seconds" in client.get("/metrics").text


def test_rate_limit_returns_429(upstream_url):
    with client_for(upstream_url, "limited:1") as client:
        payload = {"prompt": "hi", "max_tokens": 8, "stream": False}
        response = client.post("/generate", json=payload, headers={"X-API-Key": "limited"})
        assert response.status_code == 200
        limited = client.post("/generate", json=payload, headers={"X-API-Key": "limited"})
        assert limited.status_code == 429
        assert "Retry-After" in limited.headers


def test_rag_ingest_and_generate(upstream_url):
    with client_for(upstream_url) as client:
        ingest = client.post(
            "/rag-ingest",
            json={
                "doc_id": "kv-cache",
                "title": "KV cache notes",
                "text": "KV cache stores key and value tensors so decoding does not "
                        "recompute attention over the prompt. It improves throughput.",
            },
            headers={"X-API-Key": "testkey"},
        )
        assert ingest.status_code == 200
        assert ingest.json()["chunks"] > 0

        response = client.post(
            "/rag-generate",
            json={"question": "what does KV cache store?", "max_tokens": 16,
                  "stream": False},
            headers={"X-API-Key": "testkey"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["answer"] == "Hello world"
        assert body["citations"][0]["document"] == "kv-cache"
        assert "KV cache" in body["citations"][0]["text"]


def test_rag_generate_without_documents_returns_400(upstream_url):
    with client_for(upstream_url) as client:
        response = client.post(
            "/rag-generate", json={"question": "anything", "stream": False},
            headers={"X-API-Key": "testkey"},
        )
        assert response.status_code == 400


def test_rag_reingest_same_doc_id_is_idempotent(upstream_url):
    with client_for(upstream_url) as client:
        payload = {"doc_id": "dup", "text": "KV cache avoids recomputation."}
        headers = {"X-API-Key": "testkey"}
        assert client.post("/rag-ingest", json=payload, headers=headers).status_code == 200
        assert client.post("/rag-ingest", json=payload, headers=headers).status_code == 200
        stats = client.get("/rag/stats", headers=headers).json()
        assert stats["documents"] == 1
        assert stats["chunks"] == 1


def test_rag_stream_starts_with_citations(upstream_url):
    with client_for(upstream_url) as client:
        client.post(
            "/rag-ingest",
            json={"doc_id": "kv-stream", "text": "KV cache avoids recomputing attention."},
            headers={"X-API-Key": "testkey"},
        )
        response = client.post(
            "/rag-generate",
            json={"question": "KV cache?", "max_tokens": 16, "stream": True},
            headers={"X-API-Key": "testkey"},
        )
        assert response.status_code == 200
        events = [
            json.loads(line[5:].strip())
            for line in response.text.splitlines()
            if line.startswith("data: ") and line.strip() != "data: [DONE]"
        ]
        assert events[0]["type"] == "citations"
        assert events[0]["citations"][0]["document"] == "kv-stream"
        assert any(e["type"] == "delta" for e in events[1:])
