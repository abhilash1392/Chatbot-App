"""Post-run evaluator (judge) - CORRECTED.
Bank A: exact numeric match. Bank B: LLM judge 0-10.
Fixes: empty=0, think=False, temp=0, json format,
strict cap only on contradiction, compaction-count warning.
Dependencies: stdlib + requests only.
"""
from __future__ import annotations
import argparse, csv, datetime as dt, json, re
from collections import defaultdict, Counter
from pathlib import Path
from typing import Any
import requests

JUDGE_MODEL = "gemma4:latest"
NUM_CTX = 4096
KEEP_ALIVE = "10m"
OLLAMA_URL = "http://localhost:11434/api/chat"
REQUEST_TIMEOUT_S = 600
LOGS_DIR = Path("logs")
DEFAULT_CSV = LOGS_DIR / "results.csv"
JUDGE_CSV = LOGS_DIR / "judge_results.csv"

DEFAULT_RUBRIC = {
    "10": "Correct, explicitly uses both required facts, no contradicting facts.",
    "7-9": "Correct conclusion, omits one required fact or minor non-conflicting detail.",
    "4-6": "Partially correct; one required fact correct, other wrong/missing.",
    "1-3": "Wrong conclusion, some relevant understanding.",
    "0": "Empty, hallucinates, or relies on general knowledge not passage.",
    "strict_cap": (
        "Cap at 3 ONLY if a price, name, or month CONTRADICTS the correct "
        "answer or required facts. Extra facts that are true in the passage "
        "are NOT hallucination, even if not listed in required facts."
    ),
}

def strip_thinking(text: str) -> str:
    return re.sub(r"", "", text or "", flags=re.DOTALL).strip()

def extract_last_number(text: str):
    cleaned = strip_thinking(text).replace(",", "")
    matches = re.findall(r"-?\d+(?:\.\d+)?", cleaned)
    return float(matches[-1]) if matches else None

def load_answer_key(banks_path: Path, answers_path: Path):
    banks_raw = json.loads(banks_path.read_text(encoding="utf-8"))
    answers_raw = json.loads(answers_path.read_text(encoding="utf-8"))
    bank_a_expected, bank_b_expected = {}, {}

    for item in banks_raw.get("bank_a", []):
        if item.get("expected_final") is not None:
            bank_a_expected[str(item["set_id"])] = float(item["expected_final"])
    for k, v in (answers_raw.get("bank_a") or {}).items():
        if isinstance(v, dict) and "final_answer" in v:
            bank_a_expected[str(k)] = float(v["final_answer"])
        elif isinstance(v, (int, float)):
            bank_a_expected[str(k)] = float(v)
    for k, v in (answers_raw.get("bank_a_arithmetic") or {}).items():
        sid = re.search(r"(\d+)", k).group(1) if re.search(r"(\d+)", k) else k
        if isinstance(v, dict) and "final_answer" in v:
            bank_a_expected[sid] = float(v["final_answer"])

    for k, v in (answers_raw.get("bank_b") or {}).items():
        if isinstance(v, dict) and "questions" in v:
            bank_b_expected[str(k)] = v["questions"]
    for k, v in (answers_raw.get("bank_b_passage") or {}).items():
        pid = re.search(r"(\d+)", k).group(1) if re.search(r"(\d+)", k) else k
        if isinstance(v, dict) and "questions" in v:
            bank_b_expected[pid] = v["questions"]

    rubric = answers_raw.get("scoring_rubric_0_to_10")
    if not rubric and isinstance(answers_raw.get("scoring_policy"), dict):
        rubric = answers_raw["scoring_policy"].get("rubric_bands")
    return bank_a_expected, bank_b_expected, rubric or DEFAULT_RUBRIC

def build_question_lookup(banks_path: Path):
    raw = json.loads(banks_path.read_text(encoding="utf-8"))
    lookup = {}
    for item in raw.get("bank_b") or raw.get("bank_b_passages") or []:
        pid = str(item["passage_id"])
        for idx, q in enumerate(item.get("questions", []), 1):
            if isinstance(q, str):
                lookup[(pid, f"Q{idx}")] = q
            else:
                lookup[(pid, q.get("question_id", f"Q{idx}"))] = q["prompt"]
    return lookup

