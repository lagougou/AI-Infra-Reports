# K8s 监控：kube-prometheus-stack（vLLM + DCGM）

前提：`llm` namespace 的 `vllm-single` 正常运行，`gpu-operator` 的
`nvidia-dcgm-exporter` Service 正常（9400）。

## 1. 安装 kube-prometheus-stack

在 node1 上（需要 helm）：

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update

helm install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace \
  --version 96.11.2 \
  -f kps-values.yaml
```

values 的要点：

- `grafana.adminPassword: admin123`（仅实验用，勿公网暴露）；
- `serviceMonitorSelectorNilUsesHelmValues: false`：让 Prometheus 选中所有
  ServiceMonitor（包括我们在 `llm` / `gpu-operator` 里创建的）；
- 关闭 K3s 不提供的 etcd / controller-manager / scheduler / kube-proxy / coredns
  ServiceMonitor，关闭默认大套告警规则（后面写 LLM/GPU 自己的）；
- Prometheus 保留 2 天（emptyDir，Pod 重建会丢历史，实验用）。

等待 Pod 就绪（首次要拉一些镜像）：

```bash
sudo k3s kubectl -n monitoring get pods -w
```

## 2. 创建 ServiceMonitor

```bash
sudo k3s kubectl apply -f servicemonitor-vllm.yaml
sudo k3s kubectl apply -f servicemonitor-dcgm.yaml
sudo k3s kubectl -n monitoring get servicemonitor -A
```

如果 `gpu-operator` 里已经有自己创建的 ServiceMonitor，不要再重复创建；
本文件使用 `nvidia-dcgm-exporter-lab` 这个独立名字。

## 3. 验证 Targets

```bash
sudo k3s kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090
```

打开 <http://127.0.0.1:9090/targets>。应该能看到：

- `llm/vllm` 有 **2 个** target（两个 vLLM Pod）；
- `gpu-operator/nvidia-dcgm-exporter-lab` 有 **2 个** target（node1 / node3）。

在 Query 页面测试：

```promql
up{service="llm-api"}
vllm:num_requests_running
vllm:kv_cache_usage_perc
DCGM_FI_DEV_GPU_UTIL_RATIO
DCGM_FI_DEV_FB_USED_BYTES
DCGM_FI_DEV_GPU_TEMP_CELSIUS
```

> DCGM 指标名带单位后缀；0.4.x 老教程里的 `DCGM_FI_DEV_GPU_UTIL` / `FB_USED` 在这里不适用。

## 4. Grafana

```bash
sudo k3s kubectl -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80
```

打开 <http://127.0.0.1:3000>：用户名 `admin`，密码 `admin123`。

kube-prometheus-stack 自带一批 K8s dashboard；LLM/GPU 的专用 dashboard 下一步做
（参照 `monitoring/grafana/dashboards/llm-overview.json` 的指标但改成新的 DCGM 名称）。

## 5. 常见问题

- `ServiceMonitor` apply 报 no matches for kind：CRD 还没安装完/安装失败，看
  `kubectl get crd | grep monitoring`。
- Target 是 DOWN：先确认 Pod `llm` / `gpu-operator` 运行、Service port 名字和
  ServiceMonitor 的 `port` 一致。
- Grafana 登录失败：默认 admin 密码由 values 设置；也可以从 secret 读（chart 默认随机），
  但本 values 已显式设成 admin123。

## 6. Grafana dashboard

`llm-k8s-dashboard.json` 是从旧的 `monitoring/grafana/dashboards/llm-overview.json`
改来的 18 面板 dashboard：vLLM 指标 + 新 DCGM 指标名 + 每个 hostname 一条 GPU 曲线。

应用配置（sidecar 会自动发现 `grafana_dashboard=1` 的 ConfigMap）：

```bash
sudo k3s kubectl apply -f llm-dashboard-configmap.yaml
sudo k3s kubectl -n monitoring get configmap llm-inference-dashboard
```

或者通过 Grafana API（不需要 port-forward，用临时 curl Pod）确认 dashboard 已加载：

```bash
sudo k3s kubectl run curl-debug --rm -it --restart=Never --image=curlimages/curl -- \
  curl -s -u admin:admin123 \
  'http://kube-prometheus-stack-grafana.monitoring.svc.cluster.local:80/api/search?type=dash-db'
```

## 7. 告警

```bash
sudo k3s kubectl apply -f prometheusrule-llm.yaml
sudo k3s kubectl -n monitoring get prometheusrule
```

规则包含：vLLM / DCGM target down、waiting queue > 16、KV cache > 90%、
preemptions、GPU 温度 > 85C、TTFT P95 > 500ms。

查 `ALERTS`：

```bash
sudo k3s kubectl run curl-debug --rm -it --restart=Never --image=curlimages/curl -- \
  curl -sG 'http://kube-prometheus-stack-prometheus.monitoring.svc.cluster.local:9090/api/v1/query' \
  --data-urlencode 'query=ALERTS'
```

> Alertmanager 已安装但暂未配置通知 receiver；先看 Prometheus 里规则和 ALERTS 状态。
