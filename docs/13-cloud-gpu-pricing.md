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
- 更省的专用 GPU 云（RunPod/Vast.ai 等）通常比三大云便宜，但它们一般不是托管 K8s。
  **Vast.ai 已提供 VM 模式（beta）**，可以 systemd/嵌套容器化，能自己装 k3s——见 §7.5；
  它的默认 Docker 实例仍然不能在容器里再跑 Docker。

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

## 7. 国内云（阿里云 / 腾讯云 / 华为云）与 GCP 的结算门槛

### 7.1 GCP 要先开结算账号

- 用 GCP GPU 必须有 **已启用结算的 Cloud Billing 账号**（绑有效信用卡/付款方式，可能还要验证银行账户）。
- $300/90 天免费试用注册时也要填付款方式；**免费试用账号不能加 GPU**，要升级为付费账号后才能用 GPU。
- 中国大陆账单地址的 Google Cloud 注册/试用有地区限制，$300 试用不一定可用；没有国际信用卡的话，GCP 不一定是最省事的选择。

### 7.2 国内云的参考价格（元/卡/小时，按量）

> 国内价格受**地域、活动、镜像/系统盘和账号资格**影响很大，下面是从公开价格页/文章查到的量级，
> 实际请以控制台下单页为准。

| 云 | GPU | 规格示例 | 按量参考 |
|---|---|---|---:|
| 阿里云 | T4 16GB | `ecs.gn6i-c4g1.xlarge`（4 核 15G） | 文章参考 ¥2.3–3.55/h；**2026-12-27 用户控制台显示 ¥11.63/h** |
| 阿里云 | A10 24GB | `ecs.gn7i-c8g1.2xlarge` | 约 **¥9.53/h** |
| 腾讯云 | T4 16GB | GN7（8 核 32G） | 约 **¥5.21/h** |
| 腾讯云 | A10 24GB | — | 约 **¥10.8/h** |
| 华为云 | T4 16GB | `pi2.2xlarge.4`（8 核 32G） | 约 **¥7.42/h**（北京四） |

- 阿里云 T4 是便宜的入门选项（但 T4 是老卡，只适合练 K8s / 小模型）。
  注意：不同地域/账号的控制台价可能比文章参考价高很多——本例 2026-12-27 控制台 `gn6i-c4g1.xlarge` 是 ¥11.63/h；
  不要拿 `sgn8ia`（vGPU 分片，¥8.44/h）当等价整卡比较。
- 要 24GB 显存，阿里云 A10 约 ¥9.5/h、腾讯云 A10 约 ¥10.8/h；比 GCP L4（$0.707≈¥5.1/h，
  如果账号能开通）贵。
- 国内云支付通常用实名认证 + 支付宝/微信，不用国际信用卡；有正规发票。
- 阿里云 ACK / 腾讯云 TKE / 华为云 CCE 都有托管 K8s；控制面通常免费或很便宜（以当期计费为准），
  但 GPU 节点照常收费。短期实验仍然推荐 **2 台 GPU VM + k3s**。
- 国内网络下载 HuggingFace 模型可能不稳，Qwen2.5-3B 可从 ModelScope 拉，或先传到实例。
- 国内 GPU 也有配额/库存，按量实例记得设置预算告警，用完立刻**释放**（关机不等于免费）。

### 7.3 怎么选

| 你的情况 | 建议 |
|---|---|
| 能开 GCP 结算、想要便宜 24GB | GCP 2× g2-standard-4（L4） |
| 没有国际卡 / 希望开票方便 | 阿里云或腾讯云 T4（最便宜）；要 24GB 选 A10 |
| 最省钱、只是练 K8s 调度 | 阿里云 T4 gn6i 或 AWS g4dn / Azure T4 |
| 要 TP=2 | 选单节点 2×GPU 的规格（GCP g2-standard-24 或对应国内 2 卡规格） |

