# 01 · 实验环境与 CUDA 踩坑记录

> 这一篇记录"环境为什么跑了三天"。所有坑都有报错原文和修复命令，可直接复现。

## 1. 硬件与平台

| 项 | 值 |
|---|---|
| 平台 | AutoDL（租用，按量 1.88 元/h） |
| GPU | RTX 4090D 24GB × 1（重庆 A 区） |
| CPU / 内存 | 15 vCPU Xeon Platinum 8474C / 80GB |
| 系统盘 / 数据盘 | 30GB / 50GB |
| 驱动 | **570.124.04，CUDA ≤ 12.8** |
| 预装镜像 | PyTorch 2.5.1 / Python 3.12 / CUDA 12.4 |

**注意**：平台实例列表页面展示的驱动是别的机器（079 机，580.76.05 / CUDA 13.0）的，实际分配到的 038 机是 570 / 12.8。
**先 `nvidia-smi` 再装包，不要信页面。**

```console
$ nvidia-smi | head -3
NVIDIA-SMI 570.124.04    Driver Version: 570.124.04    CUDA Version: 12.8
```

## 2. 最终可用环境

```
conda env: /root/autodl-tmp/envs/vllm  (Python 3.11.18)
torch          2.11.0+cu128
torchvision    0.26.0+cu128
torchaudio     2.11.0+cu128
vllm           0.26.0   ← wheel 来自 wheels.vllm.ai/0.26.0/cu129
torchcodec     ← 从 download.pytorch.org/whl/cu128 安装
环境变量        VLLM_USE_FLASHINFER_SAMPLER=0
模型            Qwen2.5-3B-Instruct / Qwen2.5-3B-Instruct-AWQ
```

启动脚本：

```bash
export VLLM_USE_FLASHINFER_SAMPLER=0
PY=/root/autodl-tmp/envs/vllm/bin/python
$PY -m vllm.entrypoints.openai.api_server \
  --model /root/autodl-tmp/models/Qwen2.5-3B \
  --served-model-name Qwen2.5-3B \
  --port 8000 --max-model-len 8192
```

## 3. 五个坑（按遇到顺序）

### 坑 1：torch 默认是 CUDA 13 构建

报错：

```
RuntimeError: The NVIDIA driver on your system is too old (found version 12080).
```

驱动只到 CUDA 12.8，而 `pip install vllm` 拉到的 torch 是 cu13 构建。修复：从 cu128 索引装 torch。

```bash
python -m pip install torch==2.11.0 torchvision==0.26.0 torchaudio==2.11.0 \
  --index-url https://download.pytorch.org/whl/cu128
```

### 坑 2：新 vllm 要的 torch 不在 cu128 里

vllm 0.35.0 要求 `torch==2.14.0`；vllm 0.27–0.32 要求 `torch==2.13.0`；
而 **cu128 索引最高只有 torch 2.11.0**（2.12+ 只有 CUDA 13 构建）。
pip 找不到匹配版本时会持续"回溯"，逐个下载 200–300MB 的旧 vllm wheel——非常慢。

版本映射（通过 PyPI metadata 查到）：

| vllm | 要求 torch |
|---|---|
| 0.33–0.35 | 2.14.0 |
| 0.27–0.32 | 2.13.0 |
| **0.20–0.26** | **2.11.0** |
| 0.18–0.19 | 2.10.0 |

修复：**用 vllm 0.26.0 + torch 2.11.0**。查看依赖的方法：

```bash
curl -s https://pypi.org/pypi/vllm/0.26.0/json | python -c "
import json,sys
d=json.load(sys.stdin)
print([x for x in d['info']['requires_dist'] if x.startswith('torch')])"
# → ['torch==2.11.0', 'torchaudio==2.11.0', 'torchvision==0.26.0', ...]
```

### 坑 3：vllm 的 PyPI wheel 也是 CUDA 13 构建

```
ImportError: libcudart.so.13: cannot open shared object file
```

