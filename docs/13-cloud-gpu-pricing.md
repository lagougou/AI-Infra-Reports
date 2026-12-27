# 13 · 云上 GPU 价格与 2 节点 K8s 预算（AWS / GCP / Azure）

> 快照：2026-12-27。下面都是 **Linux、按需（on-demand）的 Linux 实例美元价**，
> 取 **us-east-1 / us-central1 / East US** 的公开 list price；
> **不含**税费、磁盘、公网 IP、出站流量。实际价格按区域/账号/库存变化，租前以官网计算器为准。

## 1. 适合做 2 节点 K8s 实验的单 GPU 机型

| 云 | 机型 | GPU | vCPU / RAM | 按需 USD/小时 |
|---|---|---|---|---:|
| AWS | g4dn.xlarge | 1× T4 16GB | 4 / 16GiB | **$0.526** |
| AWS | g6.xlarge | 1× L4 24GB | 4 / 16GiB | **$0.8048** |
| AWS | g5.xlarge | 1× A10G 24GB | 4 / 16GiB | $1.006 |
| AWS | g6e.xlarge | 1× L40S 48GB | 4 / 16GiB | $1.861 |
| GCP | g2-standard-4 | 1× L4 24GB | 4 / 16GiB | **$0.7068** |
| GCP | g2-standard-8 | 1× L4 24GB | 8 / 32GiB | $0.8536 |
| Azure | NC4as_T4_v3 | 1× T4 16GB | 4 / 28GiB | **$0.526** |
| Azure | NC24ads_A100_v4 | 1× A100 80GB | 24 / 220GiB | $3.673 |
| GCP | a2-highgpu-1g | 1× A100 40GB | 12 / 85GiB | $3.6734 |
| Azure | NC40ads_H100_v5 | 1× H100 | — | $6.98 |

高配参考（不是这个实验必要）：AWS p5.48xlarge 8×H100 = $55.04/小时（约 $6.88/GPU-h）；
GCP a3-highgpu-8g 8×H100 = $88.49/小时（约 $11.06/GPU-h）。

**多卡单节点样例**（想练真的 TP=2）：
- GCP `g2-standard-24`：2×L4，24 vCPU/96GiB，**$2.0008/h**
- AWS `g6.12xlarge`：4×L4，**$4.6016/h**
- AWS `g5.12xlarge`：4×A10G，$5.672/h
- Azure A100/H100 的 1-GPU 机型已列在上表

## 2. 两台机器跑 8 小时大概多少钱

只算两个 GPU VM 主机费用，不含磁盘/流量/托管控制面：

| 组合 | $/小时（两台） | 4 小时 | 8 小时 |
|---|---:|---:|---:|
| 2× AWS g4dn.xlarge / 2× Azure NC4as_T4_v3（1×T4 each） | $1.052 | $4.21 | **$8.42** |
| 2× GCP g2-standard-4（1×L4 each） | $1.414 | $5.65 | **$11.31** |
| 2× AWS g6.xlarge（1×L4 each） | $1.610 | $6.44 | $12.88 |
| 2× GCP g2-standard-24（2×L4 each，可做 TP=2） | $4.002 | $16.01 | $32.01 |
| 2× Azure NC24ads_A100_v4（1×A100 80GB each） | $7.346 | $29.38 | $58.77 |
| 2× Azure NC40ads_H100_v5（1×H100 each） | $13.96 | $55.84 | $111.68 |

**结论（按需 list price）：**

- 最便宜能跑“真 GPU K8s 节点”的是 **T4**（AWS g4dn / Azure NC4as），两台约 **$1.05/h**；
  但 T4 是较老的卡（16GB），只适合补 K8s 经验，不适合认真压 vLLM。
- **最推荐的性价比是 GCP g2-standard-4（1×L4 24GB）**，两台约 **$1.41/h**；
  L4 的显存够跑 Qwen2.5-3B，单卡就能完成 vLLM 的常规部署。
- 想在这两台集群里做 **`--tensor-parallel-size 2`**：需要选 **单节点 2×GPU** 的规格
  （例如 GCP g2-standard-24）；两台单卡节点无法拼成一个 2-GPU Pod。
- H100/A100 对这个 3B 实验是明显的过度配置。

## 3. 托管 Kubernetes 的额外费用

- **EKS** 控制面：**$0.10/集群/小时**（约 $73/月）。
- **GKE** 控制面：**$0.10/集群/小时**（按秒计）。
- **AKS** 有免费控制面层（更高 SLA 的 Standard/Premium 另计）。

**为了学习，最省钱的是“2 台 GPU VM + k3s”**：没有 $0.10/h 控制面费，而且安装
k3s 本身也是很好的学习内容。托管集群的优势是省运维，但不会自动帮你解决 GPU 调度。

## 4. Spot / Preemptible

- GCP Spot `g2-standard-4`：约 **$0.423016/h**（官方 Spot 价格页）。
- Azure Spot `NC4as_T4_v3`：Azure Retail API 里约 **$0.1804/h**（East US）。
- AWS Spot 是动态价格，取决于 AZ/时间；可以在控制台查询。
- Spot 节点会被回收，不适合长期集群；做实验可以省不少钱，但要接受中断。
- 更省的专用 GPU 云（RunPod/Vast.ai 等）通常比三大云便宜，但它们一般不是托管 K8s；
  如果机型支持 Docker、给独立 IP，也可以自己装 k3s。

## 5. 其他成本/坑

- **GPU 配额**：新账号的 GPU vCPU 配额往往为 0，要提前申请；有配额/库存才能开机。
- 磁盘：系统盘 + 模型缓存（Qwen2.5-3B 约 6GB；AWQ 更小），几十 GB 就够；
  建议给两台机器一样的环境镜像。
- 公网 IP / NAT / 出站流量：长期跑要算进去，短时实验通常是小头。
- **新账号赠送额度**（以当期活动为准）：GCP 常见 $300/90 天、Azure 常见 $200/30 天；
  AWS Free Tier 不覆盖 GPU 实例。
- 记得设置预算告警、用按量/定额停机， experimentation 结束就删除实例/集群。
- 云厂商的 GPU 列表里没有 **RTX 4090**；24GB 级别是 L4 / A10G，T4 是 16GB。

## 6. 对当前 2 节点 K8s 实验的选型建议

1. **只验证 K8s GPU 调度、预算最小** → 2× AWS g4dn.xlarge 或 2× Azure NC4as_T4_v3。
2. **要顺便跑 Qwen2.5-3B、想更现代** → **2× GCP g2-standard-4（L4 24GB）**，约 $1.41/h。
3. **一定要做单节点 2 卡 TP=2** → 2× GCP g2-standard-24（2×L4）或至少给其中一个节点选 2 卡规格。
4. **不用买托管 K8s**：两台 VM + k3s 最便宜，而且能把 node/GPU 配置完全看清。

## 7. 数据来源

- AWS：<https://instances.vantage.sh/aws/ec2/g6.xlarge> 等实例价格页（2026-12-27 查询）
- GCP：<https://cloud.google.com/products/compute/pricing/accelerator-optimized>
  （以及 Spot VM 价格页）
- Azure：Azure Retail Prices API（`prices.azure.com`），East US，Linux，Consumption
- EKS：<https://aws.amazon.com/eks/pricing/>；GKE：<https://cloud.google.com/kubernetes-engine/pricing>
- AutoDL 对比：当前 AutoDL 4090D 约 ¥1.88/h（≈$0.26/h），但容器实例不能搭 K8s 节点。
