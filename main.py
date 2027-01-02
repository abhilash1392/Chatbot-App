"""Context compaction experiment harness for local Ollama - CORRECTED.

Compares: full / truncate / compact
Fixes vs v1:
 - think=False, temperature=0, num_predict cap (no sampling variance)
 - trigger BEFORE call, not after answer
 - strip thinking before history, handle empty content
 - keep-last aligned to user turn
 - summarizer preserves exact numbers/prices/dates
 - preflight warning if trigger unreachable
Dependencies: Python stdlib + requests only.
"""
from __future__ import annotations
import argparse, csv, datetime as dt, json, re, time
from pathlib import Path
from typing import Any
import requests

MODEL_NAME = "qwen3.5:2b"
NUM_CTX = 2048
TRIGGER_TOKENS = 1100
KEEP_LAST_MESSAGES = 4  # = last 2 turns
KEEP_ALIVE = "10m"
OLLAMA_URL = "http://localhost:11434/api/chat"
REQUEST_TIMEOUT_S = 600
TEMPERATURE = 0
NUM_PREDICT = 400

DEFAULT_SYSTEM_PROMPT = (
    "You are a careful, concise assistant participating in a multi-turn "
    "memory evaluation. Follow instructions accurately and keep track of all "
    "stated facts, numbers, names, dates, and decisions. Answer concisely."
)

SUMMARIZER_SYSTEM_PROMPT = (
    "Summarize ONLY for continuity. Preserve in structured form: "
    "CURRENT STATE (exact numbers, total, decisions), DECISIONS MADE, "
    "OPEN TODOS, KEY FACTS. "
    "Preserve ALL numbers, prices, dates, months, names, and roles EXACTLY "
    "as written, including old and new values. "
    "Do NOT write prose paragraphs. Use bullet points. "
    "Do NOT invent numbers, names, or dates. If unsure, write 'unclear'. "
    "Discard small talk and dead ends."
)

LOGS_DIR = Path("logs")
CSV_PATH = LOGS_DIR / "results.csv"
CSV_FIELDNAMES = [
    "run_id","timestamp","arm","bank","set_id","turn_no","turn_label",
    "model","summarizer_model","num_ctx","trigger_tokens","action",
    "kv_cache_invalidated","prompt_eval_count","eval_count",
    "prompt_eval_duration_ns","eval_duration_ns","total_duration_ns",
    "wall_time_s","ttft_s","eval_rate_tps","summary_overhead_s",
    "response_text","summary_text","thinking_chars",
]

def strip_thinking(text: str) -> str:
    return re.sub(r"", "", text or "", flags=re.DOTALL).strip()

def estimate_tokens(text: str) -> int:
    # Rough pre-flight estimate only. Ground truth is prompt_eval_count.
    return max(1, int(len(text.split()) * 1.35))

def estimate_messages_tokens(messages: list[dict[str,str]]) -> int:
    return sum(estimate_tokens(m["content"]) + 4 for m in messages)

def call_ollama_chat(messages, model, num_ctx, ollama_url=OLLAMA_URL,
                     keep_alive=KEEP_ALIVE, timeout_s=REQUEST_TIMEOUT_S):
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "keep_alive": keep_alive,
        "think": False,
        "options": {
            "num_ctx": num_ctx,
            "temperature": TEMPERATURE,
            "num_predict": NUM_PREDICT,
        },
    }
    t0 = time.perf_counter()
    resp = requests.post(ollama_url, json=payload, timeout=timeout_s)
    wall_time_s = time.perf_counter() - t0
    resp.raise_for_status()
    data = resp.json()
    message = data.get("message") or {}
    content = strip_thinking(message.get("content", ""))
    thinking = message.get("thinking", "") or ""
    return {
        "content": content,
        "thinking_chars": len(thinking),
        "prompt_eval_count": int(data.get("prompt_eval_count") or 0),
        "eval_count": int(data.get("eval_count") or 0),
        "prompt_eval_duration_ns": int(data.get("prompt_eval_duration") or 0),
        "eval_duration_ns": int(data.get("eval_duration") or 0),
        "total_duration_ns": int(data.get("total_duration") or 0),
        "wall_time_s": wall_time_s,
    }

