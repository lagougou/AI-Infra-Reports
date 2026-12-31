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

## 4. node3 驱动更新后的 2048 anchor（2026-12-31 02:40）

node3 因驱动 580.95.05→580.196.07 重启恢复后，先把参数从 4096 改回 2048，再跑 c=50、400 请求 ×2：

| run | ok | TTFT p50 | TTFT p95 | TTFT p99 | TPOT p50 | TPOT p95 | TPOT p99 | ITL p99 | req/s | out tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| anchor r1 | 400/400 | 270.4ms | **477.4ms** | 546.9ms | 10.7 | 12.9 | 13.6 | 80.9 | 42.97 | 3353.5 |
| anchor r2 | 400/400 | 260.0 | **413.4** | 471.8 | 10.8 | 12.9 | 13.8 | 80.2 | 44.79 | 3494.2 |

- 这次两轮 P95 都 <500ms（477.4、413.4），P99 为 546.9、471.8；吞吐比
  4096 的 2007–2814 高很多，也比更早的 2048 数据（3137/2959）高。
- 之前 2048 的 492–598ms 两轮和这轮 413–477ms 有明显 **session/环境漂移**：
  中间 node3 从 driver 580.95.05 更新到 580.196.07 并重启，因此不能把前后当成同一组
  baseline；但 **同为新 driver 的 4096（p95 582–1460，tok/s 2007–2814）vs 2048
  （p95 413–477，tok/s 3354–3494）** 的对比仍然支持 4096 更差。
- 目前能说：**在 node1+node3 都为 580.196.07、max-num-batched-tokens=2048 的这次 session 中，
  50 并发 400 请求的 TTFT P95 为 413–477ms**，达到 Project 103 的 P95<500ms 目标；
  但历史波动很大，不能只凭两轮就断言长期稳定。

下一步：继续测 1024 两轮（看是否更好）；然后 1 vs 2 副本 E15-3。若时间有限，
现在也可直接以 2048 为“当前最佳配置”，记录 1024 为可选。

## 5. E15-4：`max-num-batched-tokens=1024`（4096 / 2048 之后的第三档）

Service c=50、400 请求 ×2（node1/node3 都是 580.196.07；两个副本）：

| 配置 | run | TTFT p50 | TTFT p95 | TTFT p99 | TPOT p95 | ITL p95 | ITL p99 | req/s | out tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1024 | r1 | 207.6ms | **402.1ms** | 481.4ms | 12.8ms | 39.8ms | 46.0ms | 45.65 | 3562.5 |
| 1024 | r2 | 203.6 | **372.2** | 559.8 | 13.4 | 38.8 | 45.6 | 43.86 | 3423.8 |

与同一 driver/session 的 2048 anchor（p95 477.4 / 413.4；tok/s 3353.5 / 3494.2）
相比：

- **TTFT p95 平均约 387ms vs 445ms**（1024 更好），两轮都 <500ms；
- 吞吐略高（平均 3493 vs 3424 out tok/s，约 +2%），差异不大；
- TPOT p95 基本一样（12.8–13.4ms）；
- ITL p95：1024 为 39ms，2048 为 26ms（1024 的中间尾部更差）；
  ITL p99：1024 为 46ms，2048 为 80ms（1024 的最坏尾部更好）；
- 4096（较早两轮）p95 582–1460ms、tok/s 2007–2814——三档里最差。

### 当前结论

| 配置 | TTFT p95（当前 session 两轮） | 结论 |
|---|---|---|
| 1024 | 372–402ms | **当前最佳（TTFT P95 最好，吞吐与 2048 相当）** |
| 2048 | 413–477ms | 合格；但尾延迟略高 |
| 4096 | 582–1460ms | 明显退化，不用 |

> 注意：这是当前 session 的两轮；之前 2048 在不同 driver session 下有 492–598ms，
> 因此不能声称“绝对稳定”。以 1024 为当前最优，继续做 E15-3（1 vs 2 副本）。

## 6. E15-3 的操作计划（1 vs 2 副本）

