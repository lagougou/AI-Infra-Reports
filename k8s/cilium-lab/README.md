# Cilium + eBPF K8s fault lab (Tailscale underlay)

Runbook: [docs/25-cilium-ebpf-lab.md](../../docs/25-cilium-ebpf-lab.md)

Files:
- `cilium-values-tailscale.yaml`: Cilium 1.20.6, MTU 1230, devices=tailscale0,
  Hubble UI NodePort 30096; phase-1 keeps K3s kube-proxy.
- `netlab.yaml`: namespace + nginx server + netshoot client for fault injection.
- `deny-dns-allow-server.yaml`: allow client→server:80 but drop DNS, then observe
  `hubble observe --verdict DROPPED` / Cilium monitor.