def summarize_messages(to_summarize, summarizer_model, num_ctx,
                       ollama_url=OLLAMA_URL, keep_alive=KEEP_ALIVE):
    transcript = "\n\n".join(
        f"{m['role'].upper()}: {strip_thinking(m['content'])}"
        for m in to_summarize
    )
    summary_messages = [
        {"role": "system", "content": SUMMARIZER_SYSTEM_PROMPT},
        {"role": "user", "content":
            "Summarize the following earlier conversation turns for continuity:\n\n"
            + transcript},
    ]
    result = call_ollama_chat(summary_messages, summarizer_model, num_ctx,
                              ollama_url, keep_alive)
    return result["content"], result["wall_time_s"]

def load_banks(path: Path):
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    bank_a_raw = raw.get("bank_a")
    if bank_a_raw is None and isinstance(raw.get("bank_a_arithmetic"), dict):
        bank_a_raw = raw["bank_a_arithmetic"].get("sets", [])
    bank_a_sets = []
    for item in bank_a_raw or []:
        turns = []
        for idx, t in enumerate(item.get("turns", []), 1):
            if isinstance(t, str):
                turns.append({"label": f"Turn {idx}", "prompt": t})
            else:
                turns.append({"label": f"Turn {t.get('turn', idx)}",
                              "prompt": t["prompt"]})
        bank_a_sets.append({"set_id": item["set_id"], "turns": turns})

    bank_b_raw = raw.get("bank_b", raw.get("bank_b_passages", []))
    bank_b_passages = []
    for item in bank_b_raw or []:
        questions = []
        for idx, q in enumerate(item.get("questions", []), 1):
            if isinstance(q, str):
                questions.append({"label": f"Q{idx}", "prompt": q})
            else:
                questions.append({"label": q.get("question_id", f"Q{idx}"),
                                  "prompt": q["prompt"]})
        bank_b_passages.append({
            "passage_id": item["passage_id"],
            "title": item.get("title", ""),
            "passage": item["passage"],
            "questions": questions,
        })
    return bank_a_sets, bank_b_passages

def init_csv(csv_path: Path):
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    if not csv_path.exists():
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=CSV_FIELDNAMES).writeheader()

def append_csv_row(csv_path: Path, row: dict[str, Any]):
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=CSV_FIELDNAMES).writerow(row)

def write_md_turn(md_file, row):
    md_file.write(f"### Arm `{row['arm']}` | Bank `{row['bank']}` | "
                  f"Set `{row['set_id']}` | Turn {row['turn_no']} ({row['turn_label']})\n\n")
    md_file.write(
        f"- **Action:** `{row['action']}` | **KV Cache Invalidated:** `{row['kv_cache_invalidated']}`\n"
        f"- **prompt_eval_count:** {row['prompt_eval_count']} | **eval_count:** {row['eval_count']} | **thinking_chars:** {row['thinking_chars']}\n"
        f"- **prompt_eval_duration_ns:** {row['prompt_eval_duration_ns']} (TTFT proxy: {row['ttft_s']:.4f} s)\n"
        f"- **eval_duration_ns:** {row['eval_duration_ns']} | **eval_rate:** {row['eval_rate_tps']:.2f} tok/s\n"
        f"- **wall_time_s:** {row['wall_time_s']:.4f} | **summary_overhead_s:** {row['summary_overhead_s']:.4f}\n\n"
        f"**Response:**\n\n```text\n{row['response_text']}\n```\n\n")
    if row["summary_text"]:
        md_file.write(f"**Summary (COMPRESSED MEMORY):**\n\n```text\n{row['summary_text']}\n```\n\n")
    md_file.write("---\n\n"); md_file.flush()

def align_keep(messages, keep_n):
    """Return (to_summarize, keep) with keep starting on a user message."""
    if len(messages) <= 1 + keep_n:
        return [], messages[1:]
    keep = messages[-keep_n:]
    # If keep starts with assistant, drop it into summarize bucket
    while keep and keep[0]["role"] != "user":
        keep = keep[1:]
    to_summarize = messages[1:len(messages)-len(keep)]
    return to_summarize, keep

