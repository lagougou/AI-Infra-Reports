# Multi-GPU Scheduling Lab (KWOK simulation)

这些 manifest 用来学习 **Kubernetes 的 GPU 资源模型和调度**，不是用来在模拟集群里真正跑推理。

## 前置

- Docker（本机已有）
- `kwokctl` + `kwok`（KWOK: Kubernetes WithOut Kubelet）

macOS 安装（任选）：

```bash
brew install kwok
# 或者下载 release 二进制，放到 PATH 里
```

## 建 4 节点 × 4 GPU 的模拟集群

```bash
kwokctl create cluster --name gpu-sim
# 看当前 context 名（通常是 kwok-gpu-sim）
kubectl config get-contexts

kubectl apply -f k8s/multigpu-sim/00-fake-gpu-nodes.yaml

kubectl get nodes \
  -o custom-columns='NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu,ZONE:.metadata.labels.topology\.kubernetes\.io/zone'
```

应该有 4 个节点，每个 `nvidia.com/gpu=4`，总计 16。

## 实验 A：单 GPU 副本

```bash
kubectl apply -f k8s/multigpu-sim/01-vllm-single-gpu.yaml
kubectl get pods -n llm-sim -o wide
kubectl get nodes -o json | jq '.items[] | {name:.metadata.name, gpu:.status.allocatable["nvidia.com/gpu"]}'
```

观察：

- `vllm-single` 的 4 个 Pod 是否 Running（KWOK 会模拟 Running，不真的拉镜像）
- 调度器把它们放在了哪些节点？为什么？

## 实验 B：2 GPU Pod 必须落在同一个节点

```bash
kubectl scale -n llm-sim deployment/vllm-single --replicas=12
sleep 5
kubectl get pods -n llm-sim -o wide
kubectl apply -f k8s/multigpu-sim/02-vllm-tp2.yaml
kubectl get pods -n llm-sim -o wide
```

此时 16 个 GPU 用掉 12 个，剩 4 个（通常每个节点 1 个）；`vllm-tp2` 可能需要
等某个节点空出 2 张卡。跨节点"凑 2 张卡"是不允许的。

```bash
kubectl describe pod -n llm-sim vllm-tp2 | tail -30
```

要观察真正的 `Insufficient nvidia.com/gpu`：把 `vllm-single` 扩到 16 个副本，再提交
`vllm-tp2`；应该看到 Pending 事件。

```bash
kubectl scale -n llm-sim deployment/vllm-single --replicas=16
```

## 实验 C：配额、优先级（可选）

```bash
# GPU 配额：只允许 8 个 GPU（另开 ns 做）
kubectl create namespace quota-demo
kubectl create quota gpu-quota -n quota-demo --hard=requests.nvidia.com/gpu=8,pods=20

# 优先级：高优先级 pod 可以抢占低优先级 pod；用 kubectl describe events 看 Scheduled/Preempted
# 见 docs/12-kubernetes-gpu-lab.md 的说明。
```

## 清理

```bash
kwokctl delete cluster --name gpu-sim
```

> KWOK 只模拟 Node/Pod 状态，不会真的执行容器、也不会做 GPU 计算。
> 真实 NVIDIA Device Plugin / GPU Operator / DCGM 的验证需要真 GPU 节点，见
> `docs/12-kubernetes-gpu-lab.md`.
