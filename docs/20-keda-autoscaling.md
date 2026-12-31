# 20 · KEDA queue-based autoscaling 试验

## 配置

- KEDA chart 2.21.2，namespace `keda`
- `ScaledObject` 名 `vllm-single`，目标 Deployment `vllm-single`
- `minReplicaCount: 1`, `maxReplicaCount: 2`（集群只有 2 张 4090）
- Prometheus scaler：
  - `query: sum(vllm:num_requests_waiting) or vector(0)`
  - `metricType: AverageValue`（阈值按当前副本平均）
  - 第一轮：threshold 8 / polling 15s
  - 第一轮结果后改为：threshold 4 / polling 5s
  - `cooldownPeriod: 300`, scaleDown stabilization 300s
- KEDA 创建 HPA `keda-hpa-vllm-single`；`0/8 (avg)` 为 idle 时 target 读数

## 第一轮结果（2000 请求，c=50）

- `/tmp/keda_c50_2000.csv`：2000/2000 成功，TTFT p95 447.4ms，p99 665.9ms，
  out tok/s **2475.6**，req/s 31.73
- 时长 ≈ 2000 / 31.73 = **63.0s**
- 吞吐与之前 1 副本（约 2493–2505 tok/s）一致 → 负载绝大部分时间只有 1 副本服务
- `max_over_time(vllm:num_requests_waiting[30m])`：只有当前旧 Pod `9ktwn` 为 **10**，
  其他是旧 ReplicaSet 的 0；即 queue 峰值只有 10，阈值 8 只是勉强超过

## 事件时间线（相对）

- HPA / ScaledObject 创建：约 5m31s 前
- HPA 创建时立即把 2 副本缩到 1（idle，符合 minReplicaCount=1）
- 3m40s 前：HPA `SuccessfulRescale New size: 2`，reason 为 external metric
  `s0-prometheus` above target
- 同一时刻创建新 Pod `...hzqq5`，容器启动
- 负载结束时新 Pod 仍 0/1 Running，startupProbe 未过；约 4s 龄

因此 **HPA/KEDA 机制在工作，但新 Pod 的冷启动时间（KEDA/HPA 周期 + 调度 + 模型加载）
超过了 63s 的负载时长**。KEDA 对 LLM 冷启动重服务的突发扩容不是瞬时。

## 下一步

1. 已把默认 values 改成 `pollingInterval: 5`、`queueThreshold: "4"`，需要
   `helm upgrade vllm . -n llm --set autoscaling.keda.enabled=true` 应用；
2. 在 1 副本状态再次跑 **6000 请求**（约 3 分钟），观察是否在负载期间扩到 2 并
   开始分担流量；
3. 如果仍来不及，保留 `minReplicaCount: 2` 作为严格 SLO 配置（两个暖副本），
   KEDA 只作为省 GPU 成本的非实时手段。
4. 相关日志：
   `kubectl -n llm describe hpa keda-hpa-vllm-single`；
   `kubectl -n llm get events --sort-by=.lastTimestamp`。
