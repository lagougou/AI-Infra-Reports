#!/bin/bash
# 一键安装/启动监控栈：Prometheus + Alertmanager + Grafana + GPU exporter + webhook
# 用法: bash install.sh
# 可覆盖变量: ROOT=/root/autodl-tmp/monitoring PY=/root/autodl-tmp/envs/vllm/bin/python
set -euo pipefail

ROOT=${ROOT:-/root/autodl-tmp/monitoring}
PY=${PY:-/root/autodl-tmp/envs/vllm/bin/python}
# 默认版本 = 国内镜像（NJU/TUNA）里 LatestRelease 的版本；如镜像没同步可自行改旧版本
PROM_VER=${PROM_VER:-3.17.0}
AM_VER=${AM_VER:-0.35.1}
GRAFANA_VER=${GRAFANA_VER:-11.3.0}

SRC=$(cd "$(dirname "$0")" && pwd)
if [ "$SRC" != "$ROOT" ]; then
  mkdir -p "$ROOT"
  cp -r "$SRC"/. "$ROOT"/
fi
cd "$ROOT"
mkdir -p bin logs prom-data alertmanager-data grafana-data grafana-logs
sed -i "s#__ROOT__#$ROOT#g" grafana/provisioning/dashboards/dashboards.yml

# 依次尝试多个 URL，成功则停止；失败自动换下一个镜像
fetch() {
  local dest=$1; shift
  local url
  for url in "$@"; do
    echo "==> trying $url"
    if curl -fSL --retry 3 --retry-delay 2 --connect-timeout 15 "$url" -o "$dest.part"; then
      mv "$dest.part" "$dest"
      return 0
    fi
    rm -f "$dest.part"
  done
  echo "!! failed to download $dest"
  return 1
}

if [ ! -x bin/prometheus ]; then
  fetch /tmp/prometheus.tgz \
    "https://mirror.nju.edu.cn/github-release/prometheus/prometheus/LatestRelease/prometheus-${PROM_VER}.linux-amd64.tar.gz" \
    "https://mirrors.tuna.tsinghua.edu.cn/github-release/prometheus/prometheus/LatestRelease/prometheus-${PROM_VER}.linux-amd64.tar.gz" \
    "https://github.com/prometheus/prometheus/releases/download/v${PROM_VER}/prometheus-${PROM_VER}.linux-amd64.tar.gz"
  rm -rf "/tmp/prometheus-${PROM_VER}.linux-amd64" /tmp/prometheus-extract
  mkdir -p /tmp/prometheus-extract
  tar -xzf /tmp/prometheus.tgz -C /tmp/prometheus-extract
  cp "/tmp/prometheus-extract/prometheus-${PROM_VER}.linux-amd64/prometheus" bin/
  cp "/tmp/prometheus-extract/prometheus-${PROM_VER}.linux-amd64/promtool" bin/ 2>/dev/null || true
fi

if [ ! -x bin/alertmanager ]; then
  fetch /tmp/alertmanager.tgz \
    "https://mirror.nju.edu.cn/github-release/prometheus/alertmanager/LatestRelease/alertmanager-${AM_VER}.linux-amd64.tar.gz" \
    "https://github.com/prometheus/alertmanager/releases/download/v${AM_VER}/alertmanager-${AM_VER}.linux-amd64.tar.gz"
  rm -rf "/tmp/alertmanager-${AM_VER}.linux-amd64" /tmp/alertmanager-extract
  mkdir -p /tmp/alertmanager-extract
  tar -xzf /tmp/alertmanager.tgz -C /tmp/alertmanager-extract
  cp "/tmp/alertmanager-extract/alertmanager-${AM_VER}.linux-amd64/alertmanager" bin/
fi

