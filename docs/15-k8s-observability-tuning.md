# 15 · K8s 上的 vLLM 性能监控、链路追踪与调优实验（计划）

> 前置：已完成 [14-real-k8s-gpu-cluster.md](14-real-k8s-gpu-cluster.md) 的 2 节点 GPU K8s 集群；
> 2 个 `vllm-single` 副本、Service `llm-api` 正常。
> 本文件记录下一阶段的**指标口径、实验矩阵和测量协议**；结果出来后另补数据。

> **2026-12-31 进度**：监控栈、E15-2 / E15-3 / E15-4 已完成，数据与结论见
> [17-k8s-baseline-loadtest.md](17-k8s-baseline-loadtest.md)。
> 当前最佳配置是 `max-num-batched-tokens=1024` + 2 副本；下一步是 E15-7
> OpenTelemetry + Jaeger tracing。下文第五节是尚未执行时的旧计划，实际命令以
> `k8s/monitoring/README.md` 的 "Jaeger + OTLP tracing" 一节为准。

## 0. 目标

1. 把 **vLLM 服务指标 + GPU 硬件指标 + K8s 调度指标** 放到同一个监控视图里；
2. 用可重复的压测回答 K8s 特有的问题：Service 是否均衡、1→2 副本的扩展效率；
3. 在 4090 上做单变量 vLLM 调参：`max-num-batched-tokens` 等对 TTFT / ITL / 吞吐的取舍；
4. 用 **OpenTelemetry + Jaeger** 做请求级链路追踪，把 TTFT 拆成排队 / prefill / decode 各段；
5. 每一步都有数据、有对照、有结论，而不是"感觉变快了"。

## 1. 指标清单

### 1.1 vLLM（`/metrics`，v0.26.0）

- 队列/并发：`vllm:num_requests_running`、`vllm:num_requests_waiting`
- KV：`vllm:kv_cache_usage_perc`（0.26 已改名，不是 `gpu_cache_usage_perc`）
- 延迟：`vllm:time_to_first_token_seconds_bucket`、
  `vllm:request_time_per_output_token_seconds_bucket`、
  `vllm:inter_token_latency_seconds_bucket`
- 量：`vllm:prompt_tokens_total`、`vllm:generation_tokens_total`、
  `vllm:request_success_total`
- 缓存：`vllm:prefix_cache_queries_total`、`vllm:prefix_cache_hits_total`
- 抢占：`vllm:num_preemptions_total`

> 部署里没有 `--disable-log-stats`，`/metrics` 应已可用；先用 Service 的 debug pod 确认。

### 1.2 GPU（GPU Operator 的 DCGM exporter）

- Service：`gpu-operator` namespace 的 `nvidia-dcgm-exporter:9400`
  （26.7.3 的 GPU Operator 自带 dcgm-exporter 4.7，**指标名带单位后缀**：
  `DCGM_FI_DEV_GPU_UTIL_RATIO`、`DCGM_FI_DEV_FB_USED_BYTES`、`DCGM_FI_DEV_FB_FREE_BYTES`、
  `DCGM_FI_DEV_GPU_TEMP_CELSIUS`、`DCGM_FI_DEV_BOARD_POWER_WATTS`。
  网上的旧教程常写 `DCGM_FI_DEV_GPU_UTIL` / `FB_USED` / `POWER_USAGE`，不要混用。）
- 指标 label 里带有 `hostname`、`pod`、`namespace`、`container`，
  可以按 vLLM Pod 做归因。实测 node3 的输出：
  `FB_USED_BYTES≈2.437e10`（24.37 GB）、`GPU_TEMP_CELSIUS=37`、`GPU_UTIL_RATIO=0`
  （idle 时），`DCGM_FI_SYSTEM_DRIVER_VERSION="580.95.05"`。
- 用 Service 发一次 curl 只会被 kube-proxy 选到一个 exporter Pod（实测打到 node3）；
  想看两台节点，要等 Prometheus 用 ServiceMonitor/Endpoints 逐个 endpoint 抓。
- 关注：GPU 利用率是否和 vLLM 均衡；显存是否接近上限；是否温度/功耗墙；
  GPU 一直高但吞吐没升 → 瓶颈可能在 KV/调度/CPU。

