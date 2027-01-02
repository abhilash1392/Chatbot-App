# Ollama Context Compaction Experiment Harness

A minimal Python harness (stdlib + `requests` only) to compare three context management strategies on local [Ollama](https://ollama.com) with `num_ctx=8096`:

1. **`full`** — Send full conversation history every turn; let Ollama handle truncation.
2. **`truncate`** — When `prompt_eval_count > 6800`, drop oldest turns (keep original system prompt + last 4 messages verbatim), no summary.
3. **`compact`** — When `prompt_eval_count > 6800`, synchronously summarize older turns using the **same model** (`SUMMARIZER_MODEL = MODEL_NAME`) and rebuild `[original_system, COMPRESSED MEMORY, *last_4_messages]`.

## Files

- `main.py` — Runs the experiment across arms and banks, logs every turn to `logs/run_<timestamp>.md` and `logs/results.csv`.
- `judge.py` — Separate post-run evaluator. Checks exact number match for Bank A and uses the judge model (`qwen3:8b`, 0–10 rubric) for Bank B.
- `banks.json` — Dummy input file (1 example per bank) in the simple schema.
- `answers.json` — Dummy answer key matching `banks.json`.
- `question_bank.json` / `answer_bank.json` — Full evaluation banks (5 arithmetic sets + 3 business passages), also supported directly by `main.py` and `judge.py`.

## Prerequisites

- Python 3.9+
- `requests` (`pip install requests`)
- Ollama running locally with `qwen3:8b` pulled:

```powershell
ollama pull qwen3:8b
```

## Quick Start

Run all 3 arms on both banks using `banks.json`:

```powershell
python main.py --arm all --bank all
```

Then run the judge separately (does **not** affect chat wall times):

```powershell
python judge.py
```

## Running with the Full Evaluation Bank

Both `main.py` and `judge.py` support `question_bank.json` and `answer_bank.json` directly:

```powershell
python main.py --arm all --bank all --banks-file question_bank.json
python judge.py --banks-file question_bank.json --answers-file answer_bank.json
```

## CLI Options

### `main.py`

| Flag | Default | Description |
| --- | --- | --- |
| `--arm` | `all` | `full`, `truncate`, `compact`, or `all` |
| `--bank` | `all` | `a`, `b`, or `all` |
| `--model` | `qwen3:8b` | Reply model name |
| `--summarizer-model` | same as `--model` | Summarizer model name for the `compact` arm |
| `--num_ctx` | `8096` | Context window size passed to Ollama `options.num_ctx` |
| `--trigger-tokens` | `6800` (for `num_ctx=8096`) | Override `prompt_eval_count` compaction trigger |
| `--banks-file` | `banks.json` | Path to question bank JSON |
| `--ollama-url` | `http://localhost:11434/api/chat` | Ollama chat endpoint |

### `judge.py`

| Flag | Default | Description |
| --- | --- | --- |
| `--csv` | `logs/results.csv` | Results CSV produced by `main.py` |
| `--run-id` | latest run in CSV | Specific `run_id` to judge |
| `--banks-file` | `banks.json` | Path to question bank JSON |
| `--answers-file` | `answers.json` | Path to answer key JSON |
| `--model` | `qwen3:8b` | Judge model for Bank B scoring |
| `--num_ctx` | `8096` | Context window size for judge calls |
| `--ollama-url` | `http://localhost:11434/api/chat` | Ollama chat endpoint |

## Outputs

- `logs/run_<timestamp>.md` — Per-turn Markdown log including `prompt_eval_count`, `eval_count`, durations (ns), `wall_time_s`, TTFT proxy (`prompt_eval_duration_ns`), `response_text`, `summary_text`, `summary_overhead_s`, and KV cache invalidation marker.
- `logs/results.csv` — One row per turn for analysis in pandas/Excel.
- `logs/judge_<timestamp>.md` and `logs/judge_results.csv` — Post-run scoring report from `judge.py`.

## Existing Scripts in This Repo

This repository also contains earlier standalone utilities (`chatbot.py`, `benchmark_bank.py`, `compare_flows.py`) and their tests (`test_*.py`), which remain untouched.
