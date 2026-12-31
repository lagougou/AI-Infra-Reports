# E16 monitoring stack (Prometheus / Grafana / DCGM)

Prerequisites: the new 6000 Ada K3s cluster is up, GPU Operator is running,
and both nodes show `nvidia.com/gpu: 2`. This is the **new temporary cluster**,
not the old 4090 cluster. Commands run on **e16-node1** with the new kubeconfig:

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
```

> **Tracing overlay 不是独立的 values 文件。** `-f .../values-tracing-*.yaml` 必须和
> `-f k8s/e16-6000ada/values-tp2.yaml`（或 `values-replicas.yaml`）一起用，否则 chart
> 会回到默认值：`monitoring.serviceMonitor.enabled=true`、`prometheusRule.enabled=true`，
> 与这里手工 apply 的 `llm-gpu-lab` PrometheusRule / `e16-vllm` ServiceMonitor 冲突，
> Helm 会报 ownership/label 错误。出现冲突时不要删除监控资源来迁就 chart，补上基础
> values 再 `helm upgrade --install` 即可。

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

The E16 vLLM values keep `tracing.enabled: false` so the default benchmark measures
pure inference. To enable tracing, first deploy the E16 Jaeger (same all-in-one
image as the old lab, UI NodePort **30086**, OTLP gRPC 4317, in-memory storage):

```bash
sudo k3s kubectl apply -f k8s/e16-6000ada/monitoring/jaeger.yaml
sudo k3s kubectl -n monitoring rollout status deployment/jaeger --timeout=5m
```

Then add the matching overlay when deploying vLLM:

```bash
# Test A: 2 replicas × TP1
helm upgrade --install vllm k8s/charts/vllm-single -n llm \
  -f k8s/e16-6000ada/values-replicas.yaml \
  -f k8s/e16-6000ada/monitoring/values-tracing-replicas.yaml

# Test B: 1 replica × TP2
helm upgrade --install vllm k8s/charts/vllm-single -n llm \
  -f k8s/e16-6000ada/values-tp2.yaml \
  -f k8s/e16-6000ada/monitoring/values-tracing-tp2.yaml
```

The overlays set `OTEL_SERVICE_NAME` to `e16-vllm-replicas` / `e16-vllm-tp2` and
send traces to `grpc://jaeger.monitoring.svc.cluster.local:4317`.

Open Jaeger UI via Tailscale: `http://<e16-node-tailscale-ip>:30086`.
After some requests, `/api/services` should list `e16-vllm-replicas` or
`e16-vllm-tp2` (plus `jaeger-all-in-one` — that is Jaeger's own self-monitoring
trace; do not mistake it for a vLLM trace).

To also emit a client span, the existing bench supports:

```bash
sudo k3s kubectl -n llm exec -it loadgen -- python3 /scripts/bench.py \
  --url http://llm-api.llm.svc.cluster.local:8000/v1/chat/completions \
  --model qwen2.5-3b --concurrency 50 --requests-per-level 400 \
  --max-tokens 128 --prompt-chars 800 --unique-prompt \
  --trace-endpoint http://jaeger.monitoring.svc.cluster.local:4317 \
  --trace-service llm-bench --out /tmp/e16-tracing-c50.csv
```

The traces are in-memory only. The old 4090 cluster owns the old Jaeger
(100.95.127.9:30086); this new one is independent.
