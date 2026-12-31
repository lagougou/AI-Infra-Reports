# AI-Infra-Reports

> 单卡 RTX 4090D 上的大模型推理容量实验：吞吐、延迟、成本、量化，以及 Prometheus/Grafana 可观测性与告警演练；全部带原始数据与脚本。

这个仓库记录了一次完整的 LLM 推理服务性能评估过程，目标是回答 LLM SRE / AI Infra 场景里的几个核心问题：

- 一张卡能扛多少并发？**拐点**在哪？
- 给定 SLO，**最优并发**是多少？
- 实际 **成本**是多少？**量化**值不值？
- 压测结果为什么**不可信**？怎么让它可信？
- 服务跑起来之后，**怎么看见它在发生什么**？SLO 被打破时怎么告警？

## 结论速览

| 指标 | 结果 |
|---|---|
| 模型 / 框架 | Qwen2.5-3B-Instruct（FP16 / AWQ）/ vLLM 0.26.0 |
| 硬件 | RTX 4090D 24GB ×1，15 vCPU，80GB 内存 |
| 共享 prompt 吞吐平台 | ~9k output tokens/s |
| 吞吐拐点 | 并发 128–192 |
| 唯一 prompt 吞吐 | ~2.8k tokens/s（**降 3.1 倍**） |
| 瓶颈 | 共享 prompt：decode 显存带宽；唯一 prompt：prefill 算力 |
| AWQ 4bit | 吞吐基本不变，**KV 容量 +25%**（8K 并发 55x → 69x），质量 15/20 vs 16/20（无显著退化） |
| 成本 | 0.058 元（共享 prompt）~ 0.201 元（唯一 prompt）/ 百万输出 token |
| 关键教训 | 同一张卡、同一个模型，**只改 prompt 分布，吞吐与成本差 3 倍** |
| 可观测性 | Prometheus 3.17 + Grafana 11.3 + Alertmanager 0.35；18 个面板；压测演练触发 TTFT/TPOT/ITL 三条告警并正常 resolved |
| 调度预算 | `max_num_batched_tokens` 512→8192：吞吐 2369→3010 t/s（+27%），TTFT p99 5729→3854 ms，ITL p99 99→377 ms；加密确认 ITL p50 在 1664→2048 是过渡带（79→35→18 ms）、不是单点跳变；**无单一最优** |
| prefix caching A/B | 同一共享 prompt、只关开关：吞吐 9446→2914 t/s（−69%），TTFT p99 702→4102 ms（5.84×），prefix cache 命中率 98%→0 |

## 实验过程

| 步骤 | 做了什么 | 关键发现 | 文档 |
|---|---|---|---|
| 0 | 环境搭建 | 踩了 5 个 CUDA 版本坑，最终固化版本矩阵 | [01-environment.md](docs/01-environment.md) |
| 1 | 并发扫描（共享 prompt） | 吞吐平台约 9k；拐点 128–192；GPU 利用率 100%、功耗 411W | [03-capacity-report.md](docs/03-capacity-report.md) |
| 2 | 重复测量（3 次） | 单次可能差 8%，重复后波动 0.4–2.2% | 同上 §3.3 |
| 3 | `max_num_seqs=512` 验证 | 256 并发吞吐未回升 → 不是调度上限 | 同上 §3.2 |
| 4 | 唯一 prompt（击穿前缀缓存） | 吞吐降 3.1 倍，瓶颈转为 prefill 算力 | 同上 §4 |
| 5 | AWQ 4bit 评估 | 吞吐无收益，容量 +25% | [04-quantization-report.md](docs/04-quantization-report.md) |
| 6 | 质量对比（20 题） | FP16 15/20，AWQ 16/20，错误同源 | [05-quality-eval.md](docs/05-quality-eval.md) |
| 7 | 可观测性与告警演练 | 18 个面板；唯一 prompt 高并发触发 TTFT/TPOT/ITL 3 条告警，90s 后 resolved | [07-observability.md](docs/07-observability.md) |
| 8 | chunked prefill 预算扫描（粗扫 + 细扫 + 加密 + 迭代级） | 512→8192：吞吐 +27%、TTFT p99 −33%、ITL p99 99→377ms；ITL p50 在 1664→2048 为过渡带（79→35→18 ms）；按 token 加权的 pure-decode 占比 44.4→55.1% | [08-scheduling.md](docs/08-scheduling.md) |
| 9 | prefix caching 严格 A/B | 同 prompt 开关级验证：吞吐 3.24×、TTFT p99 5.84×、TPOT p50 3.62×；命中率 98%→0 | [10-prefix-cache-ab.md](docs/10-prefix-cache-ab.md) |

