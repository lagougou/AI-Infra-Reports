#!/bin/bash
# A/B 实验：prefix caching on vs off（同一个共享 prompt，同并发）
#
#   on  = 默认（prefix caching 开启）
#   off = 加 --no-enable-prefix-caching（关闭）
#
# 每轮按 on → off 交替重启服务，避免时间漂移只影响某一侧。
# 注意：脚本会重启 8000 端口的 vLLM；建议先 `bash monitoring/stop.sh`。
#
# 用法: bash run_prefix_cache_ab.sh
# 可覆盖变量: REPEATS=2 CONCURRENCY=192 MAX_TOKENS=128 PROMPT_CHARS=800
#             BATCHED_TOKENS="" PREFIX_OFF_FLAG="--no-enable-prefix-caching"
set -euo pipefail

ROOT=${ROOT:-/root/autodl-tmp}
PY=${PY:-$ROOT/envs/vllm/bin/python}
MODEL=${MODEL:-$ROOT/models/Qwen2.5-3B}
MODEL_NAME=${MODEL_NAME:-Qwen2.5-3B}
OUT=${OUT:-$ROOT/runs/prefix_cache_ab}
BENCH=${BENCH:-$ROOT/scripts/bench.py}
CONCURRENCY=${CONCURRENCY:-192}
MAX_TOKENS=${MAX_TOKENS:-128}
PROMPT_CHARS=${PROMPT_CHARS:-800}
REPEATS=${REPEATS:-2}
BATCHED_TOKENS=${BATCHED_TOKENS:-}
PREFIX_OFF_FLAG=${PREFIX_OFF_FLAG:---no-enable-prefix-caching}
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

stop_vllm() {
  local pids pid
  pids="$(cat "$LOG_DIR/vllm.pid" 2>/dev/null || true) $(server_pids)"
  for pid in $pids; do kill "$pid" 2>/dev/null || true; done
  for _ in $(seq 1 30); do
    if ! port_listening; then return 0; fi
    sleep 1
  done
  echo "warning: port ${PORT} still listening; force kill"
  for pid in $pids; do kill -9 "$pid" 2>/dev/null || true; done
  for _ in $(seq 1 15); do
    if ! port_listening; then return 0; fi
    sleep 1
  done
  echo "!! port ${PORT} still in use after kill"
  return 1
}

# start_server <served_name> <logfile> [extra vllm args...]
start_server() {
  local served=$1 logfile=$2; shift 2
  local args=(--model "$MODEL" --served-model-name "$served" --port "$PORT" --max-model-len 8192 "$@")
  nohup "$PY" -m vllm.entrypoints.openai.api_server "${args[@]}" \
    > "$LOG_DIR/$logfile" 2>&1 &
  echo $! > "$LOG_DIR/vllm.pid"
  for _ in $(seq 1 150); do
    if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:${PORT}/v1/models" 2>/dev/null | grep -Fq "\"$served\""; then
      echo "-- vLLM ready (served=$served)"
      return 0
    fi
    sleep 2
  done
  echo "!! vLLM not ready; see $LOG_DIR/$logfile"
  return 1
}

# 预检：确认关闭 prefix caching 的开关存在（不同版本名字可能不同）
HELP_TEXT=$("$PY" -m vllm.entrypoints.openai.api_server --help 2>&1 || true)
if ! grep -qF -- "$PREFIX_OFF_FLAG" <<< "$HELP_TEXT"; then
  echo "WARN: did not find prefix flag '$PREFIX_OFF_FLAG' in --help; check flag name and set PREFIX_OFF_FLAG"
  exit 1
fi

stop_vllm
for r in $(seq 1 "$REPEATS"); do
  for arm in on off; do
    served="${MODEL_NAME}-pc-${arm}"
    extra=()
    if [ "$arm" = "off" ]; then
      extra+=("$PREFIX_OFF_FLAG")
    fi
    if [ -n "$BATCHED_TOKENS" ]; then
      extra+=(--max-num-batched-tokens "$BATCHED_TOKENS")
    fi

    echo "==> prefix_cache=$arm rep=$r (served=$served)"
    start_server "$served" "vllm_pc_${arm}_rep${r}.log" "${extra[@]}"

    "$PY" "$BENCH" --model "$served" \
      --concurrency "$CONCURRENCY" --max-tokens "$MAX_TOKENS" \
      --prompt-chars "$PROMPT_CHARS" \
      --out "$OUT/pc_${arm}_rep${r}.csv"

    # 记录累计的 prefix cache 指标，验证命中差异
    curl --noproxy '*' -fsS --max-time 3 "http://127.0.0.1:${PORT}/metrics" 2>/dev/null \
      | grep -E '^vllm:(prefix_cache_(hits|queries)_total|kv_cache_usage_perc)' \
      > "$OUT/pc_${arm}_rep${r}.metrics.txt" || true

    stop_vllm
  done
done

echo "==> restore default vLLM (prefix caching on, no extra flags)"
start_server "$MODEL_NAME" "vllm_default.log"
echo "done: $OUT"
