# 22 · 成本模型：2×RTX 4090 的 $/1M tokens 与三种硬件对比

> 2026-12-31。价格来自 Vast.ai 控制台当前两台实例的小时价；吞吐来自本仓库
> `scripts/gateway_bench.py` 的 50 并发、Qwen2.5-3B、unique prompt、max_tokens=128。
> **本文是稳态满载成本**，不包含空闲、warmup、失败重试、存储和网络。

## 1. 实付价与公式

控制台显示两台 RTX 4090 的时价：

| 实例 | GPU | $/h |
|---|---|---:|
| 实例 1 | 1× RTX 4090 24GB | 0.450 |
| 实例 2 | 1× RTX 4090 24GB | 0.375 |
| **合计** | **2× RTX 4090** | **$0.825/h** |

`$/1M output tokens = 时价 / (output tokens/s × 3600) × 1,000,000`

同样可算 input 和 total tokens：

- `$/1M input = 时价 / (input tokens/s × 3600) × 1e6`
- `$/1M total = 时价 / ((input + output tokens/s) × 3600) × 1e6`

## 2. 本次实际测得的稳态成本

good 轮次：50 并发、每轮 400 请求、400/400 成功。用 5 轮完整 bench 的
`tokens_per_s`（3356.5、3344.5、3551.8、3436.5、3473.7）：

| 指标 | 值 |
|---|---:|
| output tokens/s（mean，median） | 3432.6 / 3436.5 |
| output tokens/s（range） | 3344.5–3551.8 |
| requests/s（mean） | 43.996 |
| prompt tokens / 请求 | 434.8 |
| input tokens/s（mean） | 19,129.5 |
| **$/1M output tokens（mean）** | **$0.0668** |
| $/1M output tokens（range） | $0.0645–0.0685 |
| $/1M input tokens（mean） | $0.0120 |
| $/1M total tokens（input+output 同价合并） | $0.0102 |
| $/请求（平均） | $0.00000521 |
| 30 天 ×24h 连续租金 | $594 |

不确定性：用 5 轮的好轮次计算，吞吐相对均值在 −2.6% / +3.5%，对应 cost 在
$0.0645–0.0685；如果价格按截图账单不变，**稳态估算相对实测波动低于 15%**。
**不包括**空转/低利用率、启动加载、失败重试、存储和网络；这些会抬高实际成本。
低利用率时把成本除以利用率：例如利用率 50% → $0.1335/1M output。

直接用脚本复算：

```bash
python3 scripts/cost_model.py --hourly 0.825 \
  --output-tokens-per-s 3356.5 --output-tokens-per-s 3344.5 \
  --output-tokens-per-s 3551.8 --output-tokens-per-s 3436.5 \
  --output-tokens-per-s 3473.7 --input-tokens-per-s 19129.5
```

## 3. 三种硬件/平台对比（同一 Qwen2.5-3B、同一 50 并发口径）

4090 行是**本仓库实测**；L4 / A10G 没有租机实测，只做有明确假设的估算。

| 方案（2 GPU） | $/h | 假设 or 实测的 output tok/s | $/1M output | 依据 |
|---|---:|---:|---:|---|
| **Vast.ai 2×RTX 4090** | **$0.825** | **3432.6（实测均值）** | **$0.0668** | 本次 50 并发实测 |
| GCP 2×L4（g2-standard-4 ×2） | $1.4136 | 3432.6（假设与 4090 同吞吐，乐观下界） | $0.1144 | 按需 list price；docs 13 |
| 同上，按显存带宽缩放 | $1.4136 | ~1021.6（估算） | ~$0.384 | 300/1008 × 4090 吞吐 |
| AWS 2×A10G（g5.xlarge ×2） | $2.012 | 3432.6（同吞吐假设，乐观下界） | $0.1628 | 按需 list price；docs 13 |
| 同上，按显存带宽缩放 | $2.012 | ~2043.2（估算） | ~$0.2735 | 600/1008 × 4090 吞吐 |
| AutoDL 1×4090D（参考，非 K8s） | ¥1.88 ≈ $0.261 | 唯一 prompt 场景约 2.84k | ¥0.184 ≈ $0.0256 | docs 03 的前一轮实验 |

L4 与 A10G 的“同吞吐”行是**最乐观下界**（假设它们和实测 2×4090 一样快，成本仍高
1.71× / 2.44×）。按显存带宽缩放只是 order-of-magnitude：4090=1008 GB/s、L4=300 GB/s、
A10G=600 GB/s（NVIDIA 数据手册），而 3B decode 在 50 并发下是 GPU/HBM-bound
（docs 03 的结论）；实际还要看 kernel、显存容量、CPU/PCIe 和可用性，**不是实测**。
要用 L4 达到 4090 的 $0.0668/1M，2×L4 要跑到约 5882 tok/s；A10G 要跑到约 8371 tok/s，
均显著高于带宽代理估算；GCP L4 更适合无 4090 库存/需要托管 Kubernetes 的场景。

AutoDL 1×4090D 的单卡时价明显更低（≈$0.26/h），docs 03 的唯一 prompt 成本
¥0.184/1M output；但它是容器实例，不能做真 K8s 节点，而且模型/版本/负载与本次
并不完全同口径，只作价格参照。

## 4. 结论

- 真实 2×4090 稳态成本：**约 $0.067 / 1M output tokens**（≈¥0.48），
  输入 token 约 $0.012/1M，合并计约 $0.010/1M total。
- 在 4090 的 50 并发 SLO（TTFT p95 <500ms）下，这个价格显著低于 2×L4 / 2×A10G
  的按需 list price，甚至后两者假设同吞吐的乐观下界也更贵。
- 成本会随价格、利用率、输出/输入比例、重试与空闲变化；本文只覆盖满载稳态。
