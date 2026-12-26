# 08 · Chunked Prefill 预算调参：`max_num_batched_tokens`

> 问题：vLLM 每步的 token 预算怎么选？它如何影响 TTFT、TPOT/ITL 与吞吐？
>
> 结论先行（粗扫 + 细扫 + 断崖加密）：
> - **吞吐整体随预算上升**：512→8192 为 2369→3010 tokens/s（+27%）；细扫 640→1536 为 2462→2812（+14%）
> - **TTFT p99 随预算单调下降**：5729→3854 ms（8 个预算点，基本单调）
> - **ITL p99 随预算单调上升**：99→377 ms
> - **TPOT/ITL 的 p50 并不单调**：1024–1664 是高位平台；**1664→1792 开始下降（79→35ms），1920 为 26.7ms，2048 为 17.6ms**
> - 没有唯一最优：512 的 decode 最平滑，8192 的吞吐/TTFT p99 最好，但 ITL p99 最大

## 1. 背景

vLLM v1 使用 chunked prefill：一个调度步里可以同时处理若干 prefill token 和每个运行序列的
1 个 decode token。`--max-num-batched-tokens` 限制每步最多处理的 token 数
（prefill chunk + decode token）。

假设：调小预算 → prefill 被切得更碎 → decode 不再被大 prefill 步阻塞（TPOT/ITL 改善），
但 prefill 完成更慢（TTFT 变差）、吞吐可能略降。

## 2. 方法

| 项 | 值 |
|---|---|
| 模型 / 框架 | Qwen2.5-3B-Instruct (FP16) / vLLM 0.26.0，单卡 RTX 4090D |
| 负载 | 唯一 prompt（击穿 prefix cache），800 字符 ≈ 435 prompt token；`max_tokens=128`（平均输出 78 token） |
| 并发 | 192，每轮 768 请求 |
| 粗扫（session 1） | 512 / 1024 / 2048 / 8192 token/step |
| 细扫（session 2） | 640 / 768 / 1024 / 1280 / 1536 token/step（1024 复测，用于对齐两次 session） |
| 重复 | 每档 2 次 |
| 指标 | TTFT p50/p99、TPOT p50/p99（每请求平均）、ITL p50/p99（客户端 content chunk 间隔）、吞吐 |

**关键要求**：每个档位都必须真正重启 vLLM 并确认生效。脚本为每档设置唯一的
`--served-model-name`（`Qwen2.5-3B-bt512` 等），bench 只请求该名字；每档日志中的
`POST /v1/chat/completions` 数必须为 **1540**（2 次 × 770 请求），否则说明测到的不是该档位。

> 第一次实现时脚本漏了"每档之间 stop vLLM"，后续档位都因 `Address already in use` 失败，
> bench 悄悄打在了第一个档位服务上——两次实验看起来"4 档完全一样"。
> 修复脚本并加入唯一 served name 校验后才得到现在的结果。

## 3. 结果

### 3.1 粗扫（session 1，2 次均值）

| budget | 吞吐 t/s | TTFT p50 | TTFT p99 | TPOT p50 | TPOT p99 | ITL p50 | ITL p99 | 成本 (元/M) |
|---|---|---|---|---|---|---|---|---|
| 512 | 2368.6 | 3619 ms | 5729 ms | 33.0 ms | 33.3 ms | 33.0 ms | 99.5 ms | 0.2205 |
| 1024 | 2521.0 | 1028 ms | 5004 ms | 62.8 ms | 63.3 ms | 62.6 ms | 189.2 ms | 0.2071 |
| 2048 | 2778.8 | 1099 ms | 4337 ms | 55.2 ms | 66.1 ms | 18.5 ms | 322.3 ms | 0.1879 |
| 8192 | 3009.8 | 2062 ms | 3854 ms | 37.2 ms | 59.1 ms | 15.5 ms | 377.0 ms | 0.1735 |

*成本按 1.88 元/h 折算。*

### 3.2 细扫（session 2，2 次均值）

| budget | 吞吐 t/s | TTFT p50 | TTFT p99 | TPOT p50 | TPOT p99 | ITL p50 | ITL p99 | 成本 (元/M) |
|---|---|---|---|---|---|---|---|---|
| 640 | 2461.6 | 2876 ms | 5478 ms | 39.65 ms | 39.95 ms | 39.6 ms | 119.5 ms | 0.2122 |
| 768 | 2542.7 | 2193 ms | 5230 ms | 46.2 ms | 46.5 ms | 46.05 ms | 139.3 ms | 0.2054 |
| 1024 | 2629.9 | 985 ms | 4800 ms | 60.05 ms | 60.45 ms | 59.8 ms | 180.8 ms | 0.1986 |
| 1280 | 2739.8 | 1113 ms | 4499 ms | 55.15 ms | 66.05 ms | 68.4 ms | 211.1 ms | 0.1906 |
| 1536 | 2811.8 | 842 ms | 4339 ms | 57.35 ms | 65.0 ms | 76.75 ms | 244.3 ms | 0.1857 |

