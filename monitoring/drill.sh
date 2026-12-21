#!/bin/bash
# 告警演练：持续高负载 > 1 分钟，触发 TTFT_P99_High
# 用法: bash drill.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PY:-/root/autodl-tmp/envs/vllm/bin/python}
MODEL=${MODEL:-Qwen2.5-3B}

for i in 1 2 3 4; do
  echo "==> drill run $i/4 (unique prompt, concurrency=192)"
  "$PY" scripts/bench.py --model "$MODEL" \
    --concurrency 192 --max-tokens 128 --prompt-chars 800 --unique-prompt \
    --out "/tmp/drill_$i.csv"
done
