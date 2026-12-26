#!/usr/bin/env python3
"""Compare Ollama chatbot output with and without rolling summarization.

Runs all questions from Questions.md through two flows using the exact
`OllamaClient` and `ConversationMemory` from `chatbot.py`:
  1. Flow A: No summarizer (full raw conversation history)
  2. Flow B: Hybrid summarizer (keep latest N turns + rolling summary)

Then asks a judge LLM (default: `qwen3.5:latest`) to compare both answers
against `Answer_key.md` and writes a scored Markdown report.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Optional

from chatbot import (
    DEFAULT_HOST,
    DEFAULT_KEEP_RECENT,
    ConversationMemory,
    OllamaClient,
    OllamaError,
    TurnRecord,
    _select_initial_model,
)

DEFAULT_QUESTIONS_FILE = "Questions.md"
DEFAULT_ANSWER_KEY_FILE = "Answer_key.md"
DEFAULT_JUDGE_MODEL = "qwen3.5:latest"
DEFAULT_REPORT_FILE = "comparison_report.md"

_SUBJECT_RE = re.compile(r"^##\s+(.+?)\s*$")
_QUESTION_RE = re.compile(r"^\*\*(\d+)\.\*\*\s+(.+?)\s*$")
_ANSWER_RE = re.compile(r"^(\d+)\.\s+(.+?)\s*$")

JUDGE_SYSTEM_PROMPT = """You are a strict, impartial grader comparing two LLM answers to a reference answer key.
Score each answer from 0 to 10 for factual accuracy, numerical precision, and completeness relative to the answer key.
For chained questions, penalize answers that lose track of prior values or concepts when the answer key expects them.
Respond with ONLY a valid JSON object matching this exact schema (no markdown fences, no extra text):
{
  "no_summary_score": <integer 0-10>,
  "with_summary_score": <integer 0-10>,
  "winner": "<no_summary|with_summary|tie>",
  "reason": "<brief 1-2 sentence explanation>"
}"""


@dataclass
class BenchmarkQuestion:
    global_index: int
    subject: str
    number: int
    question: str
    answer_key: str = ""


@dataclass
class FlowAnswer:
    question: BenchmarkQuestion
    answer: str
    thinking: str
    context_chars: int
    latency_seconds: float
    summary_latency_seconds: float = 0.0
    context_summary: str = ""
    context_label: str = ""
    error: str = ""


@dataclass
class JudgeVerdict:
    no_summary_score: Optional[int]
    with_summary_score: Optional[int]
    winner: str
    reason: str
    raw: str = ""


@dataclass
class ComparisonEntry:
    question: BenchmarkQuestion
    no_summary: FlowAnswer
    with_summary: FlowAnswer
    verdict: Optional[JudgeVerdict] = None


@dataclass
class SubjectStats:
    subject: str
    count: int = 0
    no_summary_total: int = 0
    with_summary_total: int = 0
    no_summary_wins: int = 0
    with_summary_wins: int = 0
    ties: int = 0
    extra: dict = field(default_factory=dict)


def parse_questions_file(path: str | Path) -> list[BenchmarkQuestion]:
    text = Path(path).read_text(encoding="utf-8")
    questions: list[BenchmarkQuestion] = []
    subject = "General"
    global_index = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        subj_match = _SUBJECT_RE.match(line)
        if subj_match:
            subject = subj_match.group(1).strip()
            continue
        q_match = _QUESTION_RE.match(line)
        if q_match:
            global_index += 1
            questions.append(
                BenchmarkQuestion(
                    global_index=global_index,
                    subject=subject,
                    number=int(q_match.group(1)),
                    question=q_match.group(2).strip(),
                )
            )
    return questions


def parse_answer_key_file(path: str | Path) -> dict[tuple[str, int], str]:
    text = Path(path).read_text(encoding="utf-8")
    answers: dict[tuple[str, int], str] = {}
    subject = "General"

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        subj_match = _SUBJECT_RE.match(line)
        if subj_match:
            subject = subj_match.group(1).strip()
            continue
        a_match = _ANSWER_RE.match(line)
        if a_match:
            answers[(subject, int(a_match.group(1)))] = a_match.group(2).strip()
    return answers


def load_benchmark_items(
    questions_path: str | Path,
    answer_key_path: str | Path,
    limit: Optional[int] = None,
) -> list[BenchmarkQuestion]:
    questions = parse_questions_file(questions_path)
    answers = parse_answer_key_file(answer_key_path)
    for item in questions:
        item.answer_key = answers.get((item.subject, item.number), "")
    if limit is not None and limit > 0:
        return questions[:limit]
    return questions


def _extract_json_object(text: str) -> Optional[dict]:
    cleaned = text.strip()
    if not cleaned:
        return None

    # Strip optional markdown code fences.
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def _clamp_score(value) -> Optional[int]:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return max(0, min(10, num))


def _normalize_winner(raw_winner: str, a_score: Optional[int], b_score: Optional[int]) -> str:
    if a_score is not None and b_score is not None:
        if a_score > b_score:
            return "no_summary"
        if b_score > a_score:
            return "with_summary"
        return "tie"
    normalized = str(raw_winner or "").strip().lower()
    if normalized in ("no_summary", "with_summary", "tie"):
        return normalized
    return "tie"


def run_flow(
    *,
    client: OllamaClient,
    items: list[BenchmarkQuestion],
    model: str,
    summary_enabled: bool,
    summary_model: Optional[str] = None,
    keep_recent: int = DEFAULT_KEEP_RECENT,
    concise: bool = True,
    temperature: Optional[float] = 0.0,
    max_tokens: Optional[int] = None,
    num_ctx: Optional[int] = None,
    reset_per_subject: bool = False,
    label: str = "Flow",
) -> list[FlowAnswer]:
    memory = ConversationMemory(keep_recent=keep_recent, enabled=summary_enabled)
    active_summary_model = summary_model or model
    results: list[FlowAnswer] = []
    prev_subject: Optional[str] = None

    print(f"\n=== Running {label} ===")
    for item in items:
        if reset_per_subject and prev_subject is not None and item.subject != prev_subject:
            memory.reset()
        prev_subject = item.subject

        messages = memory.build_messages(
            concise=concise,
            current_user_input=item.question,
        )
        context_chars = sum(len(m["content"]) for m in messages)
        context_label = memory.describe_context()

        start = time.perf_counter()
        error = ""
        answer = ""
        thinking = ""
        try:
            res = client.stream_chat(
                model=model,
                messages=messages,
                think_mode="auto",
                temperature=temperature,
                max_tokens=max_tokens,
                num_ctx=num_ctx,
            )
            if res.interrupted:
                raise KeyboardInterrupt
            answer = res.content
            thinking = res.thinking
        except OllamaError as exc:
            error = str(exc)
        latency = time.perf_counter() - start

        summary_latency = 0.0
        compaction_summary = ""
        if not error and answer:
            memory.add_turn(
                TurnRecord(
                    number=item.global_index,
                    user_input=item.question,
                    model_thinking=thinking,
                    model_output=answer,
                )
            )
            if memory.needs_compaction():
                s_start = time.perf_counter()
                try:
                    compaction = memory.compact(client, active_summary_model, num_ctx=num_ctx)
                    if compaction is not None:
                        compaction_summary = compaction.summary
                except OllamaError as exc:
                    error = f"Summary skipped ({active_summary_model}): {exc}"
                summary_latency = time.perf_counter() - s_start

        status = f"ERR: {error}" if error else f"{latency:.2f}s"
        if summary_latency > 0:
            status += f" (+{summary_latency:.2f}s summary)"
        print(
            f"  [{item.global_index:02d}/{len(items):02d}] "
            f"{item.subject} #{item.number} | ctx ~{context_chars} chars | {status}"
        )

        results.append(
            FlowAnswer(
                question=item,
                answer=answer,
                thinking=thinking,
                context_chars=context_chars,
                latency_seconds=latency,
                summary_latency_seconds=summary_latency,
                context_summary=compaction_summary,
                context_label=context_label,
                error=error,
            )
        )
    return results


def judge_entry(
    *,
    client: OllamaClient,
    judge_model: str,
    item: BenchmarkQuestion,
    no_summary: FlowAnswer,
    with_summary: FlowAnswer,
) -> JudgeVerdict:
    prompt = (
        f"Subject: {item.subject} (Question {item.number})\n\n"
        f"Question:\n{item.question}\n\n"
        f"Reference Answer Key:\n{item.answer_key or '(no answer key provided)'}\n\n"
        f"Answer A (no_summary):\n{no_summary.answer or '(no answer)'}\n\n"
        f"Answer B (with_summary):\n{with_summary.answer or '(no answer)'}"
    )
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]

    try:
        res = client.stream_chat(
            model=judge_model,
            messages=messages,
            think_mode="off",
            temperature=0.0,
            max_tokens=250,
        )
        if res.interrupted:
            raise KeyboardInterrupt
    except OllamaError as exc:
        return JudgeVerdict(
            no_summary_score=None,
            with_summary_score=None,
            winner="tie",
            reason=f"Judge error: {exc}",
        )

    parsed = _extract_json_object(res.content)
    if parsed is None:
        return JudgeVerdict(
            no_summary_score=None,
            with_summary_score=None,
            winner="tie",
            reason="Could not parse judge JSON response.",
            raw=res.content,
        )

    a_score = _clamp_score(parsed.get("no_summary_score"))
    b_score = _clamp_score(parsed.get("with_summary_score"))
    winner = _normalize_winner(parsed.get("winner", ""), a_score, b_score)
    reason = str(parsed.get("reason", "")).strip() or "No explanation provided."
    return JudgeVerdict(
        no_summary_score=a_score,
        with_summary_score=b_score,
        winner=winner,
        reason=reason,
        raw=res.content,
    )


def compute_stats(entries: list[ComparisonEntry]) -> tuple[dict, list[SubjectStats]]:
    by_subject: dict[str, SubjectStats] = {}
    scored_count = 0
    a_total = 0
    b_total = 0
    a_wins = 0
    b_wins = 0
    ties = 0

    for entry in entries:
        subj = entry.question.subject
        stats = by_subject.setdefault(subj, SubjectStats(subject=subj))
        stats.count += 1
        if entry.verdict is None:
            continue
        if (
            entry.verdict.no_summary_score is not None
            and entry.verdict.with_summary_score is not None
        ):
            scored_count += 1
            a_total += entry.verdict.no_summary_score
            b_total += entry.verdict.with_summary_score
            stats.no_summary_total += entry.verdict.no_summary_score
            stats.with_summary_total += entry.verdict.with_summary_score
            if entry.verdict.winner == "no_summary":
                a_wins += 1
                stats.no_summary_wins += 1
            elif entry.verdict.winner == "with_summary":
                b_wins += 1
                stats.with_summary_wins += 1
            else:
                ties += 1
                stats.ties += 1

    count = max(1, len(entries))
    overall = {
        "total_questions": len(entries),
        "scored_questions": scored_count,
        "no_summary_total": a_total,
        "with_summary_total": b_total,
        "no_summary_avg": (a_total / scored_count) if scored_count else 0.0,
        "with_summary_avg": (b_total / scored_count) if scored_count else 0.0,
        "no_summary_wins": a_wins,
        "with_summary_wins": b_wins,
        "ties": ties,
        "no_summary_avg_ctx": sum(e.no_summary.context_chars for e in entries) / count,
        "with_summary_avg_ctx": sum(e.with_summary.context_chars for e in entries) / count,
        "no_summary_total_time": sum(e.no_summary.latency_seconds for e in entries),
        "with_summary_chat_time": sum(e.with_summary.latency_seconds for e in entries),
        "with_summary_sum_time": sum(e.with_summary.summary_latency_seconds for e in entries),
        "no_summary_avg_out": sum(len(e.no_summary.answer) for e in entries) / count,
        "with_summary_avg_out": sum(len(e.with_summary.answer) for e in entries) / count,
    }
    return overall, list(by_subject.values())


def _recommendation(overall: dict) -> str:
    if overall["scored_questions"] == 0:
        return "Judge scoring was skipped or produced no numeric scores — inspect the answers below."
    diff = overall["no_summary_avg"] - overall["with_summary_avg"]
    ctx_saved = 0.0
    if overall["no_summary_avg_ctx"] > 0:
        ctx_saved = (
            1.0 - overall["with_summary_avg_ctx"] / overall["no_summary_avg_ctx"]
        ) * 100.0
    if diff > 0.5:
        return (
            f"**Without summarizer** scored noticeably higher (+{diff:.2f} avg pts/question). "
            f"The summarizer saved {ctx_saved:.1f}% context chars, so consider increasing `--keep-recent` "
            "or using a larger summary model if you want better accuracy on chained questions."
        )
    if diff < -0.5:
        return (
            f"**With summarizer** scored higher (+{-diff:.2f} avg pts/question) while saving "
            f"{ctx_saved:.1f}% context chars — clear win for the hybrid summary flow."
        )
    return (
        f"**Nearly tied** (score delta {diff:+.2f} avg pts/question). "
        f"The summarizer changed average context size by {-ctx_saved:+.1f}%, "
        "so pick based on total latency and whether the summary model stayed fast."
    )


def render_report(
    *,
    entries: list[ComparisonEntry],
    model: str,
    summary_model: str,
    judge_model: Optional[str],
    keep_recent: int,
    concise: bool,
    reset_per_subject: bool,
    num_ctx: Optional[int] = None,
    timestamp: Optional[datetime] = None,
) -> str:
    now = timestamp or datetime.now()
    overall, subject_stats = compute_stats(entries)
    with_total_time = overall["with_summary_chat_time"] + overall["with_summary_sum_time"]
    max_total = overall["scored_questions"] * 10

    lines: list[str] = [
        "# Chatbot Comparison: Without Summarizer vs. With Summarizer",
        "",
        f"- **Date:** {now.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **Chat Model:** `{model}`",
        f"- **Summary Model:** `{summary_model}` (keep last `{keep_recent}` turns verbatim)",
        f"- **Judge Model:** `{judge_model or 'skipped'}`",
        f"- **num_ctx:** `{num_ctx if num_ctx is not None else 'default'}`",
        f"- **Concise Mode:** `{'on' if concise else 'off'}`",
        f"- **Reset Per Subject:** `{'yes' if reset_per_subject else 'no (single continuous conversation)'}`",
        "",
        "## Overall Summary",
        "",
        "| Metric | Without Summarizer | With Summarizer |",
        "| --- | ---: | ---: |",
        f"| Total Score | {overall['no_summary_total']} / {max_total} | {overall['with_summary_total']} / {max_total} |",
        f"| Average Score (0–10) | {overall['no_summary_avg']:.2f} | {overall['with_summary_avg']:.2f} |",
        f"| Question Wins | {overall['no_summary_wins']} | {overall['with_summary_wins']} |",
        f"| Ties | {overall['ties']} | {overall['ties']} |",
        f"| Avg Context Sent (chars) | {overall['no_summary_avg_ctx']:.0f} | {overall['with_summary_avg_ctx']:.0f} |",
        f"| Avg Output Length (chars) | {overall['no_summary_avg_out']:.0f} | {overall['with_summary_avg_out']:.0f} |",
        f"| Chat Generation Time (s) | {overall['no_summary_total_time']:.2f} | {overall['with_summary_chat_time']:.2f} |",
        f"| Summary Overhead Time (s) | 0.00 | {overall['with_summary_sum_time']:.2f} |",
        f"| Total Wall Time (s) | {overall['no_summary_total_time']:.2f} | {with_total_time:.2f} |",
        "",
        "### Recommendation",
        "",
        _recommendation(overall),
        "",
        "## Per-Subject Breakdown",
        "",
        "| Subject | Questions | No Summary Score | With Summary Score | Wins (No / With / Tie) |",
        "| --- | ---: | ---: | ---: | --- |",
    ]

    for stats in subject_stats:
        s_max = stats.count * 10
        lines.append(
            f"| {stats.subject} | {stats.count} | {stats.no_summary_total} / {s_max} | "
            f"{stats.with_summary_total} / {s_max} | "
            f"{stats.no_summary_wins} / {stats.with_summary_wins} / {stats.ties} |"
        )

    lines.extend(["", "## Detailed Question-by-Question Results", ""])

    for entry in entries:
        q = entry.question
        a = entry.no_summary
        b = entry.with_summary
        lines.extend(
            [
                f"### Q{q.global_index} · {q.subject} #{q.number}",
                "",
                f"**Question:** {q.question}",
                "",
                f"**Answer Key:** {q.answer_key or '_(missing)_'}",
                "",
                f"#### Without Summarizer ({a.latency_seconds:.2f}s · ~{a.context_chars} chars context)",
                "",
                a.answer or f"_(Error: {a.error})_",
                "",
                f"#### With Summarizer ({b.latency_seconds:.2f}s chat + {b.summary_latency_seconds:.2f}s summary · ~{b.context_chars} chars context)",
                "",
                b.answer or f"_(Error: {b.error})_",
                "",
            ]
        )
        if b.context_summary:
            lines.extend(
                [
                    "#### Summary Updated After This Turn",
                    "",
                    b.context_summary,
                    "",
                ]
            )
        if entry.verdict is not None:
            v = entry.verdict
            lines.extend(
                [
                    "#### Judge Verdict",
                    "",
                    f"- **Without Summarizer:** {v.no_summary_score if v.no_summary_score is not None else 'N/A'} / 10",
                    f"- **With Summarizer:** {v.with_summary_score if v.with_summary_score is not None else 'N/A'} / 10",
                    f"- **Winner:** `{v.winner}`",
                    f"- **Reason:** {v.reason}",
                    "",
                ]
            )
        lines.extend(["---", ""])

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Benchmark Ollama chatbot without vs. with rolling summarization against Questions.md and Answer_key.md."
    )
    parser.add_argument(
        "--questions",
        default=DEFAULT_QUESTIONS_FILE,
        help=f"Path to questions Markdown file (default: {DEFAULT_QUESTIONS_FILE}).",
    )
    parser.add_argument(
        "--answer-key",
        default=DEFAULT_ANSWER_KEY_FILE,
        help=f"Path to answer key Markdown file (default: {DEFAULT_ANSWER_KEY_FILE}).",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=os.environ.get("OLLAMA_MODEL"),
        help="Chat model to test in both flows (defaults to OLLAMA_MODEL or first installed model).",
    )
    parser.add_argument(
        "--summary-model",
        default=os.environ.get("OLLAMA_SUMMARY_MODEL"),
        help="Summary model for the summarizer flow (defaults to the chat model).",
    )
    parser.add_argument(
        "--judge-model",
        default=DEFAULT_JUDGE_MODEL,
        help=f"Judge model used to score both answers (default: {DEFAULT_JUDGE_MODEL}).",
    )
    parser.add_argument(
        "--keep-recent",
        type=int,
        default=DEFAULT_KEEP_RECENT,
        help=f"Most recent turns kept verbatim in the summarizer flow (default: {DEFAULT_KEEP_RECENT}).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("OLLAMA_HOST", DEFAULT_HOST),
        help=f"Ollama server URL (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=DEFAULT_REPORT_FILE,
        help=f"Markdown report output path (default: {DEFAULT_REPORT_FILE}).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Sampling temperature for both flows (default: 0.0 for reproducibility).",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Optional max output tokens (num_predict) for both flows.",
    )
    parser.add_argument(
        "--num-ctx",
        type=int,
        default=None,
        help="Optional Ollama context window size (options.num_ctx, e.g. 1024 or 2048) for both flows.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Disable the default concise-response instruction.",
    )
    parser.add_argument(
        "--reset-per-subject",
        action="store_true",
        help="Reset conversation memory between subjects (default: single 20-turn chat).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional limit on the number of questions to run (useful for quick smoke tests).",
    )
    parser.add_argument(
        "--skip-judge",
        action="store_true",
        help="Run both chat flows and write answers without calling the judge model.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = build_parser().parse_args(argv)
    items = load_benchmark_items(args.questions, args.answer_key, limit=args.limit)
    if not items:
        print(f"Error: No questions found in {args.questions}.", file=sys.stderr)
        return 1

    client = OllamaClient(host=args.host)
    try:
        model = _select_initial_model(client, args.model)
    except OllamaError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    summary_model = args.summary_model or model
    concise = not args.verbose

    ctx_label = str(args.num_ctx) if args.num_ctx is not None else "default"
    print(
        f"Loaded {len(items)} questions | Chat model: {model} | "
        f"Summary model: {summary_model} (keep_recent={args.keep_recent}) | "
        f"num_ctx: {ctx_label} | Judge: {'skipped' if args.skip_judge else args.judge_model}"
    )

    try:
        no_summary_answers = run_flow(
            client=client,
            items=items,
            model=model,
            summary_enabled=False,
            keep_recent=args.keep_recent,
            concise=concise,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            num_ctx=args.num_ctx,
            reset_per_subject=args.reset_per_subject,
            label="Flow A: Without Summarizer (full history)",
        )

        with_summary_answers = run_flow(
            client=client,
            items=items,
            model=model,
            summary_enabled=True,
            summary_model=summary_model,
            keep_recent=args.keep_recent,
            concise=concise,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            num_ctx=args.num_ctx,
            reset_per_subject=args.reset_per_subject,
            label=f"Flow B: With Summarizer ({summary_model}, keep_recent={args.keep_recent})",
        )

        entries: list[ComparisonEntry] = []
        if not args.skip_judge:
            print(f"\n=== Judging with {args.judge_model} ===")
        for item, a, b in zip(items, no_summary_answers, with_summary_answers):
            verdict: Optional[JudgeVerdict] = None
            if not args.skip_judge:
                verdict = judge_entry(
                    client=client,
                    judge_model=args.judge_model,
                    item=item,
                    no_summary=a,
                    with_summary=b,
                )
                print(
                    f"  [{item.global_index:02d}/{len(items):02d}] "
                    f"NoSum={verdict.no_summary_score} | WithSum={verdict.with_summary_score} "
                    f"| Winner={verdict.winner}"
                )
            entries.append(
                ComparisonEntry(
                    question=item,
                    no_summary=a,
                    with_summary=b,
                    verdict=verdict,
                )
            )
    except KeyboardInterrupt:
        print("\nInterrupted by user. Exiting.", file=sys.stderr)
        return 130

    report = render_report(
        entries=entries,
        model=model,
        summary_model=summary_model,
        judge_model=None if args.skip_judge else args.judge_model,
        keep_recent=args.keep_recent,
        concise=concise,
        reset_per_subject=args.reset_per_subject,
        num_ctx=args.num_ctx,
    )
    out_path = Path(args.output)
    out_path.write_text(report, encoding="utf-8")

    overall, _ = compute_stats(entries)
    print("\n=== Final Score ===")
    if not args.skip_judge:
        max_total = overall["scored_questions"] * 10
        print(
            f"  Without Summarizer: {overall['no_summary_total']} / {max_total} "
            f"(avg {overall['no_summary_avg']:.2f}/10, wins: {overall['no_summary_wins']})"
        )
        print(
            f"  With Summarizer:    {overall['with_summary_total']} / {max_total} "
            f"(avg {overall['with_summary_avg']:.2f}/10, wins: {overall['with_summary_wins']})"
        )
        print(f"  Ties:               {overall['ties']}")
    print(
        f"  Avg Context Sent:   {overall['no_summary_avg_ctx']:.0f} chars (no sum) vs "
        f"{overall['with_summary_avg_ctx']:.0f} chars (with sum)"
    )
    print(f"  Report saved to:    {out_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