def call_judge_model(question, correct_answer, required_facts, rubric,
                     model_response, judge_model, num_ctx, ollama_url):
    clean = strip_thinking(model_response)
    if not clean:
        return 0, "empty response"
    rubric_text = "\n".join(f"- {k}: {v}" for k, v in rubric.items())
    facts_text = "\n".join(f"- {f}" for f in required_facts) or "- (none)"
    system_prompt = (
        "You are a strict, impartial grader. Output ONLY JSON: "
        '{"score": <int 0-10>, "reason": "<one sentence>"}. '
        "Cap at 3 ONLY if price/name/month contradicts correct answer "
        "or required facts. Extra true passage facts are not hallucination."
    )
    user_prompt = (
        f"QUESTION:\n{question}\n\nCORRECT ANSWER:\n{correct_answer}\n\n"
        f"REQUIRED FACTS:\n{facts_text}\n\nRUBRIC:\n{rubric_text}\n\n"
        f"CANDIDATE RESPONSE:\n{clean}\n\nRespond with JSON only."
    )
    payload = {
        "model": judge_model,
        "messages": [{"role": "system", "content": system_prompt},
                     {"role": "user", "content": user_prompt}],
        "stream": False, "keep_alive": KEEP_ALIVE, "think": False,
        "format": "json",
        "options": {"num_ctx": num_ctx, "temperature": 0.0, "num_predict": 200},
    }
    resp = requests.post(ollama_url, json=payload, timeout=REQUEST_TIMEOUT_S)
    resp.raise_for_status()
    msg = resp.json().get("message") or {}
    content = strip_thinking(msg.get("content", ""))
    if not content:
        return 0, "judge returned empty content"
    try:
        m = re.search(r"\{.*\}", content, flags=re.DOTALL)
        parsed = json.loads(m.group(0) if m else content)
        return max(0, min(10, int(parsed["score"]))), str(parsed.get("reason","")).strip()
    except Exception:
        m = re.search(r"\b(10|[0-9])\b", content)
        return (int(m.group(1)) if m else 0), f"Fallback parse: {content[:200]}"

def load_rows(csv_path: Path, run_id):
    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError(f"No rows in {csv_path}")
    selected_id = run_id or rows[-1].get("run_id", "")
    selected = [r for r in rows if r.get("run_id") == selected_id]
    if not selected:
        raise ValueError(f"No rows for run_id={selected_id}")
    return selected_id, selected

def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--csv", default=str(DEFAULT_CSV))
    p.add_argument("--run-id", default=None)
    p.add_argument("--banks-file", default="question_bank_small.json")
    p.add_argument("--answers-file", default="answer_bank_small.json")
    p.add_argument("--model", default=JUDGE_MODEL)
    p.add_argument("--num_ctx", type=int, default=NUM_CTX)
    p.add_argument("--ollama-url", default=OLLAMA_URL)
    return p.parse_args()

