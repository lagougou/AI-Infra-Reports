# E16 · 2×RTX 6000 Ada 单机多卡前置

完整步骤见 [docs/24-e16-6000ada.md](../../docs/24-e16-6000ada.md)。

- 两台 2×48GB 的 RTX 6000 Ada 组成新的独立 K3s 集群（每台 `nvidia.com/gpu: 2`）
- 先跑 `preflight.sh`
- 用 `values-replicas.yaml` 测 2 个独立副本（TP1），再用 `values-tp2.yaml` 测单机 TP=2
- 旧的 2×4090 集群和 gateway 不动
