# 10 · Prefix Caching 的严格 A/B：同一 prompt，只切开关

> 之前的"共享 prompt vs 唯一 prompt"是间接证据。这篇是**同一共享 prompt**、只切
> `--no-enable-prefix-caching` 的开关级 A/B，用来回答：那 3 倍差距是不是 prefix caching 造成的？

## 0. 结论

在相同 prompt、相同并发（192）、相同模型（Qwen2.5-3B FP16）下，**开启 prefix caching** 相比关闭：

| 指标 | on | off | 差异 |
|---|---|---|---|
| 吞吐（tokens/s） | **9446** | **2914** | **3.24×** |
| req/s | 120.0 | 37.3 | 3.21× |
| TTFT p50 | 353 ms | 891 ms | 2.52× |
| TTFT p99 | 702 ms | 4102 ms | 5.84× |
| TPOT p50 | 15.0 ms | 54.4 ms | 3.62× |
| TPOT p99 | 18.1 ms | 62.6 ms | 3.46× |
| E2E p50 | 1580 ms | 5104 ms | 3.23× |
| ITL p99 | 53.5 ms | 303.1 ms | 5.67× |
| prefix cache 命中率 | **97.99%**（319,904 / 326,480） | 0 | — |
| 成本（1.88 元/h） | ~0.055 元/M | ~0.179 元/M | 3.24× |

**结论：3 倍差距确实来自 prefix caching。** 关闭后，吞吐/延迟回到之前"唯一 prompt"的水平（2914 vs 2834 t/s）。

## 1. 方法

| 项 | 值 |
|---|---|
| 模型 / 框架 | Qwen2.5-3B-Instruct FP16 / vLLM 0.26.0，RTX 4090D 24GB |
| prompt | **共享 prompt**（同一段 800 字符，无随机前缀）；`prompt_tokens_avg = 424` |
| 并发 / 请求数 | c=192；每轮 768 请求 |
| 输出 | `max_tokens=128`，平均约 78.7 token |
| 重复 | 2 次，按 on → off 交替（降低时间漂移影响） |
| 开关 | on=默认；off=`--no-enable-prefix-caching` |
| 验证 | 每臂使用唯一 served name（`Qwen2.5-3B-pc-on` / `-pc-off`），`/v1/models` 确认后再压测 |
| 其他 | `max_model_len=8192`；default `max_num_batched_tokens`（未额外指定） |

脚本：`scripts/run_prefix_cache_ab.sh`。执行后每个请求的 `POST /v1/chat/completions` 计数、CSV 全部成功（768/768）。

**指标证据**（每轮压测结束后从 `/metrics` 读取，累计计数器）：

```
on  : prefix_cache_queries_total = 326,480
      prefix_cache_hits_total    = 319,904
      → hit rate = 97.99%
off : prefix_cache_queries_total = 0
      prefix_cache_hits_total    = 0
```

> 不是 100% 命中的原因：block 粒度、首请求冷启动、每个请求末尾 block 需要重算取 logits。
> 97.99% 已经非常接近满命中。

## 2. 结果解读

- **吞吐 3.24×**：on 时，第一个请求把 prompt 的 KV 填进 prefix cache 后，后续请求直接复用前缀 KV，
  prompt 的 prefill 几乎被跳过，GPU 主要在 decode；off 时每个请求都要完整 prefill，prefill 算力
  成为瓶颈（input token/s 50.9k vs 15.8k，即请求完成速率差 3.2 倍）。
- **TTFT p99 5.84×**：off 时长 prompt 被 chunked prefill 分摊，请求排队、等待 prefill 完成。
- **TPOT p50 3.62× / ITL p99 5.67×**：on 时 decode 不被大 prefill 打断；off 时 prefill/decode 干扰让
  token 间隔被大幅拉长。
- **成本** 从 0.179 元/M 降到 0.055 元/M（3.24×），与吞吐比一致。

与之前"共享 vs 唯一 prompt"对比（见 `03-capacity-report.md` §4）：

| | 之前共享 prompt | 之前唯一 prompt | 本次 on | 本次 off |
|---|---|---|---|---|
| 吞吐 tokens/s | 8955 | 2834 | 9446 | 2914 |

差异在 2–5% 内（环境/输出长度/时间漂移），方向一致——**开关级 A/B 与 prompt 分布对比互相验证**。

## 3. 局限

- **这是上界**：所有请求 prompt 完全相同（100% 共享前缀），真实业务通常只是共享 system prompt，
  命中率会低于 98%，收益介于两者之间。可用 `hit_rate × prompt 前綴可复用比例` 估算。
- 只测了 Qwen2.5-3B FP16、单卡 4090D、c=192；AWQ / 更大并发 / 真实流量未测。
- 2 次重复；差异远超噪声（on 两次 9430/9463，off 2913/2915），但严格结论仍需更多样本。
- 每轮的 `kv_cache_usage_perc` 都是压测结束后抓的（已降为 0），没拿到压测中的 KV 使用率；
  若要比较 KV 用量，需要在压测中抓取或看 Grafana 历史。
- prefix caching 只减少重复的 prefill，不改变模型输出质量，也不减少 decode 成本。

## 4. 复现

```bash
# 本地
scp -P <端口> scripts/run_prefix_cache_ab.sh root@<host>:/root/autodl-tmp/scripts/

# 服务器（先停监控，避免重启时触发 VLLMDown 告警）
bash /root/autodl-tmp/monitoring/stop.sh

cd /root/autodl-tmp/scripts
REPEATS=2 bash run_prefix_cache_ab.sh

bash /root/autodl-tmp/monitoring/install.sh
```

脚本会：
- 每轮按 `on → off` 重启 vLLM（每臂唯一 served name 校验）
- 跑共享 prompt（**不加 `--unique-prompt`**）、c=192、max_tokens=128
- 每轮抓 `/metrics` 到 `pc_{on,off}_rep*.metrics.txt`
- 结束时恢复默认 vLLM

输出目录：`/root/autodl-tmp/runs/prefix_cache_ab/`

原始数据：[`data/prefix_cache_ab/`](../data/prefix_cache_ab/)；汇总：
[`data/prefix_cache_ab_summary.csv`](../data/prefix_cache_ab_summary.csv)。

## 5. 一句话

> **同一 prompt、只关掉 prefix caching：吞吐 9446 → 2914 t/s（−69%），TTFT p99 702 → 4102 ms，TPOT p50 15 → 54 ms，prefix cache 命中率 98% → 0。**
> 这是之前"共享 vs 唯一 prompt 3 倍差距"的因果确认实验。
