# LLM Gateway（FastAPI）

把 vLLM 的 OpenAI 兼容接口包装成项目要求的 API 层：

- `POST /generate`：`prompt` → SSE 流式输出（也支持 `"stream": false`）
- `GET /health`：gateway + 上游 vLLM `/health`
  - `/health` 调上游 `/health` 的 timeout 由 `GATEWAY_HEALTH_TIMEOUT_S` 控制，默认 **5s**；
    K8s readinessProbe 的 `timeoutSeconds` 设为 **6s**
- `GET /metrics`：gateway 自身 Prometheus 指标
- `POST /rag-ingest`：把文档分块写入内存向量库
- `POST /rag-generate`：检索 top-k 上下文 → 注入 prompt → 生成并返回 citations（支持 `stream`）
- `GET /rag/stats`：文档块数量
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

测试用假上游覆盖了鉴权、非流式、SSE、限流、/health、RAG ingest/generate。

## 最小 RAG（MVP）

`rag.py` 是零外部依赖的最小实现：

- 分块：按段落，单块 ≤600 字符，长段落 80 字符 overlap
- embedding：英文词 + 中文字符 bigram 的 signed hashing（512 维），不是语义模型
- vector store：进程内 list + cosine；数据在 gateway 重启后丢失
- `/rag-generate` 返回 `citations`（doc/chunk/score/text 摘要）

这满足接口与流程（ingest → chunk → vector → retrieve → injection → generation），
但质量上限受 hashed BoW 限制；要换 sentence-transformers / Chroma 只替换 `rag.py` 的
`embed` 和 store 即可，HTTP 接口不变。

示例：

```bash
curl -s http://llm-gateway.llm.svc.cluster.local:8080/rag-ingest \
  -H 'Content-Type: application/json' -H 'X-API-Key: local-demo-key' \
  -d '{"doc_id":"kv","title":"KV cache","text":"KV cache stores key and value tensors so decoding does not recompute prompt attention."}'

curl -s http://llm-gateway.llm.svc.cluster.local:8080/rag-generate \
  -H 'Content-Type: application/json' -H 'X-API-Key: local-demo-key' \
  -d '{"question":"What does KV cache store?","top_k":1,"max_tokens":128,"stream":false}'
```

流式 RAG 的第一条事件是 `{"type":"citations","citations":[...]}`，后面与 `/generate` 相同。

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
  --from-file=rag.py=services/gateway/rag.py \
  --dry-run=client -o yaml | sudo k3s kubectl apply -f -
```

### 3. 部署

```bash
sudo k3s kubectl apply -f k8s/gateway/gateway.yaml
sudo k3s kubectl apply -f k8s/gateway/servicemonitor-gateway.yaml
sudo k3s kubectl -n llm rollout status deployment/llm-gateway --timeout=5m
sudo k3s kubectl -n llm get pods,svc -l app=llm-gateway
```

如果 gateway 已经在运行，更新 `gateway-code` 后需要重启让新代码生效：

```bash
sudo k3s kubectl -n llm rollout restart deployment/llm-gateway
sudo k3s kubectl -n llm rollout status deployment/llm-gateway --timeout=5m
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
- RAG 是 hashed BoW + 内存向量库（非语义、非持久化），只用于最小功能闭环
- 未实现 `/v1/models` 透传、API key 管理界面等
