# 15 · K8s 上的 vLLM 性能监控与调优实验（计划）

> 前置：已完成 [14-real-k8s-gpu-cluster.md](14-real-k8s-gpu-cluster.md) 的 2 节点 GPU K8s 集群；
> 2 个 `vllm-single` 副本、Service `llm-api` 正常。
> 本文件记录下一阶段的**指标口径、实验矩阵和测量协议**；结果出来后另补数据。

## 0. 目标

1. 把 **vLLM 服务指标 + GPU 硬件指标 + K8s 调度指标** 放到同一个监控视图里；
2. 用可重复的压测回答 K8s 特有的问题：Service 是否均衡、1→2 副本的扩展效率；
3. 在 4090 上做单变量 vLLM 调参：`max-num-batched-tokens` 等对 TTFT / ITL / 吞吐的取舍；
4. 每一步都有数据、有对照、有结论，而不是"感觉变快了"。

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
- 关键指标：`DCGM_FI_DEV_GPU_UTIL`、`DCGM_FI_DEV_FB_USED`、`DCGM_FI_DEV_FB_FREE`、
  `DCGM_FI_DEV_POWER_USAGE`、`DCGM_FI_DEV_GPU_TEMP`、`DCGM_FI_DEV_MEM_COPY_UTIL`
- 关注：GPU 利用率是否和 vLLM 均衡；显存是否接近上限；是否温度/功耗墙；
  GPU 一直高但吞吐没升 → 瓶颈可能在 KV/调度/CPU。

### 1.3 K8s 层

- `kubectl get pods -o wide`、Pod 重启次数、Endpoints 数量；
- `restartCount`、`Pending`、`Scheduling` 事件；
- 每个 Pod 的 `vllm:request_success_total` 增量（判断 Service 是否把请求分给了两个副本）；
- Deployment 副本数、ResourceQuota、节点 `nvidia.com/gpu` allocatable。

## 2. 监控栈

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

## 3. 实验矩阵

| 编号 | 问题 | 变量 | 固定量 | 指标 |
|---|---|---|---|---|
| E15-1 | 指标是否齐全 | — | — | `/metrics` 的指标名、label、值 |
| E15-2 | 2 副本各自收到多少请求 | Service 的两副本 | 同一负载 | 每 Pod 的 request_success 增量、各 Pod 日志 |
| E15-3 | 1→2 副本扩展效率 | `replicas` 1 vs 2 | 相同总并发或总请求率（两种都要做） | 吞吐、TTFT p99、TPOT p99、单卡 GPU util |
| E15-4 | 调度预算 | `--max-num-batched-tokens` 1024 / 2048 / 4096 | prompt 长度、max_tokens、并发 | 吞吐、TTFT p99、ITL p99、KV%、队列 |
| E15-5 | 并发上限 | `--max-num-seqs` 不同档（可选） | 同一负载 | 队列、TPOT、preemption |
| E15-6 | Autoscaling（可选） | KEDA 按排队数 1↔2 | 压测请求 | 扩容延迟、Pending 时间、是否 2 副本饱和 |

> 只改一个变量；每档 2 次重复；不要在两次扫描中间改模型/镜像/驱动。

## 4. 测量协议（避免之前踩过的坑）

- 模型固定 `Qwen/Qwen2.5-3B-Instruct`，`--max-model-len 8192`，`VLLM_USE_FLASHINFER_SAMPLER=0`；
- 负载固定：prompt 长度相同（先 800 chars）、`max_tokens=128`、unique prompt、流式 OpenAI chat；
- 先发 warmup 请求，再开始计时；等待日志出现 `Application startup complete`；
- 每个配置至少 2 次重复；记录测量时间和 session（防止跨会话漂移）；
- 同时记录 **客户端侧** TTFT/TPOT/ITL/吞吐 和 **服务端指标**；二者要能对上；
- 1 副本 vs 2 副本时，要区分“相同总并发”和“相同每卡并发”，否则会误读扩展效率；
- Service 层的 HTTP keep-alive 可能让连接粘在一个 Pod 上。用每个 Pod 的
  `request_success_total` 增量确认负载真的分到了两个 Pod；必要时调客户端连接复用/连接数；
- 每轮只改一个 vLLM 参数，改完必须 rollout 重建 Pod；确认两副本都 Ready 后再打流量。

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
  grep -E 'DCGM_FI_DEV_(GPU_UTIL|FB_USED|FB_FREE|POWER_USAGE|GPU_TEMP)' | head -20
```

确认能拿到两类指标后，任务顺序是：

```
E15-1 指标盘点 → Prometheus/Grafana → E15-2 Service 均衡
→ E15-3 1 vs 2 副本 → E15-4 max-num-batched-tokens 调参
→ （可选）E15-6 KEDA 自动扩缩容
```