细扫的日志已核验：640/768/1024/1280/1536 五档均为 **POST=1540**，且启动日志里的
`max_num_batched_tokens` 分别等于档位值——每一档确实由新启动的服务处理。

### 3.3 两轮 session 的漂移：用 1024 复测做锚点

同一个 1024 档在两轮都测了：

| 指标 | 粗扫 1024 | 细扫 1024 | 变化 |
|---|---|---|---|
| 吞吐 t/s | 2521.0 | 2629.9 | +4.3% |
| TTFT p50 | 1028 ms | 985 ms | −4.2% |
| TTFT p99 | 5004 ms | 4800 ms | −4.1% |
| TPOT p50 | 62.8 ms | 60.05 ms | −4.3% |
| ITL p99 | 189.2 ms | 180.8 ms | −4.4% |

**细扫所在的 session 整体快了约 4.3%**。所以跨 session 的绝对值不能直接比；只需要看趋势，
按 1024 锚点做大约 4% 的修正后：

- 粗扫 2048 的吞吐 ≈ 2900 t/s、TTFT p99 ≈ 4160 ms（修正值），与细扫 1536（2812、4339）连起来看，
  吞吐上升、TTFT p99 下降、ITL p99 上升的趋势仍然成立；
- 细扫 640 与粗扫 512（修正后 ≈2471 t/s、5496 ms）几乎接上。

图表用 8 个预算点的原始均值（1024 取细扫值）；看图时请记住两轮 session 有约 4% 的绝对差。

![吞吐 vs 预算](../charts/fig7_budget_throughput.png)
![TTFT vs 预算](../charts/fig8_budget_ttft.png)
![TPOT/ITL vs 预算](../charts/fig9_budget_tpot_itl.png)

**重复性**：吞吐、TTFT p99、TPOT p99、ITL p99 的重复差多在 1% 以内；但 **TTFT p50 在 1280/1536
的两次重复分别相差 18%**（1280: 1210.4/1014.7 ms；1536: 917.5/766.0 ms），TPOT p50 也有约 4% 的
重复差。因此 p50 类指标不要把单次值当结论。

### 3.4 断崖加密扫描（session 3，2 次均值）

| budget | 吞吐 t/s | TTFT p50 | TTFT p99 | TPOT p50 | TPOT p99 | ITL p50 | ITL p99 | 成本 (元/M) |
|---|---|---|---|---|---|---|---|---|
| 1536 | 2812.9 | 641 ms | 4334 ms | 60.3 ms | 65.4 ms | 78.15 ms | 246.4 ms | 0.1857 |
| 1600 | 2816.6 | 542 ms | 4299 ms | 61.4 ms | 65.1 ms | 80.35 ms | 255.5 ms | 0.1854 |
| 1664 | 2850.9 | 635 ms | 4228 ms | 59.45 ms | 64.5 ms | 79.15 ms | 261.0 ms | 0.1832 |
| 1792 | 2875.8 | 800 ms | 4210 ms | 56.55 ms | 63.8 ms | 35.3 ms | 274.6 ms | 0.1816 |
| 1920 | 2902.9 | 673 ms | 4088 ms | 57.3 ms | 63.4 ms | 26.7 ms | 290.9 ms | 0.1799 |
| 2048 | 2920.7 | 801 ms | 4114 ms | 55.35 ms | 62.7 ms | 17.55 ms | 306.1 ms | 0.1788 |

锚点核对：本 session 的 1536 与细扫 1536 几乎一致（2812.9 vs 2811.8 t/s；ITL p99 246.4 vs 244.3 ms），
说明两者处于同一速度水平；本 session 的 2048 比粗扫 2048 快约 5.1%，与之前测到的 4.3% session 漂移一致。
因此 2048 的最新绝对值以本表为准。

**结论：ITL p50 不是 2048 的单点跳变。** 1536/1600/1664 都在约 79–80 ms，1792 已降到 35.3 ms，
1920 是 26.7 ms，2048 是 17.55 ms。**过渡从大约 1664–1792 开始，到 2048 才接近低平台。**