1. 保持 `--max-num-batched-tokens=1024`，把 Deployment 缩到 `replicas=1`；
   等一个 Pod Ready 后，Service c=50、400 请求 ×2。
2. 可选：1 副本 c=25 与 2 副本 c=50 对照（相同每 GPU 并发）来比较“扩展效率”；
   同总并发（50）则主要看延迟代价。
3. 完成后 scale 回 2，确认两个副本都 Ready。

## 7. E15-3：1 vs 2 副本（1024）

保持 `--max-num-batched-tokens=1024`，把副本缩到 1：

| 配置 | TTFT p50 | TTFT p95 | TTFT p99 | TPOT p50 | ITL p99 | req/s | out tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 副本 c=50 r1 | 300.5ms | 701.5ms | 974.0ms | 16.1ms | 63.6ms | 31.93 | 2492.9 |
| 1 副本 c=50 r2 | 262.8 | 627.7 | 919.2 | 16.3 | 65.0 | 32.09 | 2505.0 |
| 1 副本 c=25 r1 | 225.3 | 338.2 | 405.5 | 11.3 | 45.1 | 22.81 | 1779.5 |
| 2 副本 c=50（§5） | 207.6 / 203.6 | **402.1 / 372.2** | 481.4 / 559.8 | 11.3 / 11.2 | 46.0 / 45.6 | 45.65 / 43.86 | 3562.5 / 3423.8 |

### 同总并发（50 流）

- 1 副本：平均 req/s≈32.0，out tok/s≈2499，TTFT p95≈665ms → **不满足 <500ms**
- 2 副本：平均 req/s≈44.8，out tok/s≈3493，TTFT p95≈387ms
- 增加 1 张 4090 后：吞吐 **+40%**，p95 **下降 42%**。注意总并发固定为 50 时 2 副本
  的每卡并发只有约 25，所以不能期望 2×。

### 同每 GPU 并发（1 副本 c=25 vs 2 副本 c=50，约 25/GPU）

- 1 副本 c=25：1779.5 out tok/s，22.81 req/s（每卡）
- 2 副本 c=50 分摊后：约 1746.6 out tok/s/卡，22.4 req/s/卡
- **按每卡计，扩展效率约 98%**（1 副本 25 流略高于 2 副本各 25 流的每卡吞吐；
  差异在 run-to-run 范围内）。
- p95：1 副本 c=25 为 338ms，2 副本 c=50 为 387ms；同每卡并发下 1 副本略好，
  说明多副本 Service 转发/调度有少量额外开销。

### 结论

- 要满足 50 并发 TTFT P95<500ms：**当前最佳是 `max-num-batched-tokens=1024` + 2 副本**
  （p95 372–402ms，吞吐 3.4–3.6k out tok/s）。
- 1 副本 c=50 的 p95 是 628–702ms，不达标；1 副本 c=25 的 p95 338ms 可以。
- 同每卡并发时横向扩展基本线性（约 98%），这是健康的结果。

## 8. 大负载：c=100、长 prompt（2026-12-31 14:47）

配置仍为 1024 + 2 副本 + tracing；`--concurrency 100 --requests-per-level 600
--max-tokens 256 --prompt-chars 2000 --unique-prompt`（`/tmp/big_c100.csv`）。

| 指标 | c=50（1024 基线） | c=100 大负载 |
|---|---:|---:|
| ok / err | 400 / 0 | 600 / 0 |
| prompt_tokens_avg | 434.8 | **1003.9** |
| completion_tokens 平均 | 78.1 | 76.4（提前 EOS，未到 256） |
| TTFT p50 | 194.7 ms | 295.5 ms |
| TTFT p95 | **370.9 ms** | **1631.5 ms** |
| TTFT p99 | 533.9 ms | 2385.7 ms |
| TPOT p50 | 11.2 ms | 30.3 ms |
| TPOT p95 | 12.7 ms | 37.3 ms |
| ITL p50 / p95 / p99 | 8.9 / 39.4 / 46.6 ms | 40.7 / 59.5 / 144.9 ms |
| e2e p50 / p95 | 1075.1 / 1227.9 ms | 2694.6 / 4034.3 ms |
| req/s | 44.26 | 34.3 |
| out tok/s | 3456.6 | 2619.9 |
| input tok/s | 19244.2 | 34436.7 |

