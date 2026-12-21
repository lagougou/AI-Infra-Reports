# 可观测性监控栈（Prometheus + Grafana + Alertmanager）

目标：**让推理服务的性能与可靠性可见**——指标、面板、SLO 告警，以及一次真实的“压测触发告警”演练。

## 架构

```
                        ┌──────────────────────────────┐
                        │  Grafana :3000               │
                        │  LLM Inference Overview      │
                        └──────────────┬───────────────┘
                                       │ 查询
┌──────────┐   /metrics :8000  ┌────────▼──────────┐
│  vLLM    ├──────────────────►│  Prometheus :9090 │──► 告警规则
│  服务    │                   └────────┬──────────┘
└──────────┘                            │ 告警
┌──────────┐   :9101          ┌────────▼──────────┐   webhook  ┌────────────┐
│ GPU      ├──────────────────►│  Alertmanager     │──────────►│ :5001      │
│ exporter │ (nvidia-smi)      │  :9093            │           │ webhook    │
└──────────┘                   └───────────────────┘           └────────────┘
```

| 组件 | 端口 | 说明 |
|---|---|---|
| vLLM | 8000 | 自带 Prometheus 指标（`/metrics`） |
| GPU exporter | 9101 | 本目录 `gpu_exporter.py`，用 nvidia-smi 采样 |
| Prometheus | 9090 | 抓取 + 规则计算 |
| Alertmanager | 9093 | 告警路由 |
| Grafana | 3000 | 面板（admin / admin） |
| webhook | 5001 | 接收告警并写 `alert.log` |

## 部署（在 AutoDL 实例上执行）

先把仓库的 `monitoring/` 目录传到服务器，然后：

```bash
scp -P <端口> -r monitoring root@<host>:/root/autodl-tmp/

# 服务器上
cd /root/autodl-tmp/monitoring
bash install.sh
```

安装脚本会下载 Prometheus / Alertmanager / Grafana 的静态二进制并启动五个进程。
默认版本：**Prometheus 3.17.0 / Alertmanager 0.35.1 / Grafana 11.3.0**。

**下载源（按顺序自动回退）**：

| 组件 | 源 |
|---|---|
| Prometheus | 南京大学镜像 → 清华镜像 → GitHub |
| Alertmanager | 南京大学镜像 → GitHub |
| Grafana | Grafana 官方 `dl.grafana.com` → 华为云镜像（enterprise 构建，功能兼容） |

- 国内镜像只保留 `LatestRelease`。如果手动把版本改旧，镜像会 404 并自动回退 GitHub。
- Grafana 官方源慢时可 `GRAFANA_MIRROR=huawei bash install.sh`（走华为云）。
- 仍要用 GitHub 时，先 `source /etc/network_turbo`（AutoDL 学术加速）再重跑。
- 实在下载不动：在本地把三个 tgz 下好，scp 到服务器的 `/tmp/`，然后手动解压到
  `bin/` 与 `grafana-app/`（脚本检测到二进制已存在会跳过下载）。

## 访问

AutoDL 的 3000/9090 端口默认不对外，用 SSH 端口转发最省事：

```bash
ssh -N -p <AutoDL端口> root@<AutoDL主机> \
    -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 -L 9093:127.0.0.1:9093
```

然后本地打开：

- Grafana：<http://localhost:3000>（admin / admin）
- Prometheus：<http://localhost:9090>
- Alertmanager：<http://localhost:9093>

## 先核对指标名（重要）

告警规则与面板依赖 vLLM 的指标名，不同版本可能有差异。先看一眼：

```bash
curl -s http://127.0.0.1:8000/metrics | grep -E '^vllm:' | cut -d'{' -f1 | sort -u
```

本仓库使用的指标：

| 指标 | 用途 |
|---|---|
| `vllm:request_success_total` | QPS |
| `vllm:generation_tokens_total` | 输出 tokens/s |
| `vllm:num_requests_running` / `vllm:num_requests_waiting` | 运行/排队请求数 |
| `vllm:kv_cache_usage_perc` | KV cache 使用率 |
| `vllm:time_to_first_token_seconds` | TTFT 直方图 |
| `vllm:request_time_per_output_token_seconds` | 每请求平均 TPOT 直方图 |
| `vllm:inter_token_latency_seconds` | 逐 token 间隔（ITL）直方图 |
| `vllm:num_preemptions_total` | 抢占次数 |
| `vllm:prefix_cache_hits_total` / `vllm:prefix_cache_queries_total` | 前缀缓存命中率 |
| `vllm:request_queue_time_seconds` | 排队时间直方图 |
| `vllm:request_prefill_time_seconds` / `vllm:request_decode_time_seconds` | prefill/decode 拆分 |
| `vllm:e2e_request_latency_seconds` | E2E 直方图 |

