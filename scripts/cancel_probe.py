#!/usr/bin/env python3
"""Verify that closing a gateway SSE stream aborts the vLLM request.

Run inside the loadgen Pod (has aiohttp), passing the current vLLM Pod IPs:

  IPs=$(sudo k3s kubectl -n llm get pods -l app=vllm-single \
        -o jsonpath='{range .items[*]}{.status.podIP}{" "}{end}')
  sudo k3s kubectl -n llm exec -it loadgen -- \
    python3 /tmp/cancel_probe.py --vllm-pod-ip $IPs

The script starts a streaming /generate request through the gateway, waits for
the first content delta, closes the client stream, then polls each vLLM Pod's
/metrics every ~20ms. It reports the time from closing the client stream until
vllm:num_requests_running returns to its pre-request baseline.
"""

import argparse
import asyncio
import json
import time

import aiohttp


async def total_running(session, pod_ips):
    total = 0.0
    for ip in pod_ips:
        try:
            async with session.get(
                f"http://{ip}:8000/metrics",
                timeout=aiohttp.ClientTimeout(total=2),
            ) as resp:
                text = await resp.text()
        except Exception as exc:  # noqa: BLE001
            print(f"metric fetch {ip} failed: {exc}", flush=True)
            continue
        for line in text.splitlines():
            if not (line.startswith("vllm:num_requests_running{")
                    or line.startswith("vllm:num_requests_running ")):
                continue
            try:
                total += float(line.rsplit(" ", 1)[1])
            except (IndexError, ValueError):
                pass
    return total


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway-url",
                    default="http://llm-gateway.llm.svc.cluster.local:8080/generate")
    ap.add_argument("--api-key", default="local-demo-key")
    ap.add_argument("--vllm-pod-ip", nargs="+", required=True)
    ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--chunks-before-cancel", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args()

    headers = {"Content-Type": "application/json", "X-API-Key": args.api_key}
    payload = {
        "prompt": "Write a long, detailed explanation of the history of computing. "
                  "Continue until you reach the token limit.",
        "max_tokens": args.max_tokens,
        "temperature": 0.0,
        "stream": True,
    }
    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(
        connector=connector, timeout=aiohttp.ClientTimeout(total=args.timeout)
    ) as session:
        baseline = await total_running(session, args.vllm_pod_ip)
        print(f"baseline running={baseline:g}", flush=True)

        started = time.perf_counter()
        first_delta = None
        deltas = 0
        cancel_at = None
        running_before_cancel = None

        async with session.post(args.gateway_url, headers=headers, json=payload) as resp:
            print(f"gateway HTTP {resp.status}", flush=True)
            if resp.status != 200:
                print(await resp.text(), flush=True)
                return

            async for raw in resp.content:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if obj.get("type") != "delta" or not obj.get("text"):
                    continue
                if first_delta is None:
                    first_delta = time.perf_counter() - started
                    print(f"first delta after {first_delta * 1000:.1f}ms", flush=True)
                deltas += 1
                if deltas >= args.chunks_before_cancel:
                    running_before_cancel = await total_running(session, args.vllm_pod_ip)
                    cancel_at = time.perf_counter()
                    break

        if cancel_at is None:
            print("stream ended before cancellation", flush=True)
            return 1

        print(f"client closed after {deltas} delta(s); "
              f"running before cancel={running_before_cancel:g}", flush=True)
        if not running_before_cancel or running_before_cancel <= baseline:
            print("WARNING: did not observe a running request before cancel", flush=True)

        samples = []
        deadline = time.perf_counter() + 2.0
        while time.perf_counter() < deadline:
            total = await total_running(session, args.vllm_pod_ip)
            elapsed = time.perf_counter() - cancel_at
            samples.append((elapsed, total))
            if total <= baseline:
                print(f"running back to baseline after {elapsed * 1000:.1f}ms "
                      f"(samples={len(samples)})", flush=True)
                break
            await asyncio.sleep(0.02)
        else:
            print("timeout waiting for running to drop", flush=True)
            print(f"last {samples[-5:]}", flush=True)
            return 1

        for elapsed, total in samples[:8]:
            print(f"  t+{elapsed * 1000:.1f}ms running={total:g}")
        print(f"cancellation-to-drop={elapsed * 1000:.1f}ms "
              f"(client close -> first observed running<=baseline)")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
