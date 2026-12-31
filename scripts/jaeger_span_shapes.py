#!/usr/bin/env python3
"""Print span shapes of recent llm-bench traces (standard library only)."""

import argparse
import json
import urllib.parse
import urllib.request
from collections import Counter


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://jaeger.monitoring.svc.cluster.local:16686")
    ap.add_argument("--service", default="llm-bench")
    ap.add_argument("--client-op", default="bench.chat.completions")
    ap.add_argument("--lookback", default="30m")
    ap.add_argument("--limit", type=int, default=10)
    args = ap.parse_args()

    q = urllib.parse.urlencode({
        "service": args.service, "lookback": args.lookback, "limit": args.limit
    })
    with urllib.request.urlopen(f"{args.url.rstrip('/')}/api/traces?{q}", timeout=60) as r:
        payload = json.load(r)

    traces = payload.get("data") or []
    print(f"traces={len(traces)}")
    for tr in traces:
        procs = {k: v.get("serviceName") for k, v in (tr.get("processes") or {}).items()}
        spans = tr.get("spans") or []
        if not any(s.get("operationName") == args.client_op for s in spans):
            continue
        ops = Counter((procs.get(s.get("processID")), s.get("operationName")) for s in spans)
        print(f"trace={tr.get('traceID')} spans={len(spans)} "
              f"services={sorted(set(procs.values()))}")
        for (svc, op), n in ops.most_common():
            print(f"  {n:>4}  {svc} / {op}")


if __name__ == "__main__":
    main()
