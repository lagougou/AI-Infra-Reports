# 09 · vLLM 原理补课：6 周循序渐进计划

> 目标：从"会跑 vLLM"到"能解释调度、显存与服务行为"，支撑 LLM SRE / AI Infra 工作与面试。
> 方式：**每周一个主题 = 读资料 + 读一处源码 + 做一个实验 + 写一篇笔记**。
> 原则：只补与性能/可靠性相关的原理，不钻 kernel 与编译器细节。

## 0. 使用方法

每周 3–4 小时，按这个节奏走：

| 步骤 | 时间 | 做什么 |
|---|---|---|
| ① 读 | 30–60 min | 官方文档 / 论文摘要与机制部分，先把术语对齐 |
| ② 查 | 30 min | 带着一个问题读源码，定位到具体函数/类 |
| ③ 做 | 60 min | 用已有脚本做一个小实验（能复用前面实验更好） |
| ④ 写 | 30 min | 写 `docs/09-0x-*.md`，并回答自测题 |

**每个概念都回答三个问题**：
1. 它解决什么问题？
2. 它维护什么状态（队列 / 内存 / 元数据）？
3. 它影响我观测的哪个指标（TTFT / TPOT / 吞吐 / 显存）？

**机制卡模板**（每篇笔记至少包含一张）：

```
实验：
改了哪个变量：
假设的机制：
预测（哪个指标 ↑/↓）：
实测：
公式/量化验证：
源码或论文依据：
结论 / 反例：
```

> 进度记录：完成一项把 `[ ]` 改成 `[x]`。每周的产出并入本仓库。

## 1. 范围：必须会 / 可以先跳过

**必须会（SRE 日常排障 + 面试）**

- [ ] 请求生命周期：HTTP → APIServer → EngineCore → Scheduler → Worker/ModelRunner → Sampler → SSE
- [ ] vLLM v1 组件划分：APIServer、EngineCore、Worker、ModelRunner、KV cache manager
- [ ] Prefill / Decode 两阶段；TTFT、TPOT、ITL、E2E 的定义与关系
- [ ] KV Cache：per-token 公式、block / block table / block pool、PagedAttention
- [ ] Continuous Batching：请求如何动态进出、吞吐与延迟的权衡
- [ ] Chunked Prefill：每一步的 token 预算怎么分给 prefill 与 decode
- [ ] Prefix Caching：命中/未命中时 KV 如何复用、指标怎么看
- [ ] 显存与抢占：`gpu_memory_utilization`、KV 池容量、preemption（swap / recompute）
- [ ] 关键配置：`max-num-seqs`、`max-num-batched-tokens`、`max-model-len`、量化、GQA
- [ ] 指标的采集与聚合：counter/gauge/histogram、rate、histogram_quantile、p99 样本量

**可以先跳过**

- CUDA kernel / attention kernel 实现、CUDA 编程
- 编译器、inductor、cudagraph 的底层细节（知道它省开销即可）
- LoRA、多模态、结构化输出等特性的内部实现
- 全部 CLI 参数（用到时查 `--help`）
- 训练侧：FSDP、Megatron、RLHF 等

**三条主线**：服务（HTTP/流式/排队）、内存（KV/GPU）、调度（batching/preemption）。
任何新概念先看它落在哪条线上。

## 2. 六周计划

> 每周产出一篇 `docs/09-0x-*.md`，完成后打勾。
> 第 1、2 周是地基；时间紧优先做这两周。

### Week 1 · vLLM 架构与 KV Cache / PagedAttention

- [ ] 读 vLLM 文档：V1 design、Architecture Overview、Metrics、Prefix Caching
- [ ] 读 PagedAttention 论文（重点看 KV cache 分页管理部分）
- [ ] 读 `vllm/v1/` 源码，定位请求从入口到 Scheduler、Worker 的调用链
- [ ] 画出请求生命周期图 + 进程/组件职责图
- [ ] 用已有数据验证 KV 公式（36KB/token；19.44GiB → 566,160 tokens）
- [ ] 用 prefix cache 指标解释共享 prompt 与唯一 prompt 的 3 倍吞吐差
- [ ] 完成 [09-01-architecture.md](09-01-architecture.md) 并把自测题答完

