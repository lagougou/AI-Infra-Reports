# 11 · 外部课程评估：`ai-infra-curriculum/ai-infra-engineer-learning`

> 评估日期：2026-12-27
> 对象：<https://github.com/ai-infra-curriculum/ai-infra-engineer-learning>（MIT）
> 结论先行：**作为 AI Infra 的广度地图 8/10；作为 LLM SRE 专属主线 6/10；作为 vLLM 原理深挖 4/10。**
> 适合当"第二轨道"，不适合从头到尾线性刷。

## 1. 仓库快照

截至 2026-12-27：

| 项 | 值 |
|---|---|
| Stars / forks | 约 1,989 / 333（GitHub API） |
| 最近 push | 2026-12-02 |
| 内容 | 10 个模块、500+ 小时、62 个 lab、119 个练习、3 个项目 |
| 配套 | [solutions 仓库](https://github.com/ai-infra-curriculum/ai-infra-engineer-solutions)：10 个模块、119/119 个练习有参考实现 |
| 定位 | AI Infrastructure Engineer（repo 描述：2–4 年经验）；前置要求：Junior 课程或中高级 Python / Linux / ML / Docker / Kubernetes |
| 许可 | MIT |

模块顺序：

```
101 Foundations → 102 Cloud → 103 Containerization → 104 Kubernetes
→ 105 Data Pipelines → 106 MLOps → 107 GPU Computing
→ 108 Monitoring & Observability → 109 IaC → 110 LLM Infrastructure
```

项目：Basic Model Serving、End-to-End MLOps Pipeline、LLM Deployment Platform（vLLM + RAG + 向量库 + K8s）。

## 2. 值得肯定的地方

1. **广度完整**：容器、K8s、GPU、监控、IaC、LLM serving 都有，正好补我们仓库的短板——
   目前实验做得多，Docker / Kubernetes / 生产部署 / IaC 还没成体系。
2. **有可执行的结构**：每个模块有 labs、exercises、quizzes；Module 110 的练习覆盖
   vLLM deployment、prefix caching、speculative decoding、LoRA、priority 等。
3. **项目导向**：3 个 end-to-end 项目，其中 Project 03 是完整的 LLM Deployment Platform
   （47 个文件），可以作为作品集素材。
4. **更新持续**：2026 年仍在 push；有配套 solutions 仓库，119 个练习都有参考实现。
5. **系统性**：比零散博客更适合做"还缺什么"的 checklist。

## 3. 问题和注意点

1. **比 LLM SRE 宽得多**：500+ 小时里 LLM infra 只占 1/10；Cloud（3 家）、Data Pipelines、
   MLOps、IaC 占了大头。只看 LLM serving/SRE 的话，按顺序刷的性价比很低。
2. **vLLM 深度不够**：Module 10 lesson 02 讲架构、PagedAttention、continuous batching、
   部署和配置，但没有展开 chunked prefill、`max_num_batched_tokens`、KV 压力/抢占、调度器源码。
   Lesson 06 才讲 continuous batching、KV cache、prefix caching 等优化。
   **我们的 `docs/08`、`docs/09` 已经比教材更深。**
3. **示例版本偏旧**（针对我们环境的 vLLM 0.26.0）：
   - Lab 01 用 `vllm/vllm-openai:v0.5.0`，检查 `vllm:gpu_cache_usage_perc`；
     0.26.0 的指标是 `vllm:kv_cache_usage_perc`。
   - Exercise 03 用 `--speculative-model` / `--num-speculative-tokens`；
     0.26.0 用 `--speculative-config`。
   可以学思路，但**命令和配置要按当前版本改**。
4. **文档口径不一致**：
   - README 顶部徽章说 100% complete；但 "What's New" 仍写"32 of 119 exercises present"；
   - 实际文件树有 119 个练习、62 个 lab；
   - COMPLETENESS_MATRIX（2026-11-03）写 119/119，CURRICULUM 的 Progress Notes
     （最后更新 2026-05-22）还写 32/119。
   → 以当前文件树 + COMPLETENESS_MATRIX 为准，别被徽章影响。
5. **前置要求不低**：它默认 Linux / Docker / K8s / PyTorch 基础；如果只有 Python 基础和
   大学数学，Module 01 之后可能需要补不少。建议先按 PREREQUISITES.md 自测。
6. 薪资、就业、"production-ready" 之类的说法是营销文案，不必当事实。

## 4. 对我们这个 LLM SRE 路线的取舍

| 模块 | 对 LLM SRE 的价值 | 建议 |
|---|---|---|
| 101 Foundations | 中 | 当 checklist，缺什么补什么 |
| 102 Cloud | 低–中 | 暂缓；先了解 AWS/GCP 基础，不必刷三家 |
| 103 Containerization | 高 | 做，K8s 的前置 |
| 104 Kubernetes | **最高** | 完整做，重点 GPU scheduling、HPA、Helm |
| 105 Data Pipelines | 低 | 跳过/只读概览（当前不做训练数据管道） |
| 106 MLOps | 中 | 只读 model registry / CI-CD / 发布回滚 |
| 107 GPU Computing | 高 | 重点 GPU 显存、CUDA 基础、profiling；训练并行按需 |
| 108 Monitoring & Observability | 高 | 已做 Prometheus/Grafana/Alertmanager；补 OpenTelemetry、tracing、SLO 体系 |
| 109 IaC | 中 | Terraform 基础 + GitOps，不必全做 |
| 110 LLM Infrastructure | 高 | 重点 lesson 02/06/07/08、labs 01/05/06/08；RAG / vector DB / fine-tuning 可暂缓 |

**总分（主观）**：广度地图 8/10；LLM SRE 主线 6/10；vLLM 原理深挖 4/10。

## 5. 裁剪后的路线（与我们的 6 周 vLLM 计划接续）

> 目标不是把 500 小时刷完，而是补齐"能做生产级 LLM 服务"的短板。

| 阶段 | 内容 | 产出 |
|---|---|---|
| 1（2–3 周） | Module 103 Containerization 选做；Module 104 Kubernetes 重点做（GPU 调度、HPA、Helm） | 把现有 vLLM 服务容器化并部署到 K8s |
| 2（1–2 周） | Module 107 GPU Computing 选读；Module 108 的 Observability 缺口（OTel / tracing / SLO） | GPU 指标 + 结构化日志 + tracing |
| 3（2–3 周） | Module 110 选读（lessons 02/06/07/08）+ labs 01/05/06/08；参考 Project 03 | 一个带监控的 LLM 部署项目 |
| 4（1 周） | Module 109 IaC 的 Terraform 基础 + GitOps | infra 可复现 |
| 5（1–2 周） | Capstone：K8s GPU 部署 Qwen2.5-3B + vLLM + Prometheus/Grafana + 压测 | 作品集 / 面试材料 |

可以并行，但**深度主线仍是我们自己的 vLLM 6 周计划**；这个仓库用来做广度补齐和项目参考。

## 6. 一句话

> 这是一张不错的「AI Infra 还缺什么」地图，不是一本「LLM SRE 从入门到精通」。
> 用它补 Docker / Kubernetes / 监控 / 生产化，vLLM 和调度器原理继续用我们自己的实验。
