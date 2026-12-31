# 21 · FastAPI Gateway：鉴权、限流、SSE、取消与最小 RAG

## 1. 范围

`services/gateway/app.py` 是一个挂在 vLLM `llm-api` 前面的 FastAPI 网关：

- `POST /generate`：prompt → SSE（`delta` / `usage` / `done` / `[DONE]`）或非流式 JSON
- `POST /rag-ingest`：文档分块入内存向量库
- `POST /rag-generate`：检索 top-k → 上下文注入 → 生成 + citations
- `GET /health`、`GET /metrics`：给 kubelet/Prometheus，按设计不鉴权
- `X-API-Key` 或 `Authorization: Bearer`；只有 `/generate`、`/rag-*` 需要 key
- 每 key 滑动窗口 RPM 限流（进程内）；超限 429 + `Retry-After`
- 客户端断开 SSE 后关闭上游 aiohttp 流；vLLM 的 `with_cancellation` 取消生成

部署用 `vllm/vllm-openai:v0.26.0` 镜像 + ConfigMap（镜像已缓存，含 fastapi/uvicorn/
aiohttp/prometheus-client）；`services/gateway/Dockerfile` 是后续独立轻量镜像的入口。

## 2. 已用集群验证的结果

| 检查 | 结果 |
|---|---|
| `GET /health` | `{"status":"ok","upstream":"ok"}` |
| `/generate` SSE（max_tokens=32） | 正常输出 `delta`；`finish_reason:length`；usage；done；`[DONE]` |
| 无 API key 调 `/generate` | `401 Unauthorized`，gateway access log 确认 |
| `ratelimit-test`（5 RPM）连续 6 次 | 5×`200` + 第 6 次 `429` |
| Prometheus | kubelet 200 `/health`、10.42.0.93 `/metrics` 200；ServiceMonitor 已抓到 gateway |
| 客户端取消 | 首个 delta 52.9ms；running before cancel=1；关闭后 **90.2ms** running=0 |

取消测试用 `scripts/cancel_probe.py`，关闭 SSE 后每约 20ms 轮询两份 vLLM `/metrics`：
`baseline running=0 → 1 → 0`。第一次样本在 t+33.4ms 仍为1、t+90.2ms 为0，因此
**实测 90.2ms < 100ms**；但只有一轮且轮询有 20ms 粒度，实际值可能在 33–90ms 之间。
正式验收建议重复 3 次取最差。

## 3. 本地测试

`services/gateway/test_app.py` 用 `http.server` 假上游覆盖：401、非流式、SSE、
限流、health、RAG ingest/generate 及 RAG SSE citations；`pytest` 8 passed。

## 4. 最小 RAG 的边界

`rag.py` 是零外部依赖 MVP：

- 段落/固定窗口分块（≤600 字符、80 overlap）
- 英文词 + 中文 bigram 的 signed hashing 512 维 embedding
- 内存 list + cosine top-k；重启丢失
- 返回 citations（doc/title/chunk/score/text 摘要）

它打通了 `ingest → chunk → vector → retrieve → 注入 → 生成 → citation` 接口，但
embedding 不是语义模型，检索质量有限；换 sentence-transformers/Chroma 只需替换
`rag.py`，HTTP API 不变。

## 5. 后续工作

- gateway 50 并发稳定性（成功轮次已达标，间歇性 tail 见第 8 节）
- 成本模型、Top-15 troubleshooting
- 单机多卡 E16 最后做

## 6. RAG 实际验证（2026-12-31）

修复同 doc_id 重复 ingest 的幂等 bug（`f818936`）后重启 gateway 并清空内存库：

- ingest：`{"chunks":1,"chunk_ids":["kv#0000"],"stats":{"documents":1,"chunks":1,"dimension":512}}`
- `/rag-generate`（top_k=2, stream=false）：回答
  "KV cache stores key and value tensors. It helps in avoiding recomputation..."
  并返回 `citations:[{"document":"kv","chunk_id":"kv#0000","score":0.2309,...}]`；
  `prompt_tokens=94, completion_tokens=38, finish_reason=stop`。
- 观察到首次未等 Pod 完成就删除的问题（日志为空）；应等待 Pod Succeeded 再读日志/删除。
- 向量库为进程内内存，gateway 重启会清空，需要重新 ingest。

