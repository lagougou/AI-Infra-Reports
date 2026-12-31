# SSE load test with Locust

`locustfile.py` sends streaming requests through the FastAPI gateway:

- HTTP row `POST /generate [SSE]` (Locust's response-time-to-headers)
- custom `LLM_TTFT / ttft` row: time to first content delta
- custom `LLM_TPOT / tpot` row: (end - first_delta) / (completion_tokens - 1)
- unique prompt prefix each request (avoid prefix cache)

## Run from the loadgen Pod

The `loadgen` Pod already has Python/aiohttp. Install Locust once in it:

```bash
sudo k3s kubectl -n llm exec loadgen -- python3 -m pip install --quiet locust
```

Copy this file into the Pod:

```bash
sudo k3s kubectl -n llm cp loadtest/locustfile.py loadgen:/tmp/locustfile.py
```

Start with 50 users and 90 seconds (gateway key `local-demo-key` allows 6000 RPM):

```bash
sudo k3s kubectl -n llm exec -it loadgen -- \
  python3 -m locust -f /tmp/locustfile.py --headless \
  -u 50 -r 50 -t 90s \
  --host http://llm-gateway.llm.svc.cluster.local:8080 \
  --csv=/tmp/gateway_locust \
  --only-summary
```

Results: `gateway_locust_stats.csv` contains the HTTP, TTFT and TPOT rows with
the p50/p95/p99 columns; `gateway_locust_failures.csv` is the failure list.
Copy them out after the run:

```bash
sudo k3s kubectl -n llm cp loadgen:/tmp/gateway_locust_stats.csv ./gateway_locust_stats.csv
sudo k3s kubectl -n llm cp loadgen:/tmp/gateway_locust_failures.csv ./gateway_locust_failures.csv
```

If `python3 -m pip` is unavailable in the vLLM image, use a small Python Pod
or install Locust in a separate harness; the locustfile only needs Python 3
and locust. This harness is separate from `scripts/bench.py` (which is still the
low-level in-cluster SSE benchmark used for the tuned vLLM baseline).

Check that `GATEWAY_RATE_LIMIT_RPM` is high enough before a 50-user run.
Our demo key is `local-demo-key:6000`, so 50 users for 90s at ~44 rps is about
4000 requests (the sliding window is 60s and 50 users at ~44 rps is roughly
2640 rpm sustained, below 6000).

Do not run two load tests at the same time; capture the Prometheus sample and the
dashboard screenshot during the steady-state window.
