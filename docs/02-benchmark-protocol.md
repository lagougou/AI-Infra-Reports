# 02 · 压测方法与实验设计

## 1. 指标定义

```
请求发出 t0 ──[排队 + prefill]──▶ 首 token t1 ──token2──token3──...──▶ 末 token tn
                └───── TTFT ─────┘         └──────── 每个间隔是 TPOT ─────────┘
```

| 指标 | 定义 | 说明 |
|---|---|---|
| **TTFT** | `t1 - t0` | 首 token 延迟，含排队 + prefill；用户体感"多久开始出字" |
| **TPOT** | `(tn - t1) / (n - 1)` | 解码阶段平均每 token 时间（也叫 ITL）；用户体感"出字多快" |
| **E2E** | `tn - t0` | 端到端；约等于 `TTFT + TPOT × (n-1)` |
| **吞吐** | 总输出 token / 墙钟时间 | 本文均为 **output tokens/s** |
| **req/s** | 成功请求数 / 墙钟时间 | 跨模型对比应优先用这个 |
| **Goodput** | 满足 SLO 的吞吐 | 容量规划真正要优化的量 |

## 2. 压测脚本

[`scripts/bench.py`](../scripts/bench.py) —— 纯异步（aiohttp），OpenAI 兼容接口，SSE 流式。

```bash
python scripts/bench.py \
  --model Qwen2.5-3B \
  --concurrency 1,2,4,8,16,32,48,64,96,128,192,256 \
  --max-tokens 128 \
  --prompt-chars 800 \
  --requests-per-level 0 \
  --out sweep.csv
```

实现要点：

- 每个请求 `stream=True`，从 SSE chunk 里记录**首 token 到达时间**得到 TTFT；
- 输出 token 数优先取 `stream_options: {include_usage: true}` 返回的 `usage.completion_tokens`，取不到则按 chunk 计数；
- 每档并发前跑 `--warmup 2` 次，减少首次 JIT / CUDA graph 捕获的影响；
- 并发用信号量控制：同一档位内最多 N 个在途请求；
- `requests-per-level=0` 时自动取 `max(并发×4, 8)`；
- 输出：均值/中位数/P99 的 TTFT、TPOT、E2E、ITL，吞吐、req/s、输出 token 总数、prompt token 均值。

**`--unique-prompt`**（关键）：给每个请求加随机前缀 `[req-<uuid8>]`，强制击穿 prefix caching，模拟真实流量。
不加这个开关时，所有请求共用同一段 prompt，前缀缓存会让结果偏乐观 3 倍。

## 3. 实验设计

| # | 实验 | 目的 | 关键参数 | 数据 |
|---|---|---|---|---|
| E1 | 共享 prompt 并发扫描 | 找吞吐拐点与扩展性 | prompt 800 字符固定；max_tokens=128；c=1…256 | `../data/sweep_fp16_shared.csv` |
| E2 | 重复测量 | 量化噪声 | c=96/128/160/192 × 3 次 | `06-results-log.md §2` |
| E3 | max_num_seqs 验证 | 确认 256 回落是否调度上限 | `--max-num-seqs 512`；c=192/256/384 | `06-results-log.md §2` |
| E4 | 唯一 prompt | 真实负载；对比瓶颈 | `--unique-prompt`；c=64/128/192；FP16 vs AWQ | `../data/unique_prompt_compare.csv` |
| E5 | AWQ 容量/吞吐 | 量化收益评估 | AWQ 共享 prompt；c=96…192 × 3 | `../data/awq_shared.csv` |
| E6 | 质量对比 | 量化是否变笨 | 20 题自动判分 | `../data/quality.csv`、`05-quality-eval.md` |
| E7 | 监控采样 | 判断瓶颈在 GPU 还是 CPU | `scripts/monitor.sh` | `06-results-log.md §2` |
| E8 | chunked prefill 预算扫描（粗扫 + 细扫 + 加密） | TTFT/TPOT/ITL 的预算权衡 | 唯一 prompt、c=192；粗扫 512/1024/2048/8192；细扫 640–1536；加密 1536–2048；每档 × 2 | `../data/batched_tokens*_summary.csv`、`08-scheduling.md` |
| E9 | prefix caching 开关 A/B | 同一 prompt 下只切缓存开关，验证因果 | 共享 prompt、c=192；on/off 交替 × 2；`--no-enable-prefix-caching` | `../data/prefix_cache_ab_summary.csv`、`10-prefix-cache-ab.md` |

## 4. 正确性自检

压测数据要能做一致性校验，否则可能是计时/统计写错了：

- **`req/s ≈ 并发 / E2E`**：如 c=192、E2E=1572ms → 192/1.572=122.1，实测 118.2（差在长尾）
- **`E2E ≈ TTFT + TPOT × (n-1)`**：如 c=192、TTFT=1075ms、TPOT=54ms、n=78 → 5233ms，实测 5169ms
- 三类指标（吞吐、延迟、req/s）应当自洽

## 5. 测量陷阱（本次实验里真实遇到）

1. **单次测量不可信**：同一并发两次可差 8%（9273 vs 8539）；重复 3 次后波动 0.4–2.2%。
2. **P99 样本量不够**：每档几百请求时 P99 只落 4–5 个样本，抖动大（96 档 440/431/519）。
   建议每档 ≥2000 请求，或同时报告 p95。
3. **共享 prompt 会让 prefix caching"作弊"**：KV 使用率只看到 3.2%；实测唯一 prompt、c=192 时约 15%（见 drill 面板）。
4. **跨模型比较不要用 tokens/s**：AWQ 平均输出 71 token、FP16 78 token，直接比 tokens/s 会得出错误结论；
   用 req/s 或先对齐输出长度。
5. **GPU 利用率是粗指标**：100% 只能说明"有活干"，是否饱和要看吞吐平台与功耗/频率。
6. **输出长度本身可能被量化改变**：deterministic（temperature=0）下 FP16 稳定 78 token、AWQ 71 token，
   这是分布偏移信号，需要质量评测确认。

## 6. 复现环境

```bash
# 1. 安装环境（见 01-environment.md）
# 2. 下载模型
modelscope download --model Qwen/Qwen2.5-3B-Instruct --local_dir /root/autodl-tmp/models/Qwen2.5-3B
modelscope download --model Qwen/Qwen2.5-3B-Instruct-AWQ --local_dir /root/autodl-tmp/models/Qwen2.5-3B-AWQ
# 3. 启动服务（scripts/start_vllm.sh）
# 4. 压测（scripts/bench.py）
# 5. 质量评测（scripts/eval.py → scripts/compare.py）
# 6. 出图（python scripts/make_charts.py，在仓库根目录执行）
```

## 7. 结果使用说明

- 本次实验是**单卡、短时、合成流量**，不代表生产环境的突发性、多租户、网络开销。
- 吞吐受共享宿主机（同机 12 卡）与温升影响，存在 ±2% 级别噪声。
- 所有原始数据、重复次数与版本矩阵见 [`06-results-log.md`](06-results-log.md)。
