# DeepSeek-R1-14B TP2 scheduler tuning

Target: 14B TP2 at c=50 currently TTFT p95 1761ms (SLO <500ms). Tried scheduler
knobs before quantizing. **All overlays must be combined with the base file:**

```bash
helm upgrade --install vllm k8s/charts/vllm-single -n llm \
  -f k8s/e16-6000ada/values-tp2-deepseek-r1-14b.yaml \
  -f k8s/e16-6000ada/tuning/deepseek14b-mbt512.yaml
sudo k3s kubectl -n llm rollout status deployment/vllm-tp2 --timeout=15m
sudo k3s kubectl -n llm exec -it loadgen -- python3 /scripts/bench.py \
  --url http://llm-api.llm.svc.cluster.local:8000/v1/chat/completions \
  --model deepseek-r1-14b --concurrency 50 --requests-per-level 400 \
  --max-tokens 128 --prompt-chars 800 --unique-prompt \
  --out /tmp/e16-ds14-mbt512.csv
```

Result so far: baseline `maxNumBatchedTokens=1024` is best.
- mbt=2048: TTFT p95 1921.6ms (p50 806.9ms), worse; ITL p95 237.4ms.
- mbt=4096: TTFT p95 2198.1ms (p50 1471.7ms), worse; ITL p99 520ms.
- mbt=512: TTFT p50 242.9ms / p95 1921.4ms / p99 3023ms; ITL p95 81.3ms; 1074.4 tok/s. p50 best but p95 worse than baseline 1024 (1761.4ms).

**Do NOT use `--max-num-partial-prefills`, `--max-long-partial-prefills` or
`--long-prefill-token-threshold` on vLLM 0.26**: `_check_feature_supported()` raises
`NotImplementedError: Concurrent Partial Prefill is not supported` and the server
will not start. The old prefill4 overlays were removed for this reason. The only
supported value is the default `max_num_partial_prefills=1`.

Do not change model/traffic during the sweep (same prompt, c=50, 400 requests).
mbt512 did not improve p95 either; the 14B model is compute-bound at this concurrency:
sweep c=5,10,20,30 to find the SLO boundary, or use a 4-bit/quantized model.
`gpu-memory-utilization` won't help (KV is plentiful at 96GB) and `max_num_seqs`
default 128 does not bind at c=50.
