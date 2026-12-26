# 一张 4090 上的大模型推理容量实验：吞吐、延迟与成本的完整复盘

> 单卡 RTX 4090D，Qwen2.5-3B + vLLM。结论先行：
> **同一张卡、同一个模型，只改 prompt 分布，吞吐差 3 倍，成本从 0.06 元/百万 token 涨到 0.18 元。**

## 0. TL;DR

| 结论 | 数据 |
|---|---|
| 共享 prompt 的吞吐平台 | 约 9k output tokens/s |
| 拐点 | 并发 128–192 |
| 唯一 prompt 的吞吐 | 约 2.8k tokens/s（降 3.1 倍） |
| 瓶颈变化 | decode 显存带宽 → prefill 算力 |
| AWQ 4bit | 吞吐不变，KV 容量 +25%，小样本质量无显著退化 |
| 成本区间 | 0.058 ~ 0.201 元 / 百万输出 token |

---

## 1. 为什么做这个实验

目标很具体：为一个大模型推理服务回答三个问题。

1. 一张卡能扛多少并发？**拐点**在哪？
2. 给定 SLO（比如 TTFT P99 < 500ms），**最优并发**是多少？
3. 实际成本是多少？**量化值不值**？

这些问题不是"跑个 benchmark"能回答的。下面记录整个过程中**两个反直觉的发现**。

## 2. 实验环境

| 项 | 值 |
|---|---|
| GPU | RTX 4090D 24GB（AutoDL 单卡） |
| CPU / 内存 | 15 vCPU Xeon 8474C / 80GB |
| 模型 | Qwen2.5-3B-Instruct（FP16 / AWQ） |
| 推理框架 | vLLM 0.26.0 |
| 关键版本 | 驱动 570.124.04，CUDA 12.8，torch 2.11.0+cu128 |

**环境部分踩的坑**（值得单独写一篇）：PyPI 默认的 torch / vllm wheel 是 CUDA 13 构建，与 570 驱动不兼容；
vllm 要按 CUDA 版本从官方 wheel 索引装；torchcodec 同样要按 CUDA 版本装；
flashinfer 的 JIT 缺 `curand.h`，最后通过 `VLLM_USE_FLASHINFER_SAMPLER=0` 绕过。
一个重要经验：**装 vllm 前先锁死 torch 版本，否则 pip 会把已装好的 torch 换掉。**

## 3. 第一个实验：共享 prompt 下的并发曲线

压测方式：固定 prompt（800 字符），所有请求共用同一段文本；`max_tokens=128`（平均输出 78 token）；
按并发 1→256 逐档扫，每档请求数随并发放大。

![吞吐 vs 并发](../charts/fig1_throughput_shared.png)

**拐点在 128–192 之间。** 具体地：

| 并发 | tokens/s | req/s | TTFT p50 | TTFT p99 | TPOT p50 |
|---|---|---|---|---|---|
| 64 | 5179 | 65.5 | 213 ms | 295 ms | 9.5 ms |
| 96 | 6906 | 88.3 | 254 ms | 368 ms | 10.4 ms |
| 128 | 7818 | 99.1 | 284 ms | 503 ms | 12.4 ms |
| 192 | **9273** | 118.2 | 445 ms | 779 ms | 14.6 ms |
| 256 | 8928 | 113.4 | 615 ms | 1203 ms | 20.6 ms |

> 上表为首次扫描结果；重复测量见 3.3，192 并发的吞吐均值为 8955 t/s。

![TTFT vs 并发](../charts/fig2_ttft_shared.png)
![TPOT vs 并发](../charts/fig3_tpot_shared.png)

### 3.1 怎么选"最优并发"

**不存在一个绝对的最优并发，只有"在 SLO 下的最大可用并发"。**

| SLO（TTFT P99） | 最大并发 | Goodput |
|---|---|---|
| < 300 ms | 64 | 5179 t/s |
| < 400 ms | 96 | 6906 t/s |
| < 550 ms | 128 | 7818 t/s |
| < 800 ms | 192 | 9273 t/s |

同一个服务，SLO 松紧不同，最佳并发差 3 倍。**正确的容量规划顺序是：先定 SLO，再找满足 SLO 的最大吞吐。**

### 3.2 瓶颈在哪

监控读数：

- GPU 利用率：负载期间 **100%**
- 功耗：**411W**（TDP 425W），SM 频率 2760 → 2670 MHz
- KV Cache 使用率：**最高只有 3.2%**（共享 prompt 场景）
- 放开 `max_num_seqs=512` 后，256 并发吞吐没有回升（8814 vs 8928）

**瓶颈是 HBM 带宽**（decode 每 token 都要读一遍权重），不是调度、不是 KV 容量、不是 CPU。

### 3.3 必须重复测量

第一次压测时，同样的 192 并发跑出过 9273 和 8539，差了 8%。于是固定 96/128/160/192 各跑 3 次：

| 并发 | 吞吐均值 ± 标准差 | 变异系数 |
|---|---|---|
| 96 | 6505 ± 24 | 0.4% |
| 128 | 7893 ± 56 | 0.7% |
| 160 | 8275 ± 153 | 1.9% |
| 192 | 8955 ± 194（n=2） | 2.2% |

**单次测量不可信**；重复后波动降到 0.4–2.2%。这也是面试常问的"你怎么保证压测数字可信"。

---

## 4. 第二个实验：唯一 prompt，吞吐掉了 3 倍

