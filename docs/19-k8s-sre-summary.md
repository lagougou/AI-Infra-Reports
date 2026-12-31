# 19 · K8s GPU 推理 SRE 实验总结（E15）

> 2026-12-31。把 2×RTX 4090 的 K3s 集群、vLLM、Prometheus/Grafana、Jaeger
> 串成一个可复现的 LLM serving SRE 实验。详细原始数据在 [17](17-k8s-baseline-loadtest.md)
> 和 [18](18-k8s-vllm-tracing.md)。

## 1. 最终状态

| 项 | 配置 |
|---|---|
| 节点 | Vast.ai 2×RTX 4090 VM：k3s-node1、k3s-node3；Tailscale 组网 |
| K3s / GPU | K3s v1.37.4+k3s1；GPU Operator 26.7.3；每节点 `nvidia.com/gpu=1` |
| 驱动 | 两个节点最终都是 580.196.07 |
| 模型 | Qwen2.5-3B-Instruct，`--served-model-name qwen2.5-3b` |
| 服务 | 2 个单卡副本；Deployment `vllm-single`；Service `llm-api:8000` |
| 关键参数 | `--max-model-len 8192`，`--max-num-batched-tokens 1024`，`VLLM_USE_FLASHINFER_SAMPLER=0` |
| Tracing | `--otlp-traces-endpoint grpc://jaeger.monitoring.svc.cluster.local:4317`、`OTEL_SERVICE_NAME=vllm-single` |
| 监控 | kube-prometheus-stack + vLLM ServiceMonitor + DCGM exporter；Jaeger all-in-one |
| 压测 | `loadgen` Pod 在集群内发 SSE 请求，`scripts/bench.py`；TTFT/TPOT/ITL 为客户端口径 |

**当前最佳 SLO 工作点：c=50，2 副本，`max-num-batched-tokens=1024`。**

## 2. 核心数据

### 2.1 并发与 SLO

| 配置 | 请求 | TTFT p50 | TTFT p95 | TTFT p99 | out tok/s | req/s |
|---|---:|---:|---:|---:|---:|---:|
| **2 副本 c=50（1024 + client tracing）** | 400 | 194.7ms | **370.9ms** | 533.9ms | **3456.6** | 44.26 |
| 2 副本 c=50（1024, tracing only） | 400 | 180.8 | 393.1 | 496.8 | 3477.3 | 44.57 |
| 2 副本 c=50（1024, tracing off） | 400 | 190.7 | 428.2 | 608.2 | 3364.9 | 43.13 |
| 1 副本 c=50（1024） | 400 | 262.8–300.5 | 627.7–701.5 | 919–974 | 2493–2505 | 31.9–32.1 |
| 1 副本 c=25（1024） | 400 | 225.3 | 338.2 | 405.5 | 1779.5 | 22.81 |
| 2 副本 c=100 / prompt≈1004 / max_tokens=256 | 600 | 295.5 | **1631.5** | 2385.7 | 2619.9 | 34.3 |

结论：**50 并发、2 副本时 TTFT P95 稳定落在 371–428ms，满足 <500ms 目标**；
c=100 过载，不再满足 SLO。

### 2.2 扩展与调参

- 1→2 副本（相同总并发 c=50）：吞吐约 +40%，并让 p95 从不达标回到 ~370–400ms。
- 相同每 GPU 并发（1×25 vs 2×50）：每卡 out tok/s 1779.5 vs ≈1746.6，**横向扩展约 98%**。
- `max-num-batched-tokens`：1024（p95 371–402ms）≈最佳；2048 anchor 为 413–477ms；
  4096 为 582–1460ms；**1024 为当前最佳**。
- 超过约 50 并发后 GPU/调度 queue 成为瓶颈；KV 仍低。

### 2.3 资源结论（c=100 大负载）

- GPU util 峰值 **100%**，power ~450W，temperature ~60°C。
- Node CPU <约 10%；Node memory ~10%；vLLM Pod CPU 峰值 ~**0.11 cores**；
  Pod working set ~2.8GiB；**CPU / 主机内存不是瓶颈**。
- KV cache `max_over_time` 峰值：node3 9.86%、node1 13.19%；
  仍然远低于满容量；GPU memory 22.8GiB 是 vLLM 的预分配池。
- c=100 时 `num_requests_running` 峰值合计 99；waiting 峰值按 Pod 为 1/33，
  与 TTFT p95 1.63s 的排队过载一致。

