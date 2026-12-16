# Cross-Model Evaluation Summary

- **Pricing as of:** 2026-12-11
- **Last updated:** 2026-12-11 00:00 UTC
- **Suite note:** Entries with 18 cases are the historical v1 baseline suite captured before the 60-case expansion.
- **Source:** `python -m src.report --model <id> --runs N`

| Model | Provider | Cases | Runs | Accuracy | Stable Cases | Latency Avg (ms) | p95 (ms) | StdDev (ms) | Cost (USD) | Last Run |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `gemini-2.5-flash` | gemini | 18 | 1 | 94.4% | 17 | 2,941.5 | 7,019.9 | 1,675.6 | n/a | 2026-11-30 05:37 UTC |
| `qwen3.8:27b` | openai_compatible | 18 | 1 | 94.4% | 17 | 6,647.2 | 20,582.4 | 5,115.4 | $0.000000 | 2026-11-27 12:52 UTC |
| `qwen3.8-27b-uncensored-mtp` | openai_compatible | 18 | 1 | 83.3% | 15 | 7,094.2 | 23,518.3 | 5,303.5 | $0.000000 | 2026-11-27 10:47 UTC |

> Accuracy is the share of collected samples without accuracy/security failures. Stable cases passed every requested run. Latency is measured per model call.