上面的压测有个隐藏假设：**所有请求的 prompt 完全相同**。这让 prefix caching（前缀缓存）生效了——
800 字符的公共前缀只计算一次，GPU 几乎只在做 decode。

真实流量不会这么友好。把每个请求的 prompt 加上随机前缀，强制击穿前缀缓存：

![唯一 prompt 吞吐](../charts/fig4_unique_compare.png)

| 指标（192 并发） | 共享 prompt | 唯一 prompt |
|---|---|---|
| 吞吐（output t/s） | 8136（AWQ）/ 8955（FP16） | **2604（AWQ）/ 2834（FP16）** |
| req/s | 125 / 118 | **36.7 / 36.3** |
| TTFT p50 | 445 ms | 1075 ms |
| TTFT p99 | 779 ms | **4299 ms** |
| TPOT p50 | 15.6 ms | **54.0 ms** |

**降幅 3.1 倍，且两个不同模型（FP16 / AWQ）测得比例几乎一致（3.16× / 3.12×）。**
这说明差异不是模型带来的，是**负载形态**带来的。

### 4.1 为什么

- 共享前缀 → 前缀缓存 → 每个请求只需要做 decode（读一遍权重，内存带宽瓶颈）
- 每个 prompt 都不同 → **每个请求都要完整 prefill**，prefill 是算力密集型，把 GPU 占满，decode 只能排队
- 结果：TPOT 从 15ms 恶化到 54ms —— 典型的 **prefill/decode 互相干扰**

**Prefix caching 在这个负载下值 3.1 倍吞吐。** 如果业务上统一 system prompt，这笔收益是实打实的。

> 后续在同一共享 prompt 下做了开关级 A/B（`--no-enable-prefix-caching`），确认这 3.1 倍来自 prefix caching：见 [10-prefix-cache-ab.md](10-prefix-cache-ab.md)。

### 4.2 成本

| 场景 | 每百万输出 token 成本（1.88 元/h 折算） |
|---|---|
| 共享 prompt | 0.058 元 |
| 唯一 prompt | 0.184 元 |

![成本对比](../charts/fig5_cost.png)

**3.1 倍的成本差异，仅由 prompt 分布不同造成。**

---

## 5. 第三个实验：AWQ 4bit 到底买到了什么

| 维度 | 结果 |
|---|---|
| 吞吐 | 基本不变（唯一 prompt 下 req/s 差异在噪声内） |
| KV 容量 | **+25%**：15.6 GiB → 19.44 GiB；8K 并发 55x → 69x |
| 质量 | 20 题：FP16 15/20，AWQ 16/20，无显著退化 |

启动日志的两个数字直接验证了 KV 公式：

```
Available KV cache memory: 19.44 GiB
GPU KV cache size: 566,160 tokens
Maximum concurrency for 8,192 tokens per request: 69.11x

566,160 token × 36,864 B/token = 19.44 GiB  ✓
```

（Qwen2.5-3B 每 token KV = 2 × 36 层 × 2 KV头 × 128 × 2B = 36KB）

![KV 容量](../charts/fig6_kv_capacity.png)

**结论**：量化在当前负载下主要买"容量"（更高的并发上限 / 更长的上下文），不是峰值吞吐。
因为吞吐受 prefill 算力与 KV 读取限制，而量化省的是权重访存。

### 质量对比（20 题自动判分）

| 模型 | 通过 |
|---|---|
| FP16 | 15 / 20 |
| AWQ | 16 / 20 |

两边答错的是同样的题（两道算术 + 一道字数限制），属于 3B 模型自身能力问题。**1 题之差在噪声范围内。**
（注意：20 题只能做 smoke test，不能证明"无损"。）

---

## 6. 五条可复用的压测教训

1. **压测结论高度依赖负载假设**：同一脚本、同一张卡，prompt 分布不同 → 吞吐差 3 倍。
2. **共享 prompt 会让 prefix caching "作弊"**：KV 使用率被低估（共享 prompt 3.2%；唯一 prompt、c=192 约 15%）。
3. **必须重复测量**：单次可能差 8%，3 次后波动降到 0.4–2.2%。
4. **P99 需要足够样本**：每档几百请求时 P99 只落几个样本，抖动大；报告 p95 或加大样本量。
5. **跨模型对比别用 tokens/s**：输出长度不同（AWQ 71 vs FP16 78 token）会让结论反转，改用 req/s。

## 7. 复现

| 文件 | 作用 |
|---|---|
| [`scripts/bench.py`](../scripts/bench.py) | 异步压测（OpenAI 兼容接口，SSE 流式，测 TTFT/TPOT/吞吐）；`--unique-prompt` 加随机前缀击穿 prefix caching |
| [`scripts/monitor.sh`](../scripts/monitor.sh) | GPU / vLLM 指标采样 |
| [`scripts/eval.py`](../scripts/eval.py) + [`data/evalset.json`](../data/evalset.json) + [`scripts/compare.py`](../scripts/compare.py) | 20 题质量对比 |
| [`scripts/make_charts.py`](../scripts/make_charts.py) | 从 `data/*.csv` 生成本文所有图 |
| [`06-results-log.md`](06-results-log.md) | 全部原始数据与版本矩阵 |
| [`01-environment.md`](01-environment.md) | 环境踩坑记录 |

压测命令示例：

```bash
python scripts/bench.py --model Qwen2.5-3B \
  --concurrency 64,128,192 --max-tokens 128 \
  --prompt-chars 800 --unique-prompt \
  --out sweep_unique.csv
```