### 2.4 Trace 拆解（c=50，400 对 client/server span）

- client − server 时长 p95 **35.69ms**；client − server TTFT p95 33.73ms
  → **客户端/网络开销小**。
- server TTFT p95 339.8ms；其中 **queue p95 224.1ms**（最大来源），
  prefill p95 124.6ms，decode p95 978.3ms。
- 因此 **TTFT 尾部主要是调度排队，不是 prefill 也算不上客户端**。
- Jaeger 里每条 trace 有 2 个 span：`llm-bench bench.chat.completions` → child
  `vllm-single llm_request`；W3C traceparent 正确传播。
- 曾出现一次 tracing-on c=50 大退化（p95 1142ms），复测未复现；不能归因于
  OTel SDK 1.40 的大请求量泄漏 bug。该 issue 仍是长期高流量风险。

## 3. 关键踩坑

1. **Service 命名冲突**：Service 叫 `vllm` 会注入 `VLLM_PORT=tcp://...`，与 vLLM 自身
   env 冲突；改名为 `llm-api` 且 `enableServiceLinks:false`。
2. **K8s 不会跨节点拼 GPU**：两台各 1 张空闲 GPU，申请 `nvidia.com/gpu:2` 的 Pod 仍
   Pending。多卡 TP 必须同机；这也是下一阶段单机多卡实验的动机。
3. **NVIDIA driver/library mismatch**：node3 的内核模块 580.95.05 vs 用户态 580.196.07
   → `nvidia-smi` 报错、`nvidia-persistenced` 无 socket、GPU Pod start 失败。
   重启节点加载新模块后恢复；要留意 Vast 镜像的自动驱动升级。
4. **K8s GPU Pod 重建后 CDI 挂载错误**：`open /run/nvidia-persistenced/socket` 缺失是
   驱动 mismatch 的连带现象，不是 vLLM 参数问题。
5. **NodePort 不自动等于公网可达**：Vast.ai VM 在 NAT 后，需要端口映射；用 Tailscale
   或 SSH 隧道。Grafana 曾经 30030 端口只在本机可访问。
6. **Tracing 初始异常**：一次 tracing-on 测得 p95 1142ms，复测 393ms；异常未复现，
   先保留 tracing，但长期高流量注意 vLLM #60508 的 OTel SDK 1.40 meter leak。
7. **V1 没有 detailed trace**：vLLM 0.26.0 的 V1 engine 不消费
   `--collect-detailed-traces`；每请求只有一个 `llm_request` span。
8. **Tailscale DNS search 污染集群 DNS**：Tailscale `accept-dns=true` 会把
   `search tail9ed3a2.ts.net` 写进节点 `/etc/resolv.conf`，Kubelet 再带进 Pod 的
   resolv.conf。FQDN `llm-api.llm.svc.cluster.local` 含 4 个点 < ndots:5，解析器会先拼
   `.tail9ed3a2.ts.net` 发给 CoreDNS；CoreDNS 只能转发到上游 10.0.2.3，超时后客户端
   报 "Could not resolve host"。kubelet 探针用 Pod IP，不受影响。
   - 快速验证：给 FQDN 加尾点，`http://llm-api.llm.svc.cluster.local.:8000/health`
     返回 200，即可确认是 search domain 问题。
   - 长期修复：在 K8s 节点上 `sudo tailscale set --accept-dns=false`，确认
     `/etc/resolv.conf` 不含 tailnet search；重建 Pod 让新的 resolv.conf 生效。
   - 这也会让 CoreDNS 日志里出现大量 `*.tail9ed3a2.ts.net` 和
     `huggingface.co` 的 upstream timeout。
9. **CPU/内存不是 LLM 推理瓶颈**：3B / 4090 的 GPU 100% 时 CPU 只 ~0.1 核，
   主机内存 ~2.8GiB；不要只凭 CPU 扩容。

## 4. 还没做（按优先级）

- **P1 可靠性**：startup/readiness/liveness probes、PDB、优雅终止已加；
  Helm chart 在 `k8s/charts/vllm-single/`；还需 HPA/KEDA 按 queue 扩缩容。
- **P2 Project 103 业务面**：FastAPI `/generate` `/rag-generate` `/health` `/metrics`、
  API key、rate limit、request cancellation、k6/Locust、CI、RAG、成本模型、
  Top-15 troubleshooting。
- **最后**：单机 2×4090 多卡实验（TP=2 / 2 副本同机 / 14B 模型）。
