# 14 · 真实 2 节点 GPU K8s 实验记录（Vast.ai ×2 RTX 4090）

> 实际执行：2026-12-29。目标不是跑分，而是把「两台真实 GPU 机器 → K8s GPU 资源 →
> GPU Operator → vLLM → Service → 多卡调度边界」整条链路走通。
> 计划见 [12-kubernetes-gpu-lab.md](12-kubernetes-gpu-lab.md)，价格见
> [13-cloud-gpu-pricing.md](13-cloud-gpu-pricing.md)，manifests 在
> [`k8s/multigpu-real/`](../k8s/multigpu-real/)。

## 0. 最终结果

| 项目 | 结果 |
|---|---|
| 节点 | 2 台 Vast.ai VM，`k3s-node1` / `k3s-node2`，均 Ready |
| GPU | 每台 1× RTX 4090 24GB，`nvidia.com/gpu` allocatable = **1 / 1** |
| 驱动 | 580.196.07（内核模块与用户态一致），CUDA 13.0 |
| K3s | v1.37.4+k3s1，server + agent；flannel 走 Tailscale |
| GPU Operator | v26.7.3；`driver.enabled=false`，复用宿主驱动 |
| vLLM | 2 个单卡副本，`1/1 Running`，分别落在 node1 / node2 |
| Service | ClusterIP `llm-api`；集群内 DNS 请求返回 200，模型 `qwen2.5-3b` |
| 2-GPU Pod | `Pending`：`0/2 nodes are available: 2 Insufficient nvidia.com/gpu` |

![两个 vLLM Pod 分别运行在 k3s-node1 / k3s-node2](img/k8s-real-vllm-pods.jpg)

## 1. 环境

- **Vast.ai VM（beta）**：每台 1×RTX 4090 24GB；Ubuntu 22.04；
  实测主机内存约 98GiB、磁盘 130GB；两台位于不同地区。
- **网络**：Vast.ai 没有 VPC 内网；两台都用 Tailscale，得到 `100.x` 地址后互通
  （跨地区 ping 约 144ms）。K3s 的 `--node-ip`、`--flannel-iface=tailscale0` 都指向 Tailscale。
- **K3s**：v1.37.4+k3s1（内置 containerd 2.x，containerd 配置为 v3 格式）。
- **GPU Operator**：v26.7.3（支持 K8s 1.33–1.37）。
- **vLLM**：镜像 `vllm/vllm-openai:v0.26.0`，Qwen2.5-3B-Instruct，`--max-model-len 8192`，
  `VLLM_USE_FLASHINFER_SAMPLER=0`。

> AutoDL 普通实例是容器，里面不能再跑 Docker/K8s；GCP 的结算门槛对个人较麻烦；
> 最终用 Vast.ai 的 **VM 模式**（不是默认 Docker 容器）拿到了完整 Linux + systemd。

## 2. 关键步骤

### 2.1 Tailscale + K3s

两台的 hostname 改唯一后安装 Tailscale；拿到各自 100.x 地址。

node1（k3s server）：

```bash
curl -sfL https://get.k3s.io | \
  INSTALL_K3S_EXEC="server \
    --node-ip=<node1-tailscale-ip> \
    --tls-san=<node1-tailscale-ip> \
    --flannel-iface=tailscale0 \
    --write-kubeconfig-mode 644 \
    --disable traefik --disable servicelb" sh -
```

node2（agent）：

```bash
curl -sfL https://get.k3s.io | \
  K3S_URL=https://<node1-tailscale-ip>:6443 \
  K3S_TOKEN=<node1 的 /var/lib/rancher/k3s/server/node-token> \
  INSTALL_K3S_EXEC="agent \
    --node-ip=<node2-tailscale-ip> \
    --flannel-iface=tailscale0" sh -
```

验证：`sudo k3s kubectl get nodes -o wide`，两台都 Ready。

### 2.2 GPU Operator（预装驱动）

```bash
helm install gpu-operator -n gpu-operator --create-namespace \
  nvidia/gpu-operator --version v26.7.3 \
  --set driver.enabled=false
```

关键：K3s 的 containerd 配置和 socket 不在 GPU Operator 的默认位置，需要把
`toolkit.env` 指到 K3s 路径，并写入 K3s 的 v3 drop-in 目录：

