# vllm-single Helm chart

把当前的 2×4090 K8s vLLM 部署封装成一个 Helm chart：

- Deployment（2 副本、单 GPU/副本、Recreate）
- Service `llm-api`
- startup/readiness/liveness probes + preStop + `terminationGracePeriodSeconds`
- PDB `minAvailable: 1`
- vLLM ServiceMonitor（`/metrics`）
- PrometheusRule（vLLM / DCGM / TTFT 告警）

默认值就是 E15 的当前最佳配置：

- `Qwen/Qwen2.5-3B-Instruct`，`--served-model-name qwen2.5-3b`
- `--max-num-batched-tokens 1024`
- `--max-model-len 8192`
- OTLP tracing → `jaeger.monitoring.svc.cluster.local:4317`
- 2 副本

## 校验

```bash
# helm upgrade/install needs the kubeconfig; lint/template do not.
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

helm lint .
helm template vllm . -n llm > /tmp/vllm-chart-rendered.yaml
```

## 新集群安装

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

sudo k3s kubectl create namespace llm --dry-run=client -o yaml | sudo k3s kubectl apply -f -

helm upgrade --install vllm . -n llm \
  --set monitoring.namespace=monitoring

sudo k3s kubectl -n llm rollout status deployment/vllm-single --timeout=15m
sudo k3s kubectl -n llm get pods,pdb,svc | grep -E 'vllm|llm-api|NAME'
```

如果集群没有 Prometheus Operator CRD：

```bash
helm upgrade --install vllm . -n llm \
  --set monitoring.serviceMonitor.enabled=false \
  --set monitoring.prometheusRule.enabled=false
```

## 从手工 kubectl 部署迁移（当前集群）

chart 产生的资源名和原来的手工 manifests 一致（Deployment/PDB `vllm-single`、
Service `llm-api`、ServiceMonitor `vllm`、PrometheusRule `llm-gpu-lab`），但
**PrometheusRule/ServiceMonitor 放到了 `monitoring` namespace**。

当前集群最简单的是先删除手工资源，再让 Helm 接管。这个操作会重建 vLLM Pod，
期间 `llm-api` 没有后端，请在维护窗口做：

```bash
sudo k3s kubectl -n llm delete deployment vllm-single
sudo k3s kubectl -n llm delete service llm-api
sudo k3s kubectl -n llm delete pdb vllm-single
sudo k3s kubectl -n llm delete servicemonitor vllm
sudo k3s kubectl -n monitoring delete prometheusrule llm-gpu-lab

cd k8s/charts/vllm-single
helm upgrade --install vllm . -n llm
```

安装后验证：

```bash
sudo k3s kubectl -n llm get deploy,pods,svc,pdb,servicemonitor
sudo k3s kubectl -n monitoring get prometheusrule llm-gpu-lab
sudo k3s kubectl -n llm get endpoints llm-api
```

若使用 Helm ≥3.17，可尝试 `--take-ownership` 接管已有资源；但本仓库没有在当前
Helm 3.16 上验证这个路径，上面的删除后安装是已写明的最简单路径。

## 常用 values

| value | 默认 | 说明 |
|---|---|---|
| `replicaCount` | `2` | GPU 节点数决定上限 |
| `engine.maxNumBatchedTokens` | `1024` | E15-4 最佳值；4096 明显更差 |
| `model.id` / `model.servedName` | Qwen2.5-3B | 修改后要同步 readiness/负载测试 |
| `tracing.enabled` / `tracing.endpoint` | true / Jaeger OTLP | 关闭则不加 `--otlp-traces-endpoint` |
| `probes.*` | startup 15min / ready 10s / live 20s | 见 values.yaml |
| `pdb.minAvailable` | `1` | 2 副本时允许 1 个中断 |
| `monitoring.namespace` | `monitoring` | ServiceMonitor / PrometheusRule 的 namespace |
| `monitoring.*.enabled` | true | 没有 CRD 时关闭 |
| `hfCache.hostPath` | `/var/lib/vllm/hf-cache` | 两个节点各自缓存模型 |

修改后重新渲染和验证：

```bash
helm diff upgrade vllm . -n llm   # 若安装 helm-diff plugin
helm upgrade vllm . -n llm
sudo k3s kubectl -n llm rollout status deployment/vllm-single --timeout=15m
```

## 可选：KEDA 按 waiting queue 扩缩容

GPU 只有 2 张，所以 `minReplicaCount: 1`、`maxReplicaCount: 2`。KEDA 的
Prometheus scaler 每 15s 查询：

```
sum(vllm:num_requests_waiting) or vector(0)
```

使用 `AverageValue`（阈值 4/pod、5s 轮询）。这是第一轮 KEDA 试验后的修正：
原阈值 8、15s 轮询时，c=50 的 63s 负载只在末尾短暂让 waiting 达到 10，HPA 到
负载结束才扩到 2。先降低阈值/轮询间隔，再用更长的负载验证。缩容有 300s
cooldown + 300s stabilization，避免流量刚停就缩。

先安装 KEDA（需 KUBECONFIG）：

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
helm repo add kedacore https://kedacore.github.io/charts
helm repo update
helm install keda kedacore/keda --namespace keda --create-namespace --version 2.21.2
sudo k3s kubectl -n keda get pods
sudo k3s kubectl get crd scaledobjects.keda.sh
```

然后开启 chart 的 ScaledObject：

```bash
helm upgrade vllm . -n llm --set autoscaling.keda.enabled=true
sudo k3s kubectl -n llm get scaledobject,hpa
```

验证扩缩容时：负载持续足够长（KEDA 每 15s 才评估，扩容后的 Pod 还要加载模型），
观察 `kubectl -n llm get pods -w` 和 Deployment replicas。空闲约 5 分钟后应回到
1 个副本；负载来临时要从 1 个副本扩到 2 个，需要预留模型加载时间。

关闭 KEDA 扩缩容回到固定 2 副本：

```bash
helm upgrade vllm . -n llm --set autoscaling.keda.enabled=false
```