if [ ! -x grafana-app/bin/grafana ] && [ ! -x grafana-app/bin/grafana-server ]; then
  # 默认官方源；GRAFANA_MIRROR=huawei 可优先走华为云（enterprise 构建，功能兼容）
  if [ "${GRAFANA_MIRROR:-official}" = "huawei" ]; then
    fetch /tmp/grafana.tgz \
      "https://mirrors.huaweicloud.com/grafana/${GRAFANA_VER}/grafana-enterprise-${GRAFANA_VER}.linux-amd64.tar.gz" \
      "https://dl.grafana.com/oss/release/grafana-${GRAFANA_VER}.linux-amd64.tar.gz"
  else
    fetch /tmp/grafana.tgz \
      "https://dl.grafana.com/oss/release/grafana-${GRAFANA_VER}.linux-amd64.tar.gz" \
      "https://mirrors.huaweicloud.com/grafana/${GRAFANA_VER}/grafana-enterprise-${GRAFANA_VER}.linux-amd64.tar.gz"
  fi
  rm -rf /tmp/grafana-extract && mkdir -p /tmp/grafana-extract
  tar -xzf /tmp/grafana.tgz -C /tmp/grafana-extract
  GDIR=$(find /tmp/grafana-extract -maxdepth 2 -type d -name conf | head -1 | xargs dirname)
  rm -rf grafana-app && mv "$GDIR" grafana-app
fi

start() {
  local name=$1 pattern=$2; shift 2
  if pgrep -f "$pattern" >/dev/null 2>&1; then
    echo "-- $name already running"
    return
  fi
  nohup "$@" > "logs/$name.log" 2>&1 &
  echo $! > "logs/$name.pid"
  echo "-- started $name (pid $!)"
}

start gpu_exporter "gpu_exporter.py" "$PY" "$ROOT/gpu_exporter.py"
start webhook "webhook_receiver.py" "$PY" "$ROOT/webhook_receiver.py"
start alertmanager "alertmanager --config.file" "$ROOT/bin/alertmanager" \
  "--config.file=$ROOT/alertmanager.yml" \
  "--storage.path=$ROOT/alertmanager-data" \
  "--web.listen-address=:9093"
start prometheus "prometheus --config.file" "$ROOT/bin/prometheus" \
  "--config.file=$ROOT/prometheus.yml" \
  "--storage.tsdb.path=$ROOT/prom-data" \
  "--web.enable-lifecycle" \
  "--web.listen-address=:9090"

if [ -x grafana-app/bin/grafana ]; then
  GBIN="$ROOT/grafana-app/bin/grafana"; GARGS="server"
else
  GBIN="$ROOT/grafana-app/bin/grafana-server"; GARGS=""
fi
if ! pgrep -f "grafana.*homepath" >/dev/null 2>&1; then
  nohup env \
    GF_PATHS_PROVISIONING="$ROOT/grafana/provisioning" \
    GF_PATHS_DATA="$ROOT/grafana-data" \
    GF_PATHS_LOGS="$ROOT/grafana-logs" \
    GF_SECURITY_ADMIN_PASSWORD=admin \
    "$GBIN" $GARGS --homepath="$ROOT/grafana-app" > logs/grafana.log 2>&1 &
  echo $! > logs/grafana.pid
  echo "-- started grafana (pid $!)"
fi

check() {
  local name=$1 url=$2
  for _ in $(seq 1 60); do
    if curl --noproxy '*' -fsS --max-time 2 "$url" >/dev/null 2>&1; then
      echo "ok: $name"
      return 0
    fi
    sleep 2
  done
  echo "FAIL: $name ($url)"
  return 1
}

echo "==> health checks"
check prometheus http://127.0.0.1:9090/-/healthy || true
check alertmanager http://127.0.0.1:9093/-/healthy || true
check grafana http://127.0.0.1:3000/api/health || true
check gpu_exporter http://127.0.0.1:9101/metrics || true
check vllm http://127.0.0.1:8000/metrics || echo "!! vLLM 未启动？告警规则会显示 VLLMDown"

cat <<INFO

监控栈已启动：
  Prometheus   http://127.0.0.1:9090
  Alertmanager http://127.0.0.1:9093
  Grafana      http://127.0.0.1:3000   (admin / admin)
  GPU exporter http://127.0.0.1:9101/metrics
  告警日志      $ROOT/alert.log

从本地访问（SSH 端口转发）：
  ssh -N -p <AutoDL端口> root@<AutoDL主机> \\
      -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 -L 9093:127.0.0.1:9093

停止：
  bash $ROOT/stop.sh
INFO