- c=100 + 1004 token prompt 让 input tok/s 提到约 34.4k，但 **output tok/s 反而 −24%**，
  TTFT p95 从 371ms 升到 **1.63s**，TTFT p99 2.39s，ITL p99 145ms。
  说明这个工作点已经明显过载（队列无法消化），`c=50` 是更合适的 SLO 工作点。
- completion_tokens 平均只有 76，说明很多请求在 256 上限之前遇到 EOS；
  “长 prompt”比“长输出”更明显（prompt 平均从 435 → 1004）。
- GPU 资源证据（Grafana 截图）：GPU util 峰值 100%，power ~450W，
  temperature 峰值 ~60°C；GPU memory 22.8GiB used 是 vLLM 预分配池，不是泄漏。
- **CPU / 主机内存不是瓶颈**：Node CPU 在压测期间仍 <约 10%；Node memory 约 10%，
  基本平稳；vLLM Pod CPU 峰值约 **0.11 cores**；Pod working set ~2.8GiB，平稳。
  这个 3B / 4090 的负载是 GPU-bound（队列/解码调度），不是 CPU 或 host memory bound。
  注意 CPU 面板是 `rate(...[5m])`，短时峰值会被平滑，但离 100% 仍很远。
- KV cache 面板在 **load 结束后的 14:48 显示 0**，属于 gauge 瞬时值正常回落；
  窗口最大使用率需用 `max_over_time(vllm:kv_cache_usage_perc[30m])` 再确认。
  CPU/内存截图时间轴为 25 分钟，17s 的短负载在较长面板上也会被采样/平滑得很不明显。

### 8.1 KV cache 峰值确认（`max_over_time[30m]`）

30m 窗口的 `max_over_time(vllm:kv_cache_usage_perc[30m])` 返回 4 条 series：

- 旧 ReplicaSet `77c6cd9cb4` 的两个 Pod：`0`
- 当前 ReplicaSet `77f5f75bb9` 的两个 Pod：
  - `...gmbp2`（node3, 10.42.1.65）：**0.0986 = 9.86%**
  - `...mgvvz`（node1, 10.42.0.105）：**0.1319 = 13.19%**

所以 screenshot 里的 0 是历史 Pod 的 series / idle 后瞬时值；真正的当前 Pod 在 c=100 大负载
期间 KV 峰值是 **9.9% / 13.2%**。相比 c=50 的 2.6–3.1% 明显上升了约 4 倍，但仍然远低于 100%，
**KV cache 仍不是瓶颈**。之前的“0”不表示指标缺失。

已把 KV 面板的 legend 改成 `{{pod}}`，避免历史 Pod 和当前 Pod 的同名线混淆。

### 8.2 c=100 的队列/运行峰值（30m max）

按 `max_over_time(...[30m])` 的返回（旧 ReplicaSet `77c6...` 两个 Pod 都是 0，应忽略：

- `vllm:num_requests_waiting` 峰值：当前 Pod `gmbp2`(node3) **1**、`mgvvz`(node1) **33**
- `vllm:num_requests_running` 峰值：`gmbp2` **43**、`mgvvz` **56**（合计 99）

说明：c=100 时确实最多约 99 个请求同时 running；`waiting` 峰值合计约 34（两个 Pod 的
最大值不一定发生在同一时刻，不能直接相加当成同时队列）。低并发 c=50 时的 waiting 峰值
只有 10/11，c=100 时明显出现排队，这与 TTFT p95 1.63s 对得上。
`waiting` 的 per-Pod 峰值分布不均（33 vs 1）可能来自采样时刻/连接分布，需要按时间序列
再看，不能凭两个 max 判断负载不均衡。