![ITL / TPOT 断崖加密](../charts/fig10_budget_cliff_itl.png)
![吞吐断崖加密](../charts/fig11_budget_cliff_throughput.png)

### 3.5 B：iteration-details 诊断（1664/1792/2048，每档 1 次，`LOG_ITER=1`）

> ⚠️ 更正（2026-12-26 晚）：日志前 60 行显示 vLLM 日志**从 bench 的 warmup 开始**——
> 每次 warmup 是 1 个 424-token 的 context 步，后面跟一串 `1 generation request, 1 generation token`
> 的 decode 步。下面的"初版"统计**没有剔除 warmup**，所以 pure-decode 步占比、pure 步的
> gen-token 中位和 pure run length 被这些小步抬高；正文的判断需要等重算后替换。
> analyzer 现已默认跳过 warmup（`--include-warmup` 可保留旧行为）。

B 的 bench 结果与 A 一致：吞吐 2863/2880/2920 t/s，ITL p50 **78.5 / 36.9 / 20.8 ms**，
TPOT p50 59.3/59.4/56.4 ms，TTFT p99 4195/4195/4052 ms。日志的逐步统计：

| budget | iterations | pure-decode 步占比 | pure-decode 按 generation token 加权 | ctx 步占比 | ctx token 中位 | ctx 请求中位 | gen token 中位 | pure 步 gen token 中位 | ctx 步 gen token 中位 | pure 连续段 中位/p90/max | ctx 连续段 中位/max |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1664 | 542 | 59.4% | **44.6%** | 40.6% | 1493 | 5 | 157 | 18.5 | 171 | 32 / 78 / 78 | 53 / 55 |
| 1792 | 566 | 63.4% | **48.5%** | 36.6% | 1619 | 5 | 147 | 1.0 | 173 | 20 / 78 / 78 | 1 / 51 |
| 2048 | 557 | 67.7% | **55.3%** | 32.3% | 1880 | 5 | 165 | 24.0 | 167 | 22 / 78 / 78 | 1 / 44 |

`ctx_only` 步（有 context、无 generation）只占 0.5–0.6%。

**怎么读：**

- 按 generation token 加权的 pure-decode 占比 **44.6% → 48.5% → 55.3%**，在 1792→2048 之间越过 50%；
  这与 ITL p50 中位数在 2048 降到 20.8 ms 的方向一致。
- 含 context 的步更少，但每一步更重：ctx token 中位 1493→1880；ctx 请求中位始终是 5。
- 初版看到 pure-decode 步的 gen token 中位很小、run max=78，曾怀疑是 closed-loop 波次效应。
  但日志前 60 行显示：**这是 bench 的 warmup**——Iteration 0 是 `1 context request, 424 tokens`，
  Iteration 1–59 全是 `1 generation request, 1 generation token`，即每个 warmup 请求以 1 token/步
  解码。上面表格未剔除这 2 个 warmup，所以 pure 步占比、pure 步 gen-token 中位与 run length 都
  被这些小步抬高了；**等重算后再下结论**（token 加权的 pure 占比受影响很小，因为 warmup 总共
  只有约 156 个 generation token）。
- `iter_ms_med≈4ms` 不是整步 GPU 耗时（TPOT 约 55ms），不要拿它解释 TPOT。

下一步需要原始日志的逐步序列（例如 1664 的 53 步连续 ctx 段之后是否紧接 pure 段），
`data/batched_tokens_iter/` 只存了 bench CSV；完整日志在公司/服务器上，scp 到本地后再分析。

## 4. 观察（把三轮放在一起）

1. **吞吐整体上升**：512→8192 为 2369→3010 t/s（+27%）；细扫 640→1536 为 2462→2812（+14%）。
   预算越大，prefill 推进越快、吞吐越高；1536 以后边际收益变小。
2. **TTFT p99 基本单调下降**：5729 → 5478 → 5230 → 4800 → 4499 → 4339 → 4337 → 3854 ms
   （512→8192）。预算太小会把 prefill 切成过多小块，尾部首字等待变长。
3. **TPOT p50 是一个"高原"而不是单点异常**：33.0（512）→ 60.05（1024）→ 55–57（1280/1536/2048）
   → 37.2（8192）。之前只看 4 个点时把 1024 当成孤立异常；细扫显示 1024–1536 都在高位。