### 7.4 阿里云 24GB 显存机型（不止 gn7i）

阿里云当然不止 T4/A10 两种，GPU 卡和规格族很多；但按**整卡 24GB 显存**筛选，主要看：

| 规格族 | GPU | 实例示例（官方规格页） | 说明 |
|---|---|---|---|
| **gn7i** | NVIDIA A10 24GB | `ecs.gn7i-c8g1.2xlarge`：8 vCPU/30GiB/1 卡<br>`ecs.gn7i-2x.8xlarge`：32 vCPU/128GiB/2 卡<br>`ecs.gn7i-4x.8xlarge`：4 卡 | 多卡规格可选；也可以 8 卡 |
| **gn7s** | NVIDIA A30 24GB | `ecs.gn7s-c8g1.2xlarge`：8 vCPU/60GiB/1 卡 | 24GB 但通常更贵、更少见 |
| **ebmgn7i** | A10 24GB ×4 | 裸金属整机；`ecs.ebmgn7i.32xlarge` | 整机包月，不是按量小规格 |
| vgn7i-vws / sgn7i-vws | A10 的 **虚拟化分片** | `ecs.vgn7i-vws-m24.7xlarge` 才是整卡 A10 24GB；其余是 1/12、1/6、1/3、1/2 卡 | **不是整卡**，不要被 "24GB" 倍数误导；多数分片不适合跑 LLM |
| sgn8ia | L20 的 **vGPU 分片** | `ecs.sgn8ia-m16.8xlarge` 为 1× vGPU 16GB，按量参考 ¥8.44/h | 便宜但**不是整卡**；不适合 GPU Operator 整卡调度 / 不能当普通 T4 用 |

相近但**不是 24GB** 的：gn6i（T4 16GB）、gn6v（V100 16GB）、gn7（40GB）、
gn8is（L20 48GB）、gn8v（96GB）等。

**价格（按量，国内核心地域，参考）：**

- **gn7i（A10 24GB）**：公开文章区间约 ¥4.4–10.18/小时（随 vCPU/内存档位、地域和活动变化）；
  **2026-12-27 用户控制台（乌兰察布）**：`ecs.gn7i-c8g1.2xlarge` **¥8.5794/h**、
  `ecs.gn7i-c16g1.4xlarge` ¥9.084/h。两台 c8g1.2xlarge 约 ¥17.16/h，8 小时约 ¥137（不含盘/网络）。
  2 卡 `gn7i-2x.8xlarge` 的海外（US Virginia）价约 **$3.20/h**（≈¥23/h）；
  国内多卡版请以控制台实时价格为准。
- **gn7s（A30 24GB）**：价格通常比 A10 高/库存少；不要默认有货。
- **gn8is（L20 48GB）**：公开文章约 **¥9.6/h**（单卡）级别——如果以后要更大显存，
  48GB 的 L20 可能比 24GB A10 更划算；但 3B 实验没必要。
- 以上都是**仅实例计算资源**，不含 ESSD 云盘、公网带宽；按量关机是否计费、活动价是否可续
  都以控制台为准。

**选型建议（阿里云）：**

- **只练 2 节点 K8s 调度** → 2× `gn6i` T4 ✓ 最便宜
- **要 24GB 并跑 Qwen2.5-3B** → 2× `gn7i-c8g1.2xlarge`（A10 24GB），预计按量 **~¥19–20/h（两台合计）**；
  8 小时 ~¥152–160（不含磁盘）。
- **需要单节点 2 卡 TP=2 而不只做调度** → 至少一台 `gn7i-2x.8xlarge`（2×A10 24GB）；
  价格按卡数上升，国内查询控制台实时价。
- 与 GCP L4 相比，阿里云 A10 按量更贵；但不用国际卡/结算，开票方便。

### 7.5 Vast.ai 能不能用来搭 2 节点 K8s？

**可以，但必须选「VM」实例，不是默认的 Docker 容器实例。**

