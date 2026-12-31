# 25 · Cilium + eBPF：K8s 网络故障流程实验

> 状态：**前置准备**。目标硬件是两台**便宜的 CPU 机器**（无 GPU），用 Tailscale
> 做 underlay，K3s 使用 Cilium 作为 CNI。这是新的独立实验集群，不改旧 4090 或 E16
> 6000 Ada 集群。先不启用 Cilium kube-proxy replacement，避免把两个大变量混在一起。

## 0. 机器与环境

- 2 台，最低建议 **2 vCPU / 4GB RAM / 20GB 磁盘**；Ubuntu 22.04/24.04 即可。
- 不需要 GPU；不要用 `nvidia.com/gpu` 资源。
- 两台在同一个 Tailscale tailnet，彼此能 `ping` 对方 100.x 地址。
- 内核建议 ≥5.15（Cilium 的 eBPF 特性在旧内核上会有功能限制）；
  Ubuntu 22.04 的 5.15 可用。
- hostname 分别设成 `cilium-node1` / `cilium-node2`；确认时间同步。
- 旧 4090 集群的 kubeconfig 不要拿来用；新集群所有操作在 cilium-node1。

```bash
# 两台都做（只接受本次 Tailscale 的 100.x）
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
hostname
tailscale ip -4
```

## 1. 新 K3s：必须一开始就关掉 Flannel

