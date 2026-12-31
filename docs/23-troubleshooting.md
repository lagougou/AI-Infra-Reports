# 23 · Top-15 troubleshooting runbook

> 只收录本仓库真实遇到过的问题（E15/E16 与 gateway/RAG 实验），每条给出症状、证据命令、
> 原因和修复。只在对应证据出现时按“修复”操作，不要无脑套用。

先看四层：**节点/GPU → Kubernetes → vLLM → gateway**。每层至少看 `kubectl get pods/events`、
对应 Pod 日志与 `/metrics`，避免把 gateway 的问题修到 vLLM 上（例如 docs 21 的 50 并发 tail）。

## 索引

| # | 症状 | 先看 |
|---|---|---|
| 1 | Pod `Pending`，事件 insufficient `nvidia.com/gpu` | `kubectl describe pod` |
| 2 | `nvidia-smi` 失败 / driver/library mismatch | 两节点 driver 版本、reboot |
| 3 | vLLM `VLLM_PORT` 冲突、启动失败 | Service 名、注入环境变量 |
| 4 | 集群内 FQDN 查询超时 | Tailscale accept-dns / resolv.conf |
| 5 | `helm` 连接 localhost:8080 refused | KUBECONFIG 未 export |
| 6 | Helm 不能接管已有资源 / `--take-ownership` unsupported | Helm 版本、旧手工对象 |
| 7 | KEDA/HPA 不扩或扩了来不及 | ScaledObject/HPA events、冷启动 |
| 8 | 高负载慢，但 CPU/内存/KV 都不高 | waiting/running/GPU/KV 指标 |
| 9 | vLLM 启动很慢、readiness 抖动 | startupProbe/模型加载时间 |
| 10 | gateway readiness 503（health upstream failed） | `/health` 上游 timeout |
| 11 | gateway c50 TTFT p95 很高 | Locust vs aiohttp bench、loop lag |
| 12 | upstream `Connection reset` / `ServerDisconnectedError` | gateway 是否重启、连接池 |
| 13 | Service endpoint 是否掉到 1 个 | events、EndpointSlice、KSM 指标缺失 |
| 14 | Prometheus/Grafana 没数据、Jaeger 看错 trace | target/service、指标名 |
| 15 | RAG ingest 统计不一致或重启后无文档 | doc_id 去重、内存态 |

---

## 1. `nvidia.com/gpu:2` Pending，`nvidia.com/gpu:1` 能调度

**原因**：Kubernetes 不会跨两个节点拼一张卡。2 个节点各有 1 张 GPU 时，要求 2 GPU 的 Pod
不可能被调度；可调度的是 2 个各要 1 GPU 的 replica。

```bash
kubectl -n llm describe pod <pending-pod> | tail -30
kubectl get nodes -o custom-columns='NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu'
```

**修复**：用 2 replicas × `nvidia.com/gpu:1`，或真的租一台单节点 2×GPU 的机器（E16）。
这不是 vLLM 配置问题。

## 2. GPU Operator 已跑但 `nvidia-smi` 失败：driver 版本 mismatch

**症状**：`nvidia-smi` 报 driver/library mismatch；`/run/nvidia-persistenced/socket` 不存在；
GPU pod 无法使用 GPU。两节点都曾出现内核 driver `580.95.05` 与用户态 `580.196.07` 不一致。

```bash
nvidia-smi
cat /proc/driver/nvidia/version
nvidia-smi --query-gpu=driver_version --format=csv,noheader
```

**修复**：**reboot 节点**；两个节点最终都要求 driver **580.196.07**。建议 `apt-mark hold`
nvidia 相关包并检查 unattended-upgrades，避免再次升级内核 driver 而用户态没变。

## 3. vLLM 起不来，环境里多了 `VLLM_PORT`

**原因**：Service 名不能叫 `vllm`。Kubernetes 会注入 `VLLM_PORT=tcp://10.x.x.x:8000`，
和 vLLM 自己的 `VLLM_PORT` 冲突。

**修复**：Service 改叫 `llm-api`，并给 vLLM pod `enableServiceLinks: false`。

```bash
kubectl -n llm exec deploy/vllm-single -- env | grep -E 'VLLM_|LLM_API'
# 检查 Service 名
kubectl -n llm get svc
```

## 4. 集群内 Pod 解析 FQDN 超时

**症状**：`llm-api.llm.svc.cluster.local` 解析超时；CoreDNS 日志显示到 `10.0.2.3:53` 超时；
Pod `/etc/resolv.conf` 多出 `search tailXXXX.ts.net`，`ndots:5` 让 FQDN 又被拼后缀。

**原因**：Tailscale `accept-dns=true` 把 search domain 注入了节点 resolver。

