Tested hybrid context compaction locally on Ollama (i7-8650U, 16 GB DDR3, CPU-only) to measure net latency and token trade-offs vs. full history.

Implementation:
Direct `/api/chat` NDJSON client (Python stdlib). Lossless Markdown logging (`message.thinking` + `<think>` parser, output, summary). Prompt context keeps the last 2 turns verbatim and folds older turns once via a separate summarizer (`think: false`, `temperature: 0.1`, `num_predict: 200`).

Benchmark (20 chained questions, 4 subjects × 5 turns, reset per subject):
- Reply: `gemma4:latest` | Summarizer: `gemma3:1b` | Judge: `qwen3.5:latest` (0–10 vs. answer key)
- Score: 142/190 (full, 7.47 avg) vs. 137/190 (summarized, 7.21 avg; 1 unscored)
- Avg context: 1,184 vs. 1,033 chars (−12.7%)
- Wall time: 1,547s (full) vs. 2,196s (summarized; 163s summarizing, remainder model-swap overhead in 16 GB RAM)

Caveat: sample is too small and 5-turn resets do not stress context length enough to generalize. Results are inconclusive.

Next run: 7 stateful conversations (27 probe turns: arithmetic updates, debugging, style rules, topic switches, reversals), fixed `num_ctx`/`seed`, `prompt_eval_count` + `eval_count` net accounting, and checkpointed `--skip-judge` / `--judge-only` execution to avoid reloading the judge model per conversation.
