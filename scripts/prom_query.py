#!/usr/bin/env python3
"""Query the Prometheus HTTP API from a Pod that has Python (e.g. loadgen).

Example (inside loadgen):
  python3 /tmp/prom_query.py \
    'max_over_time(vllm:num_requests_waiting[30m])'

Avoids spawning a curlimages/curl Pod for every diagnostic query (and therefore
avoids image-pull/DNS issues during the lab).
"""

import argparse
import json
import urllib.parse
import urllib.request


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument(
        "--url",
        default="http://kube-prometheus-stack-prometheus.monitoring.svc.cluster.local:9090",
    )
    ap.add_argument("--time", default=None, help="optional Unix timestamp or RFC3339")
    args = ap.parse_args()

    params = {"query": args.query}
    if args.time:
        params["time"] = args.time
    url = args.url.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as response:
        payload = json.load(response)
    if payload.get("status") != "success":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1
    print(f"query={args.query}")
    for row in payload["data"]["result"]:
        metric = row.get("metric") or {}
        print(json.dumps({"metric": metric, "value": row.get("value")},
                         ensure_ascii=False))
    if not payload["data"]["result"]:
        print("(empty result)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
