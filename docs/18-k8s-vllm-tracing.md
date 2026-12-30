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

## 4. 第一次 c=50 / 400 请求的 trace 聚合（tracing 开启）

`python3 /tmp/jaeger_llm_stats.py --lookback 15m --max-tokens 128` 输出：
`traces=405 matched_spans=402`（400 个正式请求 + 2 个 warmup；另有 3 条非 128 token 的验证请求）。

| metric | n | p50 | p95 | p99 |
|---|---:|---:|---:|---:|
| TTFT | 402 | 167.4ms | **295.8ms** | 381.5ms |
| queue | 402 | 29.17ms | **161.1ms** | 221.7ms |
| prefill | 402 | 72.46ms | 123.1ms | 128.8ms |
| decode | 402 | 779.4ms | 880.6ms | 908.6ms |
| inference | 402 | 856.2ms | 959.6ms | 979.3ms |
| e2e | 402 | 983.0ms | 1060.3ms | 1177.9ms |
| prompt_tokens | 402 | 435 | 436 | 436 |
| completion_tokens | 402 | 78 | 78 | 78 |
| TTFT − queue − prefill | 402 | 26.04ms | 74.53ms | — |
| e2e − inference | 402 | 81.29ms | 204.4ms | — |

### 解读

- **TTFT 的 p95 尾部主要来自 `time_in_queue`（161.1ms）**；prefill 的 p95 是 123.1ms，
  且 p99 只到 128.8ms，比较稳定。说明 50 并发时，调度排队是 TTFT 变长的主要原因，
  而不是 prefill 计算本身。
- queue 的 p99 221.7ms + prefill 128.8ms 已经接近 TTFT p99 381.5ms（不同百分位，
  不能严格相加）；还有一块 `TTFT − queue − prefill` 的开销，p95 约 74.5ms，
  需要更细的 instrumentation 才能归因（tokenization/request processing 等）。
- **不要用百分比相加**：表中的 p95 是分别对每个分布取分位，不是同一个请求的各段总和。
  只能定性判断 queue 是最大来源。
- 服务端 TTFT p95=295.8ms，低于之前客户端 bench 1024 的 p95 372–402ms；
  二者差的是 HTTP/客户端调度等链路时间，需要把同一轮 bench 的 `trace_c50.csv`
  拿来对比，不能直接当同一口径。
- decode 的 p95 880.6ms、p99 908.6ms 很稳定；e2e p95 1060.3ms。

## 5. 重要异常：tracing 开启后的客户端 c=50 退化

上节服务端 tags 看起来正常，但**同一轮**的客户端 `bench.py`（`/tmp/trace_c50.csv`，400/400 ok）
明显退化：

| 指标 | 1024 无 tracing（r1/r2） | 1024 有 tracing（本轮） |
|---|---:|---:|
| TTFT p50 | 207.6 / 203.6 ms | 209.9 ms |
| TTFT p95 | 402.1 / 372.2 ms | **1142.4 ms** |
| TTFT p99 | 481.4 / 559.8 ms | 3147.2 ms |
| e2e p95 | 1206.5 / 1293.3 ms | **4199.0 ms** |
| req/s | 45.65 / 43.86 | 10.94 |
| out tok/s | 3562.5 / 3423.8 | **853.7** |

同一轮 Jaeger tags 的 TTFT p95 只有 295.8ms、e2e p95 1060ms，说明**瓶颈不在服务端
的 prefill/queue，而在客户端/响应链路上的长时间停顿**。这不是正常的 tracing 小开销，
不能用来做 SLO 结论。

### 可疑根因（待验证）

官方 `vllm/vllm-openai:v0.26.0` 镜像里是 `opentelemetry-sdk==1.40.0`（trace 的 Process
里也能看到 `telemetry.sdk.version=1.40.0`）。vLLM issue
[#60508](https://github.com/vllm-project/vllm/issues/60508) 报告：

- 只要带 `--otlp-traces-endpoint`，`TracerProvider.get_tracer()` 每次调用会生成
  `TracerMetrics` 并注册一个新的 `_ProxyMeter`；
- 没有配置 MeterProvider 时这些对象永远留在全局 `_ProxyMeterProvider` 的 list 里；
- Python heap 线性增长，gen-2 GC 停顿越来越长；生产中最终会出现 30–40 秒停顿甚至
  liveness restart。
- 该 issue 描述 v0.26.0 可复现；SDK 1.41.0 才有上游修复。Issue 本身还开着。

需要做一个 A/B 才能确认：**先复跑一次 tracing on；若退化复现，再移除 OTLP endpoint
关闭 tracing，确认基线是否回到 p95 ~400ms**。如果确认，可采用 issue 中的 workaround
（通过 `--middleware` 在 tracing 初始化前设置
`metrics.set_meter_provider(metrics.NoOpMeterProvider())`）或换用修复后的 SDK；
在修复前不要在性能测试时打开 tracing。
