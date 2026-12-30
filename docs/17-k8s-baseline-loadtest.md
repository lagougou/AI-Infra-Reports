# 17 · K8s 两副本 vLLM 基线压测（E15-2/E15-3 第一轮）

> 2026-12-31。2 台 Vast.ai RTX 4090（node1、node3），2 个 `vllm-single` 副本；
> 集群内 `loadgen` Pod 经 Service `llm-api` 压测，避免把 Mac 到 Vast 的 Tailscale RTT
> 算进 TTFT。Qwen2.5-3B-Instruct，`max-model-len=8192`，`max_tokens=128`，prompt 800 chars，
> unique prompt（击穿 prefix cache），warmup 2。
>
> 单次运行，每档请求数 = max(concurrency×4, 8)，没有重复。因此低并发的 p99 样本很小。
> 这是**基线**，不是最终结论。

## 0. 原始结果

| concurrency | req | ok | err | TTFT p50 | TTFT p99 | TPOT p50 | TPOT p99 | e2e p50 | req/s | out tok/s | prompt tok/req | in tok/s | ITL p50 | ITL p99 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 8 | 8 | 0 | 39.2 ms | 44.9 ms | 7.7 ms | 7.7 ms | 631.3 ms | 1.58 | 123.5 | 435.4 | 689.6 | 7.7 ms | 23.1 ms |
| 4 | 16 | 16 | 0 | 78.3 | 95.0 | 8.6 | 8.6 | 741.9 | 5.36 | 417.7 | 434.9 | 2328.9 | 8.6 | 25.9 |
| 8 | 32 | 32 | 0 | 124.6 | 142.8 | 8.6 | 9.2 | 790.9 | 10.04 | 783.3 | 434.8 | 4366.4 | 8.7 | 26.4 |
| 16 | 64 | 64 | 0 | 139.2 | 231.8 | 8.9 | 10.2 | 878.6 | 17.99 | 1404.5 | 435.0 | 7823.9 | 8.7 | 28.0 |
| 32 | 128 | 128 | 0 | 213.1 | 352.7 | 9.9 | 15.2 | 985.1 | 31.33 | 2444.9 | 435.0 | 13628.3 | 8.5 | 80.7 |
| 50 | 200 | 200 | 0 | 263.2 | 552.9 | 10.5 | 13.6 | 1168.5 | 41.3 | 3224.3 | 434.9 | 17958.4 | 8.8 | 79.9 |

（`output_tokens` 总量：c=1 624 → c=50 15615；平均每请求约 78 output tokens。
`tokens/s` 这里严格是 **output tokens/s**，input 吞吐另列 `input_tokens_per_s`。）

## 1. 观察

### 1.1 扩展 / 吞吐

- 从 c=1 → c=50：**output tokens/s 123.5 → 3224.3（26.1×）**，
  req/s 1.58 → 41.3（26.1×），并发是 50×。
- 32 → 50 并发：并发 +56%，output tok/s 2444.9 → 3224.3（+31.9%），req/s +31.8%。
  **还在上升，没看到明显饱和点**；50 并发不足以把两个 4090 压到吞吐平台。
- 全部 448 个正式请求 + 各档 warmup，**err=0**。

### 1.2 延迟

- TTFT p50：39.2ms → 263.2ms（6.7×）；TTFT p99：44.9 → 552.9ms。
- c≤32 时 TTFT p99 仍在 500ms 以下；**c=50 时 p99 已经 552.9ms**。
- 单个请求的 TPOT p50 从 7.7 → 10.5ms，轻微变慢；e2e p50 631 → 1168ms。
- ITL p99 在 c=32/50 升到约 80ms（低并发约 23–28ms），说明高并发下 prefill/调度对 decode
  的干扰开始明显。这个现象以后用 vLLM 内部指标 / iteration details / trace 区分。
- **注意**：当前 `bench.py` 之前只输出了 p50/p99，**没有 p95**。Project 103 的验收是
  **50 并发下 TTFT P95 < 500ms**，目前不能判定是否达标（p50=263，p99=553，P95 在中间）。
  已给 bench.py 加上 p95 字段，下一步需要重跑 c=50 并保留 2 个重复。

### 1.3 配套 Prometheus 证据（窗口 2h）

- **Service 分布**：`increase(vllm:request_success_total[2h])`
  按 pod 是 **1092.4 / 976.5**，合计约 2069 个成功请求 → **52.8% / 47.2%**。
  两副本都在服务，偏差约 5.6%，不是单 Pod 粘住；HTTP keep-alive 下可以接受。
- **GPU 利用率峰值**：`max_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[2h])`
  两个 hostname 都是 **1.0 = 100%**，两卡都曾被压满（峰值，不是全程均值）。
- **等待队列峰值**：`max_over_time(vllm:num_requests_waiting[2h])`
  node1 **10**，node3 **11**；没有大规模排队积压。
- **KV cache 峰值**：`max_over_time(vllm:kv_cache_usage_perc[2h])`
  node1 **2.62%**，node3 **3.08%** → KV 远不是瓶颈（50 并发、128 output tokens）。

**解读**：50 并发时 GPU 峰值已跑满、队列只有 10–11、KV 只用了 3%，说明瓶颈不是显存容量，
更可能是算力/scheduler/小 batch 的 prefill、decode 调度。TTFT 的尾部要结合 queue time
和 trace 再判断。注意 [2h] 窗口包含了多次测试与 warmup，不是单次 c=50 的精确窗口。

- c=1 的 p99 只有 8 个样本，不能当统计结论。

### 1.4 c=50 重复验证（400 requests/run，含 p95）

