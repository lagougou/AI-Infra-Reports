#!/bin/bash
# 实验：max_num_batched_tokens（chunked prefill 单步 token 预算）对 TTFT/TPOT/ITL 的影响
#
# 关键点：每个预算档位之间必须 stop_vllm 并确认 8000 端口释放，否则新服务会
#         因 "Address already in use" 失败，后续所有压测都会悄悄打到旧服务上。
#
# 用法: bash run_batched_tokens_sweep.sh
# 可覆盖变量: BUDGETS="512 1024 2048 8192" REPEATS=2 CONCURRENCY=192 MAX_TOKENS=128
#             LOG_ITER=1 (加 --enable-logging-iteration-details，每步打 context/generation 详情)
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
LOG_ITER=${LOG_ITER:-0}
BUDGETS=${BUDGETS:-"512 1024 2048 8192"}
PORT=${PORT:-8000}
LOG_DIR="$ROOT/logs"

mkdir -p "$OUT" "$LOG_DIR"
export VLLM_USE_FLASHINFER_SAMPLER=0

port_listening() {
  if command -v ss >/dev/null 2>&1; then
    ss -ltn 2>/dev/null | grep -qE ":${PORT}[[:space:]]"
  else
    curl --noproxy '*' -fsS --max-time 1 "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1
  fi
}

server_pids() {
  ps -eo pid=,args= | awk '/vllm\.entrypoints\.openai\.api_server/ && !/awk/ {print $1}'
}

# 停掉当前 vLLM，并等待端口真正释放
stop_vllm() {
  local pids pid
  pids="$(cat "$LOG_DIR/vllm.pid" 2>/dev/null || true) $(server_pids)"
  for pid in $pids; do
    kill "$pid" 2>/dev/null || true
  done
  for _ in $(seq 1 30); do
    if ! port_listening; then
      return 0
    fi
    sleep 1
  done
  echo "warning: port ${PORT} still listening; force kill"
  for pid in $pids; do
    kill -9 "$pid" 2>/dev/null || true
  done
  for _ in $(seq 1 15); do
    if ! port_listening; then
      return 0
    fi
    sleep 1
  done
  echo "!! port ${PORT} is still in use after kill"
  return 1
}

# 参数为空表示使用 vLLM 默认预算（用于最后恢复）
start_vllm() {
  local bt=${1:-}
  local tag=${bt:-default}
  local served
  if [ -n "$bt" ]; then
    served="${MODEL_NAME}-bt${bt}"
  else
    served="${MODEL_NAME}"
  fi
  local args=(--model "$MODEL" --served-model-name "$served" --port "$PORT" --max-model-len 8192)
  if [ -n "$bt" ]; then
    args+=(--max-num-batched-tokens "$bt")
    if [ "$LOG_ITER" = "1" ]; then
      args+=(--enable-logging-iteration-details)
    fi
  fi
  nohup "$PY" -m vllm.entrypoints.openai.api_server "${args[@]}" \
    > "$LOG_DIR/vllm_bt_${tag}.log" 2>&1 &
  echo $! > "$LOG_DIR/vllm.pid"

  # 就绪判定必须看到本档位独有的 served name，防止误用旧服务
  for _ in $(seq 1 150); do
    if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:${PORT}/v1/models" 2>/dev/null | grep -Fq "\"$served\""; then
      echo "-- vLLM ready (budget=${bt:-default}, served=$served)"
      return 0
    fi
    sleep 2
  done
  echo "!! vLLM not ready (budget=${bt:-default}); see $LOG_DIR/vllm_bt_${tag}.log"
  return 1
}

stop_vllm
for bt in $BUDGETS; do
  if ! start_vllm "$bt"; then exit 1; fi
  for r in $(seq 1 "$REPEATS"); do
    echo "==> budget=$bt repeat=$r concurrency=$CONCURRENCY"
    "$PY" "$BENCH" --model "${MODEL_NAME}-bt${bt}" \
      --concurrency "$CONCURRENCY" --max-tokens "$MAX_TOKENS" \
      --prompt-chars "$PROMPT_CHARS" --unique-prompt \
      --out "$OUT/bt${bt}_rep${r}.csv"
  done
  # 关键：每档跑完必须停服务，确认端口释放后再进入下一档
  stop_vllm
done

echo "==> restore default vLLM (no --max-num-batched-tokens)"
start_vllm
echo "done: $OUT"
