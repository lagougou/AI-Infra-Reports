# 12 · Kubernetes 多卡 GPU 管理实验

> 云 GPU 价格对比见 [13-cloud-gpu-pricing.md](13-cloud-gpu-pricing.md)。
>
> 目标：理解 Kubernetes 怎么把 GPU 变成可调度资源、一个 Pod 怎么拿多张卡、
> 多节点集群怎么管 GPU；最后能在真实 GPU 集群上跑一个 vLLM 多卡部署。
>
> 状态（2026-12-29）：已在 **Vast.ai 2×RTX 4090 VM** 上实际完成 2 节点 K3s +
> GPU Operator + 2 个 vLLM 单卡副本，以及 2-GPU Pod Pending 验证；
> 真实实验记录、踩坑和证据见 [14-real-k8s-gpu-cluster.md](14-real-k8s-gpu-cluster.md)。
> 阶段 0 的 KWOK 模拟仍未执行（本机未装 KWOK）。

## 0. 先看现实约束

- 现在的 AutoDL 实例是 **单卡 4090D 的容器环境**，没有第二张 GPU，也无法在上面搭出真正的多节点 K8s。
- 本地 Mac：Docker 可用，但尚未安装 kind/kwok；可以先用来做**零成本的调度模拟**。
- 真实的多卡 K8s 至少需要：一台 2 卡以上的机器，或两个以上的 GPU 节点（或云上托管 Kubernetes + GPU 节点池）。

所以实验分三层，**先零成本模拟，再真单卡，再多卡**：

| 阶段 | 环境 | 能验证什么 | 不能验证 | 成本 |
|---|---|---|---|---|
| **0 · 模拟** | Mac + Docker + KWOK；4 个虚拟节点 × 4 GPU | `nvidia.com/gpu` 调度、配额、优先级、抢占、原子多卡分配、碎片 | 真 GPU 驱动/device plugin、vLLM 计算、NCCL | 0 |
| **1 · 真 GPU 单节点** | GPU 云主机/工作站 + k3s 或托管 K8s | GPU Operator、Device Plugin、vLLM Pod、DCGM 指标 | 跨节点网络/多节点 TP | 低（按小时） |
| **2 · 多节点/多卡** | 2 个以上 GPU 节点（托管 K8s 或实体机） | Node pool、节点亲和/taint、MIG、拓扑、多节点调度 | — | 中/高 |

**不要混淆两件事**：集群里"有很多张卡"（可以跑很多 1-GPU 副本）≠ "一个模型跨多张卡"（vLLM `--tensor-parallel-size N` 的多卡 Pod）。

### 0.1 两台 GPU 实例能做 K8s 节点吗？先预检

- **AutoDL 普通「GPU 实例」是容器实例**：官方文档写明「容器实例是使用 Docker 技术进行资源
  划分与隔离的 Container」「容器实例内不支持使用 Docker」，也没有独立 IP，
  不能直接作为 Kubernetes 节点（不是「两台机器 + root」的 VM）。如果要真 K8s，需换 **VM/裸金属**
  或云托管 Kubernetes 的 GPU 节点池。
- 注意口径：**不是 AutoDL 不支持容器，而是它的实例本身就是容器、里面不能再跑 Docker（nested Docker）**。
  它不影响你用 conda/Python/CUDA 跑模型。AutoDL 同一物理主机上也支持选多块 GPU（多卡实例），
  可以用来做 vLLM `--tensor-parallel-size 2` 实验——但那时还是一个容器，不是 K8s 集群。
  要用 Docker/K8s 可以问客服租**裸金属**（整机包月起租）。
- 两台分别跑一遍 [`k8s/two-node-preflight.sh`](../k8s/two-node-preflight.sh)，
  至少确认：systemd/root、能运行 Docker/containerd、`nvidia-smi` 正常、两台之间网络可达、
  GPU 数量（每台 1 张还是多张）。
- **每台 1 GPU**：能练多节点调度（两个 1-GPU vLLM 副本、2-GPU Pod 会 Pending），
  但不能直接做 vLLM `--tensor-parallel-size 2`；跨节点 TP 要上 Ray 且网络通常不划算。
- **有一台是 2+ GPU**：可以验证真正的 Tensor Parallel。
- 预检通过后的最小路径：k3s 两节点集群（server + agent）→ NVIDIA GPU Operator / Device Plugin
  → `kubectl get nodes` 看到每台 `nvidia.com/gpu` → 跑 `01-vllm-single-gpu.yaml`（副本数改成 2）
  → 再验证 2-GPU Pod（若没有 2 卡节点，它应 Pending）。
