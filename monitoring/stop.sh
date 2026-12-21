#!/bin/bash
# 停止监控栈（不动 vLLM）
cd "$(dirname "$0")"
for name in prometheus alertmanager gpu_exporter webhook grafana; do
  if [ -f "logs/$name.pid" ]; then
    pid=$(cat "logs/$name.pid")
    if kill "$pid" 2>/dev/null; then echo "stopped $name ($pid)"; fi
    rm -f "logs/$name.pid"
  fi
done