Cilium 文档要求先关闭 K3s 的默认 CNI 和内置 NetworkPolicy 控制器
（[Cilium K3s 安装文档](https://docs.cilium.io/en/stable/installation/requirements-k3s/)）。

在 **cilium-node1** 上：

```bash
TS1=$(tailscale ip -4 | head -1)
curl -sfL https://get.k3s.io | \
  INSTALL_K3S_VERSION=v1.37.4+k3s1 \
  INSTALL_K3S_EXEC="server \
    --node-ip=$TS1 --tls-san=$TS1 \
    --cluster-cidr=10.244.0.0/16 \
    --flannel-backend=none \
    --disable-network-policy \
    --write-kubeconfig-mode 644 \
    --disable traefik --disable servicelb" sh -

sudo cat /var/lib/rancher/k3s/server/node-token
```

在 **cilium-node2** 上（把 `<TS1>`、`<TOKEN>` 替换）：

```bash
TS2=$(tailscale ip -4 | head -1)
curl -sfL https://get.k3s.io | \
  K3S_URL=https://<TS1>:6443 K3S_TOKEN=<TOKEN> \
  INSTALL_K3S_VERSION=v1.37.4+k3s1 \
  INSTALL_K3S_EXEC="agent --node-ip=$TS2" sh -
```

注意：

- **不加 `--flannel-iface=tailscale0`**：Flannel 已经禁用了。
- **暂不加 `--disable-kube-proxy`**：第一阶段保留 K3s 的 kube-proxy。Cilium 仍使用
  eBPF CNI 数据面、NetworkPolicy 和 Hubble；等基础实验完成后再单独做 Cilium
  kubeProxyReplacement 实验。
- 在 Cilium 安装好之前节点会 `NotReady`，CoreDNS 也会等 CNI，这是正常的。

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
sudo k3s kubectl get nodes -o wide      # 预期两台 node Ready 需要等 Cilium
```

## 2. 安装 Cilium（Tailscale + MTU）

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
helm repo add cilium https://helm.cilium.io/
helm repo update

helm install cilium cilium/cilium -n kube-system --version 1.20.6 \
  -f k8s/cilium-lab/cilium-values-tailscale.yaml \
  --set k8sServiceHost=$TS1 --set k8sServicePort=6443

sudo k3s kubectl -n kube-system rollout status ds/cilium --timeout=10m
sudo k3s kubectl get nodes
```

`cilium-values-tailscale.yaml` 的关键点：

- `ipam.mode=cluster-pool` + Pod CIDR **10.244.0.0/16**，与 K3s 的 `--cluster-cidr` 一致
- `kubeProxyReplacement=false`（第一阶段）
- **MTU 1230**：Tailscale `tailscale0` 是 1280，Cilium VXLAN 再叠加约 50 字节
  （Cilium [`MTU` 字段](https://docs.cilium.io/en/stable/helm-reference/#mtu)）。
  不显式设置时自动探测可能取到 eth0 的1500，表现为小包正常、大包/TLS 卡死。
- `devices: "tailscale0"`：显式告诉 Cilium 用 Tailscale 作为 underlay
- Hubble relay/UI 打开，UI 在 **NodePort 30096**

安装后用 Tailscale IP 访问：

```
http://<cilium-node1-tailscale-ip>:30096
```

可选的 Cilium CLI（`cilium status --wait`、`cilium connectivity test`）需要单独安装；
不装 CLI 也可以用以下检查：

```bash
sudo k3s kubectl -n kube-system get pods -l k8s-app=cilium -o wide
sudo k3s kubectl -n kube-system get ds cilium
sudo k3s kubectl get crd ciliumnetworkpolicies.cilium.io
sudo k3s kubectl get nodes -o wide
```

## 3. Hubble / eBPF 观察入口

- Hubble UI：NodePort 30096（Tailscale IP 直接访问）
- Hubble flows（Cilium CLI）：`hubble observe --namespace netlab --last 100`
- Dropped flows：`hubble observe --verdict DROPPED --last 100`
- DNS：`hubble observe --protocol DNS --namespace netlab --last 100`
- 内核侧丢弃事件（agent Pod）：
  ```bash
  sudo k3s kubectl -n kube-system exec ds/cilium -- cilium-dbg monitor --type drop
  ```
- bpftrace（在 node1 上 `sudo apt install -y bpftrace`）：
  ```bash
  # 观察 TCP 重传（跨节点/Tailscale 大包问题的线索）
  sudo bpftrace -e 'tracepoint:tcp:tcp_retransmit_skb { @retrans[comm] = count(); }'
  ```
  还可看 `tracepoint:sock:inet_sock_set_state`、`tracepoint:skb:kfree_skb`；
  先用 `bpftrace -l 'tracepoint:tcp:*'` 找本内核可用事件。

## 4. 故障实验顺序

1. 部署 [k8s/cilium-lab/netlab.yaml](../k8s/cilium-lab/netlab.yaml)：
   `kubectl apply -f`，等 server Pods Ready、client Pod 可 exec。
2. **基线**：
   ```bash
   kubectl -n netlab exec client -- curl -sS -m 5 http://server.netlab
   kubectl -n netlab get pods -o wide
   hubble observe --namespace netlab --last 50
   ```
   （`hubble` 命令需 Cilium CLI；没有 CLI 用 Hubble UI。）
3. **NetworkPolicy 丢 DNS**：apply `k8s/cilium-lab/deny-dns-allow-server.yaml`，
   `curl http://server.netlab` 应域名解析失败；在 Hubble 过滤 `--protocol DNS` 和
   `--verdict DROPPED`，看 policy 名称与源/目的；再 `kubectl -n netlab delete -f` 恢复。
4. **Service 无 endpoint**：临时 `kubectl -n netlab scale deploy/server --replicas=0` 或
   改 selector；看 `kubectl get endpoints server`、`cilium service list`、Hubble 流。
5. **错误端口**：把 Service targetPort 改成 8080，观察 connection refused/timeout 与
   Hubble 的 ENDPOINT_NOT_FOUND 等；恢复。
6. **MTU 黑盒**：用大响应/大包请求验证 Tailscale 1230 的设置；怀疑时检查
   `cilium status` 是否显示 MTU1230、`ip link` 的 tailscale0/veth MTU、重传 trace。
7. **Node/underlay 断链**：`sudo tailscale down` 一台节点（不要影响旧 tailnet 的其他节点，
   可用路由/防火墙模拟），看 `cilium status`、节点事件和 Hubble 流中断；恢复。
8. 记录每一步的**证据链**：症状 → `kubectl` 事件 → Hubble verdict → `cilium-dbg monitor`
   → 必要的 bpftrace → 结论/修复。

## 5. 不要一开始就做的

- 不要在旧 4090 / E16 集群上切 CNI。
- 不要同时开 Cilium kubeProxyReplacement；先验证 Cilium CNI/Hubble 基线，
  再把 KPR 当作单独实验（需要另行禁用 K3s 的 kube-proxy，会重新装集群参数）。
- 不要在 Tailscale underlay 下照搬1500 MTU；先用 `curl --max-time 5` 做小包/大包
  对比确认。
- 不要用 `ip link set dev tailscale0 mtu 1500`：Tailscale 自己需要1280。

## 6. 文件

| 文件 | 用途 |
|---|---|
| `k8s/cilium-lab/cilium-values-tailscale.yaml` | Cilium Helm values（MTU1230、Hubble UI30096） |
| `k8s/cilium-lab/netlab.yaml` | nginx server + netshoot client |
| `k8s/cilium-lab/deny-dns-allow-server.yaml` | 只允许 client→server:80，丢 DNS 的故障注入 |
| `k8s/cilium-lab/README.md` | 文件索引 |
