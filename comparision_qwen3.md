# Comparison: Run 1 (`gemma4:latest` + `gemma3:1b`) vs. Run 2 (`qwen3:0.6b` + `qwen3:0.6b`)

Benchmark setup: 20 chained questions (`Questions.md` / `Answer_key.md`), 4 subjects × 5 turns, reset per subject, `keep_recent=2`, concise mode `on`, judged by `qwen3.5:latest`, hardware: Intel i7-8650U, 16 GB DDR3 (CPU-only).

## Overall Summary

| Metric | Run 1 Full | Run 1 Summarized | Run 2 Full | Run 2 Summarized |
| --- | ---: | ---: | ---: | ---: |
| Chat / Summary Model | `gemma4:latest` | `gemma4:latest` / `gemma3:1b` | `qwen3:0.6b` | `qwen3:0.6b` / `qwen3:0.6b` |
| `num_ctx` | default | default | `4096` | `4096` |
| Total Score | 142 / 190 | 137 / 190 | 110 / 200 | 97 / 200 |
| Avg Score (0–10) | 7.47 | 7.21 | 5.50 | 4.85 |
| Compaction Delta (Full − Sum) | — | +0.26 | — | +0.65 |
| Wins (Full / Sum / Tie) | 4 / 3 / 12 | — | 6 / 5 / 9 | — |
| Avg Context Sent (chars) | 1,184 | 1,033 (−12.7%) | 968 | 858 (−11.3%) |
| Avg Output Length (chars) | 430 | 401 | 246 | 221 |
| Chat Generation Time (s) | 1,547.27 | 2,032.44 | 731.06 | 803.97 |
| Summary Overhead Time (s) | 0.00 | 163.37 | 0.00 | 71.66 |
| Total Wall Time (s) | 1,547.27 | 2,195.81 (+41.9%) | 731.06 | 875.63 (+19.8%) |

## Per-Subject Breakdown (out of 50)

| Subject | Run 1 Full | Run 1 Sum | Run 2 Full | Run 2 Sum |
| --- | ---: | ---: | ---: | ---: |
| Fluid Mechanics | 15 | 12 | 37 | 33 |
| Thermodynamics | 35 | 34 | 34 | 25 |
| Philosophy | 43 | 41 | 16 | 10 |
| Psychology | 49 | 50 | 23 | 29 |

## Key Latency Outliers (Concurrent Memory / Paging)

| Run | Question | Full Time (s) | Summarized Chat Time (s) | Summary Time (s) |
| --- | --- | ---: | ---: | ---: |
| Run 1 | Q14 · Philosophy #4 | 44.19 | 924.28 | 16.38 |
| Run 1 | Q8 · Thermodynamics #3 | 262.28 | 71.99 | 17.55 |
| Run 2 | Q3 · Fluid Mechanics #3 | 75.48 | 155.89 | 6.49 |
| Run 2 | Q6 · Thermodynamics #1 | 62.15 | 177.17 | 0.00 |

## Judge Audit (`qwen3.5:latest`)

| Run | Question | Issue | Observed Verdict |
| --- | --- | --- | --- |
| Run 2 | Q7 | Rounding penalty (`3457 J` vs `3458 J`; exact `3457.76 J`) | A: `9/10`, B: `10/10` |
| Run 1 | Q10 | Rounding penalty (`3467.7 J` vs `3470 J`) | A: `10/10`, B: `9/10` |
| Run 1 | Q9 | Inverted sign check (key: `−11.53 J/K`) | A (`+11.56`): `10/10`, B (`−11.56`): `5/10` |
| Run 2 | Q5 | Magnitude blindness (key: `156,800`) | A (`1.6e7`): `5/10`, B (`1.066e7`): `2/10` |
| Run 2 | Q3 | False formula credit (water density not subtracted) | A praised for using `Δρ = ρ_Hg − ρ_water` |
| Run 1 | Q20 | Hallucinated rationale (phrases absent from reply) | B: `10/10` |
| Run 1 | Q8 | Unparseable JSON output | Dropped from denominator (`/190`) |

## Takeaways

1. **5-turn resets do not amortize compaction:** prompt context drops only 11–13%, while total wall time rises +19.8% (single model) to +41.9% (dual model).
2. **Error propagation is worse with a weak single model:** `qwen3:0.6b` compressed its own mistakes as facts, widening the compaction penalty from `+0.26` to `+0.65` avg pts.
3. **LLM-as-a-judge needs deterministic guardrails:** sign, unit, and numerical tolerance checks should be evaluated in code rather than delegated entirely to `qwen3.5:latest`.