4. **ITL p50 的"断崖"是过渡带**：33.0 → 39.6 → 46.05 → 59.8 → 68.4 → 76.75 → 78.15（1536）
   → 80.35（1600）→ 79.15（1664）→ **35.3（1792）→ 26.7（1920）→ 17.55（2048）** → 15.45（8192）。
   1664→1792 开始明显下降，到 2048 才接近低平台。ITL p99 则一路单调上升
   （99.5→…→244.3→306.1→377.0）。**p50 与 p99 朝不同方向走**。
5. **TTFT p50 不单调且噪声大**：粗扫看似 1024 最低（1028 ms），细扫里 1536 更低（842 ms），
   但 1280/1536 的两次重复相差 18%；加密扫描中 1536 又变成 641 ms、1600 为 542 ms。
   旧的"1024 TTFT p50 最低"结论被细扫推翻，**不建议用 p50 选预算**。
6. **成本随预算下降**：512 为 0.2205 元/M，1536 为 0.1857，8192 为 0.1735（−21%）。
7. **加密段（1536→2048）的收益/代价**：吞吐 2813→2921 t/s（+3.8%），TPOT p50 60.3→55.35（−8.2%），
   TPOT p99 65.4→62.7，TTFT p99 4335→4114 ms，但 ITL p99 从 246→306 ms（+24%）。

## 5. 解释（假设，待源码验证）

- **小预算**（512–768）：每步留给 prefill 的 token 很少，prefill 必须分很多步；请求排队时间拉长
  → TTFT 高、吞吐低；但 decode 的 token 间隔短而均匀（ITL p99 低）。
- **大预算**（8192）：prefill 块大、完成快 → 吞吐高、TTFT p99 低；但大 prefill 步会周期性
  阻塞 decode → ITL 长尾（p99 377ms）。ITL p50 很低说明大部分步仍然很快。
- **1664–2048 的 ITL p50 过渡带**、以及 1024–1664 的 TPOT 高原目前还没有机制解释。
  已核对 vLLM 0.26.0 源码：scheduler 没有 `decode phase / prefill phase` 之分——每一步先调度
  running，再用剩余 token budget 从 waiting 里填 prefill；`long_prefill_token_threshold`
  默认 0（不设上限）。`max_num_partial_prefills` 在 v0.26 的 SchedulerConfig/CLI 里存在，
  但在 `vllm/v1/core/sched/scheduler.py` 里**没有被使用**（只在 config/arg_utils 命中）。
  所以先不靠这个参数解释，下一步用 iteration-details 日志看调度模式的组合（见 §9）。
- **测量注意**：本 bench 的 ITL 是从 SSE `content` chunk 的到达时间算的，不等于严格逐 token 间隔。
  p50 的跳变更敏感于 chunk 打包方式；在把断崖当成调度结论前，最好用 vLLM 服务端
  `vllm:inter_token_latency_seconds` 指标再核对。

## 6. 怎么选预算（按 SLO）

| 优化目标 | 推荐预算 | 数据依据 |
|---|---|---|
| 最大吞吐 / 最低成本 | **8192** | 3010 t/s，0.1735 元/M；ITL p99 377ms |
| TTFT p99 优先 | **8192** | 3854 ms（512 为 5729 ms） |
| TTFT p50 / 首字体验 | **不建议作选型依据** | 同一 1536 档跨 session 842→641ms；1600 为 542ms；噪声大 |
| 流式平滑（严格 ITL p99 / TPOT p99） | **512** | ITL p99 99.5ms、TPOT p99 33.3ms；但 TTFT p50 3.6s |
| 折中（吞吐 + 尾延迟，能接受 ITL p99 ~246ms） | **1536** | 2813 t/s、TTFT p99 4335ms、ITL p99 246ms |
| 过渡带折中（ITL p50 中间值） | **1792 / 1920** | 1792: 2876 t/s、ITL p50 35.3、ITL p99 274.6；1920: 2903 t/s、ITL p50 26.7、ITL p99 290.9 |
| 折中（更高吞吐，能接受 ITL p99 ~306ms） | **2048** | 2921 t/s、TTFT p99 4114ms、ITL p50 17.55ms、ITL p99 306ms（加密扫描最新值） |

> 没有"整体最优"的一档：**要求吞吐就接受 decode 长尾；要求流式平滑就接受 TTFT 与成本。**
> 真实选择应先把 TTFT p99 / ITL p99 写成 SLO，再做取舍。

## 7. 复现

