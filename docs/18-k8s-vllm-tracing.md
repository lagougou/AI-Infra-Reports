# 18 · K8s vLLM OpenTelemetry + Jaeger tracing

## 1. 部署与接入

- Jaeger all-in-one 1.57，namespace `monitoring`，in-memory storage
- ClusterIP Service `jaeger`：OTLP gRPC `4317`、OTLP HTTP `4318`、UI `16686`
- NodePort `jaeger-ui:30086`：仅通过 Tailscale 访问 `http://100.95.127.9:30086`
- vLLM Deployment 增加：
  - `--otlp-traces-endpoint grpc://jaeger.monitoring.svc.cluster.local:4317`
  - `OTEL_SERVICE_NAME=vllm-single`
  - 没有开 `--collect-detailed-traces`，只要求普通的 `llm_request` span
- 验证 `/api/services` 返回：
  `{"data":["jaeger-all-in-one","vllm-single"]}`

> 注意 Jaeger UI 里也有 `jaeger-all-in-one /api/traces` 这种自监控 trace，
> 它不是 vLLM 的 trace。必须选 Service `vllm-single`，或直接按 trace ID 查询。

## 2. 第一条成功的 vLLM trace

用 `traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01`
发一条 `max_tokens=16` 的请求，Jaeger 中出现：

- Service：`vllm-single`
- Operation：`llm_request`
- Trace ID：`4bf92f3577b34da6a3ce929d0e0e4736`
- Duration：**232.71 ms**；只有 1 个 span（客户端没有生成 span）

| trace tag | 值 | 换算 |
|---|---:|---:|
| `gen_ai.latency.e2e` | 0.232075 s | 232.08 ms |
| `gen_ai.latency.time_to_first_token` | 0.113830 s | 113.83 ms |
| `gen_ai.latency.time_in_queue` | 0.0000252 s | 0.025 ms |
| `gen_ai.latency.time_in_model_prefill` | 0.092823 s | 92.82 ms |
| `gen_ai.latency.time_in_model_decode` | 0.118015 s | 118.02 ms |
| `gen_ai.latency.time_in_model_inference` | 0.210839 s | 210.84 ms |
| `gen_ai.request.max_tokens` | 16 | |
| `gen_ai.usage.prompt_tokens` | 30 | |
| `gen_ai.usage.completion_tokens` | 16 | |

### 这条 trace 怎么读

```
TTFT (113.83ms) = queue (0.025ms) + prefill (92.82ms) + 约 20.98ms 未单列开销
inference (210.84ms) ≈ prefill (92.82ms) + decode (118.02ms)
e2e (232.08ms) - inference (210.84ms) ≈ 21.24ms 未单列开销
```

- 这是一个 **30 prompt token、16 output token 的小请求**：queue 为 0（单请求，无竞争），
  prefill 占 TTFT 主体，decode 占 e2e 约 51%。不能用这条来说 50 并发时的尾部来源。
- 有约 21ms 的路径没有被 `time_in_queue/prefill/decode` 覆盖（例如 tokenization、
  request preprocessing、框架内部环节；具体需要更细的 instrumentation 才能定界）。
- Tag 是 **服务端** 计时的；bench 的 TTFT 是 **客户端** HTTP 流式计时，二者口径差一个网络往返
  和客户端读取延迟。
- 该 trace 的 warning：
  `invalid parent span IDs=00f067aa0ba902b7; skipping clock skew adjustment`
  是因为我们手动注入的 `traceparent` 只有 parent span id，没有真正的客户端 parent span。
  `vllm-single` 的 trace ID 仍正确沿用了我们给的 trace ID，说明 context extraction 成功。
  要消掉 warning，需要客户端也用 OTel 创建并导出 root span；这只是 end-to-end 可观测性的
  下一步，不影响服务端 span。

## 3. 高并发下如何看“TTFT 花在哪”

`scripts/jaeger_llm_stats.py` 只使用 Python 标准库，从 Jaeger API 聚合
`vllm-single` 的 `llm_request` tags。把它复制到 loadgen Pod 运行：

```bash
sudo k3s kubectl -n llm cp scripts/jaeger_llm_stats.py loadgen:/tmp/jaeger_llm_stats.py
sudo k3s kubectl -n llm exec -it loadgen -- python3 /tmp/jaeger_llm_stats.py \
  --lookback 15m --max-tokens 128
```

建议在 c=50 / requests-per-level=400 的压测**刚结束**后马上跑（`--lookback 15m`），
输出各段的 p50/p95/p99：

- TTFT
- queue
- prefill
- decode
- inference
- e2e
- `TTFT - queue - prefill`
- `e2e - inference`

这样就能判断 c=50 的 P95 尾部到底是排队、prefill 还是 decode。

注意：

- Jaeger 是 in-memory；Pod 重启会丢 trace；
- `--max-tokens 128` 用来排除手动发的那条 `max_tokens=16` 的验证请求；
- bench.py 目前不发送 traceparent，每条请求仍会被 vLLM 记录，但 trace 彼此独立。
  如果要验证 client→vLLM 的完整链路，需要给 bench 客户端加 OTel instrumentation。