## 7. Locust harness 与 CI

- `loadtest/locustfile.py`：50 users SSE 压测，正常 HTTP 行 + 自定义 `LLM_TTFT` /
  `LLM_TPOT` 事件行；每次请求唯一前缀。
- 本地用 fake upstream 跑通（3 秒 2 用户 smoke；CSV 包含 TTFT p95 列）。
- `.github/workflows/ci.yml`：gateway pytest + Python 编译 + helm lint/template。
- 下一步在集群内对 **gateway**（不是直连 vLLM）跑 50 并发，验证 gateway 本身
  是否也能满足 TTFT P95<500ms（`local-demo-key:6000` 的速率上限足够）。

## 8. Gateway 50 并发 SSE 压测（2026-12-31）

### 直连 vLLM 对照（aiohttp `scripts/bench.py`，c=50，400 请求）

- TTFT p50 153–176ms，p95 **383–483ms**，p99 1191–1223ms
- 吞吐 37.56–38.66 req/s，~3018–2930 tok/s，400/400 成功

### 经 gateway（`scripts/gateway_bench.py`，c=50，max_tokens=128，400 请求）

| 轮次 | TTFT p95 | req/s | 结果 |
|---|---:|---:|---|
| Locust 50 users（90s） | 3400ms | 23.75 | 0 fail；但客户端本身也增加了变量 |
| aiohttp gateway bench | 3411ms | 11.8 | 397/400，3 个 upstream connection reset |
| 重启后第 1 轮 | **440ms** | 43.03 | 400/400 |
| 空闲 180s 后 | 1200ms | 25.98 | 398/400，2 个 client ServerDisconnected |
| 最新代码重启后立即 | 1247ms | 29.79 | 400/400 |
| 空闲 180s 后 | **423ms** | 42.86 | 400/400 |
| 连续第 2 轮 | **362ms** | 45.51 | 400/400 |
| 连续第 3 轮 | **441ms** | 44.05 | 400/400 |
| 连续第 4 轮（try_3） | **478ms**\* | — | 400/400 |
| 连续第 5 轮（try_4） | **420ms** | 44.53 | 400/400 |

\* try_3 的 bench 汇总行被终端截断；478ms 取同窗口
`gateway_time_to_first_token_seconds` histogram p95。try_4 的
`gateway_time_to_first_token_seconds` / `gateway_upstream_first_delta_seconds` /
vLLM TTFT p95 为 464 / 438 / 456ms。

好轮次 gateway 与直连基本同档（TTFT p95 362–441ms）。好轮次的
`gateway_time_to_first_token_seconds` p95 297–459ms，
`gateway_upstream_first_delta_seconds` p95 282–415ms，
`gateway_upstream_response_headers_seconds` p95 78–95ms，
loop lag max 33ms，vLLM waiting 0–6，活跃流可达 50。

**观察到的间歇性退化（未完全归因）**。约 2/4 轮出现 p95 1.2–1.25s、吞吐 26–30 req/s；一次更早的
bad run 出现 3 个 upstream `Connection reset by peer`。已排查：

- gateway CPU 0.15–0.38 core，非 CPU 饱和；内存 ~53MB / limit 512Mi，无 OOM
- gateway Pod restarts=0，日志无 traceback（健康检查 2s 超时已改 5s，readiness 6s）
- vLLM server-side TTFT 在可观测窗口仍是 0.23–0.45s；vLLM waiting 0–6
- 事件中没有 vLLM 的 Unhealthy/readiness 失败（只有 gateway 自己滚动更新的启动失败）
- `kube_endpoint_address_available` 在该监控栈没有数据（KSM collector 未开启）
- bad run 当场没有抓到新的 first-delta/loop-lag-max 指标（10m 窗口已滚过）

结论：最新配置后已 **连续 5 轮**（423、362、441、478*、420ms）满足
**gateway c50 TTFT p95<500ms**，吞吐 42.9–45.5 req/s，且这 5 轮 loop lag max ≤33ms、
vLLM waiting 0–8。早前两次 bad run 与修复后的首次试跑仍未完全解释，已作为
intermittency known issue 保留；没有证据指向 OTel。当前可接受 SLO 结果，
不建议继续追到彻底闭环后才做后续工作。