```yaml
# /root/gpu-op-values.yaml（helm upgrade 时使用）
driver:
  enabled: false
toolkit:
  env:
    - name: CONTAINERD_CONFIG
      value: /var/lib/rancher/k3s/agent/etc/containerd/config.toml
    - name: CONTAINERD_SOCKET
      value: /run/k3s/containerd/containerd.sock
    - name: RUNTIME_DROP_IN_CONFIG
      value: /var/lib/rancher/k3s/agent/etc/containerd/config-v3.toml.d/99-nvidia.toml
```

```bash
helm upgrade gpu-operator nvidia/gpu-operator -n gpu-operator \
  --version v26.7.3 --reuse-values -f /root/gpu-op-values.yaml
```

之后验证：

```bash
sudo k3s kubectl get nodes \
  -o custom-columns='NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu'
# k3s-node1 1
# k3s-node2 1

sudo k3s kubectl get pods -n gpu-operator
sudo k3s kubectl get clusterpolicy
```

## 3. 三个真实踩坑

### 3.1 Vast VM 的驱动 / 库版本不一致

刚启动时 `nvidia-smi` 报 580.95.05；之后变成：

```
Failed to initialize NVML: Driver/library version mismatch
NVML library version: 580.196
```

`cat /proc/driver/nvidia/version` 看到已加载内核模块是 **580.95.05**，
`modinfo nvidia` 的磁盘模块是 **580.196.07**，用户态 NVML 库也是 580.196.07。
**只重启 k3s 不够，重启 VM** 后才加载新模块，驱动变成 580.196.07。
这个不一致会让 GPU Operator 的 `driver-validation` 永远失败。

### 3.2 `driver-validation` 循环等“驱动容器”

GPU Operator 日志：

```
Attempting to validate a driver container installation
failed to validate the driver, retrying after 5 seconds
```

根因：host 驱动校验失败；但 `driver.enabled=false`，没有 driver DaemonSet，于是它一直等。
修复：先把宿主 `nvidia-smi` 修好（重启 VM），再让 toolkit 重新校验；重启后正常。

### 3.3 `no runtime for "nvidia" is configured`

工具链修复后，GFD/device-plugin 的 Pod 仍然：

```
FailedCreatePodSandBox ... no runtime for "nvidia" is configured
```

因为 GPU Operator 默认配置的是 `/etc/containerd/config.toml`，而 K3s 实际在
`/var/lib/rancher/k3s/agent/etc/containerd/config.toml`。用 §2.2 的三个 `toolkit.env`
做 Helm upgrade 后，toolkit 写入 K3s 的 `config-v3.toml.d/99-nvidia.toml`，问题消失。

## 4. 验证结果

### 4.1 节点 GPU 资源 + CUDA 冒烟

```bash
sudo k3s kubectl get nodes \
  -o custom-columns='NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu'
# k3s-node1 1
# k3s-node2 1
```

`gpu-smoke` Pod（`01-cuda-smoke.yaml`）在容器内看到：

```
GPU 0: NVIDIA GeForce RTX 4090
NVIDIA-SMI 580.196.07    Driver Version: 580.196.07    CUDA Version: 13.0
24564MiB
```

说明 scheduler → device plugin/CDI → nvidia runtime → 容器内 GPU 这条链路是通的。

### 4.2 两个单卡 vLLM 副本

```bash
sudo k3s kubectl -n llm get pods -o wide
```

实际：

```
gpu-smoke    0/1 Completed  node2
vllm-single-...-4csbg  1/1 Running  node1  10.42.0.24
vllm-single-...-rzjkg  1/1 Running  node2  10.42.1.17
```

两个副本各申请 `nvidia.com/gpu: 1`，调度器自动一节点一个。

### 4.3 Service 集群内访问

创建 ClusterIP Service 后，从集群内一个临时 curl Pod：

```bash
kubectl run curl-debug --rm -it --restart=Never --image=curlimages/curl -- \
  curl -v http://llm-api.llm.svc.cluster.local:8000/v1/models
```

结果：

- `llm-api.llm.svc.cluster.local` 解析到 Service ClusterIP
- HTTP `200 OK`
- JSON：`id: qwen2.5-3b`，`root: Qwen/Qwen2.5-3B-Instruct`，`max_model_len: 8192`

这证明 `Service DNS → kube-proxy → 后端 Pod → vLLM API` 链路工作。