详细指标定义、实验设计与测量陷阱见 [02-benchmark-protocol.md](docs/02-benchmark-protocol.md)；
全部原始数据、重复次数与版本矩阵见 [06-results-log.md](docs/06-results-log.md)。

**vLLM 原理补课**：6 周循序渐进计划见 [09-vllm-learning-plan.md](docs/09-vllm-learning-plan.md)，
第 1 周笔记模板见 [09-01-architecture.md](docs/09-01-architecture.md)。

**外部课程评估**：`ai-infra-curriculum/ai-infra-engineer-learning` 的评估与裁剪路线见
[11-external-curriculum-review.md](docs/11-external-curriculum-review.md)。

**K8s 多卡实验**：三层路线（KWOK 模拟 → 单 GPU 真集群 → 多节点）与操作清单见
[12-kubernetes-gpu-lab.md](docs/12-kubernetes-gpu-lab.md)，模拟用 manifests 在 `k8s/multigpu-sim/`；
云 GPU 价格对比见 [13-cloud-gpu-pricing.md](docs/13-cloud-gpu-pricing.md)；
**真实 2 节点实验**（Vast.ai 2×4090 → Tailscale → K3s → GPU Operator → vLLM → Service）见
[14-real-k8s-gpu-cluster.md](docs/14-real-k8s-gpu-cluster.md)。
**可观测性与调优实验计划**（指标、对照实验矩阵）见
[15-k8s-observability-tuning.md](docs/15-k8s-observability-tuning.md)。
**Project 103 差距分析**：按外部 curriculum 的 LLM Deployment 项目逐项对照，见
[16-project-103-gap-analysis.md](docs/16-project-103-gap-analysis.md)。
**K8s 基线压测**：2 副本 vLLM 的并发扫描结果见
[17-k8s-baseline-loadtest.md](docs/17-k8s-baseline-loadtest.md)。
**OTel / Jaeger tracing**：第一条 `vllm-single llm_request` trace 的拆解和
高并发下的统计方法见 [18-k8s-vllm-tracing.md](docs/18-k8s-vllm-tracing.md)。
**K8s SRE 实验总结**：最终配置、SLO 结论和踩坑总汇见
[19-k8s-sre-summary.md](docs/19-k8s-sre-summary.md)。
**KEDA 队列扩缩容试验**：第一轮扩缩容时间线和冷启动问题见
[20-keda-autoscaling.md](docs/20-keda-autoscaling.md)。
**Helm chart**：K8s 部署已封装为 `k8s/charts/vllm-single/`（探针、PDB、ServiceMonitor、PrometheusRule）。
**FastAPI Gateway**：鉴权/限流/SSE/取消验证和最小 RAG 见
[21-api-gateway.md](docs/21-api-gateway.md)。
**成本模型**：真实 Vast.ai 时价 × 实测 50 并发吞吐的 $/1M tokens 和三种硬件对比见
[22-cost-model.md](docs/22-cost-model.md)。
**Troubleshooting**：真实踩过的 Top-15 故障排查手册见
[23-troubleshooting.md](docs/23-troubleshooting.md)。
**E16 单机多卡（已完成）**：单台 2×RTX 6000 Ada（96GB）的 TP=2 与 2×TP1、14B 实测、
values 和压测步骤见 [24-e16-6000ada.md](docs/24-e16-6000ada.md)。
**Cilium + eBPF 故障实验（前置）**：两台 CPU 机 + Tailscale + Cilium/Hubble 的网络故障
实验计划见 [25-cilium-ebpf-lab.md](docs/25-cilium-ebpf-lab.md)。

## 仓库结构