def run_conversation(*, run_id, arm, bank, set_id, turns, model,
                     summarizer_model, num_ctx, trigger_tokens,
                     ollama_url, md_file, csv_path):
    original_system = {"role": "system", "content": DEFAULT_SYSTEM_PROMPT}
    messages = [original_system]
    prompt_tokens_list, eval_rates_list = [], []
    total_wall_s = total_summary_s = 0.0
    compaction_count = 0
    last_prompt_eval_count = 0

    print(f"\n[RUN] arm={arm} bank={bank} set_id={set_id} turns={len(turns)} "
          f"model={model} num_ctx={num_ctx} trigger={trigger_tokens}")

    for turn_no, turn in enumerate(turns, 1):
        action = "none"
        kv_cache_invalidated = False
        summary_text = ""
        summary_overhead_s = 0.0

        # --- TRIGGER BEFORE CALL ---
        # Estimate prompt size if we append this turn now.
        est_prompt = estimate_messages_tokens(
            messages + [{"role": "user", "content": turn["prompt"]}])
        # Prefer ground truth from last turn when available.
        projected = max(est_prompt,
                        last_prompt_eval_count + estimate_tokens(turn["prompt"]))

        if (arm in ("truncate", "compact")
                and projected > trigger_tokens
                and len(messages) > 1 + KEEP_LAST_MESSAGES):
            to_summarize, keep = align_keep(messages, KEEP_LAST_MESSAGES)
            if to_summarize:
                if arm == "truncate":
                    messages = [original_system, *keep]
                    action = "truncate"
                else:
                    summary_text, summary_overhead_s = summarize_messages(
                        to_summarize, summarizer_model, num_ctx, ollama_url)
                    messages = [original_system,
                                {"role": "system",
                                 "content": "COMPRESSED MEMORY:\n" + summary_text},
                                *keep]
                    action = "compact"
                    total_summary_s += summary_overhead_s
                kv_cache_invalidated = True
                compaction_count += 1
                print(f"  [{action.upper()}] before turn={turn_no} "
                      f"projected={projected} > {trigger_tokens}; "
                      f"dropped/summarized {len(to_summarize)} msgs, "
                      f"kept {len(keep)}")

        messages.append({"role": "user", "content": turn["prompt"]})
        res = call_ollama_chat(messages, model, num_ctx, ollama_url)
        reply = res["content"]  # already stripped, may be ""
        if not reply:
            print(f"  [WARN] empty content turn={turn_no} "
                  f"thinking_chars={res['thinking_chars']}")
        messages.append({"role": "assistant", "content": reply})

        last_prompt_eval_count = res["prompt_eval_count"]
        ttft_s = res["prompt_eval_duration_ns"] / 1e9
        eval_rate = (res["eval_count"] / (res["eval_duration_ns"]/1e9)
                     if res["eval_duration_ns"] else 0.0)
        prompt_tokens_list.append(res["prompt_eval_count"])
        if eval_rate: eval_rates_list.append(eval_rate)
        total_wall_s += res["wall_time_s"] + summary_overhead_s

        row = {
            "run_id": run_id,
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "arm": arm, "bank": bank, "set_id": set_id,
            "turn_no": turn_no, "turn_label": turn["label"],
            "model": model,
            "summarizer_model": summarizer_model if arm == "compact" else "",
            "num_ctx": num_ctx, "trigger_tokens": trigger_tokens,
            "action": action, "kv_cache_invalidated": kv_cache_invalidated,
            "prompt_eval_count": res["prompt_eval_count"],
            "eval_count": res["eval_count"],
            "prompt_eval_duration_ns": res["prompt_eval_duration_ns"],
            "eval_duration_ns": res["eval_duration_ns"],
            "total_duration_ns": res["total_duration_ns"],
            "wall_time_s": round(res["wall_time_s"], 6),
            "ttft_s": round(ttft_s, 6),
            "eval_rate_tps": round(eval_rate, 4),
            "summary_overhead_s": round(summary_overhead_s, 6),
            "response_text": reply,
            "summary_text": summary_text,
            "thinking_chars": res["thinking_chars"],
        }
        append_csv_row(csv_path, row)
        write_md_turn(md_file, row)
        print(f"  turn {turn_no:>2} ({turn['label']:<7}) | "
              f"prompt_tok={res['prompt_eval_count']:>5} | "
              f"eval_tok={res['eval_count']:>4} | rate={eval_rate:>6.1f} tok/s | "
              f"wall={res['wall_time_s']:.2f}s"
              + (f" | sum={summary_overhead_s:.2f}s" if summary_overhead_s else ""))

    avg_prompt = sum(prompt_tokens_list)/len(prompt_tokens_list) if prompt_tokens_list else 0
    avg_rate = sum(eval_rates_list)/len(eval_rates_list) if eval_rates_list else 0
    summary_line = (f"[DONE] arm={arm} bank={bank} set_id={set_id} | "
        f"Total wall time: {total_wall_s:.2f}s (summary overhead: {total_summary_s:.2f}s) | "
        f"Avg prompt tokens: {avg_prompt:.1f} | Avg eval rate: {avg_rate:.2f} tok/s | "
        f"Compactions/Truncations: {compaction_count} | "
        f"Final accuracy: PENDING (run judge.py)")
    print(summary_line)
    md_file.write(f"> {summary_line}\n\n"); md_file.flush()
    return {"arm": arm, "bank": bank, "set_id": set_id,
            "total_wall_s": total_wall_s, "compaction_count": compaction_count}