> **踩坑：Service 名不能叫 `vllm`。** 第一次创建叫 `vllm` 的 Service 时请求成功；
> 但把 Deployment 缩到 0 再扩回 2 后，新 Pod 都启动失败：
> `ValueError: VLLM_PORT 'tcp://10.43.191.120:8000' appears to be a URI`。
> 原因是 Kubernetes 默认为同 namespace 的 Service 向 Pod 注入
> `VLLM_PORT=tcp://<ClusterIP>:<port>`，而 vLLM 自己也用 `VLLM_PORT` 环境变量，
> 期望的是纯端口号。修复：Service 改名为 `llm-api`，并在 Deployment 模板中
> 设 `enableServiceLinks: false`，然后重建 Pod。Service 对象本身在 Pod 创建后改名，
> 不会更新已有 Pod 的环境变量，必须重建 Pod 才生效。

修复后再次从临时 curl Pod 访问：

```
llm-api.llm.svc.cluster.local → 10.43.90.234:8000
HTTP/1.1 200 OK
{"object":"list","data":[{"id":"qwen2.5-3b",...,"max_model_len":8192}]}
```

→ `Service → Endpoints → vLLM API` 在改名重建后完全恢复。

### 4.4 2 卡 Pod 不能跨节点

```bash
sudo k3s kubectl apply -f 03-vllm-tp2-pending.yaml
sudo k3s kubectl -n llm get pod vllm-tp2-pending -o wide
sudo k3s kubectl -n llm describe pod vllm-tp2-pending | sed -n '/Events:/,$p'
```

实际：

```
STATUS    Pending
NODE      <none>
Events: Warning FailedScheduling ... 0/2 nodes are available:
  2 Insufficient nvidia.com/gpu.
  preemption: 0/2 nodes are available: 2 Preemption is not helpful for scheduling.
```

**含义**：`nvidia.com/gpu` 是按节点计数的 extended resource；一个 Pod 要求的 2 张 GPU 必须在
同一台机器上。集群总数是 2，不代表它们能拼给同一个 Pod。

**已执行严格对照**：先把 `vllm-single` 缩到 0 个副本、确认两个 vLLM Pod 完全消失
（`gpu-smoke` 是 Completed、不占 GPU），此时两台节点各空出 1 张 GPU、**总空闲 2 张**。
再把同一个 2-GPU Pod 提交，Events 仍然是：

```
0/2 nodes are available: 2 Insufficient nvidia.com/gpu
preemption: 0/2 nodes are available: 2 Preemption is not helpful for scheduling
```

所以它不是“没有空闲 GPU”，而是**调度器按节点记账，不会把两个节点各 1 张 GPU 合成一个 2 卡 Pod**。
对照组做完后必须执行：

```bash
sudo k3s kubectl -n llm delete pod vllm-tp2-pending
sudo k3s kubectl -n llm scale deployment vllm-single --replicas=2
```

## 5. 局限 / 这个实验没做什么

- Vast.ai VM 是 beta 的第三方市场资源；两台跨地区、延迟约 144ms，不是生产级集群。
- 只有 1 个 control-plane 节点；没有 HA；没有 etcd 冗余。
- 没有做 vLLM 吞吐 / 延迟压测，因此不能拿云上 4090 的数字与 AutoDL 4090D 直接对比。
- 没有 HPA/KEDA、HPA 指标、MIG、时间片、配额、preemption 和 Ingress/TLS 鉴权。
- 目前 Deployment 未加 readinessProbe；生产应加（避免模型还没加载就接流量）。
- Service 是 ClusterIP（名字 `llm-api`），只在集群内可达；本机测试用 `kubectl port-forward svc/llm-api 8000:8000`。

## 6. 清理

```bash
sudo k3s kubectl delete namespace llm
# 如不再需要 GPU Operator:
# helm uninstall gpu-operator -n gpu-operator
# sudo k3s kubectl delete namespace gpu-operator
# 最后在 Vast.ai 控制台停止/删除两台 VM（停掉 GPU 计费）。
```

## 7. 复现清单

- [k8s/multigpu-real/README.md](../k8s/multigpu-real/README.md)
- `00-namespace.yaml`：namespace llm
- `01-cuda-smoke.yaml`：1 卡 CUDA 冒烟
- `02-vllm-single.yaml`：2 副本单卡 vLLM Deployment
- `03-vllm-tp2-pending.yaml`：2 卡 Pod（应 Pending）
- `04-vllm-service.yaml`：ClusterIP Service（`llm-api`，避开 `VLLM_PORT` 注入）
- [k8s/two-node-preflight.sh](../k8s/two-node-preflight.sh)：租机前的环境预检
