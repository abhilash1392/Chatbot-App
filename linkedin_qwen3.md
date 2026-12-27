Follow-up benchmark on hybrid context compaction using a single model (`qwen3:0.6b`) for both chat and summarization vs. the earlier two-model run (`gemma4:latest` + `gemma3:1b`), judged by `qwen3.5:latest` (20 chained questions, 4 subjects × 5 turns, reset per subject, `keep_recent=2`, CPU-only i7-8650U / 16 GB DDR3).

Results (full vs. summarized):
- Run 1 (`gemma4` + `gemma3:1b`): 142/190 vs. 137/190 (+0.26 delta), 1,184 vs. 1,033 avg chars (−12.7%), 1,547s vs. 2,196s
- Run 2 (`qwen3:0.6b`, `num_ctx=4096`): 110/200 vs. 97/200 (+0.65 delta), 968 vs. 858 avg chars (−11.3%), 731s vs. 876s

Two issues dominated:
1. Using the same `0.6b` model to summarize locked in its own errors (e.g., entropy in `J` instead of `J/K`, collapsing Q10 from 10/10 to 0/10).
2. Concurrent model weights/KV caches in 16 GB DDR3 drove latency spikes even excluding summary time (+72.9s in Run 2; outliers: Q3 155.89s, Q6 177.17s).

Also found real judge drift in `qwen3.5:latest`: penalized `3457 J` vs. `3458 J` (exact value `3457.76 J`), inverted the sign check on Run 1 Q9, and rated `1.6e7` above `1.066e7` against a key of `156,800`.

Deterministic numerical checks are required alongside LLM-as-a-judge.