def main():
    args = parse_args()
    csv_path, banks_path, answers_path = Path(args.csv), Path(args.banks_file), Path(args.answers_file)
    run_id, rows = load_rows(csv_path, args.run_id)
    bank_a_expected, bank_b_expected, global_rubric = load_answer_key(banks_path, answers_path)
    question_lookup = build_question_lookup(banks_path)

    # --- Did the test actually begin? ---
    actions = Counter((r["arm"], r.get("action","none")) for r in rows)
    max_prompt = {}
    for r in rows:
        try: v = int(float(r.get("prompt_eval_count") or 0))
        except: v = 0
        max_prompt[r["arm"]] = max(max_prompt.get(r["arm"], 0), v)
    warnings = []
    for arm in sorted(set(r["arm"] for r in rows)):
        n = actions.get((arm,"truncate"),0) + actions.get((arm,"compact"),0)
        print(f"[CHECK] arm={arm} compactions/truncations={n} max_prompt_eval_count={max_prompt.get(arm)}")
        if arm in ("truncate","compact") and n == 0:
            warnings.append(f"WARNING: arm `{arm}` had 0 compactions/truncations "
                            f"(max prompt {max_prompt.get(arm)}). Test never triggered for this arm; "
                            f"scores are sampling variance, not compaction effect.")
    for w in warnings: print(w)

    print(f"Judging run_id={run_id} rows={len(rows)} judge={args.model}")

    bank_a_groups, bank_b_rows = defaultdict(list), []
    for r in rows:
        if r["bank"] == "a":
            bank_a_groups[(r["arm"], str(r["set_id"]))].append(r)
        elif r["bank"] == "b" and r.get("turn_label","").lower() != "passage":
            bank_b_rows.append(r)

    judged = []
    for (arm, set_id), group in sorted(bank_a_groups.items()):
        final = sorted(group, key=lambda x: int(x["turn_no"]))[-1]
        expected = bank_a_expected.get(set_id)
        if expected is None:
            print(f"[SKIP] Bank A {arm} set={set_id}: no expected"); continue
        got = extract_last_number(final["response_text"])
        ok = got is not None and abs(got - expected) < 1e-6
        print(f"[Bank A] {arm:<8} set={set_id} expected={expected:g} got={got} match={ok}")
        judged.append({"run_id":run_id,"arm":arm,"bank":"a","set_id":set_id,
            "item":final.get("turn_label","final"),"expected":expected,
            "extracted":got,"score":1 if ok else 0,"max_score":1,
            "reason":"exact match" if ok else ("empty response" if not strip_thinking(final['response_text']) else "mismatch")})

    for r in bank_b_rows:
        arm, pid = r["arm"], str(r["set_id"])
        qlabel = r.get("turn_label", f"Q{int(r['turn_no'])-1}")
        q_key = (bank_b_expected.get(pid) or {}).get(qlabel)
        if not q_key:
            print(f"[SKIP] Bank B {arm} p={pid} {qlabel}: no answer key"); continue
        score, reason = call_judge_model(
            question_lookup.get((pid, qlabel), qlabel),
            q_key["correct_answer"], q_key.get("required_facts", []),
            q_key.get("scoring_rubric_0_to_10") or global_rubric,
            r["response_text"], args.model, args.num_ctx, args.ollama_url)
        print(f"[Bank B] {arm:<8} p={pid} {qlabel} score={score}/10 {reason}")
        judged.append({"run_id":run_id,"arm":arm,"bank":"b","set_id":pid,
            "item":qlabel,"expected":q_key["correct_answer"],"extracted":"",
            "score":score,"max_score":10,"reason":reason})

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    fieldnames = ["run_id","arm","bank","set_id","item","expected","extracted","score","max_score","reason"]
    write_header = not JUDGE_CSV.exists()
    with JUDGE_CSV.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        if write_header: w.writeheader()
        w.writerows(judged)

    summary = defaultdict(list)
    for jr in judged: summary[(jr["arm"], jr["bank"])].append(jr)

    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = LOGS_DIR / f"judge_{ts}.md"
    lines = [f"# Judge Report for Run `{run_id}`","",
             f"- **Judge model:** `{args.model}`",
             f"- **Banks file:** `{banks_path}`",
             f"- **Answers file:** `{answers_path}`",""]
    if warnings:
        lines += ["## Warnings",""] + [f"- {w}" for w in warnings] + [""]
    lines += ["## Compaction Check","",
              "| Arm | Compactions/Truncations | Max prompt_eval_count |",
              "| --- | ---: | ---: |"]
    for arm in sorted(max_prompt):
        n = actions.get((arm,"truncate"),0) + actions.get((arm,"compact"),0)
        lines.append(f"| `{arm}` | {n} | {max_prompt[arm]} |")
    lines += ["","## Summary by Arm & Bank","",
              "| Arm | Bank | Items | Score | Max | Pct |",
              "| --- | --- | ---: | ---: | ---: | ---: |"]
    for (arm, bank), items in sorted(summary.items()):
        s, m = sum(x["score"] for x in items), sum(x["max_score"] for x in items)
        pct = 100*s/m if m else 0
        print(f"arm={arm:<8} bank={bank} {s}/{m} ({pct:.1f}%)")
        lines.append(f"| `{arm}` | `{bank}` | {len(items)} | {s} | {m} | {pct:.1f}% |")
    lines += ["","## Detailed Results",""]
    for jr in judged:
        lines.append(f"- **{jr['arm']} / bank {jr['bank']} / set {jr['set_id']} / {jr['item']}**: "
                     f"`{jr['score']}/{jr['max_score']}` — {jr['reason']}")
    report_path.write_text("\n".join(lines)+"\n", encoding="utf-8")
    print(f"Saved: {JUDGE_CSV}\nSaved: {report_path}")

if __name__ == "__main__":
    main()