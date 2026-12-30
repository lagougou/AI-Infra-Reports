# 真实 2 节点 GPU K8s 实验

前提：两台 Vast.ai VM 均已 Ready，`kubectl get nodes -o wide` 显示：
- `k3s-node1`、`k3s-node2`
- 每台 `nvidia.com/gpu: 1`

```bash
sudo k3s kubectl get nodes \
  -o custom-columns='NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu'
```

## 1. GPU 冒烟测试

```bash
sudo k3s kubectl apply -f 00-namespace.yaml
sudo k3s kubectl apply -f 01-cuda-smoke.yaml

sudo k3s kubectl -n llm get pod gpu-smoke -o wide
sudo k3s kubectl -n llm logs gpu-smoke
```

期望：Pod 在一个节点上运行并显示 RTX 4090，日志是 `nvidia-smi` 的输出。
如果没有 GPU capacity 或 `no runtime for "nvidia"`，先回到 GPU Operator 排错。

## 2. 部署 2 个单卡 vLLM 副本

```bash
sudo k3s kubectl apply -f 02-vllm-single.yaml
sudo k3s kubectl -n llm get pods -o wide -w
```

- 两个 Pod 应该分别落在 node1 和 node2；
- 首次需要拉取 vLLM 镜像和下载 Qwen2.5-3B-Instruct（模型约 6GB/节点）；
- 查看日志：`sudo k3s kubectl -n llm logs deploy/vllm-single --tail=100`；
- 等待日志出现 `Application startup complete`。

访问测试（在 node1 上）：

更规范的方式是创建一个 `Service` 作为稳定的集群内入口：

```bash
sudo k3s kubectl apply -f 04-vllm-service.yaml

# ClusterIP 只能在集群内访问，做本机测试时用 port-forward
sudo k3s kubectl -n llm port-forward svc/llm-api 8000:8000
# 另开一个终端或本机 SSH 隧道里：
curl http://127.0.0.1:8000/v1/models
```

`kubectl port-forward deploy/vllm-single` 只选一个 Pod，是调试手段；
`port-forward svc/llm-api` 通过 Service 的 Endpoints 选择一个后端，是更接近正式访问的入口。

> Service 不要叫 `vllm`：Kubernetes 会给 Pod 注入 `VLLM_PORT=tcp://<ClusterIP>:8000`，
> 与 vLLM 自己的 `VLLM_PORT` 环境变量冲突，Pod 会在启动时报
> `ValueError: VLLM_PORT 'tcp://...' appears to be a URI`。
> 本目录的 Deployment 已同时设置 `enableServiceLinks: false`。
真正对集群外提供服务还需要 NodePort / LoadBalancer / Ingress，并考虑 TLS 和鉴权。

## 3. 验证“跨节点不能拼卡”

```bash
sudo k3s kubectl apply -f 03-vllm-tp2-pending.yaml
sudo k3s kubectl -n llm get pod vllm-tp2-pending -o wide
sudo k3s kubectl -n llm describe pod vllm-tp2-pending | tail -30
```

期望：Pod 保持 `Pending`，Events 里是 `Insufficient nvidia.com/gpu`。
看完后删除它，避免一直占着调度队列：

```bash
sudo k3s kubectl -n llm delete pod vllm-tp2-pending
```

## 4. 清理

```bash
sudo k3s kubectl delete namespace llm
```

需要保留模型缓存时注意：缓存位于每个节点的 `/var/lib/vllm/hf-cache`，
删 namespace 不会清掉它。


## 5. 在集群内做基线压测

用 `loadgen` Pod（集群内访问 `llm-api`，避免把 Mac 的 Tailscale 延迟算进去）。

```bash
curl -fsSL -o /tmp/bench.py \
  https://raw.githubusercontent.com/lagougou/AI-Infra-Reports/main/scripts/bench.py

sudo k3s kubectl -n llm create configmap bench-script \
  --from-file=bench.py=/tmp/bench.py
sudo k3s kubectl apply -f 05-loadgen-pod.yaml

sudo k3s kubectl -n llm get pod loadgen -o wide
sudo k3s kubectl -n llm exec -it loadgen -- python3 /scripts/bench.py \
  --url http://llm-api.llm.svc.cluster.local:8000/v1/chat/completions \
  --model qwen2.5-3b \
  --concurrency 1,4,8,16,32,50 \
  --max-tokens 128 --prompt-chars 800 \
  --unique-prompt --out /tmp/baseline.csv

sudo k3s kubectl -n llm cp loadgen:/tmp/baseline.csv ./baseline.csv
```

跑完后 `kubectl -n llm delete pod loadgen`。注意 `--model` 是 `qwen2.5-3b`，
不是 `Qwen2.5-3B`（这是 `--served-model-name` 设置的名字）。