- Vast.ai 默认出租的是 Docker 容器 —— 官方 FAQ 写明 **不支持 Docker-in-Docker**，不能当普通 K8s 节点。
- 它现在还提供 **Virtual Machines（beta）**：完整 Linux，有 systemd，支持嵌套容器化；这正是 k3s 需要的。
  官方限制（2026-12 文档）：
  - **只支持消费级 GPU**（RTX 4090 / 5090 等），不支持 A100/H100 等数据中心卡；
  - beta，比 Docker 实例限制多；大内存 VM 可能启动 30 分钟以上；
  - 失败启动更多；**没有 Cloud Sync**，数据只能整台 VM 复制；只有 SSH 连接；
  - 需要先加 SSH key，选 VM 模板（如 `Ubuntu 22.04 VM`）。
- 价格（Vast.ai 是市场定价，实时波动）：公开页面显示 **RTX 4090 从约 $0.27–0.40/h**，
  **RTX 5090 从约 $0.31–0.48/h**（每 GPU 时）；比 GCP/Azure/AWS 的 on-demand 便宜很多。
- **没有 VPC/内网**：两台机器通常在不同 host、不同网络。需要 **Tailscale / WireGuard** 把两台节点组成一个内网，
  k3s 用 Tailscale IP 作为 `--node-ip`，flannel 绑 `tailscale0`，再用 Tailscale IP join（如
  `https://<server-tailscale-ip>:6443`）。社区有 VastAI + Tailscale + k3s 的参考脚本。
- 这是个人 host 的市场，VM 处于 beta，可靠性和隔离性不如正规云；**只适合学习/短期实验**，不要放敏感数据，
  也不要指望长时间稳定运行。
- 如果你的取舍是「最便宜 + 能接受折腾」：租 **2 台 1×4090 或 5090 的 Vast.ai VM**，Tailscale + k3s，
  成本约 **$0.6–1.0/h（两台合计）**；如果想稳定、可复现，还是阿里云（A10 ¥8.58/h/台）或 GCP L4。

## 8. 数据来源

- AWS：<https://instances.vantage.sh/aws/ec2/g6.xlarge> 等实例价格页（2026-12-27 查询）
- GCP：<https://cloud.google.com/products/compute/pricing/accelerator-optimized>
  （以及 Spot VM 价格页）
- Azure：Azure Retail Prices API（`prices.azure.com`），East US，Linux，Consumption
- EKS：<https://aws.amazon.com/eks/pricing/>；GKE：<https://cloud.google.com/kubernetes-engine/pricing>
- GCP 试用/结算要求：<https://docs.cloud.google.com/free/docs/free-cloud-features>
- 阿里云 GPU 规格族（官方）：<https://help.aliyun.com/zh/egs/gpu-accelerated-compute-optimized-instance-families>
- 阿里云 GPU 价格参考：<https://developer.aliyun.com/article/1792982>、<https://developer.aliyun.com/article/1805233>
- 阿里云 VGPU 分片规格（官方）：<https://help.aliyun.com/zh/egs/vgpu-accelerated-instance-families>
- Vast.ai VM 文档：<https://docs.vast.ai/guides/instances/virtual-machines>
- Vast.ai 实例 FAQ（无 Docker-in-Docker）：<https://docs.vast.ai/guides/reference/faq/instances>
- Vast.ai RTX 4090 / 5090 价格页：<https://vast.ai/pricing/gpu/RTX-4090>、<https://vast.ai/pricing/gpu/RTX-5090>
- 腾讯云 GPU 价格参考：<https://cloud.tencent.com.cn/developer/article/2819758>
- 华为云 GPU 资源成本示例：<https://support.huaweicloud.com/vibevoice-aislt/vibevoice_02.html>
- AutoDL 对比：当前 AutoDL 4090D 约 ¥1.88/h（≈$0.26/h），但容器实例不能搭 K8s 节点。
