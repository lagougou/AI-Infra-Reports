# 16 · Project 103（LLM Deployment）差距分析与下一步

> 对照对象：`ai-infra-engineer-learning/projects/project-103-llm-deployment`（2026-12-29 版）。
> 先说明：该项目是**练习脚手架**，不是完整实现——src 约有 798 处 TODO，tests 里大多是
> 空 `pass`，K8s manifests 也有很多 "TODO: Configure..."。所以"按项目指引做" = 要自己实现
> API/RAG/监控/测试，而不是把仓库跑起来。

## 1. 项目要求什么

README 要求一个 production-ready LLM deployment platform：

- vLLM（或 TensorRT-LLM）serving：FP16/INT8 量化、continuous batching、KV cache、streaming
- **RAG**：文档 ingestion / chunking / embedding / vector DB / 检索 / 上下文注入
- **FastAPI 自定义 API**：`/generate`、`/rag-generate`、`/health`、`/metrics`，
  API key 认证、rate limiting、SSE 流式
- **监控**：Prometheus + Grafana，LLM-specific metrics；成本追踪
- **Kubernetes**：GPU Deployment、Service、HPA、GPU node pool、PDB、probes、ConfigMap
- 测试、CI、文档、benchmark、成本分析
- `project-specifications.json` 的更严格验收口径：
  - 50 条并发流，TTFT **P95 < 500ms**；
  - 量化模型与 baseline 在 held-out eval 上差 **< 1.5pp**；
  - 客户端取消后，服务端 **< 100ms** 停止生成；
  - Grafana 能显示 queue saturation / KV cache pressure；
  - cost per million tokens 在实测生产成本 **15%** 以内；
  - deliverables 包括 docker-compose、Helm chart、k6/locust harness、
    3 种硬件成本对比、Top-15 troubleshooting runbook。
  - 建议模型是 **Llama 3.1 或 Mistral 家族**（README 仍写 Llama 2 7B，以 spec 为准）。

## 2. 我们已经做到哪

| 项目要求 | 当前状态 |
|---|---|
| GPU K8s 集群 | ✅ 2×Vast RTX 4090 VM，K3s + Tailscale，GPU Operator；`nvidia.com/gpu=1`/节点 |
| vLLM serving | ✅ vLLM 0.26.0，Qwen2.5-3B-Instruct，2 副本，OpenAI API，Service `llm-api` |
| 多卡调度/边界 | ✅ 2-GPU Pod 严格 Pending 对照 |
| 连续批处理 / chunked prefill / prefix caching | ⏳ **在 AutoDL 上有实验**（docs 08/10）；尚未在 K8s Service 上重做验证 |
| 量化 | ⏳ 有 Qwen2.5-3B AWQ 4bit 评估（docs 04/05，20 题小样本）；未在 K8s 部署、评估集偏小、模型不是 7B/8B |
| 监控 | ⏳ AutoDL 的 Prometheus/Grafana/Alertmanager 报告（docs 07）；K8s 内还没部署（docs 15 是计划） |
| tracing | ❌ 计划中（docs 15 已加入 OpenTelemetry + Jaeger） |
| 自定义 FastAPI 层 | ❌ 现在只有 vLLM 自带 OpenAI API；没有 `/generate`、`/rag-generate`、认证、rate limiting |
| RAG | ❌ 完全没做：ingestion、chunking、embedding、vector DB、retrieval、citations |
| HPA/KEDA | ❌ 没做；默认 CPU HPA 对 GPU 推理意义不大，应看 queue / waiting requests 等自定义指标 |
| readiness/liveness probe、PDB | ❌ 当前 Deployment 没有这些；项目要求有 |
| Helm chart | ❌ 当前是 raw manifests；项目 deliverable 要求 Helm |
| 负载测试 harness | ⏳ 有自写 `scripts/bench.py` + AutoDL 数据；没有符合 spec 的 k6/locust harness 和 50-stream 验收 |
| 成本分析 | ⏳ 有云价对比（docs 13）和 AutoDL 成本；没有当前 2-node 4090 的 `$/1M tokens` 实测 |
| 测试/CI | ❌ 没有针对本项目的 pytest / CI |
| 文档 | ⏳ 我们有 docs 14/15 和踩坑记录；项目模板 docs 里的架构/RAG/优化/成本/部署仍有空 |

## 3. 真正的缺口（按“项目完成”口径）

### P0 — 不做就不是完整交付

1. **RAG 系统**
   - 选一个向量库（最小路径 ChromaDB；按项目 README 可用 Milvus/Weaviate）
   - 文档加载 → 清洗 → chunk → embedding（all-MiniLM-L6-v2 等）→ 检索 → 拼上下文 → 引用
   - 加一个小的评测集，至少能手工判断“检索到了正确片段”
