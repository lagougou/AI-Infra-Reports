# 09-01 · vLLM 架构与 KV Cache（Week 1 笔记）

> 状态：`[ ] 未开始` / `[ ] 进行中` / `[ ] 已完成`
> 目标：讲清请求生命周期、组件职责、KV Cache/PagedAttention 与 prefix caching，并用已有数据验证。

## 0. 学习目标

- [ ] 画出 vLLM v1 的进程/组件图（APIServer、EngineCore、Scheduler、Worker、ModelRunner）
- [ ] 画出一次流式请求从 HTTP 到 SSE 的路径（含 prefill → decode）
- [ ] 用公式算出 Qwen2.5-3B 的 KV cache 大小并核对实验日志
- [ ] 解释 PagedAttention 的 block / block table / block pool
- [ ] 解释 prefix caching 如何命中、如何影响吞吐，并能从指标里读出来
- [ ] 回答文末 7 个自测题

## 1. 架构与请求生命周期

### 1.1 组件职责（自己填）

| 组件 | 职责（一句话） | 源码位置 | 我的理解/备注 |
|---|---|---|---|
| OpenAI API server | 接收 HTTP、解析请求、SSE 流式返回 | `vllm/entrypoints/openai/` | |
| AsyncLLM / EngineCore 客户端 | 管理引擎生命周期、把请求送进引擎 | `vllm/v1/engine/async_llm.py` | |
| EngineCore | 引擎主循环：step 调度与执行 | `vllm/v1/engine/core.py` | |
| Scheduler | 决定这一步跑哪些请求、多少 token | `vllm/v1/core/sched/scheduler.py` | |
| KV cache manager | 分配/回收 KV block，prefix cache 命中 | `vllm/v1/core/kv_cache_manager.py` | |
| Worker / ModelRunner | 在 GPU 上执行模型前向 | `vllm/v1/worker/` | |
| Sampler / OutputProcessor | 采样 token、组装输出 | `vllm/v1/sample/`、`vllm/v1/engine/output_processor.py` | |

> 思考：为什么 v1 把 APIServer 和 EngineCore 拆成不同进程？拆开对滚动升级、崩溃隔离、可观测性有什么影响？

### 1.2 请求生命周期（补全时序图）

```mermaid
sequenceDiagram
    participant C as Client
    participant A as APIServer
    participant E as EngineCore
    participant S as Scheduler
    participant W as Worker / ModelRunner
    participant G as GPU
    C->>A: POST /v1/chat/completions (stream=true)
    A->>E: TODO: 送入引擎（哪个方法？）
    E->>S: TODO: schedule()
    S-->>E: TODO: 本步要跑的 token / 序列
    E->>W: TODO: execute_model()
    W->>G: 前向计算（prefill / decode）
    G-->>W: logits
    W-->>E: TODO: 采样 & 输出
    E-->>A: TODO: 流式 token
    A-->>C: SSE data: {...}
```

> 说明：上面的 `TODO` 需要查源码后填上方法名或调用关系。
> 如果 Mermaid 不渲染，可在笔记里用纯文本箭头画。

### 1.3 记录你的理解

- [ ] 用 5 句话复述一个请求从进入到出第一个 token 的路径：

```
1.
2.
3.
4.
5.
```

## 2. KV Cache 与 PagedAttention

### 2.1 公式（已知）

```
每 token KV 字节 = 2(K,V) × 层数 × KV头数 × head_dim × dtype字节
Qwen2.5-3B (bf16): 2 × 36 × 2 × 128 × 2 = 36,864 B = 36 KB
8K tokens 单请求 ≈ 8192 × 36,864 B ≈ 302 MB (288 MiB)
```

### 2.2 已验证的实验数据

| 指标 | 值 | 来源 |
|---|---|---|
| AWQ KV 池 | 19.44 GiB | AWQ 启动日志 |
| AWQ KV tokens | 566,160 | `566,160 × 36,864 B = 19.44 GiB` ✓ |
| 8K 并发上限 | 69.11x | `566,160 ÷ 8,192 = 69.11` ✓ |
| FP16 KV 池（推算） | ~15.6 GiB → ~454k tokens → ~55x | 见 docs/04 |