```bash
# 1. 停止监控（避免重启触发 VLLMDown）
bash /root/autodl-tmp/monitoring/stop.sh

cd /root/autodl-tmp/scripts

# 2. 粗扫
BUDGETS="512 1024 2048 8192" REPEATS=2 bash run_batched_tokens_sweep.sh

# 3. 细扫（另开 OUT，避免覆盖粗扫；1024 重测作为 session 锚点）
OUT=/root/autodl-tmp/runs/batched_tokens_fine \
BUDGETS="640 768 1024 1280 1536" REPEATS=2 bash run_batched_tokens_sweep.sh

# 3b. 断崖加密扫描
OUT=/root/autodl-tmp/runs/batched_tokens_cliff \
BUDGETS="1536 1600 1664 1792 1920 2048" REPEATS=2 bash run_batched_tokens_sweep.sh

# 4. 校验每个档位都真的服务了（每档都应为 1540）
for f in /root/autodl-tmp/logs/vllm_bt_{512,1024,2048,8192,640,768,1280,1536,1600,1664,1792,1920}.log; do
  echo "$(basename $f): POST=$(grep -c 'POST /v1/chat/completions' $f)"
done

# 5. 恢复监控
bash /root/autodl-tmp/monitoring/install.sh
```

原始数据：
- 粗扫 [`data/batched_tokens/`](../data/batched_tokens/)；汇总 [`batched_tokens_summary.csv`](../data/batched_tokens_summary.csv)
- 细扫 [`data/batched_tokens_fine/`](../data/batched_tokens_fine/)；汇总 [`batched_tokens_fine_summary.csv`](../data/batched_tokens_fine_summary.csv)
- 合并（8 档，标注 session）：[`batched_tokens_all_summary.csv`](../data/batched_tokens_all_summary.csv)
- 断崖加密（6 档）：[`data/batched_tokens_cliff/`](../data/batched_tokens_cliff/)；汇总 [`batched_tokens_cliff_summary.csv`](../data/batched_tokens_cliff_summary.csv)

## 8. 未解问题

- **ITL p50 过渡带（1664→1792 开始下降，2048 到 17.55ms）**：已定位为过渡带而非单点；
  下一步用 `--enable-logging-iteration-details` 比较 1664 / 1792 / 2048 的每步 context/generation
  组成（见 §9）。
- **1024–1664 的 TPOT/ITL 高原** 仍无解释。
- 为什么 TTFT **p50** 在 1280/1536 波动 18%？调度相位还是测量噪声？需要更多重复。
- 默认配置的预算：v0.26.0 的 `vllm/engine/arg_utils.py` 对 <70GiB GPU 的
  `UsageContext.OPENAI_API_SERVER` 设 **默认 max_num_batched_tokens=2048、max_num_seqs=256**。
  这也解释了此前默认服务结果（~2.8k t/s、TTFT p50 ~1.07s、TPOT ~54ms）与 2048 档接近。
- 预热时间、随机到达率、更长 prompt、更高并发、AWQ 下的结论是否保持？未测。

## 9. 源码核对（vLLM 0.26.0）

- 默认值：`vllm/engine/arg_utils.py` 中，设备显存 <70GiB 且 usage=OpenAI API server 时，
  `default_max_num_batched_tokens=2048`、`default_max_num_seqs=256`。
  （H100/等 ≥70GiB 卡才用 8192/1024。）
- `SchedulerConfig.long_prefill_token_threshold` 默认 0 = 不限制。
  `max_num_partial_prefills` / `max_long_partial_prefills` 在 v0.26 的调度器里没有使用。
- `Scheduler.schedule()` 中每个请求由 `num_computed_tokens` 与 `num_tokens_with_spec`
  的差决定本轮 token 数：先调度 running 请求，再用剩余 `token_budget` 从 waiting 里
  取新请求，`num_new_tokens = min(remaining_prompt, token_budget)`，因此新请求可以被分块；
  waiting 的准入受 token budget、`max_num_seqs`、KV blocks 约束。
- **诊断开关**：`--enable-logging-iteration-details` 会打印每一步：
  `Iteration(n): X context requests, Y context tokens, Z generation requests, W generation tokens, iteration elapsed time: ... ms`
  可以统计"纯 decode 步"（context tokens=0）占比、每步 prefill token 数，验证
  1664/1792/2048 的差异是不是调度组成变化。扫描脚本已支持 `LOG_ITER=1` 开启该日志；
  解析脚本：`scripts/analyze_iteration_logs.py`。
- 源码：`vllm/engine/arg_utils.py`、`vllm/v1/core/sched/scheduler.py`、`vllm/v1/metrics/loggers.py`。