def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--arm", choices=["full","truncate","compact","all"], default="all")
    p.add_argument("--bank", choices=["a","b","all"], default="all")
    p.add_argument("--model", default=MODEL_NAME)
    p.add_argument("--summarizer-model", default=None)
    p.add_argument("--num_ctx", type=int, default=NUM_CTX)
    p.add_argument("--trigger-tokens", type=int, default=TRIGGER_TOKENS)
    p.add_argument("--banks-file", default="question_bank_small.json")
    p.add_argument("--ollama-url", default=OLLAMA_URL)
    return p.parse_args()

def main():
    args = parse_args()
    model = args.model
    summarizer_model = args.summarizer_model or model
    arms = ["full","truncate","compact"] if args.arm == "all" else [args.arm]
    banks_selected = ["a","b"] if args.bank == "all" else [args.bank]
    banks_path = Path(args.banks_file)
    if not banks_path.exists():
        raise FileNotFoundError(banks_path)
    bank_a_sets, bank_b_passages = load_banks(banks_path)

    # Preflight: will trigger ever fire?
    if "b" in banks_selected and bank_b_passages:
        est = estimate_tokens(bank_b_passages[0]["passage"]) + 9*90
        if args.trigger_tokens > est:
            print(f"[WARN] trigger={args.trigger_tokens} > estimated max prompt "
                  f"~{est} for Bank B. Compaction will NEVER fire. "
                  f"Lower --trigger-tokens to ~1100 for small bank.")
    if "a" in banks_selected and args.trigger_tokens > 450:
        print(f"[WARN] Bank A max prompt ~421. Trigger {args.trigger_tokens} "
              f"will never fire for Bank A (ok if Bank A is control).")

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    run_id = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    md_path = LOGS_DIR / f"run_{run_id}.md"
    init_csv(CSV_PATH)
    print(f"Run {run_id} arms={arms} banks={banks_selected} model={model} "
          f"num_ctx={args.num_ctx} trigger={args.trigger_tokens} temp=0 think=False")

    with md_path.open("w", encoding="utf-8") as md_file:
        md_file.write(f"# Context Compaction Run `{run_id}`\n\n"
            f"- **Arms:** `{', '.join(arms)}`\n- **Banks:** `{', '.join(banks_selected)}` (`{banks_path}`)\n"
            f"- **Reply model:** `{model}`\n- **Summarizer model:** `{summarizer_model}`\n"
            f"- **num_ctx:** `{args.num_ctx}`\n- **Trigger threshold:** `projected > {args.trigger_tokens}`\n"
            f"- **Keep last messages:** `{KEEP_LAST_MESSAGES}`\n- **temperature:** `0` | **think:** `False`\n\n---\n\n")
        for arm in arms:
            if "a" in banks_selected:
                for item in bank_a_sets:
                    run_conversation(run_id=run_id, arm=arm, bank="a",
                        set_id=item["set_id"], turns=item["turns"], model=model,
                        summarizer_model=summarizer_model, num_ctx=args.num_ctx,
                        trigger_tokens=args.trigger_tokens,
                        ollama_url=args.ollama_url, md_file=md_file, csv_path=CSV_PATH)
            if "b" in banks_selected:
                for item in bank_b_passages:
                    turns = [{"label": "passage", "prompt":
                        "Read the following passage carefully. I will ask you "
                        "questions about it in the following turns. Reply briefly "
                        "to acknowledge you have read it.\n\n" + item["passage"]},
                        *item["questions"]]
                    run_conversation(run_id=run_id, arm=arm, bank="b",
                        set_id=item["passage_id"], turns=turns, model=model,
                        summarizer_model=summarizer_model, num_ctx=args.num_ctx,
                        trigger_tokens=args.trigger_tokens,
                        ollama_url=args.ollama_url, md_file=md_file, csv_path=CSV_PATH)
    print(f"\nFinished. Log: {md_path}\nNext: python judge.py")

if __name__ == "__main__":
    main()