2. **自定义 FastAPI API 层**
   - `/generate`、`/rag-generate`、`/health`、`/metrics`
   - SSE streaming、请求取消（验收要求 <100ms 停止生成）
   - API key、rate limiting、错误处理
   - 用它包住/代理现有 vLLM `llm-api`（或直接用 vllm client）
3. **负载测试与验收**
   - k6 或 locust；固定场景、固定 prompt；至少测 50 concurrent streams
   - 输出：TTFT P50/P95/P99、TPOT/ITL、吞吐、错误率、GPU util、queue depth、KV%
   - 目标：50 streams 时 TTFT P95 < 500ms（当前机器上先测，不达标就调优）
4. **监控面板与告警**
   - Prometheus + Grafana；抓 vLLM `/metrics` 与 GPU Operator DCGM exporter
   - 面板：queue、KV cache pressure、GPU util、显存、温度、功耗、TTFT/TPOT
   - 告警：队列过长、KV% > 90%、GPU 温度、服务 down
   - 这是 docs 15 的第一优先级

### P1 — 项目明确要求的“优化/运维”

5. **量化评测**：FP16 vs AWQ/INT8，在当前 K8s 可复现；held-out 集更大；
   记录显存、并发容量、吞吐、质量差（目标 <1.5pp）。
6. **调参**：`max-num-batched-tokens`、`max-num-seqs`、prefix caching 等单变量 A/B；
   docs 15 的 E15-4 等。
7. **K8s 可靠性**：readiness/liveness/startup probes、PDB、HPA/KEDA（按队列指标，不是 CPU）、
   ResourceQuota、Helm chart、可能的 Ingress/TLS（要加鉴权）。
8. **成本**：从 Vast.ai 实际 $/h + 实测吞吐/输出 token 算 `$/1M tokens`；
   对比至少 3 种硬件/平台（docs 13 可复用），误差目标 15% 内。
9. **Tracing**：OpenTelemetry → Jaeger；trace 中看 `time_in_queue` / prefill / decode。
10. **测试/CI**：至少覆盖 API endpoints、RAG pipeline、配置/量化开关；
    GitHub Actions（仓库里已有 workflow 模板）。
11. **文档**：架构、优化、成本、部署、RAG、Top-15 troubleshooting。
12. **docker-compose / Helm**：项目 deliverable 明确列了，至少做 Helm 化现有 manifests。

## 4. 以“LLM SRE 求职”为目标的优先级

如果不想把 50h 全部花在 RAG 上，建议保留项目骨架但按 SRE 价值排序：

1. **docs 15：监控 + tracing + 负载测试 + 调优**（最高）
2. **可靠性**：probes、PDB、HPA/KEDA、Rollout/回滚、限流/取消
3. **成本**：`$/1M tokens`、三档硬件对比
4. **量化**：AWQ + 质量/容量评测
5. **自定义 API 层 + RAG**：项目要交，但求职权重低于上面几项；可做最小 RAG（Chroma + MiniLM）满足交付

## 5. 建议的下一轮（先做 1 周）

1. 部署 Prometheus + Grafana + Jaeger；确认 `/metrics`、DCGM、OTel trace 可用；
2. 用 k6 或 bench 做 baseline：2 副本 / 50 并发 / 固定 prompt；记录 TTFT/TPOT/GPU/queue；
3. 加 readinessProbe、startupProbe、PDB；用 KEDA（或 HPA+custom metric）按 queue 扩缩 1↔2；
4. 做 `max-num-batched-tokens` 两档 A/B，保留一次可复现的数据；
5. 写成本：实际 `$/h`（Vast）× 实测 token/s → `$/1M tokens`；
6. 然后开始 RAG + FastAPI API（最小可行版），别一开始就造完整平台。

## 6. 项目要求 vs 当前模型的差异

当前用 Qwen2.5-3B-Instruct 是为了省显存/跑得快；`project-specifications.json` 推荐
Llama 3.1 / Mistral（约 7B–8B）。如果目标是**严格按项目验收**，需要换 7B/8B 模型并在
24GB 4090 上确认 context/TP 设置；如果目标只是 LLM SRE 能力，3B 足够练机制，
但要清楚两者的绝对延迟/吞吐不可直接对比。

## 参考

- [Project 103 README](https://github.com/ai-infra-curriculum/ai-infra-engineer-learning/tree/main/projects/project-103-llm-deployment)
- [`project-specifications.json`](https://github.com/ai-infra-curriculum/ai-infra-engineer-learning/blob/main/curriculum/project-specifications.json) 的 `proj-103`
- 本地相关文档：[04 量化](04-quantization-report.md)、[07 可观测性](07-observability.md)、
  [08 调度预算](08-scheduling.md)、[10 prefix caching](10-prefix-cache-ab.md)、
  [14 真实 K8s](14-real-k8s-gpu-cluster.md)、[15 监控计划](15-k8s-observability-tuning.md)