| run | ok | TTFT p50 | TTFT p95 | TTFT p99 | TPOT p50 | TPOT p95 | ITL p99 | req/s | out tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| r1 | 400/400 | 266.7 ms | **597.5 ms** | 621.4 ms | 10.7 | 14.6 | 81.0 | 40.21 | 3137.2 |
| r2 | 400/400 | 228.4 | **492.0** | 1347.5 | 11.3 | 16.0 | 116.1 | 37.91 | 2958.6 |

- **一轮 P95 >500ms（597.5），一轮 P95 =492ms（勉强过）**。所以不能声称 50 并发下
  “TTFT P95 <500ms 稳定达标”。波动很大：p95 相差 105ms，p99 从 621→1348ms，
  output t/s 也有约 6% 的 run-to-run 差异（3137 vs 2959，baseline 3224）。
- 两个 run 的错误数都是 0，所以尾部延迟不是请求失败。
- 要区分是 **vLLM 内部排队/prefill** 还是 **Service 跨节点/Tailscale 网络** 导致的尾部：
  loadgen 在某个节点上，Service 会把它的一半请求转给另一个节点（节点间是 Tailscale）。
  下一步先做 per-pod 直连对照，再调 vLLM 参数，避免拿网络抖动当模型调参结果。

### 1.5 直连单 Pod 对照（排除网络因素）

- `loadgen` 所在节点：node1；vLLM Pod：node1 `10.42.0.74`、node3 `10.42.1.22`。
- node1→node3 的 Tailscale RTT：**3ms**。

| 目标 | conc | ok | TTFT p50 | TTFT p95 | TTFT p99 | TPOT p50 | out tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|
| 直连 node1（同节点） | 50 | 400/400 | 435.3ms | 817.9ms | 898.4ms | 14.7ms | 2454.6 |
| 直连 node3（跨节点） | 50 | 400/400 | 251.5ms | 776.0ms | 938.0ms | 16.5ms | 2105.6 |
| Service `llm-api` | 50 | 400/400 | 228–267ms | 492–598ms | 621–1348ms | 10.7–11.3ms | 2959–3137 |

**注意这不是同一个每卡负载**：Service c=50 会分到 2 个副本（约 25/副本），
直连某 Pod c=50 是 50 个流全压 **1 张 GPU**（相当于 Service c≈100），所以直连更慢是预期的，
不能拿它和 Service c=50 直接比较。两个直连对比的 p95 差 42ms，而节点间 RTT 只有 3ms，
**没有证据说明跨节点网络拖慢了 TTFT**；尾部主要还是单副本的调度/prefill/排队。
（本地 p50 反而比远程高、单卡吞吐本地反而高，节点 CPU/噪声差异也存在，不能从单次归因。）

## 2. 下一步（按顺序）

1. **E15-4 调参**：`--max-num-batched-tokens` 2048（当前默认）/ 4096 / 1024，单变量、每档
   2 次、Service c=50、unique prompt；重点看 TTFT p95 和 ITL p99。KV 只用了 3%，不用先调 KV 容量。
2. **E15-3**：1 vs 2 副本（相同总并发 / 相同每卡并发），等测量口径稳定后再做。
3. **Jaeger 的 OTel trace**：用 `time_in_queue/prefill/decode` 解释 TTFT 的尾部；
   trace 的 `llm_request` span 里已有这些属性。


## 3. E15-4：`max-num-batched-tokens=4096`（第一轮）

2026-12-31 02:40，在 node3 驱动重启恢复后，把 Deployment 的 args 加上
`--max-num-batched-tokens 4096`，两个副本重建后，Service c=50、400 请求 ×2：

| 配置 | run | TTFT p50 | TTFT p95 | TTFT p99 | TPOT p95 | ITL p99 | req/s | out tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2048（基线） | r1 | 266.7ms | 597.5ms | 621.4ms | 14.6ms | 81.0ms | 40.21 | 3137.2 |
| 2048（基线） | r2 | 228.4 | 492.0 | 1347.5 | 16.0 | 116.1 | 37.91 | 2958.6 |
| 4096 | r1 | 244.8 | **1459.7** | 2402.7 | 22.6 | 217.5 | 25.72 | 2006.7 |
| 4096 | r2 | 303.2 | 582.5 | 1108.1 | 25.1 | 232.0 | 36.06 | 2814.2 |

观察：

- 4096 的 TTFT 尾部/ITL/TPOT 都明显更差：p95 平均约 1021ms（2048≈545），
  ITL p99 从 81–116ms 变成 217–232ms，吞吐平均从 ~3048 降到 ~2410 output tok/s。
- 大 prefill 预算可能让较长的 prefill 占用 step，decode 被阻塞，ITL 尾部变长；
  这符合之前 `docs/08` 中 chunked prefill 预算的"更大 batch ↔ ITL 更差"的取舍。
- 但两次 4096 之间仍有很大方差，且测量发生在 node3 驱动重启之后；要确认因果，需要
  **A-B-A**：恢复 2048 再测，确认基线回来，再去测 1024 等其他档。

**下一步**：

```bash
# 把 args[9] 从 4096 改回 2048（先用 get deploy 确认 args 下标）
sudo k3s kubectl -n llm patch deployment vllm-single --type=json   -p '[{"op":"replace","path":"/spec/template/spec/containers/0/args/9","value":"2048"}]'
```
重建后重跑 c=50 ×2 作为 anchor（`bt2048_anchor_r1/r2.csv`）。若 P95 回到 ~500–600ms，
再把 args[9] 改成 1024，跑 c=50 ×2；最后在 2048/1024/4096 中选综合最好的一档。
