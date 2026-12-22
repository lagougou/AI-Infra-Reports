# 08 · Chunked Prefill 预算调参：`max_num_batched_tokens`

> 问题：vLLM 每步的 token 预算怎么选？它如何影响 TTFT、TPOT/ITL 与吞吐？
>
> 结论先行：**预算确实有效，但不是单调的 "小预算换延迟" 权衡。**
> 512 让 decode 最平滑但 TTFT 最差、吞吐最低；8192 吞吐最高、TTFT p99 最低，
> 但 ITL p99 最大（377ms）。不同 SLO 下最优预算不同。

## 1. 背景

vLLM v1 使用 chunked prefill：一个调度步里可以同时处理若干 prefill token 和每个运行序列的
1 个 decode token。`--max-num-batched-tokens` 限制每步最多处理的 token 数
（prefill chunk + decode token）。

假设：调小预算 → prefill 被切得更碎 → decode 不再被大 prefill 步阻塞（TPOT/ITL 改善），
但 prefill 完成更慢（TTFT 变差）、吞吐可能略降。本轮实验就是验证这一点。

## 2. 方法

| 项 | 值 |
|---|---|
| 模型 / 框架 | Qwen2.5-3B-Instruct (FP16) / vLLM 0.26.0，单卡 RTX 4090D |
| 负载 | 唯一 prompt（击穿 prefix cache），800 字符 ≈ 435 prompt token；`max_tokens=128`（平均输出 78 token） |
| 并发 | 192，每轮 768 请求 |
| 预算档位 | 512 / 1024 / 2048 / 8192 token/step |
| 重复 | 每档 2 次 |
| 指标 | TTFT p50/p99、TPOT p50/p99（每请求平均）、ITL p50/p99（逐 token 间隔）、吞吐 |

**关键要求**：每个档位都必须真正重启 vLLM 并确认生效。脚本为每档设置唯一的
`--served-model-name`（`Qwen2.5-3B-bt512` 等），bench 只请求该名字；每档日志中的
`POST /v1/chat/completions` 数必须为 **1540**（2 次 × 770 请求），否则说明测到的不是该档位。

> 本轮第一次实现时脚本漏了"每档之间 stop vLLM"，后续所有档位都因 `Address already in use`
> 失败，而 bench 悄悄地打在了第一个档位服务上——两次实验看起来"4 档完全一样"。
> 修复脚本并加入唯一 served name 校验后才得到下面的数据。

## 3. 结果（2 次重复均值）

| budget | output tokens/s | TTFT p50 | TTFT p99 | TPOT p50 | TPOT p99 | ITL p50 | ITL p99 | 成本 (元/百万 token) |
|---|---|---|---|---|---|---|---|---|
| 512 | 2368.6 | 3619 ms | 5729 ms | 33.0 ms | 33.3 ms | 33.0 ms | 99.5 ms | 0.2205 |
| 1024 | 2521.0 | 1028 ms | 5004 ms | 62.8 ms | 63.3 ms | 62.6 ms | 189.2 ms | 0.2071 |
| 2048 | 2778.8 | 1099 ms | 4337 ms | 55.2 ms | 66.1 ms | 18.5 ms | 322.3 ms | 0.1879 |
| 8192 | 3009.8 | 2062 ms | 3854 ms | 37.2 ms | 59.1 ms | 15.5 ms | 377.0 ms | 0.1735 |

*最后一列是"每百万输出 token 的成本"，按 1.88 元/h 折算（该节点仅跑 vLLM）。

重复性：多数指标两次重复相差 <0.5%；最大的是 2048 的 E2E p50（约 4.6%）与 8192 的 TTFT p50（约 3.7%）。
TPOT/ITL 的跨档位差异远大于重复波动，因此是真实效应。

![吞吐 vs 预算](../charts/fig7_budget_throughput.png)
![TTFT vs 预算](../charts/fig8_budget_ttft.png)
![TPOT/ITL vs 预算](../charts/fig9_budget_tpot_itl.png)

## 4. 观察

1. **吞吐随预算单调上升**：2369 → 2521 → 2779 → 3010 tokens/s（512 → 8192，+27%）。
2. **TTFT p99 随预算单调下降**：5729 → 5004 → 4337 → 3854 ms。
   预算太小会把 prefill 切成过多小块，尾等待变长。
