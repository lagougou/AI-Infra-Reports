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

## 5. tracing 开关 A/B 与第一次异常复测（2026-12-31 下午）

### 5.1 第一次 tracing-on 异常（未复现）

早上第一次 tracing-on 的 `/tmp/trace_c50.csv` 明显异常：

| 指标 | 1024 无 tracing（r1/r2，旧） | 第一次 tracing-on（异常） |
|---|---:|---:|
| TTFT p50 | 207.6 / 203.6 ms | 209.9 ms |
| TTFT p95 | 402.1 / 372.2 ms | **1142.4 ms** |
| TTFT p99 | 481.4 / 559.8 ms | 3147.2 ms |
| e2e p95 | 1206.5 / 1293.3 ms | **4199.0 ms** |
| req/s | 45.65 / 43.86 | 10.94 |
| out tok/s | 3562.5 / 3423.8 | **853.7** |

同一轮 Jaeger tags 的 TTFT p95 是 295.8ms、e2e p95 1060ms，说明问题在客户端/响应
链路而不是服务端的 prefill/queue。当时怀疑是 vLLM 官方镜像中
`opentelemetry-sdk==1.40.0` 的已知对象泄漏 issue
[#60508](https://github.com/vllm-project/vllm/issues/60508)；但 400 个请求的泄漏量
本身很小，该假设还没有得到证实。

### 5.2 复测结果：没有复现

清理 Unknown Pod、重建 loadgen 后，在同一配置（1024、2 副本、c=50、400 请求）做 A/B：

| run | TTFT p50 | TTFT p95 | TTFT p99 | ITL p99 | req/s | out tok/s |
|---|---:|---:|---:|---:|---:|---:|
| tracing on，复测 `/tmp/trace_c50_2.csv` | 180.8ms | **393.1ms** | 496.8ms | 45.5ms | 44.57 | 3477.3 |
| tracing off，`/tmp/notrace_1024_r1.csv` | 190.7 | 428.2 | 608.2 | 45.6 | 43.13 | 3364.9 |
| 1024 无 tracing 旧基线（r1/r2） | 207.6 / 203.6 | 402.1 / 372.2 | 481.4 / 559.8 | 46.0 / 45.6 | 45.65 / 43.86 | 3562.5 / 3423.8 |

- **第一次 tracing-on 的 1142ms/854 tok/s 没有复现**；复测 tracing-on 的 p95=393ms，
  与 tracing-off 的 428ms 和旧基线 372–402ms 都在同一波动范围。
- 因此目前不能说 tracing 在本实验造成了吞吐/延迟退化，也不能归因于 OTel 1.40.0 的
  对象泄漏。最可能是一次性的环境/测量噪声（例如并发的统计脚本、节点状态等）；
  没有保存当时的环境证据，不做进一步归因。
- 已知 issue #60508 仍然是**长期高请求量**下的真实风险（issue 报告是几十万请求后
  GC 停顿、RSS 增长），只是不能拿 400 请求的这次测量去定量归因。正式长跑前应观察
  vLLM 进程 RSS/GC，或考虑 NoOpMeterProvider / 升级修复后的 SDK。
- 结论：**tracing-on 可以保留**；这次运行中 tracing 没有观测到明显开销。

## 6. 客户端 OTel span：把 client → vLLM 串成一条 trace

`scripts/bench.py` 新增两个可选参数：

- `--trace-endpoint http://jaeger.monitoring.svc.cluster.local:4317`
  （OTLP gRPC；Python exporter 这里用 `http://`，不是 vLLM CLI 的 `grpc://`）
- `--trace-service llm-bench`

设置后，每个正式请求会：

1. 生成一个 client span，operation `bench.chat.completions`；
2. 通过 W3C `traceparent` 把它传给 vLLM；
3. vLLM 的 `llm_request` span 用同一 trace ID，并成为它的 child；
4. warmup 不加 client span。

### 验证步骤

先恢复 vLLM 的 tracing（如果上一步 tracing-off 对照删了 OTLP 参数）：

```bash
sudo k3s kubectl apply -f 02-vllm-single.yaml
sudo k3s kubectl -n llm rollout status deployment/vllm-single --timeout=10m
```

更新 bench script 的 ConfigMap（然后重建 loadgen，确保挂载的是新脚本）：

```bash
curl -fsSL -o /tmp/bench.py \
  https://raw.githubusercontent.com/lagougou/AI-Infra-Reports/main/scripts/bench.py
sudo k3s kubectl -n llm create configmap bench-script \
  --from-file=bench.py=/tmp/bench.py --dry-run=client -o yaml | \
  sudo k3s kubectl apply -f -
sudo k3s kubectl -n llm delete pod loadgen
sudo k3s kubectl apply -f 05-loadgen-pod.yaml
sudo k3s kubectl -n llm wait --for=condition=Ready pod/loadgen --timeout=180s
```

先跑一个 1 请求 smoke test（注意会先发 2 个 warmup，它们不计入 client span）：

```bash
sudo k3s kubectl -n llm exec -it loadgen -- python3 /scripts/bench.py \
  --url http://llm-api.llm.svc.cluster.local:8000/v1/chat/completions \
  --model qwen2.5-3b \
  --concurrency 1 --requests-per-level 1 --max-tokens 16 --prompt-chars 800 \
  --unique-prompt --trace-endpoint http://jaeger.monitoring.svc.cluster.local:4317 \
  --trace-service llm-bench --out /tmp/clienttrace_smoke.csv
```

输出会给出一行 `sample_trace_id=<32 hex>`。在 Jaeger UI 里选择服务 `llm-bench`，
或直接查：

```bash
curl -s http://jaeger.monitoring.svc.cluster.local:16686/api/traces/<trace_id>
```

预期这条 trace 有 **2 个 service、2 个 span**：

- `llm-bench` / `bench.chat.completions`（parent）
- `vllm-single` / `llm_request`（child）

如果只有 client span 或只有 server span，检查 vLLM 的 OTLP args 是否仍然存在、
以及 `traceparent` 是否被客户端自动注入。

## 7. client → vLLM trace 验证成功（trace `a25a5289...`）

1 请求 smoke test 的 Jaeger 结果：

- trace ID：`a25a5289cb744081b91ff4545438b4d0`
- 2 个 service、2 个 span，`warnings: null`
- `llm-bench / bench.chat.completions`（client，parent）→
  `vllm-single / llm_request`（server，**CHILD_OF** client span）

| 项 | 值 |
|---|---:|
| client span duration | 156.873 ms |
| server span duration | 153.414 ms |
| client start → server start | 2.03 ms |
| server end → client end | 1.429 ms |
| client − server duration | 3.459 ms |
| client `bench.ttft_ms` | 42.31 ms |
| server `time_to_first_token` | 38.93 ms |
| server `time_in_queue` | 0.057 ms |
| server `time_in_model_prefill` | 29.52 ms |
| server `time_in_model_decode` | 115.18 ms |
| server `time_in_model_inference` | 144.70 ms |
| server `e2e` | 152.93 ms |
| client `bench.tpot_ms` | 7.62 ms |
| server decode / 15 | 7.68 ms |

- 旧的手动 `traceparent` warning 消失了，因为这次有真实导出的 parent span。
- 客户端与服务端的总差值只有 **3.46ms**（含一次请求往返和客户端处理），
  说明链路上下文正确、网络额外开销很小。
- 服务端 TTFT 38.93ms = queue 0.057ms + prefill 29.52ms + 约 9.35ms 未单列开销。
- 这是 concurrency=1、max_tokens=16 的单请求，只能验证 trace 结构；
  50 并发下的尾部/队列结论仍看 §4 的 400 请求聚合。

## 8. 客户端 OTel 开启时的 c=50

`--trace-endpoint ... --trace-service llm-bench`，c=50 / 400 请求 / max_tokens=128：

| TTFT p50 | TTFT p95 | TTFT p99 | TPOT p95 | ITL p99 | e2e p95 | req/s | out tok/s |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 194.7ms | 370.9ms | 533.9ms | 12.7ms | 46.6ms | 1227.9ms | 44.26 | 3456.6 |

与 tracing-on（无 client span）的 393.1ms p95 / 3477.3 tok/s、tracing-off 的 428.2ms / 3364.9 tok/s
处于同一波动范围，未观察到 client span instrumentation 带来明显开销。

`scripts/jaeger_pair_stats.py` 用来按 trace ID 配对客户端与 vLLM span，计算
`client span - server span`、`client TTFT - server TTFT`、start/end 网络间隔等分布：

```bash
sudo k3s kubectl -n llm cp scripts/jaeger_pair_stats.py loadgen:/tmp/jaeger_pair_stats.py
sudo k3s kubectl -n llm exec -it loadgen -- python3 /tmp/jaeger_pair_stats.py \
  --lookback 1h --max-tokens 128
```

warmup 只有 vLLM span、没有 client span，会被跳过；预期配对数约 400。

## 9. 客户端/服务端 span 配对统计（`clienttrace_c50`，400 对）

`traces_returned=401, matched_pairs=400`（warmup 的 server span 不配对；1 条可能是验证请求）。

| metric (ms) | p50 | p95 | p99 |
|---|---:|---:|---:|
| client span duration | 1075.2 | 1227.9 | 1341.6 |
| server span duration | 1060.4 | 1206.8 | 1299.5 |
| **client − server duration** | **10.28** | **35.69** | 48.76 |
| client start → server start | 0.51 | 16.62 | 27.43 |
| server end → client end | 20.73 | 28.13 | 34.50 |
| client TTFT | 194.7 | 370.9 | 533.9 |
| server TTFT | 179.1 | 339.8 | 488.1 |
| **client − server TTFT** | **11.68** | **33.73** | 52.24 |
| server e2e | 1059.5 | 1206.3 | 1299.0 |
| server queue | 41.92 | **224.1** | 300.5 |
| server prefill | 82.82 | 124.6 | 126.4 |
| server decode | 857.9 | 978.3 | 1049.6 |

结论：

- **客户端链路（HTTP/TCP/客户端调度）不是主要瓶颈**：总时长差 p95 只有 **35.69ms**
  （约 2.9% of 1227.9ms），client−server TTFT p95 33.73ms（约 9% of 370.9ms）。
- **TTFT 的主要来源是服务端 queue**：server queue p95 **224.1ms**，是 server TTFT p95
  (339.8ms) 的最大分量；prefill p95 124.6ms，且 p95→p99 基本不涨（124.6→126.4），
  prefill 尾部很稳定；decode p95 978ms。
- client−server duration 和 client−server TTFT 是**逐请求配对差**的分位数，不能用不同
  分布的分位数相减；表中把各个 p95 相加会失真。
- `server schedule queue` 是下一步若要继续优化 p95 时应优先看的地方；当前
  client TTFT p95 370.9ms、p99 533.9ms，p95 <500ms 目标已满足。

## 10. E15-8：`--collect-detailed-traces=model` 在 V1 下没有额外 span

实测：加上 `--collect-detailed-traces model` 后重跑 5 个 `--max-tokens 16` 的 c=1 请求
（`/tmp/detailed_smoke.csv`，5/5 成功，TTFT p95 45.0ms），用 `jaeger_span_shapes.py`
查最近 5 条 trace，**每条仍然只有 2 个 span**：

- `llm-bench / bench.chat.completions`
- `vllm-single / llm_request`

不是配置没生效，而是 vLLM **0.26.0 的 V1 engine 没有使用这些详细 tracing 配置**：

- [vLLM 0.26 observability.py](https://github.com/vllm-project/vllm/blob/v0.26.0/vllm/config/observability.py)
  定义了 `collect_detailed_traces` / `collect_model_forward_time` /
  `collect_model_execute_time`；
- 但在整个 v0.26.0 源码里搜索，这些字段只在 `config/observability.py` 和
  `engine/arg_utils.py` 出现，V1 worker/engine 没有消费它们；
- V1 的 [output_processor.py](https://github.com/vllm-project/vllm/blob/v0.26.0/vllm/v1/engine/output_processor.py)
  只发一个 `llm_request` span，延迟拆解信息都在这个 span 的 attributes 上
  （`time_in_queue` / `prefill` / `decode` / `e2e`）。
- 部分社区资料也明确写了：V1 没有 child spans，`collect-detailed-traces` 是 V0 的遗留选项。

所以 E15-8 在当前 vLLM 0.26.0 V1 下**没有可测的额外 span/开销**，结论是 N/A；
要更细的模型级 span，只能换支持它的引擎/版本或额外 instrumentation。
现在应把 `--collect-detailed-traces model` 两个 args 移除，恢复已验证的最佳配置：
`--max-num-batched-tokens 1024` + OTLP tracing。