### 1.3 K8s 层

- `kubectl get pods -o wide`、Pod 重启次数、Endpoints 数量；
- `restartCount`、`Pending`、`Scheduling` 事件；
- 每个 Pod 的 `vllm:request_success_total` 增量（判断 Service 是否把请求分给了两个副本）；
- Deployment 副本数、ResourceQuota、节点 `nvidia.com/gpu` allocatable。

### 1.4 链路追踪（OpenTelemetry / vLLM 0.26.0）

- vLLM 0.26.0 已内置 OpenTelemetry SDK（无需在镜像里手动装包）；
  入口是 `--otlp-traces-endpoint`；可选 `--collect-detailed-traces model|worker|all`（会增加开销）。
- 请求进入 vLLM（带不带 `traceparent` 都行）会生成 `llm_request` span；
  有 W3C `traceparent` 时可以与上游 client span 串成同一条 trace。
- span 里已经带有延迟拆解属性（来自 `vllm/tracing/utils.py`）：
  `gen_ai.latency.time_in_queue`、`gen_ai.latency.time_to_first_token`、
  `gen_ai.latency.time_in_model_prefill`、`gen_ai.latency.time_in_model_decode`、
  `gen_ai.latency.e2e`，以及 prompt/completion tokens。
- 计划链路：`loadgen（client span + traceparent） → Service llm-api → 后端 vLLM → OTLP gRPC → Jaeger`。
  注意：Kubernetes Service 是 L4 转发，不会自动产生 span；不装 Ingress/Proxy 就没有这一跳。
- 首版用 Jaeger all-in-one（OTLP 4317 / UI 16686）足够；之后可换成 OTel Collector → Tempo/Jaeger。

## 2. 监控与 tracing 栈

先确认指标端点存在，再装自动化抓取：

- **第一步**：`kubectl port-forward` 手查两个 `/metrics`；
- **第二步**：在 K8s 内部署 Prometheus + Grafana（优先 `kube-prometheus-stack`，
  用 `ServiceMonitor` 抓 `llm-api` 的 Endpoints 与 `nvidia-dcgm-exporter`）；
- **第三步**：把 `monitoring/grafana/dashboards/llm-overview.json` 的 vLLM 面板迁移过来，
  补 DCGM 的 GPU util / 显存 / 温度 / 功耗面板；
- **第四步**：给服务加 readinessProbe，给 vLLM 加 scrape 标注/ServiceMonitor。

> 如果只用静态配置 Prometheus，Pod IP 变化后要更新 target；K8s 环境下优先用
> Kubernetes service discovery / ServiceMonitor，注意 GPU Operator 自带 ServiceMonitor
> 需要与 Prometheus 的 selector labels 匹配。

**Tracing（第二阶段）**

- 部署 Jaeger all-in-one，Service 暴露 4317（OTLP gRPC）和 16686（UI）；
- 给 `02-vllm-single.yaml` 的 vLLM 容器加：
  `--otlp-traces-endpoint grpc://jaeger-collector.monitoring.svc.cluster.local:4317`
  与 `OTEL_SERVICE_NAME=vllm-single`；然后 rollout；
- 先用普通请求确认 Jaeger 里能查到 `llm_request` span；
- 再用带 `traceparent` 的客户端请求，确认 client span 和 vLLM span 在同一 trace；
- `--collect-detailed-traces=model` 只对单次诊断打开，**不要在做吞吐基线时开**，
  因为它会改变被测系统。

## 3. 实验矩阵

| 编号 | 问题 | 变量 | 固定量 | 指标 |
|---|---|---|---|---|
| E15-1 | 指标是否齐全 | — | — | `/metrics` 的指标名、label、值 |
| E15-2 | 2 副本各自收到多少请求 | Service 的两副本 | 同一负载 | 每 Pod 的 request_success 增量、各 Pod 日志 |
| E15-3 | 1→2 副本扩展效率 | `replicas` 1 vs 2 | 相同总并发或总请求率（两种都要做） | 吞吐、TTFT p99、TPOT p99、单卡 GPU util |
| E15-4 | 调度预算 | `--max-num-batched-tokens` 1024 / 2048 / 4096 | prompt 长度、max_tokens、并发 | 吞吐、TTFT p99、ITL p99、KV%、队列 |
| E15-5 | 并发上限 | `--max-num-seqs` 不同档（可选） | 同一负载 | 队列、TPOT、preemption |
| E15-6 | Autoscaling（可选） | KEDA 按排队数 1↔2 | 压测请求 | 扩容延迟、Pending 时间、是否 2 副本饱和 |
| E15-7 | 一条请求的延迟花在哪 | 无（读 trace） | 单条合成请求 | `time_in_queue` / `prefill` / `decode` / `ttft` / e2e |
| E15-8 | detailed trace 的开销（可选） | `collect-detailed-traces` off / model | 固定小负载 | 吞吐、TTFT、span 丰富度 |