### 2.3 需要你补全的内容

- [ ] 画一张 block table 示意图：逻辑 token 序列 → block id → 物理 block
- [ ] 解释为什么 PagedAttention 能减少显存碎片 / 支持共享前缀
- [ ] block size（token 数）在哪里配置？对吞吐/显存有什么影响？

> 笔记区：

```
（在这里画图 / 写你的理解）
```

## 3. Prefix Caching

### 3.1 机制（先用自己的话写）

```
前缀相同的多个请求 → ...
```

### 3.2 实验证据（已有）

| 场景 | KV 使用率 | Prefix cache hit | 吞吐 |
|---|---|---|---|
| 共享 prompt（相同前缀） | 约 3.2% | 接近 100% | 约 9.3k t/s (FP16, c=192) |
| 唯一 prompt（随机前缀） | 约 15%（c=192） | 约 4–7% | 约 2.8k t/s |

结论：**共享前缀时 prefix caching 把 800 字符的 prefill 只算一次，吞吐差约 3.1 倍。**

> 同一 prompt 的开关级 A/B（on vs `--no-enable-prefix-caching`）见 [10-prefix-cache-ab.md](10-prefix-cache-ab.md)：吞吐 3.24×，命中率 97.99%。

### 3.3 指标怎么读

- `vllm:prefix_cache_queries_total` / `vllm:prefix_cache_hits_total`
- 命中率 = 命中 / 查询；`vllm:kv_cache_usage_perc`
- [ ] 在 Prometheus 里写出取命中率的 PromQL：

```
TODO
```

## 4. 自测题

1. vLLM v1 为什么把 APIServer 与 EngineCore 分开？
2. 一个请求从 HTTP 到第一个 token 经过哪些组件？
3. PagedAttention 解决什么问题？block table 存什么？
4. KV cache 每 token 的字节数怎么算？Qwen2.5-3B 是多少？
5. 为什么 `gpu_memory_utilization=0.9` 时显存几乎不变，而 AWQ 后 KV 池变大？
6. prefix caching 命中率如何影响共享 prompt 的吞吐？为什么共享/唯一 prompt 差 3 倍？
7. 为什么 AWQ 容量 +25% 但吞吐不变？

> 每题用 2–3 句话回答，写到下面：

```
1.
2.
3.
4.
5.
6.
7.
```

## 5. 待查问题

- [ ] 1024 档的非单调现象与 pending prefill 的调度关系？
- [ ] vLLM v1 的 scheduler 如何决定本步 token 预算（下周主题）
- [ ] `vllm:prefix_cache_queries_total` 的计数规则（每次请求几条？）
- [ ] 其他：

## 6. 参考资料

- vLLM 文档：V1 design / Architecture Overview / Metrics / Prefix Caching
- 论文：PagedAttention ("Efficient Memory Management for Large Language Model Serving with PagedAttention", SOSP'23)
- 源码：`vllm/v1/engine/core.py`、`vllm/v1/core/sched/scheduler.py`、`vllm/v1/core/kv_cache_manager.py`

## 7. 机制卡（示例，填完可复制到后续主题）

```
实验：共享 prompt vs 唯一 prompt
改了哪个变量：prompt 是否共享前缀
假设的机制：共享前缀 → prefix cache 命中 → 只做一次 prefill；唯一 prompt → 每请求完整 prefill
预测：共享 prompt 的吞吐更高、KV 使用率更低、prefix hit rate 更高
实测：9.3k vs 2.8k t/s；KV 3.2% vs ~15%；hit ~100% vs ~4%
公式验证：3.1 倍 ≈ prefill 计算被省掉的比例
源码或论文依据：PagedAttention / prefix caching
结论 / 反例：验证成立；但需要说明这只是合成负载的结论
```