- 阿里云 ECS 镜像建议选 **Ubuntu 22.04 64位 预装 NVIDIA GPU 驱动和 CUDA**（2026-12-22 版：
  driver 580.196.07 / CUDA 12.8；两台用同一镜像）。驱动已在宿主机，用 GPU Operator 时设
  `driver.enabled=false` 复用宿主驱动，避免它再装一遍驱动造成冲突；如果 GPU Operator 在 k3s
  上配置 containerd 出问题，退回 `nvidia-container-toolkit + nvidia-device-plugin` 也够验证
  `nvidia.com/gpu`。

## 1. 阶段 0：用 KWOK 模拟一个 4 节点 × 4 GPU 集群

KWOK = Kubernetes WithOut Kubelet，它让 Node/Pod 状态由控制器模拟，没有真实容器。
用它来学**调度器眼中的 GPU**，不花 GPU 钱。

### 1.1 工具

- [KWOK](https://kwok.sigs.k8s.io/)（`kwokctl` + `kwok`）
- 本机已有 Docker 24.0.2；还没装 kwok。
- macOS 可以 `brew install kwok`；如果 Homebrew 的 `/opt/homebrew` 权限有问题，
  可下载 release 二进制放到 PATH。

### 1.2 建集群

```bash
kwokctl create cluster --name gpu-sim
kubectl config get-contexts

kubectl apply -f k8s/multigpu-sim/00-fake-gpu-nodes.yaml

kubectl get nodes \
  -o custom-columns='NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu,ZONE:.metadata.labels.topology\.kubernetes\.io/zone'
```

期望：4 个节点，每个 `nvidia.com/gpu=4`，总计 16 个虚拟 GPU。
（这些 Node YAML 带 `kwok.x-k8s.io/node: fake` 注解，并直接声明了 capacity/allocatable，
参考 KWOK 的 virtual-gpu-node 示例。）

### 1.3 实验顺序

1. **单 GPU 副本**：`kubectl apply -f k8s/multigpu-sim/01-vllm-single-gpu.yaml`。
   4 个 Deployment 副本各请求 `nvidia.com/gpu: 1`；观察它们被放到哪些节点、为什么。
2. **2 GPU Pod**：`kubectl apply -f k8s/multigpu-sim/02-vllm-tp2.yaml`。
   `nvidia.com/gpu: 2` 的 Pod 必须被放到**同一个节点**；调度器不能跨节点拼卡。
3. **填满 16 卡**：
   ```bash
   kubectl scale -n llm-sim deployment/vllm-single --replicas=16
   ```
   再提交 `vllm-tp2`，应看到 Pending，`describe` 的 Events 里是
   `Insufficient nvidia.com/gpu`。
4. **碎片**：先 12 个单卡 Pod（每节点可能 3 张已用），再提交 2 GPU Pod。
   即使所有节点合计还有 4 张空闲，也可能没有单个节点够 2 张 → 仍然 Pending。
   这就是为什么**调度策略/装箱**对 GPU 集群比 CPU 集群更重要。
5. **配额与优先级**（可选）：
   - `ResourceQuota` 限制 namespace 的 `requests.nvidia.com/gpu`；
   - `PriorityClass` 决定谁能抢占谁（高优先级推理 vs 低优先级 batch）；
   - 用 `kubectl describe pod` / Events 看 `Scheduled`、`Preempted`。
6. **nodeSelector / taint**：用 `gpu-pool: sim-a` 或 `gpu-pool: sim-b` 选择节点池；
   给节点加 `NoSchedule` taint 后再要求 Pod 带 toleration。

模拟集群的 YAML 在 [`k8s/multigpu-sim/`](../k8s/multigpu-sim/)。
**注意**：KWOK 里 Pod 显示 Running 不代表真的拉了镜像或用了 GPU，它只验证调度层。

## 2. 阶段 1：一台真实 GPU 主机上的 K8s

拿到一台有 Docker 的 Linux GPU 主机（本地工作站或云 GPU VM）后：

1. 起单节点 K8s：`k3s`（轻量）或 `kubeadm`。
2. 安装 **NVIDIA GPU Operator**（它会安装 driver / container toolkit / device plugin /
   GPU Feature Discovery / DCGM exporter 等）：
   ```bash
   helm repo add nvidia https://helm.ngc.nvidia.com/nvidia
   helm repo update
   helm install gpu-operator nvidia/gpu-operator \
     -n gpu-operator --create-namespace
   ```
3. 看 GPU 是否成为可调度资源：
   ```bash
   kubectl get nodes -o json \
     | jq '.items[] | {name:.metadata.name, gpu:.status.allocatable["nvidia.com/gpu"]}'
   kubectl get pods -n gpu-operator
   kubectl describe node <gpu-node> | grep -A6 Allocatable
   ```
4. 用 `01-vllm-single-gpu.yaml` 的 **单 REQUEST=1** 版本验证真实推理；
   `kubectl logs` 看 vLLM 是否起来，`kubectl exec ... curl /metrics` 看指标。
5. 一台 2 卡机器可直接把 `02-vllm-tp2.yaml` 放到 K8s 上验证 `--tensor-parallel-size 2`。
   2×L4/4090 这种卡上，3B 模型 TP=2 主要是学习作用，不一定是性能最优。

### 关键检查

- `nvidia.com/gpu` 是 **extended resource**：Pod 的 requests 和 limits 必须相等，
  调度按整数卡数算，**不能像 CPU 一样超卖**。
- 一定要有 device plugin 才能把 GPU 暴露给调度器；没有插件时节点没有这个 capacity，
  Pod 会 Pending 在 `Insufficient nvidia.com/gpu`。
- 真集群里还应有一个 `DaemonSet`（dcgm-exporter，GPU Operator 会装）来暴露 GPU 利用率、
  显存、温度、ECC/XID 等指标。

## 3. 阶段 2：多 GPU / 多节点的管理要点

| 主题 | 要点 |
|---|---|
| **多卡 Pod** | 一个 Pod 请求 `nvidia.com/gpu: 2`，调度器必须找“单节点 ≥2 free”；vLLM 的 `--tensor-parallel-size` 要和 GPU 数对应 |
| **多节点** | 多节点 TP 需要 Ray（KubeRay）或 LeaderWorkerSet 等；还需要高速互联（NVLink / InfiniBand / RoCE）；跨节点的 3B 推理通常不划算 |
| **GPU 型号/拓扑** | GPU Operator 的 GFD 会打 `nvidia.com/gpu.product` 等标签；用 nodeSelector/affinity 指定 L4 vs A100；同节点多卡有 NVLink 拓扑问题 |
| **MIG** | A100/H100 可以切成 `nvidia.com/mig-1g.10gb` 等切片；能多租户，但每片算力和显存变小 |
| **Time slicing / MPS** | 多 Pod 共享一张卡：省成本但可能互相干扰，对延迟敏感的推理要谨慎 |
| **调度器扩展** | 默认调度器只看单节点资源；批量训练/多卡请求用 **Kueue、Volcano、KAI Scheduler** 等做队列和 gang scheduling |
| **弹性伸缩** | GPU HPA 不应只看 CPU；用 KEDA/Prometheus 自定义指标（排队数、等待时间）；节点扩容用 Cluster Autoscaler / Karpenter，注意 GPU 节点昂贵且启动慢 |
| **配额** | `ResourceQuota` / `LimitRange` 以 `requests.nvidia.com/gpu` 为维度限制团队额度 |
| **可观测性** | dcgm-exporter 指标 + Prometheus + 告警：GPU 利用率低但 Pod Pending → 调度/碎片问题；利用率高但延迟差 → 算力/带宽问题 |
| **健康** | GPU XID 错误、ECC、温度、驱动不匹配、device plugin 挂掉都要有告警/自愈 |

## 4. HPA / 弹性扩缩容的坑

- GPU 推理服务的瓶颈通常不是 CPU；**CPU-based HPA 基本不能用**。
- 用 **KEDA + Prometheus** 按队列长度 / TTFT / inflight 请求数扩缩；
  但 GPU 节点扩容要以分钟计，要提前做容量规划。
- `maxReplicas` 受集群 GPU 配额与节点数限制，不像 CPU 那样随时有资源。

## 5. 下一步实战清单

- [ ] 本机 KWOK：4 节点 × 4 GPU，打印 `allocatable.nvidia.com/gpu`
- [ ] 4 个单卡 vLLM Pod 的分布；`kubectl get pods -o wide`
- [ ] `vllm-tp2` 的双卡 Pod；验证“不能跨节点”
- [ ] 16 卡填充后 Pending 事件
- [ ] 碎片实验、quota、priority/preemption
- [ ] （需要真实 GPU）GPU Operator + 单卡 vLLM Pod
- [ ] （需要 2 卡）`--tensor-parallel-size 2`；对比 1 卡吞吐/延迟
- [ ] （可选）KEDA 自定义指标 HPA / Kueue / MIG / 多节点 Ray

> 如果没有真实多卡资源，先把阶段 0 全部跑通；它已经覆盖了多卡 K8s 调度 80% 的**决策概念**。
> 真实 GPU Operator / driver / NCCL 的部分，等有 2×GPU 节点再做。