> 只改一个变量；每档 2 次重复；不要在两次扫描中间改模型/镜像/驱动。

**用 trace 回答问题**：TTFT 变长时，看 `gen_ai.latency.time_in_queue`（排队）与
`gen_ai.latency.time_in_model_prefill`（prefill）哪个变大；如果是 decode 阶段变慢，
看 `gen_ai.latency.time_in_model_decode` 和 GPU util。trace 是"单请求显微镜"，
Prometheus 是"整体仪表盘"，两者要对照。

## 4. 测量协议（避免之前踩过的坑）

- 模型固定 `Qwen/Qwen2.5-3B-Instruct`，`--max-model-len 8192`，`VLLM_USE_FLASHINFER_SAMPLER=0`；
- 负载固定：prompt 长度相同（先 800 chars）、`max_tokens=128`、unique prompt、流式 OpenAI chat；
- 先发 warmup 请求，再开始计时；等待日志出现 `Application startup complete`；
- 每个配置至少 2 次重复；记录测量时间和 session（防止跨会话漂移）；
- 同时记录 **客户端侧** TTFT/TPOT/ITL/吞吐 和 **服务端指标**；二者要能对上；
- 1 副本 vs 2 副本时，要区分“相同总并发”和“相同每卡并发”，否则会误读扩展效率；
- Service 层的 HTTP keep-alive 可能让连接粘在一个 Pod 上。用每个 Pod 的
  `request_success_total` 增量确认负载真的分到了两个 Pod；必要时调客户端连接复用/连接数；
- 每轮只改一个 vLLM 参数，改完必须 rollout 重建 Pod；确认两副本都 Ready 后再打流量；
- 做 baseline 时关闭 detailed trace；打开 tracing（单个 `llm_request` span）的近零开销也要先确认，
  不要拿打开了 detailed 的吞吐和基线比。

## 5. 下一步（现在执行）

先用临时 curl Pod 确认指标端点存在（不改集群）：

```bash
# vLLM /metrics —— 会经 Service 进入其中一个后端
sudo k3s kubectl run curl-debug --rm -it --restart=Never --image=curlimages/curl -- \
  curl -s http://llm-api.llm.svc.cluster.local:8000/metrics | \
  grep -E '^vllm:(num_requests|kv_cache_usage|time_to_first_token|inter_token_latency|generation_tokens|prefix_cache)' | head -30
```

GPU 指标（DCGM exporter 在 gpu-operator 命名空间）：

```bash
sudo k3s kubectl -n gpu-operator get svc nvidia-dcgm-exporter
sudo k3s kubectl -n gpu-operator port-forward svc/nvidia-dcgm-exporter 9400:9400
# 另开终端
curl -s http://127.0.0.1:9400/metrics | \
  grep -E 'DCGM_FI_DEV_(GPU_UTIL|FB_USED|FB_FREE|POWER|GPU_TEMP)' | head -20
```

确认能拿到两类指标后，任务顺序是：

```
E15-1 指标盘点 → Prometheus/Grafana（metrics）
→ Jaeger + OTel（tracing，先跑通一条单请求 trace）
→ E15-2 Service 均衡 → E15-3 1 vs 2 副本
→ E15-4 max-num-batched-tokens 调参 → E15-7 trace 延迟拆解
→ （可选）E15-6 KEDA、E15-8 detailed trace 开销
```

vLLM tracing 的官方 POC（v0.26 的包和选项一致）：
<https://docs.vllm.ai/en/stable/examples/observability/opentelemetry/>。
