#!/bin/bash
# 复现核心压测（需先启动服务，见 start_vllm.sh）
# 用法: bash scripts/run_benchmark.sh [模型名] [输出目录]
set -euo pipefail

MODEL=${1:-Qwen2.5-3B}
OUT=${2:-runs}
PY=${PY:-python}
mkdir -p "$OUT"

echo "==> shared-prompt sweep"
"$PY" scripts/bench.py --model "$MODEL" \
  --concurrency 1,2,4,8,16,32,48,64,96,128,192,256 \
  --max-tokens 128 --prompt-chars 800 \
  --out "$OUT/sweep_shared.csv"

echo "==> unique-prompt sweep"
"$PY" scripts/bench.py --model "$MODEL" \
  --concurrency 64,128,192 --max-tokens 128 \
  --prompt-chars 800 --unique-prompt \
  --out "$OUT/sweep_unique.csv"
