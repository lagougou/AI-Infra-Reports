#!/usr/bin/env bash
# 在两台候选 GPU 实例上各跑一次，确认能否作为 Kubernetes 节点。
# 只读检查；不会安装/修改任何东西。
set -u

echo "=== hostname / os / kernel ==="
hostname
( . /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}" )
uname -r

echo "=== identity / systemd / cgroup ==="
id
(systemctl is-system-running 2>&1 || true)
(stat -fc %T /sys/fs/cgroup 2>/dev/null || true)

echo "=== cpu / memory ==="
nproc
( free -h 2>/dev/null | head -2 || true )

echo "=== container runtimes ==="
(docker info --format 'docker={{.ServerVersion}}' 2>&1 | head -2 || true)
(containerd --version 2>&1 | head -1 || true)
(crictl --version 2>&1 | head -1 || true)
(command -v k3s || true)
(command -v kubeadm || true)
(command -v kubectl || true)

echo "=== nvidia ==="
(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>&1 || true)
(nvidia-smi -L 2>&1 || true)
(nvidia-container-cli --version 2>&1 | head -1 || true)

echo "=== network ==="
(ip -br -4 addr 2>/dev/null || ifconfig 2>/dev/null | head -20)
hostname -I 2>/dev/null || true

echo "=== firewalls ==="
(command -v ufw >/dev/null && ufw status 2>&1 | head -5 || true)
(command -v firewall-cmd >/dev/null && firewall-cmd --state 2>&1 || true)

echo "=== hints ==="
echo "两台之间还要互相可达：k3s 至少需要 TCP 6443(Kubernetes API)、TCP 10250(kubelet)、"
echo "UDP 8472(Flannel) 等；云安全组/防火墙需放行，最好在同一 VPC/私网。"