**验收**：脱稿讲清"一个请求从 HTTP 到 SSE 返回经过哪些组件、KV 在哪里分配、prefix cache 在什么位置命中"。

### Week 2 · 调度器与 Chunked Prefill

- [ ] 读 Orca（continuous batching）与 Sarathi（chunked prefill）的核心机制
- [ ] 读 vLLM v1 scheduler 源码，找到 `max_num_batched_tokens` / `max_num_seqs` 的消费位置
- [ ] 细扫预算：`BUDGETS="640 768 1280 1536"`，每档 2 次
- [ ] 用 Prometheus 的 `request_queue_time_seconds` / `request_prefill_time_seconds` / `request_decode_time_seconds` 拆解 TTFT
- [ ] 解释 `max_num_batched_tokens` 实验中 1024 档的非单调结果（或给出待验证假设）
- [ ] 完成 `docs/09-02-scheduler.md`

**验收**：能解释预算为什么会让 TTFT 与 ITL 反向变化；能指出 1024 异常对应的可能的调度器行为。

### Week 3 · 显存、KV 容量、长上下文与抢占

- [ ] 读 vLLM 文档/源码：`gpu_memory_utilization`、KV block pool、preemption / swap / recompute
- [ ] 跑长上下文实验：prompt 约 7–8K token，并发 8 / 32 / 64，观察 KV 使用率、preemption、TTFT
- [ ] 用日志中的 `Maximum concurrency for 8,192 tokens per request` 对照理论计算
- [ ] 可选：`--kv-cache-dtype fp8` 的容量/质量权衡
- [ ] 完成 `docs/09-03-memory.md`

**验收**：能算"8K 上下文最多几路并发"；能解释什么时候会触发抢占，以及抢占对 TPOT 的影响。

### Week 4 · 量化、投机解码与 CUDA Graph

- [ ] 读 AWQ / GQA 的机制；用 roofline 解释 AWQ 为什么"不提吞吐、只扩容量"
- [ ] 读 speculative decoding 的原理与接受率
- [ ] 用一个小 draft 模型（如 Qwen2.5-0.5B）试投机解码，测 TPOT/吞吐（查当前版本的参数名）
- [ ] 对比 `--enforce-eager` 与默认（CUDA graph）对 TPOT/吞吐的影响
- [ ] 完成 `docs/09-04-optimizations.md`

**验收**：能解释量化在不同负载下的收益差异；能说出投机解码的收益公式（接受率 × draft 成本）。

### Week 5 · 服务化、并行与 PD 分离

- [ ] 读 vLLM 并行服务文档：TP / PP / DP 的区别与通信代价
- [ ] 读 disaggregated prefill 文档 + DistServe / Splitwise 的核心观点
- [ ] 实验（可选）：单卡起两个小模型实例 + 简单路由 / fallback；或写一份 TP/PP/PD 设计文档
- [ ] 回顾 `monitoring/` 的指标，列出你会在生产环境额外监控的 5 个指标
- [ ] 完成 `docs/09-05-serving.md`

**验收**：能解释 PD 分离为什么能分别优化 TTFT 与 TPOT；能说清 TP/PP 的瓶颈在哪。

### Week 6 · 复盘与自测

- [ ] 用已有数据做一次 roofline 复盘（权重读取、KV 读取、算力、带宽）
- [ ] 重读 scheduler / KV cache manager 源码，更新笔记
- [ ] 完成 30 题自测（见下）
- [ ] 写一份"vLLM 原理思维导图 / 一页纸"
- [ ] 完成 `docs/09-06-summary.md`

**验收**：不看资料回答核心题；能诚实说明哪些异常尚未解释。

## 3. 每周自测题

### Week 1

