#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GPU 指标 exporter（Prometheus 格式，端口 9101）

- 不需要 dcgm-exporter / docker，只要 nvidia-smi 可用
- 依赖 prometheus_client（vLLM 环境里已自带）
- 用 vllm 环境的 python 启动：
    /root/autodl-tmp/envs/vllm/bin/python gpu_exporter.py
"""
import subprocess
import time

from prometheus_client import Gauge, start_http_server

FIELDS = (
    "utilization.gpu,memory.used,memory.total,power.draw,clocks.sm,temperature.gpu"
)

GAUGES = {
    "util": Gauge("gpu_utilization_percent", "GPU utilization percent"),
    "mem_used": Gauge("gpu_memory_used_bytes", "GPU memory used in bytes"),
    "mem_total": Gauge("gpu_memory_total_bytes", "GPU memory total in bytes"),
    "power": Gauge("gpu_power_draw_watts", "GPU power draw in watts"),
    "sm_clock": Gauge("gpu_sm_clock_mhz", "GPU SM clock in MHz"),
    "temp": Gauge("gpu_temperature_celsius", "GPU temperature in Celsius"),
}


def to_float(x):
    """nvidia-smi 在部分字段上可能返回 [N/A] 或 N/A。"""
    x = x.strip()
    try:
        return float(x)
    except ValueError:
        return None


def sample():
    out = subprocess.check_output(
        ["nvidia-smi", f"--query-gpu={FIELDS}", "--format=csv,noheader,nounits"],
        text=True,
    ).strip()
    first = out.splitlines()[0]
    util, mem_used, mem_total, power, sm_clock, temp = [x.strip() for x in first.split(",")]

    vals = {
        "util": to_float(util),
        "mem_used": to_float(mem_used),
        "mem_total": to_float(mem_total),
        "power": to_float(power),
        "sm_clock": to_float(sm_clock),
        "temp": to_float(temp),
    }
    if vals["util"] is not None:
        GAUGES["util"].set(vals["util"])
    if vals["mem_used"] is not None:
        GAUGES["mem_used"].set(vals["mem_used"] * 1024 * 1024)
    if vals["mem_total"] is not None:
        GAUGES["mem_total"].set(vals["mem_total"] * 1024 * 1024)
    if vals["power"] is not None:
        GAUGES["power"].set(vals["power"])
    if vals["sm_clock"] is not None:
        GAUGES["sm_clock"].set(vals["sm_clock"])
    if vals["temp"] is not None:
        GAUGES["temp"].set(vals["temp"])


def main():
    start_http_server(9101)
    print("gpu exporter listening on :9101", flush=True)
    while True:
        try:
            sample()
        except Exception as e:  # noqa: BLE001
            print("sample failed:", repr(e), flush=True)
        time.sleep(2)


if __name__ == "__main__":
    main()