```
AI-Infra-Reports/
├── README.md
├── docs/
│   ├── 01-environment.md          # 环境与 CUDA 踩坑记录
│   ├── 02-benchmark-protocol.md   # 指标定义、实验设计、测量陷阱
│   ├── 03-capacity-report.md      # 主报告（容量/延迟/成本）
│   ├── 04-quantization-report.md  # AWQ 4bit 评估
│   ├── 05-quality-eval.md         # 质量对比
│   ├── 06-results-log.md          # 原始实验日志与版本矩阵
│   ├── 07-observability.md        # 可观测性：架构/面板/告警/演练记录
│   ├── 08-scheduling.md           # chunked prefill 预算扫描（TTFT/TPOT/ITL 权衡）
│   ├── 09-vllm-learning-plan.md   # 6 周 vLLM 原理补课计划
│   ├── 09-01-architecture.md      # Week 1 笔记模板（架构 + KV Cache）
│   ├── 10-prefix-cache-ab.md      # prefix caching 开关级 A/B 对照
│   ├── 11-external-curriculum-review.md # 外部 AI Infra 课程评估与裁剪路线
│   ├── 12-kubernetes-gpu-lab.md   # K8s 多卡管理实验（KWOK 模拟 → 真集群）
│   ├── 13-cloud-gpu-pricing.md    # AWS/GCP/Azure GPU 价格与 2 节点预算
│   ├── 14-real-k8s-gpu-cluster.md # 真实 2 节点 4090 K8s + GPU Operator + vLLM 实验
│   ├── 15-k8s-observability-tuning.md # K8s vLLM 监控与调优实验计划
│   ├── 16-project-103-gap-analysis.md # 外部 Project 103 差距分析
│   ├── 17-k8s-baseline-loadtest.md # 2 副本 vLLM 基线负载测试
│   ├── 18-k8s-vllm-tracing.md     # vLLM OTel + Jaeger trace 拆解
│   ├── 19-k8s-sre-summary.md      # K8s GPU 推理 SRE 实验总结
│   └── img/                       # 演练截图
├── monitoring/                    # Prometheus + Grafana + Alertmanager + GPU exporter
│   ├── install.sh / stop.sh       # 一键部署 / 停止
│   ├── prometheus.yml             # 抓取 vLLM(8000)、GPU exporter(9101)
│   ├── alert_rules.yml            # SLO 告警规则
│   ├── alertmanager.yml           # 告警路由到 webhook
│   ├── gpu_exporter.py            # nvidia-smi → Prometheus 指标
│   ├── webhook_receiver.py        # 告警落地到 alert.log
│   ├── drill.sh                   # 告警演练：持续压测 >1 分钟
│   └── grafana/                   # datasource + dashboard 自动加载
├── scripts/
│   ├── bench.py                   # 异步压测（SSE 流式，TTFT/TPOT/吞吐）
│   ├── monitor.sh                 # GPU / vLLM 指标采样
│   ├── eval.py                    # 20 题质量评测（自动判分）
│   ├── compare.py                 # 两模型结果对比（输出 Markdown）
│   ├── make_charts.py             # 从 data/*.csv 生成图表
│   ├── run_batched_tokens_sweep.sh # 预算扫描：逐档重启 vLLM + bench（LOG_ITER=1 开迭代日志）
│   ├── analyze_iteration_logs.py  # 解析 --enable-logging-iteration-details 日志
│   ├── run_prefix_cache_ab.sh     # prefix caching 开/关 A/B 实验
│   └── start_vllm.sh              # 服务启动脚本（含必需环境变量）
├── data/
│   ├── evalset.json               # 20 题评测集
│   ├── sweep_fp16_shared.csv      # E1 并发扫描
│   ├── unique_prompt_compare.csv  # E4 唯一 prompt（FP16 vs AWQ）
│   ├── awq_shared.csv             # E5 AWQ 重复测量
│   ├── kv_capacity.csv            # KV 容量对比
│   ├── cost.csv                   # 成本对比
│   ├── quality.csv                # 质量分类通过统计
│   ├── quality-compare.md         # 质量逐题对比表
│   ├── batched_tokens_summary.csv      # 调度预算粗扫汇总（4 档）
│   ├── batched_tokens_all_summary.csv  # 粗扫+细扫合并（8 档，标注 session）
│   ├── batched_tokens/                 # 粗扫原始数据（4 档 × 2）
│   ├── batched_tokens_fine_summary.csv # 调度预算细扫汇总（5 档，含 1024 复测）
│   ├── batched_tokens_fine/            # 细扫原始数据（5 档 × 2）
│   ├── batched_tokens_cliff_summary.csv # 断崖加密扫描汇总（6 档）
│   ├── batched_tokens_cliff/           # 断崖加密原始数据（6 档 × 2）
│   ├── batched_tokens_iter/            # iteration-details 诊断（bench CSV + iteration_summary）
│   ├── prefix_cache_ab_summary.csv # prefix caching A/B 汇总
│   └── prefix_cache_ab/           # 4 个原始 CSV + 4 个 metrics 文件
├── charts/                        # 报告用图（PNG）
└── k8s/
    ├── multigpu-sim/              # KWOK 虚拟 GPU 节点 + vLLM 调度 manifests
    ├── multigpu-real/             # 真实 2 节点 GPU 集群：CUDA 冒烟 + vLLM manifests
    └── two-node-preflight.sh      # 候选 GPU 实例能否做 K8s 节点的预检
```

## 数据 → 结论对应表

