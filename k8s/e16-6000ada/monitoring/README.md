# E16 monitoring stack (Prometheus / Grafana / DCGM)

Prerequisites: the new 6000 Ada K3s cluster is up, GPU Operator is running,
and both nodes show `nvidia.com/gpu: 2`. This is the **new temporary cluster**,
not the old 4090 cluster. Commands run on **e16-node1** with the new kubeconfig:

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
```

## 1. Install kube-prometheus-stack

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts || true
helm repo update

helm install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace \
  --version 96.11.2 \
  -f k8s/e16-6000ada/monitoring/kps-values.yaml
```

This is the same version/value profile as the old 4090 lab (`k8s/monitoring/kps-values.yaml`),
with two changes for easy access:

- Grafana Service is `NodePort 30030`
- Prometheus Service is `NodePort 30090` (read-only query API/UI)

`retention: 2d`; `defaultRules.create: false`; etcd/controller/scheduler/kube-proxy/coreDNS
monitors disabled for K3s. Default kube-prometheus-stack dashboards remain enabled.

Wait for pods/images:

```bash
sudo k3s kubectl -n monitoring get pods -w
```

## 2. Add DCGM, vLLM and LLM alerting resources

These need the Prometheus Operator CRDs, so apply after step 1:

```bash
sudo k3s kubectl apply -f k8s/monitoring/servicemonitor-dcgm.yaml
sudo k3s kubectl apply -f k8s/e16-6000ada/monitoring/servicemonitor-vllm-e16.yaml
sudo k3s kubectl apply -f k8s/monitoring/prometheusrule-llm.yaml
sudo k3s kubectl apply -f k8s/monitoring/llm-dashboard-configmap.yaml
```

- `servicemonitor-dcgm.yaml` lives in namespace `gpu-operator` and selects the
  `nvidia-dcgm-exporter` Service (port `gpu-metrics`).
- `servicemonitor-vllm-e16.yaml` lives in namespace `llm` and selects **both**
  `app=vllm-single` (Test A) and `app=vllm-tp2` (Test B).
- `prometheusrule-llm.yaml` has the waiting/KV/preemption/TTFT rules.
- The ConfigMap loads the `llm-k8s-overview` dashboard via Grafana sidecar
  (`grafana_dashboard: "1"`).

## 3. Open the UIs via Tailscale (no port-forward)

Use either new node's 100.x address:

- Grafana: `http://<e16-node-tailscale-ip>:30030`
- Prometheus: `http://<e16-node-tailscale-ip>:30090`
- Grafana login: `admin / admin123` (lab only; never expose publicly)

The dashboard UID is `llm-k8s-overview`.

## 4. Verify

In Prometheus Query, verify these return series:

```promql
up{service="llm-api"}
vllm:num_requests_waiting
vllm:num_requests_running
vllm:kv_cache_usage_perc
vllm:time_to_first_token_seconds_bucket
DCGM_FI_DEV_GPU_UTIL_RATIO
DCGM_FI_DEV_FB_USED_BYTES
```

Expected targets: 2 vLLM targets during Test A; 1 vLLM target during Test B
(TP=2 is one Pod) and 2 DCGM targets (one per node).

## 5. Optional: Jaeger

The E16 values keep `tracing.enabled: false` so the benchmark measures pure
inference. If tracing is wanted later, use `k8s/monitoring/jaeger.yaml` and set
`tracing.enabled: true` for the release (the old chart values point at
`jaeger.monitoring.svc.cluster.local:4317`). The old cluster has its own Jaeger;
do not cross-wire them.