1. vLLM v1 为什么把 APIServer 与 EngineCore 分开？
2. 一个请求从 HTTP 到第一个 token 经过哪些组件？
3. PagedAttention 解决什么问题？block table 存什么？
4. KV cache 每 token 的字节数怎么算？Qwen2.5-3B 是多少？
5. 为什么 `gpu_memory_utilization=0.9` 时显存几乎不变，而 AWQ 后 KV 池变大？
6. prefix caching 命中率如何影响共享 prompt 的吞吐？为什么共享/唯一 prompt 差 3 倍？
7. 为什么 AWQ 容量 +25% 但吞吐不变？

### Week 2

1. continuous batching 与 static batching 的区别？
2. chunked prefill 解决什么问题？
3. `max-num-batched-tokens` 与 `max-num-seqs` 分别限制什么？
4. 为什么预算 512 时吞吐低、TTFT 差、但 ITL 好？
5. 为什么预算 8192 时 ITL p99 最大？
6. 怎么从 Prometheus 的 queue/prefill/decode histogram 拆解 TTFT？
7. 怎么验证"这一轮压测确实跑在当前配置的服务上"？

### Week 3

1. KV block 怎么分配？block size 的影响？
2. `max_model_len` 如何影响 KV 池与最大并发？
3. preemption 的触发条件？swap 与 recompute 的区别？
4. 为什么 AWQ 下 8K 并发上限约 69 路、FP16 约 55 路？
5. `gpu_memory_utilization` 设得太高/太低各有什么风险？
6. 什么是"抢占风暴"，它在指标上长什么样？

### Week 4

1. AWQ/GPTQ 量化了什么？哪些计算没有省？
2. 为什么量化在低并发/长上下文与高并发/短上下文下收益不同？
3. GQA 如何减少 KV？
4. speculative decoding 的原理与接受率？
5. CUDA graph 解决什么开销？`--enforce-eager` 的后果？
6. 投机解码一定会加速吗？什么场景会变慢？

### Week 5

1. TP / PP / DP 的区别与代价？
2. PD 分离为什么能分别优化 TTFT 与 TPOT？
3. 多实例部署如何做路由、健康检查、fallback？
4. 如果模型版本升级，怎么灰度、怎么回滚？
5. 生产上你会额外监控哪些指标？

## 4. 文献与资料

**官方文档**（先读，统一术语）：vLLM 的 Architecture Overview、V1 design、Engine Arguments、Metrics、Prefix Caching、Chunked Prefill、Parallelism、Disaggregated Prefill。

**源码入口**（以本仓库环境 `vllm 0.26.0` 为准）：

```
vllm/v1/engine/core.py
vllm/v1/core/sched/scheduler.py
vllm/v1/core/kv_cache_manager.py
vllm/v1/worker/gpu_worker.py
vllm/v1/metrics/loggers.py
vllm/entrypoints/openai/
```

先用 `grep -rn "max_num_batched_tokens"` / `"prefix_cache"` / `"preempt"` 找入口，再顺着调用链读。

**论文**（用问题读，不从头啃）：

| 论文 | 带着什么问题读 |
|---|---|
| PagedAttention (vLLM, SOSP'23) | KV cache 为什么分页、block table 怎么工作 |
| Orca | continuous batching 如何提升吞吐 |
| Sarathi | chunked prefill 如何把 prefill 与 decode 拼在一起 |
| FlashAttention | 为什么 attention 是 IO-bound |
| GQA | MQA/GQA 如何减少 KV 头 |
| AWQ | 量化的是权重还是激活；为什么能不降精度 |
| speculative decoding 相关论文 | 接受率与加速比的关系 |
| DistServe / Splitwise | PD 分离的动机与调度 |

## 5. 三条学习原则

1. **先猜后验**：读文档前先写下你的预测，读完用数据验证。
2. **只读和问题相关的源码**：为回答"预算在哪被消费"去读，不要从 `main()` 开始。
3. **把反常写下来**：像 1024 档的 TPOT 反常，是下一步学习的入口，不要绕过。

## 6. 与已有实验的衔接

已有 `docs/01–08` 是"做了什么、测出什么"；本计划要补的是"为什么会这样"。
每周笔记写好后，在 README 的"实验过程"里补一行链接；旧实验就是新知识的练习本。
