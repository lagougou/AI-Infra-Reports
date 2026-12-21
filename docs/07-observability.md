# 07 · 可观测性与 SLO 告警演练

> 目标：让推理服务的性能与可靠性**可见**——指标、面板、告警，并跑通一次真实的"压测触发告警 → resolved"闭环。
> 部署与操作细节见 [`monitoring/README.md`](../monitoring/README.md)。

## 1. 架构

```
                       ┌──────────────────────────────────────────────┐
                       │              Grafana :3000                   │
                       │      LLM Inference Overview (18 panels)      │
                       └──────────────────────┬───────────────────────┘
                                              │ PromQL
                    ┌─────────────────────────▼────────────────────────┐
                    │            Prometheus :9090                      │
                    │  scrape: vllm(8000) / gpu(9101) / self(9090)     │
                    └───────┬───────────────────────────────┬──────────┘
                            │ 告警规则                       │ 指标
             ┌──────────────▼─────────────┐      ┌───────────▼───────────┐
             │     Alertmanager :9093     │      │  vLLM :8000/metrics   │
             └──────────────┬─────────────┘      └───────────▲───────────┘
                            │ webhook                        │ /metrics
             ┌──────────────▼─────────────┐      ┌───────────┴───────────┐
             │  webhook :5001             │      │  GPU exporter :9101   │
             │  → alert.log               │      │  (nvidia-smi 采样)    │
             └────────────────────────────┘      └───────────────────────┘
```

| 组件 | 版本 | 端口 |
|---|---|---|
| vLLM | 0.26.0 | 8000（自带 Prometheus 指标） |
| GPU exporter | 本项目 `gpu_exporter.py` | 9101 |
| Prometheus | 3.17.0 | 9090 |
| Alertmanager | 0.35.1 | 9093 |
| Grafana | 11.3.0 | 3000 |
| webhook 接收器 | 本项目 `webhook_receiver.py` | 5001 |

GPU exporter 用 pip 环境里的 `prometheus_client` + `nvidia-smi` 采样，
不依赖 dcgm-exporter / Docker（AutoDL 容器里更省事）。

## 2. 采集的指标

先核对过 vLLM 0.26 实际暴露的 96 个 `vllm:*` 指标名。**注意版本差异**：

| 用途 | 指标 |
|---|---|
| QPS | `vllm:request_success_total` |
| 输出/输入 token 速率 | `vllm:generation_tokens_total`、`vllm:prompt_tokens_total` |
| 并发 | `vllm:num_requests_running`、`vllm:num_requests_waiting` |
| KV 压力 | `vllm:kv_cache_usage_perc`、`vllm:num_preemptions_total` |
| 前缀缓存 | `vllm:prefix_cache_hits_total`、`vllm:prefix_cache_queries_total` |
| TTFT | `vllm:time_to_first_token_seconds` |
| **TPOT** | `vllm:request_time_per_output_token_seconds`（0.26 里**没有** `time_per_output_token_seconds`） |
| **ITL** | `vllm:inter_token_latency_seconds` |
| E2E | `vllm:e2e_request_latency_seconds` |
| 排队 / prefill / decode | `vllm:request_queue_time_seconds`、`request_prefill_time_seconds`、`request_decode_time_seconds` |

> 教训：**先 `curl /metrics | grep '^vllm:'` 核对指标名，再写面板和规则**。
> 不同版本的名字会变；名字写错时面板只是"空"，告警只是"不响"，不会报错，很难发现。

## 3. 面板（18 个）

`LLM Inference Overview`（uid `llm-inference-overview`），由 provisioning 自动加载：

- 吞吐：QPS、Output tokens/s、Prompt tokens/s
- 并发：Requests running / waiting
- 资源：KV cache usage、Preemptions/s、Prefix cache hit rate
- 延迟：TTFT p50/p99、TPOT p50/p99、ITL p50/p99、E2E p50/p99
- 拆解：Queue time、Prefill / Decode time
- GPU：utilization、memory、power、temperature、SM clock

延迟类面板全部用直方图：`histogram_quantile(0.99, sum by (le) (rate(..._bucket[1m])))`。

## 4. 告警规则

| 告警 | 阈值 | `for` | 级别 | 依据 |
|---|---|---|---|---|
| TTFT_P99_High | > 500 ms | 1m | warning | 共享 prompt 下 c=96 为 367ms、c=128 为 503ms；500ms 是延迟 SLO 的合理分界 |
| TPOT_P99_High | > 30 ms | 1m | warning | 共享 prompt c=192 p99 仅 15.8ms；唯一 prompt c=192 约 64ms。30ms ≈ 正常值 2 倍 |
| ITL_P99_High | > 50 ms | 1m | warning | 捕捉 prefill 抢占造成的逐 token 毛刺（drill 中 ~150ms） |
| RequestQueueHigh | waiting > 16 | 1m | warning | 排队是吞吐饱和的早期信号 |
| KVCacheHigh | > 90% | 1m | warning | 接近容量上限时 vLLM 会抢占重算 |
| PreemptionDetected | 5m 内 > 10 次 | 1m | warning | KV 压力/过载 |
| VLLMDown | `up{job="vllm"} == 0` | 30s | critical | 可用性 |
| GPUExporterDown | `up{job="gpu"} == 0` | 30s | warning | 采集侧可用性 |

> 这些是**演示级阈值**，真实生产应按 SLO 与误差预算标定。

