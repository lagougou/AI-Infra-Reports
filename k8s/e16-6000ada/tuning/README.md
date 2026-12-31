# DeepSeek-R1-14B TP2 scheduler tuning

Target: 14B TP2 at c=50 currently TTFT p95 1761ms (SLO <500ms). Try cheap scheduler
knobs before quantizing. **All overlays must be combined with the base file:**

```bash
# One value at a time, snapshot after each:
helm upgrade --install vllm k8s/charts/vllm-single -n llm \
  -f k8s/e16-6000ada/values-tp2-deepseek-r1-14b.yaml \
  -f k8s/e16-6000ada/tuning/deepseek14b-mbt2048.yaml
sudo k3s kubectl -n llm rollout status deployment/vllm-tp2 --timeout=15m
sudo k3s kubectl -n llm exec -it loadgen -- python3 /scripts/bench.py \
  --url http://llm-api.llm.svc.cluster.local:8000/v1/chat/completions \
  --model deepseek-r1-14b --concurrency 50 --requests-per-level 400 \
  --max-tokens 128 --prompt-chars 800 --unique-prompt \
  --out /tmp/e16-ds14-mbt2048.csv
```

Order: mbt2048 → mbt4096 → mbt2048-prefill4 → mbt4096-prefill4. If a step
regresses, use `helm upgrade` with the previous good file. The flag meanings:
`--max-num-batched-tokens` = total prefill+decode budget per engine step;
`--max-num-partial-prefills=4` = allow 4 in-progress chunked prefills concurrently
(default 1); setting `--long-prefill-token-threshold 2048` makes the 411-token
prompts count as short so the default long-prefill cap (1) does not block them.

Do not change model/traffic during this sweep (same prompt, c=50, 400 requests).
If no config comes near <500ms, the 14B model is simply compute-bound at this
concurrency — then either sweep c=5,10,20,30 to find the SLO boundary, or use
a 4-bit/quantized model. Changing `gpu-memory-utilization` won't help: memory is
not the bottleneck (KV is plentiful at 96GB). `max_num_seqs` default is 128 and
does not bind at c=50.