`torch==2.11.0` 用 cu128 没问题，但 PyPI 上的 vllm 0.26.0 wheel 是按 CUDA 13 编的。
vLLM 官方按 CUDA 版本提供独立 wheel 索引：

```bash
# 该版本有哪些 CUDA 变体？
curl -sI https://wheels.vllm.ai/0.26.0/cu128/ | head -1   # 404
curl -sI https://wheels.vllm.ai/0.26.0/cu129/ | head -1   # 200
```

**cu128 没有、cu129 有**，于是改用 cu129 构建（CUDA 12.x 内小版本兼容，570 驱动可用）：

```bash
echo "torch==2.11.0+cu128" > /tmp/c.txt
python -m pip install vllm==0.26.0 -c /tmp/c.txt \
  --extra-index-url https://wheels.vllm.ai/0.26.0/cu129 \
  --extra-index-url https://download.pytorch.org/whl/cu128 \
  -i https://pypi.tuna.tsinghua.edu.cn/simple
```

> 关键点：`-c` 约束文件锁住 torch，否则 pip 会把它换回 cu13。

### 坑 4：torchcodec 同样是 CUDA 13 构建

vllm 启动时 import 多模态模块，间接 import torchcodec：

```
OSError: libnvrtc.so.13: cannot open shared object file
```

这是 [vllm#60406](https://github.com/vllm-project/vllm/issues/60406) 记录过的上游问题。
修复：从 PyTorch 的 CUDA 索引装 torchcodec。

```bash
python -m pip uninstall -y torchcodec
python -m pip install torchcodec --index-url https://download.pytorch.org/whl/cu128
```

> 教训：`torch`、`torchvision`、`torchaudio`、`torchcodec`、`vllm` 这五个包**都要**从对应 CUDA 索引装。

### 坑 5：flashinfer JIT 缺 `curand.h`

```
fatal error: curand.h: No such file or directory
RuntimeError: Ninja build failed
```

flashinfer 用 nvcc 即时编译采样 kernel；环境里只有 pip 的 `cuda-toolkit`（nvcc），没有 CUDA dev 头文件。
修复（官方文档也推荐）——关闭 flashinfer sampler，回退到 vllm 原生采样：

```bash
export VLLM_USE_FLASHINFER_SAMPLER=0
```

## 4. 磁盘问题

系统盘只有 30GB，miniconda3 占 11GB，装依赖时曾到 90%（剩 3.3GB）。
处理：清理半装残留、把环境与缓存都放到数据盘。

```bash
conda clean -a -y && pip cache purge
rm -rf /root/miniconda3/lib/python3.12/site-packages/{torch*,vllm*,nvidia*,triton*}

# conda / pip 缓存与 env 都指向数据盘
conda config --add pkgs_dirs /root/autodl-tmp/conda-pkgs
conda config --add envs_dirs  /root/autodl-tmp/envs
export PIP_CACHE_DIR=/root/autodl-tmp/.cache/pip

conda create -p /root/autodl-tmp/envs/vllm python=3.11 -y
```

另外注意：conda 默认不会自动 `init`，activate 前要：

```bash
source /root/miniconda3/etc/profile.d/conda.sh
conda activate /root/autodl-tmp/envs/vllm
```

## 5. 验证清单

```bash
nvidia-smi | grep "CUDA Version"
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
python -c "import vllm; print(vllm.__version__)"
curl -s http://localhost:8000/v1/models | head -c 300
```

四步全过，环境才算可用。

## 6. 一条主线经验

**pip/wheel 形态的 CUDA 只保证"运行时能跑"，不保证"能编译"。**

- 能不能跑：看 wheel 的 CUDA 构建与驱动是否兼容（`libcudart.so.X`）
- 能不能编译：看系统里有没有 `nvcc` + 头文件（`curand.h`、`cuda_runtime.h`）

这两件事是分开的，所以"装完 torch 能 import"不等于"vllm 能启动"。