如果名称对不上，改 `alert_rules.yml` 与 `grafana/dashboards/llm-overview.json`（用 `make_dashboard.py` 重新生成更省事），然后：

```bash
curl -X POST http://127.0.0.1:9090/-/reload   # 热加载规则
```

## 面板内容

Grafana 会自动加载 `LLM Inference Overview`（uid `llm-inference-overview`），12 个面板：

- **Request rate (QPS)** / **Output tokens/s**
- **Requests: running / waiting**（排队增长是容量不足的早期信号）
- **KV cache usage**
- **TTFT p50/p99**、**TPOT p50/p99**、**ITL p50/p99**、**E2E p50/p99**
- **Queue time**、**Prefill/Decode time**（把 TTFT 拆开看）
- **Prefix cache hit rate**、**Preemptions/s**、**Prompt tokens/s**
- **GPU utilization**、**GPU memory**、**GPU power**、**GPU temperature**、**SM clock**

## 告警规则

| 告警 | 表达式 | 阈值 | 级别 |
|---|---|---|---|
| TTFT_P99_High | `histogram_quantile(0.99, ...time_to_first_token...)` | > 500ms 持续 1m | warning |
| TPOT_P99_High | `histogram_quantile(0.99, ...request_time_per_output_token...)` | > 30ms 持续 1m | warning |
| ITL_P99_High | `histogram_quantile(0.99, ...inter_token_latency...)` | > 50ms 持续 1m | warning |
| RequestQueueHigh | `sum(vllm:num_requests_waiting)` | > 16 持续 1m | warning |
| KVCacheHigh | `vllm:kv_cache_usage_perc` | > 90% 持续 1m | warning |
| PreemptionDetected | `increase(vllm:num_preemptions_total[5m])` | > 10 次 | warning |
| VLLMDown | `up{job="vllm"} == 0` | 30s | critical |
| GPUExporterDown | `up{job="gpu"} == 0` | 30s | warning |

## 演练：让告警真的响一次

用你已有的压测脚本，把 TTFT P99 顶过 500ms（唯一 prompt、高并发最有效）：

```bash
# 终端 A：盯告警日志
tail -f /root/autodl-tmp/monitoring/alert.log

# 终端 B：持续压 4 轮（每轮约 20s，合计 >1 分钟，满足 for: 1m）
bash drill.sh
```

> 单次压测只有十几二十秒，而告警规则要求条件持续 1 分钟；所以演练需要连续多轮。
> 正式环境的 SLO 判定窗口通常还会更长（1–5 分钟），这里保留 1m 是为了贴近常见配置。

**预期流程**（约 1–3 分钟）：

1. Grafana 上 TTFT p99 曲线抬升，超过 500ms
2. Prometheus Alerts 页面 `TTFT_P99_High` 变红（先 pending，`for: 1m` 后 firing）
3. Alertmanager 收到告警 → 转发 webhook → `alert.log` 出现 `[ttft] firing`
4. 压测结束后约 1 分钟，`resolved` 也写入日志

也可以手动验证 webhook：

```bash
curl -s -X POST http://127.0.0.1:5001/alert \
  -H 'Content-Type: application/json' \
  -d '{"status":"firing","alerts":[{"labels":{"alertname":"ManualTest"},"annotations":{"summary":"test"}}]}'
```

## 排障

| 现象 | 检查 |
|---|---|
| 面板全空 | `curl localhost:8000/metrics \| grep vllm:` 看指标名；Prometheus Targets 是否 UP |
| Grafana 打不开 | `tail logs/grafana.log`；换端口 `-L 13000:127.0.0.1:3000` |
| 没有告警 | Alertmanager 是否收到：`curl -s localhost:9093/api/v2/alerts`；`logs/alertmanager.log` |
| Prometheus 起不来 | 端口占用 / 规则语法：`bin/promtool check rules alert_rules.yml` |
| 下载失败 | `source /etc/network_turbo` 后重跑 `install.sh` |

## 停止

```bash
bash stop.sh        # 只停监控，不动 vLLM
```