## 5. 演练：压测触发告警

`drill.sh` 连续跑 4 轮唯一 prompt 压测（并发 192、max_tokens 128），合计 >1 分钟，满足 `for: 1m`：

```bash
# 终端 A
tail -f /root/autodl-tmp/monitoring/alert.log

# 终端 B
bash /root/autodl-tmp/monitoring/drill.sh
```

实际告警日志（完整生命周期）：

```
[2026-12-22 00:06:49] status=firing alerts=1
  - ManualTest [?] test

[2026-12-22 00:13:52] status=firing alerts=3
  - ITL_P99_High [firing] 逐 token 间隔 P99 偏高
  - TPOT_P99_High [firing] TPOT P99 超 SLO
  - TTFT_P99_High [firing] TTFT P99 超 SLO

[2026-12-22 00:15:22] status=resolved alerts=3
  - ITL_P99_High [resolved] 逐 token 间隔 P99 偏高
  - TPOT_P99_High [resolved] TPOT P99 超 SLO
  - TTFT_P99_High [resolved] TTFT P99 超 SLO
```

（第一条 `ManualTest` 是手动 `curl` 验证 webhook 的测试；firing 到 resolved 约 90 秒。）

![告警日志](img/alert-log.jpg)

### drill 期间面板读数

![drill 延迟面板](img/drill-dashboard.jpg)
![drill 吞吐面板](img/drill-throughput.jpg)
![drill GPU 面板](img/drill-gpu.jpg)

除了延迟之外，吞吐与资源侧的数据也完整对上了（4 轮唯一 prompt、并发 192）：

| 指标 | drill 期间 |
|---|---|
| QPS | 峰值 ~35 req/s |
| Output tokens/s | 峰值 ~2.4k |
| Prompt tokens/s | 峰值 ~15k |
| Running / Waiting | running ~180；waiting 尖峰 ~130 |
| KV cache usage | ~10–15% |
| Preemptions | 0 |
| GPU memory / power / temp / clock | 23.4 / 24 GiB；~330W；~60°C；2.5GHz |

| 指标 | drill 期间 | 对标之前基准 |
|---|---|---|
| TTFT p99 | ~4.8–5 s | 唯一 prompt、c=192 基准为 4.3 s |
| TTFT p50 | ~1 s | 基准 1.07 s |
| TPOT p99 | ~70–90 ms | 基准 p50 54 ms |
| ITL p99 | ~150 ms | — |
| E2E p99 | ~10 s | — |
| Queue time p99 | ~5 s | **TTFT 的主要成分是排队** |
| Prefix cache hit | ~4%（峰值 7%） | 唯一 prompt 几乎不命中，符合预期 |
| GPU utilization | ~100%（4 段平台，对应 4 轮） | 说明压测确实把 GPU 打满 |
| GPU power / clock | 明显抬升 | 与 100% 利用率一致 |

**三条规则同时触发是合理的**：唯一 prompt 高并发时 prefill 抢占 decode，
TTFT / TPOT / ITL 会一起恶化——正好对应前面压测定位的瓶颈。

## 6. 排障经验

1. **指标名对不上**：0.26 没有 `vllm:time_per_output_token_seconds`，只有
   `request_time_per_output_token_seconds` 与 `inter_token_latency_seconds`。
   改完后与 96 个实际指标名逐一比对，无遗漏。
2. **下载慢**：GitHub / Grafana 官方 CDN 在国内服务器只有几十 KB/s。
   改用国内镜像：Prometheus/Alertmanager 走南京大学镜像，Grafana 走华为云镜像
   （Huawei 只有 enterprise 构建，OSS 功能免费可用）。另外 AutoDL 可 `source /etc/network_turbo` 加速 GitHub。
3. **`alert.log` 一开始不存在**：webhook receiver 只在收到第一条告警时才创建文件；
   演练前 `touch alert.log` 或直接等第一条告警。
4. **GPU utilization 短暂为 0**：首轮 smoke 压测只持续约 1.5s，GPU exporter 每 2s 采样一次，漏掉了；
   drill（80s）期间稳定在 ~100%。不是 exporter 的问题。
5. **短突发被 1m 窗口稀释**：面板用 `rate(...[1m])`，1.5s 的 128 请求突发会显示成 ~2 req/s
   （128/60）；持续压测时才是真实速率。
6. **localhost 健康检查被代理影响**：`source /etc/network_turbo` 后 curl localhost 也可能走代理；
   install.sh 的健康检查加了 `--noproxy '*'`。

## 7. 复现

```bash
# 本地
scp -P <端口> -r monitoring root@<host>:/root/autodl-tmp/

# 服务器
cd /root/autodl-tmp/monitoring
bash install.sh
# SSH 隧道后打开 Grafana http://localhost:3000 (admin/admin)

# 演练
touch alert.log
tail -f alert.log        # 终端 A
bash drill.sh            # 终端 B
```

## 8. 局限与下一步

- 当前告警只到本地 webhook/日志，可接飞书/钉钉/邮件（改 `alertmanager.yml` receiver 即可）
- 没有 node_exporter：CPU/内存/磁盘未纳入监控
- 面板用 1m rate，短突发会被稀释；可加 `[30s]`/`irate` 视图
- 阈值为演示值，生产应按 SLO 与 error budget 标定
- 可加 recording rules、多模型 label、成本指标（tokens × 单价）
