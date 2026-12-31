# LLM Gateway（FastAPI）

把 vLLM 的 OpenAI 兼容接口包装成项目要求的 API 层：

- `POST /generate`：`prompt` → SSE 流式输出（也支持 `"stream": false`）
- `GET /health`：gateway + 上游 vLLM `/health`
- `GET /metrics`：gateway 自身 Prometheus 指标
- `POST /rag-generate`：已占位，RAG 阶段实现（当前 501）
- `X-API-Key` 或 `Authorization: Bearer` 鉴权
- `/health`、`/metrics` 故意不鉴权（给 kubelet 探针 / Prometheus ServiceMonitor 用）；
  鉴权只覆盖 `/generate` 和 `/rag-generate`。`/health` 只返回 ok/degraded。
- 每个 API key 的滑动窗口 RPM 限流（进程内实现, 单副本）
- 客户端断开时取消上游生成（SSE 连接关闭）

## API

```bash
curl -N http://llm-gateway.llm.svc.cluster.local:8080/generate \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: local-demo-key' \
  -d '{"prompt":"用三句话解释 KV cache","max_tokens":128,"stream":true}'
```

SSE 事件是 `data: {...}\n\n`：

```
{"type":"delta","text":"..."}
{"type":"usage","usage":{...}}
{"type":"done","finish_reason":"stop"}
data: [DONE]
```

非流式：

```bash
curl http://llm-gateway.llm.svc.cluster.local:8080/generate \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: local-demo-key' \
  -d '{"prompt":"say hi","max_tokens":16,"stream":false}'
```

返回 `text`、`finish_reason`、`usage`、`model`。

## 本地测试

```bash
cd services/gateway
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
```

测试用假上游覆盖了鉴权、非流式、SSE、限流、/health 和 /rag-generate 占位。

## K8s 部署

### 1. 创建 API key Secret

不要在仓库里提交真实 key。演示 key 的 RPM 设大一些（50 并发压测用）：

```bash
sudo k3s kubectl -n llm create secret generic llm-gateway-api-keys \
  --from-literal=GATEWAY_API_KEYS='local-demo-key:6000' \
  --dry-run=client -o yaml | sudo k3s kubectl apply -f -
```

格式 `key:rpm,key2:rpm2`。没有 `:rpm` 的 key 使用 `GATEWAY_RATE_LIMIT_RPM`。

### 2. 创建代码 ConfigMap（复用已缓存的 vllm 镜像，不新增镜像）

```bash
sudo k3s kubectl -n llm create configmap gateway-code \
  --from-file=app.py=services/gateway/app.py \
  --dry-run=client -o yaml | sudo k3s kubectl apply -f -
```

### 3. 部署

```bash
sudo k3s kubectl apply -f k8s/gateway/gateway.yaml
sudo k3s kubectl apply -f k8s/gateway/servicemonitor-gateway.yaml
sudo k3s kubectl -n llm rollout status deployment/llm-gateway --timeout=5m
sudo k3s kubectl -n llm get pods,svc -l app=llm-gateway
```

注意 gateway 使用 `vllm/vllm-openai:v0.26.0` 作为运行镜像是为了复用两个节点上
已缓存的 image；生产应按本目录 Dockerfile 构建独立的轻量镜像。

### 4. 从集群内验证

```bash
sudo k3s kubectl -n llm run curl-gw --rm -it --restart=Never \
  --image=curlimages/curl -- \
  curl -sS -H 'X-API-Key: local-demo-key' \
  http://llm-gateway.llm.svc.cluster.local:8080/health
```

流式必须加 `curl -N`：

```bash
sudo k3s kubectl -n llm run curl-gw --rm -it --restart=Never \
  --image=curlimages/curl -- \
  curl -N -sS -H 'Content-Type: application/json' -H 'X-API-Key: local-demo-key' \
  -d '{"prompt":"用三句话解释 KV cache","max_tokens":32,"stream":true}' \
  http://llm-gateway.llm.svc.cluster.local:8080/generate
```

未带 key 应返回 401；超过 RPM 返回 429 和 `Retry-After`。

## 取消

流式使用的是 Starlette `StreamingResponse`，客户端断开后下游生成器会被 cancel，
`async with aiohttp` 的退出会关闭到 vLLM 的连接；vLLM 的 chat SSE 路由带
`with_cancellation`，所以上游请求会被取消。验收时要验证客户端取消后
`vllm:num_requests_running` 在 <100ms 内回落。

实测脚本（在 loadgen Pod 里跑，aiohttp 已是现成依赖）：

```bash
curl -fsSL -o /tmp/cancel_probe.py \
  https://raw.githubusercontent.com/lagougou/AI-Infra-Reports/main/scripts/cancel_probe.py
sudo k3s kubectl -n llm cp /tmp/cancel_probe.py loadgen:/tmp/cancel_probe.py

IPs=$(sudo k3s kubectl -n llm get pods -l app=vllm-single \
  -o jsonpath='{range .items[*]}{.status.podIP}{" "}{end}')
sudo k3s kubectl -n llm exec -it loadgen -- \
  python3 /tmp/cancel_probe.py --vllm-pod-ip $IPs
```

脚本先读两个 vLLM 的 `/metrics` 作为 baseline，经 gateway 发一个流式请求，
收到首个 delta 后关闭客户端连接并开始每 ~20ms 轮询 `vllm:num_requests_running`，
输出从关闭到 running 回到 baseline 的耗时。

## 当前实现边界

- rate limit 状态在单个 gateway 进程内；多副本时应换 Redis/网关级限流
- 未实现 `/rag-generate` 的检索（下一阶段）
- 未实现 `/v1/models` 透传、API key 管理界面等
