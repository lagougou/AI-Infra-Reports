#!/bin/bash
# 实验：max_num_batched_tokens（chunked prefill 单步 token 预算）对 TTFT/TPOT/ITL 的影响
# 注意：脚本会杀掉并重启 8000 端口的 vLLM。若监控在运行，重启期间可能触发 VLLMDown 告警，
#       建议先 `bash monitoring/stop.sh`，实验后再 `bash monitoring/install.sh`。
#
# 用法: bash run_batched_tokens_sweep.sh
# 可覆盖变量: BUDGETS="2048 4096 8192 16384" REPEATS=2 CONCURRENCY=192 MAX_TOKENS=128
set -euo pipefail

ROOT=${ROOT:-/root/autodl-tmp}
PY=${PY:-$ROOT/envs/vllm/bin/python}
MODEL=${MODEL:-$ROOT/models/Qwen2.5-3B}
MODEL_NAME=${MODEL_NAME:-Qwen2.5-3B}
OUT=${OUT:-$ROOT/runs/batched_tokens}
BENCH=${BENCH:-$ROOT/scripts/bench.py}
CONCURRENCY=${CONCURRENCY:-192}
MAX_TOKENS=${MAX_TOKENS:-128}
PROMPT_CHARS=${PROMPT_CHARS:-800}
REPEATS=${REPEATS:-2}
BUDGETS=${BUDGETS:-"2048 4096 8192 16384"}
PORT=${PORT:-8000}
HEALTH="http://127.0.0.1:$PORT/v1/models"
LOG_DIR="$ROOT/logs"

mkdir -p "$OUT" "$LOG_DIR"
export VLLM_USE_FLASHINFER_SAMPLER=0

stop_vllm() {
  pkill -f "vllm.entrypoints.openai.api_server" 2>/dev/null || true
  pkill -f "vllm serve" 2>/dev/null || true
  for _ in $(seq 1 30); do
    if ! curl --noproxy '*' -fsS --max-time 1 "$HEALTH" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "warning: vllm still responding after stop attempt"
}

# 参数为空则使用 vLLM 默认（用于恢复）
start_vllm() {
  local bt=${1:-}
  local args=(--model "$MODEL" --served-model-name "$MODEL_NAME" --port "$PORT" --max-model-len 8192)
  if [ -n "$bt" ]; then
    args+=(--max-num-batched-tokens "$bt")
  fi
  local tag=${bt:-default}
  nohup "$PY" -m vllm.entrypoints.openai.api_server "${args[@]}" \
    > "$LOG_DIR/vllm_bt_${tag}.log" 2>&1 &
  echo $! > "$LOG_DIR/vllm.pid"
  for _ in $(seq 1 120); do
    if curl --noproxy '*' -fsS --max-time 2 "$HEALTH" >/dev/null 2>&1; then
      echo "-- vLLM ready (max-num-batched-tokens=${bt:-default})"
      return 0
    fi
    sleep 2
  done
  echo "!! vLLM failed to start; see $LOG_DIR/vllm_bt_${tag}.log"
  return 1
}

stop_vllm
for bt in $BUDGETS; do
  if ! start_vllm "$bt"; then exit 1; fi
  for r in $(seq 1 "$REPEATS"); do
    echo "==> budget=$bt repeat=$r concurrency=$CONCURRENCY"
    "$PY" "$BENCH" --model "$MODEL_NAME" \
      --concurrency "$CONCURRENCY" --max-tokens "$MAX_TOKENS" \
      --prompt-chars "$PROMPT_CHARS" --unique-prompt \
      --out "$OUT/bt${bt}_rep${r}.csv"
  done
done

echo "==> restore default vLLM (without --max-num-batched-tokens)"
stop_vllm
start_vllm
echo "done: $OUT"