3. **TTFT p50 不单调**：3619 → 1028 → 1099 → 2062 ms；1024 最低。
4. **TPOT/ITL 不是简单的"越小越好"**：
   - 512：TPOT p50≈p99≈33ms，ITL p99≈100ms —— decode 非常均匀，没有长停顿；
   - 1024/2048：ITL p99 升到 189/322ms，TPOT p50 反而 62.8/55.2ms；
   - 8192：ITL p50 最低（15.5ms）但 p99 最高（377ms），TPOT p50 37.2ms ——
     大部分 token 很快，但少量 token 间隔被大 prefill 步拉到 0.3–0.4s。
5. **成本随预算下降**：8192 的 0.1735 元/百万 token 比 512 的 0.2205 低约 21%。

## 5. 解释（待进一步验证）

- 预算小（512）时 prefill 被切成很多小步：decode 步短且均匀（ITL p99 低），
  但每步能推进的 prefill 有限 → 请求排队、TTFT 高、吞吐低。
- 预算大（8192）时 prefill 块可以很大：吞吐高、TTFT p99 低，但大 prefill 会
  周期性阻塞 decode，造成 ITL 长尾。ITL p50 低说明多数步仍然很快。
- **1024 的非单调点（TPOT/ITL p50 最高、TTFT p50 最低）机制尚未解释**：
  可能与调度器把 ~435 token 的 prefill 切成几块、每步混合的请求数相关；
  下一步可以细扫 640/768/1280/1536 并阅读 vLLM v1 scheduler 源码。

## 6. 怎么选预算（按 SLO）

| 优化目标 | 推荐预算 | 数据依据 |
|---|---|---|
| 最大吞吐 / 最低成本 | **8192** | 3010 t/s，0.1735 元/M；ITL p99 377ms |
| TTFT p99 优先 | **8192** | 3.85s（512 为 5.73s） |
| TTFT p50 / 首字体验 | **1024 / 2048** | 1.03s / 1.10s（8192 为 2.06s） |
| 流式平滑（严格 ITL p99） | **512** | ITL p99 99ms、TPOT p99 33ms；但 TTFT p50 3.6s |
| 综合折中 | **2048** | 吞吐 2779、TTFT p50 1.1s、TPOT 55ms；ITL p99 322ms |

> 没有"整体最优"的一档：**要求吞吐就接受 decode 长尾；要求流式平滑就接受 TTFT 与成本。**
> 真实选择应先把 TTFT p99 / ITL p99 写成 SLO，再做取舍。

## 7. 复现

```bash
# 1. 停止监控（避免重启触发 VLLMDown）
bash /root/autodl-tmp/monitoring/stop.sh

# 2. 跑预算扫描（脚本会每档重启 vLLM）
cd /root/autodl-tmp/scripts
BUDGETS="512 1024 2048 8192" REPEATS=2 bash run_batched_tokens_sweep.sh

# 3. 校验每个档位都真的服务了
for f in /root/autodl-tmp/logs/vllm_bt_{512,1024,2048,8192}.log; do
  echo "$(basename $f): POST=$(grep -c 'POST /v1/chat/completions' $f)"
done
# 期望每个都是 1540

# 4. 恢复监控
bash /root/autodl-tmp/monitoring/install.sh
```

原始数据：[`data/batched_tokens/`](../data/batched_tokens/)；汇总表：
[`data/batched_tokens_summary.csv`](../data/batched_tokens_summary.csv)。

## 8. 未解问题

- 为什么 1024 档的 TPOT/ITL p50 高、TTFT p50 却最低？需要细扫与调度器源码。
- 默认配置的预算究竟是多少？此前默认服务在唯一 prompt、c=192 的结果
  （~2.8k t/s、TTFT p50 ~1.07s、TPOT ~54ms）与本轮 2048 档接近；
  可用默认服务日志里的
  `Chunked prefill is enabled with max_num_batched_tokens=` 行确认。
- 预热时间、随机到达率、更长 prompt、更高并发下的结论是否保持？未测。