| 结论 | 支撑数据 |
|---|---|
| 吞吐拐点 128–192 | `data/sweep_fp16_shared.csv` |
| 单次测量噪声可达 8% | `docs/06-results-log.md` §2（3 次重复） |
| 瓶颈是带宽不是调度 | `06-results-log.md` §2（`max_num_seqs=512` 验证） |
| 唯一 prompt 吞吐降 3.1 倍 | `data/unique_prompt_compare.csv` |
| AWQ 容量 +25% | `data/kv_capacity.csv` + AWQ 启动日志 |
| AWQ 吞吐无收益 | `data/awq_shared.csv`、`data/unique_prompt_compare.csv` |
| 质量无显著退化 | `data/quality.csv`、`data/quality-compare.md` |
| 成本 3 倍差 | `data/cost.csv` |
| 可观测性与告警闭环 | `docs/07-observability.md`、`monitoring/` |
| 调度预算影响 | `data/batched_tokens_all_summary.csv`、`data/batched_tokens_cliff_summary.csv`、`data/batched_tokens*/` |
| prefix caching 的因果确认 | `data/prefix_cache_ab_summary.csv`、`data/prefix_cache_ab/`、`docs/10-prefix-cache-ab.md` |

## 复现

> 环境安装（含 5 个坑的修复）见 [docs/01-environment.md](docs/01-environment.md)。

```bash
# 1. 下载模型
modelscope download --model Qwen/Qwen2.5-3B-Instruct --local_dir /root/autodl-tmp/models/Qwen2.5-3B

# 2. 启动服务（脚本内含 VLLM_USE_FLASHINFER_SAMPLER=0，缺了会启动失败）
bash scripts/start_vllm.sh

# 3. 并发扫描
python scripts/bench.py --model Qwen2.5-3B \
  --concurrency 1,2,4,8,16,32,48,64,96,128,192,256 \
  --max-tokens 128 --prompt-chars 800 --out sweep.csv

# 4. 唯一 prompt（击穿前缀缓存）
python scripts/bench.py --model Qwen2.5-3B \
  --concurrency 64,128,192 --max-tokens 128 \
  --prompt-chars 800 --unique-prompt --out unique.csv

# 5. 监控（另一个终端）
bash scripts/monitor.sh gpu.csv 2 &

# 6. 质量评测（先 FP16 再换 AWQ；切换模型需重启服务）
python scripts/eval.py --out eval_fp16.json
python scripts/compare.py eval_fp16.json eval_awq.json --labels FP16 AWQ

# 7. 出图（在仓库根目录执行）
python scripts/make_charts.py

# 8. 可观测性（见 monitoring/README.md）
scp -P <端口> -r monitoring root@<host>:/root/autodl-tmp/
# 服务器上: bash monitoring/install.sh，SSH 隧道后打开 Grafana :3000 (admin/admin)

# 9. 调度预算扫描（见 docs/08-scheduling.md）
# 会逐档重启 vLLM；建议先 stop monitoring，跑完再启动
bash scripts/run_batched_tokens_sweep.sh

# 9b. 细扫（另开 OUT；先 stop monitoring）
OUT=/root/autodl-tmp/runs/batched_tokens_fine \
BUDGETS="640 768 1024 1280 1536" REPEATS=2 \
bash scripts/run_batched_tokens_sweep.sh

# 9c. 断崖加密扫描
OUT=/root/autodl-tmp/runs/batched_tokens_cliff \
BUDGETS="1536 1600 1664 1792 1920 2048" REPEATS=2 \
bash scripts/run_batched_tokens_sweep.sh

# 10. prefix caching 开关级 A/B（见 docs/10-prefix-cache-ab.md）
# 同一共享 prompt，on/off 交替重启；先 stop monitoring，跑完再启动
bash scripts/run_prefix_cache_ab.sh
```

## 环境版本矩阵

| 组件 | 版本 |
|---|---|
| 驱动 | 570.124.04（CUDA 12.8） |
| torch / torchvision / torchaudio | 2.11.0+cu128 / 0.26.0+cu128 / 2.11.0+cu128 |
| vLLM | 0.26.0（wheel 来自 `wheels.vllm.ai/0.26.0/cu129`） |
| torchcodec | 从 `download.pytorch.org/whl/cu128` 安装 |
| 环境变量 | `VLLM_USE_FLASHINFER_SAMPLER=0` |
| 模型 | Qwen2.5-3B-Instruct、Qwen2.5-3B-Instruct-AWQ |

## 范围与局限

- 单卡、短时、合成流量，**不代表生产环境的突发、多租户与网络开销**；
- 吞吐受共享宿主机与温升影响，存在 ±2% 量级噪声；
- 质量评测只有 20 题，只能做 smoke test；
- 所有数据均为本次实验实测，脚本与参数均已给出，可复现。
