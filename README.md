# Ollama Markdown Chatbot

A lightweight, zero-dependency Python CLI chatbot that talks to a local [Ollama](https://ollama.com) instance and saves **all conversations** in a single Markdown file in the order:

1. **User Input**
2. **Model Thinking**
3. **Output**

Supports both Ollama's native `message.thinking` field and inline `<think>...</think>` blocks emitted by reasoning models (e.g. `deepseek-r1`, `qwen3`). For models that do not support Ollama's `think` parameter, it automatically falls back and continues chatting seamlessly.

## Requirements

- Python 3.9+ (uses standard library only — no `pip install` needed)
- [Ollama](https://ollama.com) running locally with at least one pulled model:

```powershell
ollama pull deepseek-r1:1.5b
# or
ollama pull qwen3:4b
```

## Usage

```powershell
# Auto-select the first installed Ollama model and log to conversations.md
python chatbot.py

# Choose a specific model and custom Markdown log file
python chatbot.py --model deepseek-r1:1.5b --log-file conversations.md

# With a system prompt and temperature
python chatbot.py --model qwen3:4b --system "You are a helpful coding assistant." --temperature 0.2

# With a dedicated lightweight summarizer model (e.g. SmolLM2) and capped output length
ollama pull smollm2:360m
python chatbot.py --model gemma4:latest --summary-model smollm2:360m --max-tokens 250

# List installed models
python chatbot.py --list-models

# List saved conversations in conversations.md
python chatbot.py --list-conversations

# Resume the most recent conversation with full multi-turn context
python chatbot.py --resume

# Resume a specific conversation by ID from --list-conversations
python chatbot.py --resume-id 2
```

### Options

| Flag | Environment Variable | Default | Description |
| --- | --- | --- | --- |
| `-m`, `--model` | `OLLAMA_MODEL` | First installed model | Ollama model name to use |
| `--host` | `OLLAMA_HOST` | `http://localhost:11434` | Ollama server URL |
| `-f`, `--log-file` | `OLLAMA_CHAT_LOG` | `conversations.md` | Markdown file where all conversations are appended |
| `-s`, `--system` | — | None | Optional system prompt |
| `--think` | — | `auto` | `auto`, `on`, or `off` |
| `--hide-thinking` | — | `false` | Hide thinking in terminal (still saved to Markdown) |
| `--temperature` | — | None | Optional sampling temperature |
| `--max-tokens` | — | None | Optional max output tokens (`num_predict`) |
| `--num-ctx` | — | None | Optional Ollama context window size (`options.num_ctx`) |
| `--summary-model` | `OLLAMA_SUMMARY_MODEL` | Active chat model | Model used to summarize older turns (e.g. `smollm2:360m`) |
| `--keep-recent` | — | `2` | Most recent turns kept verbatim before summarizing older turns |
| `--no-summary` | — | `false` | Disable rolling summarization and send full raw history |
| `--verbose` | — | `false` | Disable the default concise-response instruction |
| `--list-conversations` | — | — | List saved conversations in the Markdown file and exit |
| `--resume` | — | — | Resume the latest saved conversation with full context |
| `--resume-id` | — | — | Resume a specific saved conversation by number |

### Interactive Commands

- `/help` — show commands
- `/history` — show the exact context sent to the LLM (summary + recent turns)
- `/summary` — show the current rolling summary
- `/summary-model <name>` — switch the summarizer model (e.g. `smollm2:360m`)
- `/concise <on|off>` — toggle concise, low-fluff responses
- `/conversations` — list saved conversations in the Markdown file
- `/resume [last|<n>]` — resume a saved conversation and continue appending turns to it
- `/models` — list installed Ollama models
- `/model <name>` — switch model and start a new conversation session
- `/new` — reset context and start a new session header in the Markdown file
- `/system <text|clear>` — set or clear the system prompt
- `/think <auto|on|off>` — change thinking mode
- `/log` — display the full path to the Markdown log file
- `/exit` or `/quit` — exit

For **multi-line input**, either wrap your message with `"""` on its own line or end lines with `\`.

## Example `conversations.md` Output

```markdown
# Ollama Chat Conversations

## Conversation — 2026-12-24 14:50:00

- **Model:** `deepseek-r1:1.5b`
- **Host:** `http://localhost:11434`

### Turn 1 · 14:50:12

#### User Input

Explain recursion in one sentence.

#### Model Thinking

The user wants a brief, clear one-sentence explanation of recursion. Mention self-calling and base case.

#### Output

Recursion is a technique where a function solves a problem by calling itself on smaller inputs until it reaches a base case.

---
```

## Running Tests

```powershell
python -m unittest -v test_chatbot.py test_compare.py test_benchmark_bank.py
```

## Running the Question Bank Benchmark (`C1`–`C7`)

[benchmark_bank.py](benchmark_bank.py) runs all 7 conversations (27 `[PROBE]` turns) from [question_bank.md](question_bank.md) twice (Run A: full history, Run B: summarized history), checks `[PROBE]` turns against [answer_bank.md](answer_bank.md) using **both** the `must`/`must_not` rules and `qwen3.5:latest` as judge, captures real Ollama `prompt_eval_count`/`eval_count` tokens, and writes `bank_report.md` (including the exact summary sent on each Run B probe turn for failure diagnosis).

```powershell
python benchmark_bank.py --model gemma4:latest --summary-model lfm3:1.7b --judge-model qwen3.5:latest --num-ctx 8192 --seed 42
```

Useful flags:
- `--judge-model qwen3.5:latest` — judge model used to score and compare both replies (default: `qwen3.5:latest`)
- `--limit-convs N` — run only `N` pending conversations, save to `bank_state.json` & `bank_report.md`, and resume later
- `--skip-judge` — run A/B chats first without loading the judge model (saves RAM/swapping on 16 GB laptops)
- `--judge-only` — run `qwen3.5:latest` once at the end over all saved unjudged conversations in `bank_state.json`
- `--fresh` — clear `bank_state.json` and start over
- `--conversations C1,C3` — run only specific conversations
- `--keep-recent 2` — recent turns kept verbatim in Run B (default: `2`)
- `--num-ctx 8192` — fixed context window for both runs (high enough that Run A is never truncated)
- `--seed 42` — fixed seed for both runs
- `--output bank_report.md` — custom report filename

Progress is **saved automatically after every conversation** to `bank_state.json` and published live to `bank_report.md`. Re-running the same command skips completed conversations.

## Comparing Without vs. With Summarizer

[compare_flows.py](compare_flows.py) runs all 20 chained questions in [Questions.md](Questions.md) through two flows (full history vs. hybrid rolling summary), scores both answers against [Answer_key.md](Answer_key.md) using a judge model (`qwen3.5:latest` by default), and writes a detailed Markdown report to `comparison_report.md`.

```powershell
python compare_flows.py --model gemma4:latest --summary-model smollm2:135m --judge-model qwen3.5:latest --num-ctx 1024
```

Useful flags:
- `--num-ctx 1024` — set Ollama's `options.num_ctx` context window for both flows (and summarizer)
- `--keep-recent 2` — turns kept verbatim in the summarizer flow (default: `2`)
- `--reset-per-subject` — reset memory at each subject boundary instead of running one continuous 20-turn conversation
- `--limit N` — run only the first `N` questions for a quick smoke test
- `--output report.md` — custom report filename
- `--skip-judge` — collect both flows' answers without calling the judge model
