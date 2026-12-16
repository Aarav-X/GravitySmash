# Local vision models

I compared Qwen3-VL 2B and 4B through Freefall's actual Ollama provider, target grounder, and coordinate parser. Each run used the seven fixed [Opensky benchmark screenshots](https://github.com/saadkamal/opensky/tree/main/docs/benchmarks/screenshots). The script warmed the model on a synthetic image, then asked it to point at each target. It did not capture a live screen or send clicks.

| Model | Image edge cap | Median warm request | Targets found |
| --- | ---: | ---: | ---: |
| Qwen3-VL 2B | 1280 px | 2.00 s | 5/7 |
| Qwen3-VL 2B | 768 px | 1.94 s | 5/7 |
| Qwen3-VL 4B | 1280 px | 3.18 s | 7/7 |
| Qwen3-VL 4B | 768 px | 3.15 s | 7/7 |

The 2B model missed the **Permissions** tab and **Settings** icon in this run. Its lower image cap did not improve the hit rate. The 4B model was slower but found all seven targets at both sizes, so Freefall suggests it by default. Seven controls are a small sample, not a general success rate. These are proposed coordinates, not executed actions.

The first synthetic warm-up call took 3.79 s for 2B and 10.63 s for 4B; the table excludes those first-load times. That makes model startup/prewarming a clear next latency improvement. In a separate synthetic test, 2B returned incorrect or unparseable output for screen reading, a single button target, and a three-step search. A smaller pointing specialist or a retry/fallback on a miss could keep fast targeting without using the 2B model as the planner for every task.

The test machine was an Apple M4 Pro with 24 GB unified memory, Ollama 0.40.22. Calls used loopback Ollama with cloud features disabled. The comparison is not directly comparable to Opensky's published timings: its run used an M3 Max and a different client and image-request path.

Raw calls: [2B](local-qwen3-vl-2b.jsonl) · [4B](local-qwen3-vl-4b.jsonl). To repeat, install the Freefall checkout's Python dependencies, download an Ollama model, and point at the public fixtures:

```sh
git clone https://github.com/saadkamal/opensky.git /tmp/opensky-bench
ollama pull qwen3-vl:4b-instruct
.venv/bin/python scripts/bench_local_vision.py qwen3-vl:4b-instruct \
  --screenshots /tmp/opensky-bench/docs/benchmarks/screenshots
```
