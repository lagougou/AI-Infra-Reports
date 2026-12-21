#!/bin/bash
# 启动 vLLM OpenAI 兼容服务
# 用法: bash scripts/start_vllm.sh [模型路径] [模型名] [端口]
set -euo pipefail

# 必需：否则 flashinfer sampler 会因缺少 curand.h 而在启动时失败
export VLLM_USE_FLASHINFER_SAMPLER=0

MODEL_PATH=${1:-/root/autodl-tmp/models/Qwen2.5-3B}
MODEL_NAME=${2:-Qwen2.5-3B}
PORT=${3:-8000}
PY=${PY:-/root/autodl-tmp/envs/vllm/bin/python}

exec "$PY" -m vllm.entrypoints.openai.api_server \
  --model "$MODEL_PATH" \
  --served-model-name "$MODEL_NAME" \
  --port "$PORT" \
  --max-model-len 8192