**修复**：两节点 `sudo tailscale set --accept-dns=false`（之后新 Pod 才干净）；临时可在
FQDN 末尾加 `.`（`llm-api.llm.svc.cluster.local.`）或用 `-n llm` 短名。
复核：`resolvectl status`、`cat /etc/resolv.conf`、`kubectl -n llm exec loadgen -- getent hosts llm-api...`。

## 5. `helm list` 报 localhost:8080 connection refused

**原因**：helm 没用 kubeconfig；k3s 的 kubeconfig 在 `/etc/rancher/k3s/k3s.yaml`。
`sudo k3s kubectl` 能工作不代表 helm 能。 

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
helm list -n llm
```

如果用了 `sudo helm` 别忘记 `sudo -E` 或重新 export。

## 6. Helm 不能接管旧手工资源

**症状**：`helm install` 报 ownership 冲突；Helm 3.16 不支持 `--take-ownership`。
旧手工创建的 ServiceMonitor / PrometheusRule 在 `monitoring` 命名空间，Helm release 在 `llm`。

**处理**：先 `kubectl get ... -o yaml` 留档，删除**仅本实验的**旧 Deployment/Service/PDB/
ServiceMonitor/PrometheusRule，再 `helm install`；不要删共享的 kube-prometheus-stack 资源。
迁移后验证 `helm list -n llm` 与 `kubectl get servicemonitor -n monitoring llm-...`。

## 7. KEDA 扩了 1→2，但请求已经结束了（冷启动）

**证据**：`kubectl -n llm get scaledobject,hpa`；`kubectl get events -n llm --sort-by=.lastTimestamp`；
HPA 事件 `SuccessfulRescale` 之后新 Pod 仍 `startupProbe` 失败/加载中。
阈值 8/poll 15s 时只在负载末扩；4/poll 5s 时很快扩，但新 Pod 约 3 分钟还在启动，没帮到短突发。

**结论**：2 台 VM 一直在付费，缩 1 不省钱；实验最终用**固定 2 副本**，并
`helm upgrade vllm ... --set autoscaling.keda.enabled=false`。验证 `get hpa,scaledobject` 无资源。
不要为了“看起来有 HPA”而保留对短突发无效的扩缩容。

## 8. 高负载慢：先分清 waiting / GPU / KV / CPU

查 Prometheus：

```promql
max_over_time(vllm:num_requests_waiting[30m])
max_over_time(vllm:num_requests_running[30m])
max_over_time(vllm:gpu_cache_usage_perc[30m])
max_over_time(node_cpu_seconds_total[30m])
```

c=100（prompt 平均 1004 token、max_tokens=256）时：TTFT p95 1631ms、吞吐 2620 tok/s，
GPU 100%、450W、60°C；Node CPU <10%、Pod CPU ~0.11 core、KV 最高 ~13%、waiting/running 有排队。
**结论是 GPU/queue-bound，不是 CPU/内存/KV-bound**，不要盲目加 CPU。

## 9. vLLM 启动慢 / readiness 抖动

startupProbe 用 `/health`（90×10s，最长 15 分钟）；模型加载约 2–3 分钟。启动期间不要用
readiness 作为“服务挂了”的判断；liveness 不应误杀启动中的引擎。

```bash
kubectl -n llm describe pod -l app=vllm-single | grep -A3 -E 'Startup|Readiness|Liveness'
kubectl -n llm logs -l app=vllm-single --tail=100
```

如果 `/health` 自身在负载下超时，readiness 会把健康 pod 摘出 Service。先查 evidence，
再调 `timeoutSeconds/failureThreshold` 或把 readiness 改成 TCP/local `/readyz`。

## 10. gateway `/health` 503：`health upstream failed: TimeoutError`

gateway `/health` 会调用 vLLM `/health`；原代码写死 **2s** 超时，负载下会打印空异常的
`health upstream failed:`（TimeoutError 的 str 为空）并返回 503，readiness 连续失败会摘流量。

**修复**：`GATEWAY_HEALTH_TIMEOUT_S` 默认 5s；K8s readinessProbe `timeoutSeconds: 6`。
日志现在打印异常类型。若事件里只有 gateway 自己滚动更新时的 connection refused/503，
别误判为 vLLM 故障。长期建议 readiness 用本地 `/readyz`，不要把上游健康绑进 gateway readiness。

## 11. gateway c50 TTFT p95 高：别只信 Locust

先后用 Locust 50 users 和 aiohttp `scripts/gateway_bench.py` 都复现过 p95 ~3.4s；
后来换 aiohttp 还出现 1.2–1.25s 的间歇轮次，但好轮次 362–441ms。诊断顺序：

1. 直连 `scripts/bench.py`（c50, unique prompt）→ 383–483ms，后端正常
2. 查 gateway 指标：`gateway_event_loop_lag_max_seconds`、`gateway_upstream_response_headers_seconds`、
   `gateway_upstream_first_delta_seconds`、`gateway_time_to_first_token_seconds`、`gateway_streams_active`
3. 查 vLLM：`vllm:time_to_first_token_seconds` p95、`num_requests_waiting`、per-pod success
4. 10m 窗口可能已滚过 bad run；每次 bench 完立刻用 `[3m]` 查，别等跑完下一轮

已见过：CPU 0.15–0.38 core、loop lag max 33ms、headers p95 78–95ms，均不是 CPU 饱和；
**间歇性退化根因尚未完全确认**，不要归因到 OTel。好轮次已连续 5 轮 p95<500ms。

## 12. `Connection reset by peer` / `ServerDisconnectedError`

- 之前 gateway 日志出现 upstream 3 次 `[Errno 104] Connection reset by peer`，benchmark 失败 3/400
- 另一轮 client 见 2 次 `ServerDisconnectedError('Server disconnected')`，但 gateway Pod
  `RESTARTS=0`、无 traceback、无 OOM（RSS ~53MB / limit 512Mi）
- 先查 `kubectl get pods -l app=llm-gateway` 和 `logs deploy/llm-gateway --tail=200`，排除 crash；
  再区分 upstream aiohttp 与 client 侧。aiohttp keep-alive 空闲后被 vLLM 关闭可能是原因之一，
  尚未最终证实；可做 `TCPConnector(force_close=True)` 对照实验。

## 13. Service 端点是否只剩 1 个（无法用 `kube_endpoint_address_available`）

在这套 kube-prometheus-stack 里该 KSM metric **返回空**（不是 0），不能据此判断。
先看 `kubectl get events -n llm --sort-by=.lastTimestamp | grep -iE 'unhealthy|readiness'`；
事件里没有 vLLM Unhealthy，因此“端点掉到1”的假设未确认。可现场 watch：
`kubectl -n llm get endpointslices -l kubernetes.io/service-name=llm-api -w`，
或查 `kube_pod_status_ready`（若 KSM 暴露）；必要时直接 `kubectl get endpoints llm-api`。
bad run 吞吐 ~29.8 req/s 接近单卡（~31.7），但直接证据不足，保留为未决假设。

## 14. Prometheus/Grafana 没数据、Jaeger 看错 trace

- ServiceMonitor 在 `monitoring` ns；先查 `up{service="llm-gateway"}` / `up{service="llm-api"}`；
  `/metrics` 给 Prometheus 抓取返回 200 不代表 ServiceMonitor 已选中（看 label/port 名）。
- GPU SM clock panel 没数据 → 删掉；多卡 KV legend 用 `{{pod}}`，旧 pod series 归零是正常的。
- Jaeger 的 `jaeger-all-in-one` 会有自己 `/api/traces` 的自监控 trace；要选
  `service="vllm-single"` 或 `service="llm-bench"`，别拿自监控 trace 当 LLM trace。
- `--collect-detailed-traces=model` 在 vLLM 0.26 V1 不生效（每请求仍 client+server 两个 span）；
  OTel 1.40 大流量长跑泄漏只是 issue 风险，不能用来解释一次 400 请求的异常。

## 15. RAG：ingest 统计不一致 / 重启后文档消失

同一 `doc_id` 重复 ingest 曾出现 `chunks:1` 但 `stats.chunks:2`；修复为**同 doc_id 替换旧
chunks**（test 覆盖）。`RagStore` 是内存态，gateway 重启后清空，要重新 ingest。
这是 hashed BoW 512 维 embedding + list cosine 的 MVP，不是语义检索，换
sentence-transformers/Chroma 时只改 `rag.py`。见 docs/21 §6。

---

## 次级坑（不计入 Top-15）

- `kubectl run` 后立刻 `logs/delete`：Pod 还在 `ContainerCreating`，日志为空；应
  `kubectl wait --for=jsonpath='{.status.phase}'=Succeeded pod/...` 后再 logs/delete。
  `curlimages/curl:latest` 默认 Always 拉取；用 `--image-pull-policy=IfNotPresent`。
  临时查询改用 `loadgen` 的 Python `scripts/prom_query.py` 更稳。
- Locust 安装失败 `Cannot uninstall blinker 1.4`：用 `pip install --ignore-installed blinker locust`
  或 `--target /tmp/locust_pkgs`；而且 Locust 的客户端开销要用 aiohttp bench 交叉验证。
- Vast.ai 公网不能访问 NodePort；优先 Tailscale IP（Grafana 30030、Jaeger 30086）。
  SSH 隧道的健康检查很慢（约7s），不是 vLLM 真实延迟，实验里避免用它做 SLO 测量。
- 改 Helm values 后要验证真实 StatefulSet/Deployment：`helm get values vllm -n llm`、
  `kubectl get hpa,scaledobject -n llm`；KEDA 关闭后还要确认 2 个 vLLM 副本 Ready。
