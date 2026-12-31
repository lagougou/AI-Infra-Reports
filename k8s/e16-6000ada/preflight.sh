#!/usr/bin/env bash
# E16 new 6000 Ada VM preflight; read-only, run once on EACH node after boot.
set -u

ok=0
say() { printf '%s\n' "$*"; }
check() { # check <description> <test-command...>
  local desc="$1"; shift
  if "$@" >/dev/null 2>&1; then say "  OK   $desc"; else say "  WARN $desc"; ok=1; fi
}

say "=== identity ==="
hostname
( . /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}" )
uname -r
say "kernel cmdline: $(cat /proc/cmdline 2>/dev/null || true)"

say "=== resources ==="
nproc
free -h | head -2
df -h / /var/lib 2>/dev/null | tail -n +2
say "Virtualization: $(systemd-detect-virt 2>/dev/null || true)"

say "=== NVIDIA (expect 2 x RTX 6000 Ada, 48GB each) ==="
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi -L || ok=1
  nvidia-smi --query-gpu=index,name,memory.total,driver_version,pcie.link.gen.max,pcie.link.width.max --format=csv || ok=1
  say "nvidia-smi topo:"
  nvidia-smi topo -m 2>&1 | head -30 || true
  say "kernel driver: $(cat /proc/driver/nvidia/version 2>/dev/null | head -1 || true)"
  nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | grep -qi '6000 Ada' || { say "  WARN expected RTX 6000 Ada"; ok=1; }
  nvidia-smi -L 2>/dev/null | grep -c '^GPU' | {
    read gpus
    [ "$gpus" -eq 2 ] || { say "  WARN GPU count is $gpus, expected 2"; exit 1; }
  } || ok=1
else
  say "  FAIL nvidia-smi not found"; ok=1
fi

say "=== Tailscale / network ==="
if command -v tailscale >/dev/null 2>&1; then
  tailscale ip -4 2>&1 || true
  ip -br -4 addr show tailscale0 2>&1 || true
  tailscale status 2>&1 | head -10 || true
else
  say "  WARN tailscale not installed yet"
fi
ip -br -4 addr 2>/dev/null | head -20 || true

say "=== existing Kubernetes ==="
command -v k3s || true
systemctl is-active k3s 2>&1 || true
systemctl status k3s --no-pager 2>&1 | head -12 || true
ls -l /etc/rancher/k3s 2>&1 | head -20 || true

say "=== expected before install ==="
say "  - 2 GPUs visible by nvidia-smi, driver healthy"
say "  - ~64GB+ RAM, enough disk for model (Qwen2.5-3B ~6GB, 14B ~28GB)"
say "  - tailscale0 exists and both nodes can ping each other's 100.x address"
say "  - TCP 6443 (Kubernetes API), TCP 10250, UDP 8472 reachable between nodes"
if [ "$ok" -eq 0 ]; then say "PREFLIGHT OK"; else say "PREFLIGHT HAS WARNINGS (check above)"; fi
exit "$ok"
