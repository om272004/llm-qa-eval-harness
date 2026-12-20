# Cross-Model Evaluation Summary

- **Pricing as of:** 2026-12-17
- **Last updated:** 2026-12-20 08:55 UTC
- **Suite note:** All entries cover the current 60-case suite.
- **Source:** `python -m src.report --model <id> --runs N`

| Model | Provider | Cases | Runs | Accuracy | Stable Cases (Pass^N) | Latency Avg (ms) | p95 (ms) | StdDev (ms) | Cost (USD) | Last Run |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `openai/gpt-6-luna` | openai_compatible | 60 | 3 | 98.9% | 52 | 5,228.2 | 6,954.7 | 9,043.6 | $0.021202 | 2026-12-20 08:39 UTC |
| `deepseek/deepseek-v4.1-flash-1017` | openai_compatible | 60 | 3 | 97.8% | 40 | 4,812.2 | 11,263.3 | 4,546.2 | $0.018380 | 2026-12-20 08:06 UTC |
| `anthropic/claude-haiku-5.5` | openai_compatible | 60 | 3 | 95.6% | 44 | 5,476.5 | 10,004.9 | 1,923.8 | $0.038745 | 2026-12-20 08:23 UTC |
| `qwen/qwen4-35b-a3b` | openai_compatible | 60 | 3 | 95.0% | 54 | 2,489.5 | 3,986.3 | 707.5 | $0.005865 | 2026-12-20 07:51 UTC |
| `gemini-3.5-flash-lite` | gemini | 60 | 3 | 93.9% | 54 | 1,806.8 | 3,011.6 | 913.6 | $0.062017 | 2026-12-20 08:55 UTC |

> Accuracy is the share of collected samples with no non-latency failure (text checks, provider errors, or budget stops). Provider errors count as accuracy failures; latency SLA is evaluated over samples with measured latency (`latency_ms > 0`), so provider-error samples with `0 ms` are excluded from the SLA denominator. Stable cases passed every requested check (accuracy and latency) in every run; with `--runs 1`, this equals the overall pass count. Model sampling uses `temperature=0.0`, but providers are not guaranteed to return identical outputs across runs.
