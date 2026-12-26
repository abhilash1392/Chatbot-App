#!/usr/bin/env python3
"""Run the C1-C7 question_bank.md benchmark against answer_bank.md.

Compares:
  - Run A: full conversation history
  - Run B: hybrid summarized history (keep latest N turns + rolling summary)

Enforces every rule in `question_bank.md` and `answer_bank.md`:
  - Fresh history for each conversation (C1..C7)
  - Same temperature (0), seed, and num_ctx in both runs
  - Never sends anything from answer_bank.md to either model
  - Scores only [PROBE] turns with `must` / `must_not` rules
  - Flags `check: manual` and `must_not` hits for human review
  - Reports real Ollama `prompt_eval_count` & `eval_count` token savings
  - Logs the exact summary sent on every Run B probe turn for failure diagnosis
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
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
)
from compare_flows import (
    DEFAULT_JUDGE_MODEL,
    _clamp_score,
    _extract_json_object,
)

DEFAULT_QUESTION_BANK = "question_bank.md"
DEFAULT_ANSWER_BANK = "answer_bank.md"
DEFAULT_REPLY_MODEL = "gemma4:latest"
DEFAULT_SUMMARY_MODEL = "lfm3:1.7b"
DEFAULT_NUM_CTX = 8192
DEFAULT_SEED = 42
DEFAULT_REPORT_FILE = "bank_report.md"
DEFAULT_STATE_FILE = "bank_state.json"

BANK_JUDGE_SYSTEM_PROMPT = """You are a strict, impartial evaluator comparing two chatbot replies against an expected answer.
Check factual accuracy, calculations, constraint adherence, and whether outdated values were properly replaced.
Note: mentioning an old value only to state that it changed is CORRECT (not a mistake).
Respond with ONLY a valid JSON object matching this exact schema (no markdown fences, no extra text):
{
  "passed_a": <true|false>,
  "passed_b": <true|false>,
  "score_a": <integer 0-10>,
  "score_b": <integer 0-10>,
  "winner": "<A|B|tie>",
  "reason": "<brief 1-2 sentence comparison against the expected answer>"
}"""

_CONV_RE = re.compile(r"^##\s+(C\d+):\s*(.+?)\s*$")
_TURN_RE = re.compile(r"^\*\*(C\d+-T\d+)(?:\s+\[PROBE\])?\*\*\s*$")
_HEADER_MODEL_RE = re.compile(r"^\*\*Reply model:\*\*\s*`([^`]+)`\s*$", re.MULTILINE)
_HEADER_SUMMARY_RE = re.compile(r"^\*\*Summarizer:\*\*\s*`([^`]+)`\s*$", re.MULTILINE)


@dataclass
class BankTurn:
    turn_id: str
    turn_number: int
    prompt: str
    is_probe: bool


@dataclass
class BankConversation:
    conv_id: str
    title: str
    turns: list[BankTurn] = field(default_factory=list)

    @property
    def probe_count(self) -> int:
        return sum(1 for t in self.turns if t.is_probe)


@dataclass
class AnswerRule:
    turn_id: str
    expected: str
    must: list[list[str]]  # list of AND-groups; each group is OR alternatives
    must_not: list[list[str]]
    manual_check: bool = False


@dataclass
class ProbeScore:
    passed: bool
    missing_must: list[str]
    hit_must_not: list[str]
    needs_manual_review: bool


@dataclass
class BankJudgeVerdict:
    passed_a: Optional[bool]
    passed_b: Optional[bool]
    score_a: Optional[int]
    score_b: Optional[int]
    winner: str
    reason: str
    raw: str = ""


@dataclass
class RunTurnResult:
    turn: BankTurn
    answer: str
    prompt_tokens: int
    output_tokens: int
    summary_prompt_tokens: int = 0
    summary_output_tokens: int = 0
    summary_sent: str = ""
    latency_seconds: float = 0.0
    summary_latency_seconds: float = 0.0
    error: str = ""


@dataclass
class ConversationResult:
    conv: BankConversation
    run_a: list[RunTurnResult]
    run_b: list[RunTurnResult]
    scores_a: dict[str, ProbeScore]
    scores_b: dict[str, ProbeScore]
    verdicts: dict[str, BankJudgeVerdict] = field(default_factory=dict)

    @property
    def prompt_tokens_a(self) -> int:
        return sum(r.prompt_tokens for r in self.run_a)

    @property
    def output_tokens_a(self) -> int:
        return sum(r.output_tokens for r in self.run_a)

    @property
    def prompt_tokens_b(self) -> int:
        return sum(r.prompt_tokens for r in self.run_b)

    @property
    def output_tokens_b(self) -> int:
        return sum(r.output_tokens for r in self.run_b)

    @property
    def summarizer_prompt_tokens_b(self) -> int:
        return sum(r.summary_prompt_tokens for r in self.run_b)

    @property
    def summarizer_output_tokens_b(self) -> int:
        return sum(r.summary_output_tokens for r in self.run_b)

    @property
    def summarizer_total_tokens_b(self) -> int:
        return self.summarizer_prompt_tokens_b + self.summarizer_output_tokens_b

    @property
    def passed_a(self) -> int:
        return sum(1 for s in self.scores_a.values() if s.passed)

    @property
    def passed_b(self) -> int:
        return sum(1 for s in self.scores_b.values() if s.passed)

    @property
    def judge_score_a(self) -> int:
        return sum(v.score_a for v in self.verdicts.values() if v.score_a is not None)

    @property
    def judge_score_b(self) -> int:
        return sum(v.score_b for v in self.verdicts.values() if v.score_b is not None)

    @property
    def judge_passed_a(self) -> int:
        return sum(1 for v in self.verdicts.values() if v.passed_a is True)

    @property
    def judge_passed_b(self) -> int:
        return sum(1 for v in self.verdicts.values() if v.passed_b is True)

    @property
    def judge_wins_a(self) -> int:
        return sum(1 for v in self.verdicts.values() if v.winner == "A")

    @property
    def judge_wins_b(self) -> int:
        return sum(1 for v in self.verdicts.values() if v.winner == "B")

    @property
    def judge_ties(self) -> int:
        return sum(1 for v in self.verdicts.values() if v.winner == "tie")


def normalize_text(text: str) -> str:
    """Normalize text per answer_bank.md: lowercase, remove commas and ₹."""
    return text.lower().replace(",", "").replace("₹", "")


def _split_markdown_table_row(line: str) -> list[str]:
    """Split a Markdown table row on unescaped `|` delimiters."""
    cells: list[str] = []
    current: list[str] = []
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]

    i = 0
    while i < len(stripped):
        ch = stripped[i]
        if ch == "\\" and i + 1 < len(stripped) and stripped[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    cells.append("".join(current).strip())
    return cells


def _parse_rule_cell(cell: str) -> list[list[str]]:
    """Parse backticked comma-separated groups with `a | b` alternatives."""
    raw = cell.strip()
    if not raw:
        return []
    groups: list[list[str]] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        alts = []
        for alt in part.split("|"):
            cleaned = alt.strip().strip("`").strip()
            if cleaned:
                alts.append(normalize_text(cleaned))
        if alts:
            groups.append(alts)
    return groups


def parse_question_bank(path: str | Path) -> tuple[list[BankConversation], dict[str, str]]:
    text = Path(path).read_text(encoding="utf-8")
    defaults: dict[str, str] = {}
    m_reply = _HEADER_MODEL_RE.search(text)
    m_sum = _HEADER_SUMMARY_RE.search(text)
    if m_reply:
        defaults["reply_model"] = m_reply.group(1).strip()
    if m_sum:
        defaults["summary_model"] = m_sum.group(1).strip()

    conversations: list[BankConversation] = []
    current_conv: Optional[BankConversation] = None
    current_turn_id: Optional[str] = None
    current_is_probe = False
    current_lines: list[str] = []

    def flush_turn() -> None:
        nonlocal current_turn_id, current_is_probe, current_lines
        if current_conv is not None and current_turn_id is not None:
            prompt = "\n".join(current_lines).strip()
            turn_num = len(current_conv.turns) + 1
            current_conv.turns.append(
                BankTurn(
                    turn_id=current_turn_id,
                    turn_number=turn_num,
                    prompt=prompt,
                    is_probe=current_is_probe,
                )
            )
        current_turn_id = None
        current_is_probe = False
        current_lines = []

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        conv_match = _CONV_RE.match(line.strip())
        if conv_match:
            flush_turn()
            current_conv = BankConversation(
                conv_id=conv_match.group(1).strip(),
                title=conv_match.group(2).strip(),
            )
            conversations.append(current_conv)
            continue

        turn_match = _TURN_RE.match(line.strip())
        if turn_match:
            flush_turn()
            current_turn_id = turn_match.group(1).strip()
            current_is_probe = "[PROBE]" in line
            continue

        if current_turn_id is not None:
            if line.strip() == "---":
                flush_turn()
            else:
                current_lines.append(line)

    flush_turn()
    return conversations, defaults


def parse_answer_bank(path: str | Path) -> dict[str, AnswerRule]:
    text = Path(path).read_text(encoding="utf-8")
    rules: dict[str, AnswerRule] = {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            continue
        cells = _split_markdown_table_row(line)
        if len(cells) < 4:
            continue
        turn_id = cells[0].strip()
        if not re.match(r"^C\d+-T\d+$", turn_id):
            continue
        expected = cells[1].strip()
        must = _parse_rule_cell(cells[2])
        must_not = _parse_rule_cell(cells[3])
        manual_check = "check: manual" in expected.lower()
        rules[turn_id] = AnswerRule(
            turn_id=turn_id,
            expected=expected,
            must=must,
            must_not=must_not,
            manual_check=manual_check,
        )

    return rules


def score_reply(reply: str, rule: AnswerRule) -> ProbeScore:
    normalized = normalize_text(reply)
    missing_must: list[str] = []
    for group in rule.must:
        if not any(alt in normalized for alt in group):
            missing_must.append(" | ".join(group))

    hit_must_not: list[str] = []
    for group in rule.must_not:
        for alt in group:
            if alt in normalized:
                hit_must_not.append(alt)

    passed = (not missing_must) and (not hit_must_not)
    needs_manual = rule.manual_check or bool(hit_must_not)
    return ProbeScore(
        passed=passed,
        missing_must=missing_must,
        hit_must_not=hit_must_not,
        needs_manual_review=needs_manual,
    )


def run_conversation(
    *,
    client: OllamaClient,
    conv: BankConversation,
    model: str,
    summary_enabled: bool,
    summary_model: str,
    keep_recent: int,
    num_ctx: Optional[int],
    seed: Optional[int],
    temperature: Optional[float],
    max_tokens: Optional[int],
    concise: bool,
    label: str,
) -> list[RunTurnResult]:
    memory = ConversationMemory(keep_recent=keep_recent, enabled=summary_enabled)
    results: list[RunTurnResult] = []
    print(f"  [{label}] {conv.conv_id}: {conv.title} ({len(conv.turns)} turns)")

    for turn in conv.turns:
        summary_sent = memory.summary if summary_enabled else ""
        messages = memory.build_messages(concise=concise, current_user_input=turn.prompt)

        start = time.perf_counter()
        error = ""
        answer = ""
        thinking = ""
        prompt_tokens = 0
        output_tokens = 0
        try:
            res = client.stream_chat(
                model=model,
                messages=messages,
                think_mode="auto",
                temperature=temperature,
                max_tokens=max_tokens,
                num_ctx=num_ctx,
                seed=seed,
            )
            if res.interrupted:
                raise KeyboardInterrupt
            answer = res.content
            thinking = res.thinking
            prompt_tokens = res.prompt_tokens
            output_tokens = res.output_tokens
        except OllamaError as exc:
            error = str(exc)
        latency = time.perf_counter() - start

        s_prompt_tokens = 0
        s_output_tokens = 0
        s_latency = 0.0
        if not error and answer:
            memory.add_turn(
                TurnRecord(
                    number=turn.turn_number,
                    user_input=turn.prompt,
                    model_thinking=thinking,
                    model_output=answer,
                )
            )
            if memory.needs_compaction():
                s_start = time.perf_counter()
                try:
                    compaction = memory.compact(
                        client,
                        summary_model,
                        num_ctx=num_ctx,
                        seed=seed,
                    )
                    if compaction is not None:
                        s_prompt_tokens = compaction.prompt_tokens
                        s_output_tokens = compaction.output_tokens
                except OllamaError as exc:
                    error = f"Summary skipped ({summary_model}): {exc}"
                s_latency = time.perf_counter() - s_start

        tag = " [PROBE]" if turn.is_probe else ""
        tok_info = f"in={prompt_tokens} out={output_tokens}"
        if s_prompt_tokens or s_output_tokens:
            tok_info += f" | sum_in={s_prompt_tokens} sum_out={s_output_tokens}"
        status = f"ERR: {error}" if error else f"{latency:.2f}s"
        print(f"    {turn.turn_id}{tag} | {tok_info} | {status}")

        results.append(
            RunTurnResult(
                turn=turn,
                answer=answer,
                prompt_tokens=prompt_tokens,
                output_tokens=output_tokens,
                summary_prompt_tokens=s_prompt_tokens,
                summary_output_tokens=s_output_tokens,
                summary_sent=summary_sent,
                latency_seconds=latency,
                summary_latency_seconds=s_latency,
                error=error,
            )
        )
    return results


def _to_bool(value) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "pass", "passed"):
            return True
        if low in ("false", "no", "fail", "failed"):
            return False
    return None


def _normalize_bank_winner(raw: str, score_a: Optional[int], score_b: Optional[int]) -> str:
    if score_a is not None and score_b is not None:
        if score_a > score_b:
            return "A"
        if score_b > score_a:
            return "B"
        return "tie"
    low = str(raw or "").strip().lower()
    if low in ("a", "run_a", "full", "no_summary"):
        return "A"
    if low in ("b", "run_b", "summary", "with_summary"):
        return "B"
    return "tie"


def judge_probe(
    *,
    client: OllamaClient,
    judge_model: str,
    turn: BankTurn,
    rule: AnswerRule,
    res_a: RunTurnResult,
    res_b: RunTurnResult,
    summary_sent: str,
    seed: Optional[int] = None,
) -> BankJudgeVerdict:
    must_text = ", ".join(" | ".join(g) for g in rule.must) if rule.must else "(none)"
    must_not_text = ", ".join(" | ".join(g) for g in rule.must_not) if rule.must_not else "(none)"
    summary_block = f"\nSummary sent to B:\n{summary_sent}\n" if summary_sent else ""
    prompt = (
        f"Probe ID: {turn.turn_id}\n\n"
        f"Question:\n{turn.prompt}\n\n"
        f"Expected Answer:\n{rule.expected}\n"
        f"Required items (must): {must_text}\n"
        f"Disallowed stale values (must_not): {must_not_text}\n\n"
        f"Reply A (full history):\n{res_a.answer or '(no answer)'}\n\n"
        f"Reply B (summarized history):\n{res_b.answer or '(no answer)'}\n"
        f"{summary_block}"
    )
    messages = [
        {"role": "system", "content": BANK_JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    try:
        res = client.stream_chat(
            model=judge_model,
            messages=messages,
            think_mode="off",
            temperature=0.0,
            max_tokens=300,
            seed=seed,
        )
        if res.interrupted:
            raise KeyboardInterrupt
    except OllamaError as exc:
        return BankJudgeVerdict(
            passed_a=None,
            passed_b=None,
            score_a=None,
            score_b=None,
            winner="tie",
            reason=f"Judge error: {exc}",
        )

    parsed = _extract_json_object(res.content)
    if parsed is None:
        return BankJudgeVerdict(
            passed_a=None,
            passed_b=None,
            score_a=None,
            score_b=None,
            winner="tie",
            reason="Could not parse judge JSON response.",
            raw=res.content,
        )

    score_a = _clamp_score(parsed.get("score_a"))
    score_b = _clamp_score(parsed.get("score_b"))
    passed_a = _to_bool(parsed.get("passed_a"))
    passed_b = _to_bool(parsed.get("passed_b"))
    winner = _normalize_bank_winner(parsed.get("winner", ""), score_a, score_b)
    reason = str(parsed.get("reason", "")).strip() or "No explanation provided."
    return BankJudgeVerdict(
        passed_a=passed_a,
        passed_b=passed_b,
        score_a=score_a,
        score_b=score_b,
        winner=winner,
        reason=reason,
        raw=res.content,
    )


def render_bank_report(
    *,
    conv_results: list[ConversationResult],
    rules: dict[str, AnswerRule],
    model: str,
    summary_model: str,
    judge_model: Optional[str],
    keep_recent: int,
    num_ctx: Optional[int],
    seed: Optional[int],
    temperature: Optional[float],
    concise: bool,
    timestamp: Optional[datetime] = None,
) -> str:
    now = timestamp or datetime.now()
    total_probes = sum(cr.conv.probe_count for cr in conv_results)
    total_passed_a = sum(cr.passed_a for cr in conv_results)
    total_passed_b = sum(cr.passed_b for cr in conv_results)
    prompt_a = sum(cr.prompt_tokens_a for cr in conv_results)
    out_a = sum(cr.output_tokens_a for cr in conv_results)
    prompt_b = sum(cr.prompt_tokens_b for cr in conv_results)
    out_b = sum(cr.output_tokens_b for cr in conv_results)
    sum_b_total = sum(cr.summarizer_total_tokens_b for cr in conv_results)

    has_judge = bool(judge_model) and any(cr.verdicts for cr in conv_results)
    total_j_passed_a = sum(cr.judge_passed_a for cr in conv_results)
    total_j_passed_b = sum(cr.judge_passed_b for cr in conv_results)
    total_j_score_a = sum(cr.judge_score_a for cr in conv_results)
    total_j_score_b = sum(cr.judge_score_b for cr in conv_results)
    total_wins_a = sum(cr.judge_wins_a for cr in conv_results)
    total_wins_b = sum(cr.judge_wins_b for cr in conv_results)
    total_ties = sum(cr.judge_ties for cr in conv_results)
    scored_probes = sum(
        1
        for cr in conv_results
        for v in cr.verdicts.values()
        if v.score_a is not None and v.score_b is not None
    )

    total_a = prompt_a + out_a
    total_b = prompt_b + out_b + sum_b_total
    reply_saving = ((prompt_a - prompt_b) / prompt_a * 100.0) if prompt_a > 0 else 0.0
    net_saving = ((total_a - total_b) / total_a * 100.0) if total_a > 0 else 0.0
    accuracy_drop = total_passed_a - total_passed_b

    lines: list[str] = [
        "# Question Bank Results: Full History (A) vs. Summarized History (B)",
        "",
        f"- **Date:** {now.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **Reply Model:** `{model}`",
        f"- **Summarizer:** `{summary_model}` (keep last `{keep_recent}` turns verbatim)",
        f"- **Judge Model:** `{judge_model or 'skipped'}`",
        f"- **num_ctx:** `{num_ctx if num_ctx is not None else 'default'}` | **seed:** `{seed if seed is not None else 'none'}` | **temperature:** `{temperature}` | **concise:** `{'on' if concise else 'off'}`",
        "",
        "## Results",
        "",
    ]

    if has_judge:
        lines.append(
            "| Conversation | Probes | Rule Passed (A / B) | Judge Passed (A / B) | Judge Score (A / B) | Wins (A / B / Tie) | Prompt tokens (A) | Prompt tokens (B) | Summarizer tokens (B) |"
        )
        lines.append("| --- | ---: | --- | --- | --- | --- | ---: | ---: | ---: |")
        for cr in conv_results:
            c_max = cr.conv.probe_count * 10
            lines.append(
                f"| {cr.conv.conv_id} | {cr.conv.probe_count} | {cr.passed_a} / {cr.passed_b} | "
                f"{cr.judge_passed_a} / {cr.judge_passed_b} | "
                f"{cr.judge_score_a}/{c_max} vs {cr.judge_score_b}/{c_max} | "
                f"{cr.judge_wins_a} / {cr.judge_wins_b} / {cr.judge_ties} | "
                f"{cr.prompt_tokens_a} | {cr.prompt_tokens_b} | {cr.summarizer_total_tokens_b} |"
            )
        max_total = scored_probes * 10
        lines.append(
            f"| **Total** | **{total_probes}** | **{total_passed_a} / {total_passed_b}** | "
            f"**{total_j_passed_a} / {total_j_passed_b}** | "
            f"**{total_j_score_a}/{max_total} vs {total_j_score_b}/{max_total}** | "
            f"**{total_wins_a} / {total_wins_b} / {total_ties}** | "
            f"**{prompt_a}** | **{prompt_b}** | **{sum_b_total}** |"
        )
    else:
        lines.append(
            "| Conversation | Probes | Passed (A) | Passed (B) | Prompt tokens (A) | Prompt tokens (B) | Summarizer tokens (B) |"
        )
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for cr in conv_results:
            lines.append(
                f"| {cr.conv.conv_id} | {cr.conv.probe_count} | {cr.passed_a} | {cr.passed_b} | "
                f"{cr.prompt_tokens_a} | {cr.prompt_tokens_b} | {cr.summarizer_total_tokens_b} |"
            )
        lines.append(
            f"| **Total** | **{total_probes}** | **{total_passed_a}** | **{total_passed_b}** | "
            f"**{prompt_a}** | **{prompt_b}** | **{sum_b_total}** |"
        )

    lines.extend(
        [
            "",
            "## Metrics",
            "",
            f"- **Reply model saving (%):** `{reply_saving:.1f}%` ({prompt_a} → {prompt_b} prompt tokens)",
            f"- **Net saving (%):** `{net_saving:.1f}%` (total A: `{total_a}` vs total B incl. summarizer: `{total_b}`)",
            f"- **Accuracy drop (rule check):** `{accuracy_drop}` (`{total_passed_a}` − `{total_passed_b}`)",
        ]
    )
    if has_judge:
        j_drop = total_j_passed_a - total_j_passed_b
        lines.append(
            f"- **Accuracy drop (judge `{judge_model}`):** `{j_drop}` (`{total_j_passed_a}` − `{total_j_passed_b}`)"
        )
        if scored_probes:
            avg_a = total_j_score_a / scored_probes
            avg_b = total_j_score_b / scored_probes
            lines.append(
                f"- **Judge average score:** A = `{avg_a:.2f}/10`, B = `{avg_b:.2f}/10` (delta `{avg_a - avg_b:+.2f}`)"
            )

    lines.extend(["", "## Probe-by-Probe Details", ""])

    for cr in conv_results:
        lines.append(f"### {cr.conv.conv_id}: {cr.conv.title}")
        lines.append("")
        map_a = {r.turn.turn_id: r for r in cr.run_a}
        map_b = {r.turn.turn_id: r for r in cr.run_b}

        for turn in cr.conv.turns:
            if not turn.is_probe:
                continue
            ra = map_a[turn.turn_id]
            rb = map_b[turn.turn_id]
            sa = cr.scores_a[turn.turn_id]
            sb = cr.scores_b[turn.turn_id]
            verdict = cr.verdicts.get(turn.turn_id)
            rule = rules.get(turn.turn_id)

            badge_a = "PASS" if sa.passed else "FAIL"
            badge_b = "PASS" if sb.passed else "FAIL"
            review_note = ""
            if sa.needs_manual_review or sb.needs_manual_review:
                review_note = " · **REVIEW MANUALLY**"

            lines.extend(
                [
                    f"#### {turn.turn_id} — Rule A: {badge_a} | Rule B: {badge_b}{review_note}",
                    "",
                    f"**Question:** {turn.prompt}",
                    "",
                    f"**Expected:** {rule.expected if rule else '_(missing)_'}",
                    "",
                ]
            )
            if sa.missing_must or sa.hit_must_not:
                lines.append(
                    f"- **A flags:** missing={sa.missing_must or 'none'}, must_not_hit={sa.hit_must_not or 'none'}"
                )
            if sb.missing_must or sb.hit_must_not:
                lines.append(
                    f"- **B flags:** missing={sb.missing_must or 'none'}, must_not_hit={sb.hit_must_not or 'none'}"
                )
            if sa.missing_must or sa.hit_must_not or sb.missing_must or sb.hit_must_not:
                lines.append("")

            if verdict is not None:
                pa = "PASS" if verdict.passed_a is True else ("FAIL" if verdict.passed_a is False else "N/A")
                pb = "PASS" if verdict.passed_b is True else ("FAIL" if verdict.passed_b is False else "N/A")
                lines.extend(
                    [
                        f"**Judge Verdict (`{judge_model}`):**",
                        f"- **A:** {pa} ({verdict.score_a if verdict.score_a is not None else 'N/A'}/10) | "
                        f"**B:** {pb} ({verdict.score_b if verdict.score_b is not None else 'N/A'}/10) | "
                        f"**Winner:** `{verdict.winner}`",
                        f"- **Reason:** {verdict.reason}",
                        "",
                    ]
                )

            lines.extend(
                [
                    f"**Run A (full, in={ra.prompt_tokens}, out={ra.output_tokens}, {ra.latency_seconds:.2f}s):**",
                    "",
                    ra.answer or f"_(Error: {ra.error})_",
                    "",
                    f"**Run B (summarized, in={rb.prompt_tokens}, out={rb.output_tokens}, {rb.latency_seconds:.2f}s):**",
                    "",
                    rb.answer or f"_(Error: {rb.error})_",
                    "",
                ]
            )
            if rb.summary_sent:
                lines.extend(
                    [
                        "**Summary sent to B on this turn:**",
                        "",
                        rb.summary_sent,
                        "",
                    ]
                )
            lines.extend(["---", ""])

    return "\n".join(lines)


def _serialize_conversation_result(cr: ConversationResult) -> dict:
    return {
        "conv_id": cr.conv.conv_id,
        "run_a": [asdict(r) for r in cr.run_a],
        "run_b": [asdict(r) for r in cr.run_b],
        "scores_a": {k: asdict(v) for k, v in cr.scores_a.items()},
        "scores_b": {k: asdict(v) for k, v in cr.scores_b.items()},
        "verdicts": {k: asdict(v) for k, v in cr.verdicts.items()},
    }


def _deserialize_run_turn(data: dict) -> RunTurnResult:
    turn_data = data["turn"]
    turn = BankTurn(
        turn_id=turn_data["turn_id"],
        turn_number=int(turn_data["turn_number"]),
        prompt=turn_data["prompt"],
        is_probe=bool(turn_data["is_probe"]),
    )
    return RunTurnResult(
        turn=turn,
        answer=data.get("answer", ""),
        prompt_tokens=int(data.get("prompt_tokens", 0)),
        output_tokens=int(data.get("output_tokens", 0)),
        summary_prompt_tokens=int(data.get("summary_prompt_tokens", 0)),
        summary_output_tokens=int(data.get("summary_output_tokens", 0)),
        summary_sent=data.get("summary_sent", ""),
        latency_seconds=float(data.get("latency_seconds", 0.0)),
        summary_latency_seconds=float(data.get("summary_latency_seconds", 0.0)),
        error=data.get("error", ""),
    )


def _deserialize_conversation_result(
    data: dict, conv: BankConversation
) -> ConversationResult:
    return ConversationResult(
        conv=conv,
        run_a=[_deserialize_run_turn(r) for r in data.get("run_a", [])],
        run_b=[_deserialize_run_turn(r) for r in data.get("run_b", [])],
        scores_a={k: ProbeScore(**v) for k, v in data.get("scores_a", {}).items()},
        scores_b={k: ProbeScore(**v) for k, v in data.get("scores_b", {}).items()},
        verdicts={k: BankJudgeVerdict(**v) for k, v in data.get("verdicts", {}).items()},
    )


def load_state(
    state_path: Path, conv_map: dict[str, BankConversation]
) -> dict[str, ConversationResult]:
    if not state_path.exists():
        return {}
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    saved: dict[str, ConversationResult] = {}
    for conv_id, entry in raw.get("conversations", {}).items():
        conv = conv_map.get(conv_id)
        if conv is not None:
            saved[conv_id] = _deserialize_conversation_result(entry, conv)
    return saved


def save_state(
    state_path: Path,
    results_by_id: dict[str, ConversationResult],
    meta: dict,
) -> None:
    payload = {
        "meta": meta,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "conversations": {
            cid: _serialize_conversation_result(cr)
            for cid, cr in results_by_id.items()
        },
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(state_path)


def _write_live_report(
    *,
    out_path: Path,
    all_conversations: list[BankConversation],
    results_by_id: dict[str, ConversationResult],
    rules: dict[str, AnswerRule],
    model: str,
    summary_model: str,
    judge_model: Optional[str],
    keep_recent: int,
    num_ctx: Optional[int],
    seed: Optional[int],
    temperature: Optional[float],
    concise: bool,
) -> None:
    ordered = [results_by_id[c.conv_id] for c in all_conversations if c.conv_id in results_by_id]
    if not ordered:
        return
    report = render_bank_report(
        conv_results=ordered,
        rules=rules,
        model=model,
        summary_model=summary_model,
        judge_model=judge_model,
        keep_recent=keep_recent,
        num_ctx=num_ctx,
        seed=seed,
        temperature=temperature,
        concise=concise,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run question_bank.md against answer_bank.md (Full History A vs. Summarized History B)."
    )
    parser.add_argument(
        "--questions",
        default=DEFAULT_QUESTION_BANK,
        help=f"Path to question bank Markdown file (default: {DEFAULT_QUESTION_BANK}).",
    )
    parser.add_argument(
        "--answers",
        default=DEFAULT_ANSWER_BANK,
        help=f"Path to answer bank Markdown file (default: {DEFAULT_ANSWER_BANK}).",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=None,
        help=f"Reply model (defaults to question_bank.md header or {DEFAULT_REPLY_MODEL}).",
    )
    parser.add_argument(
        "--summary-model",
        default=None,
        help=f"Summarizer model (defaults to question_bank.md header or {DEFAULT_SUMMARY_MODEL}).",
    )
    parser.add_argument(
        "--judge-model",
        default=DEFAULT_JUDGE_MODEL,
        help=f"Judge model to check and compare both replies (default: {DEFAULT_JUDGE_MODEL}).",
    )
    parser.add_argument(
        "--skip-judge",
        action="store_true",
        help="Skip LLM judging and run only the deterministic must/must_not rules.",
    )
    parser.add_argument(
        "--keep-recent",
        type=int,
        default=DEFAULT_KEEP_RECENT,
        help=f"Recent turns kept verbatim in Run B (default: {DEFAULT_KEEP_RECENT}).",
    )
    parser.add_argument(
        "--num-ctx",
        type=int,
        default=DEFAULT_NUM_CTX,
        help=f"Ollama options.num_ctx for both runs (default: {DEFAULT_NUM_CTX}).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Ollama options.seed for reproducibility (default: {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Sampling temperature for both runs (default: 0.0).",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Optional max output tokens (num_predict) for both runs.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Disable default concise-response instruction.",
    )
    parser.add_argument(
        "--conversations",
        default=None,
        help="Comma-separated conversation IDs to run (e.g. C1,C3). Defaults to all.",
    )
    parser.add_argument(
        "--limit-convs",
        type=int,
        default=None,
        help="Max number of pending conversations to run in this invocation (e.g. 1 or 2).",
    )
    parser.add_argument(
        "--state-file",
        default=DEFAULT_STATE_FILE,
        help=f"Checkpoint JSON file updated after each conversation (default: {DEFAULT_STATE_FILE}).",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Ignore any saved checkpoint and start from scratch.",
    )
    parser.add_argument(
        "--judge-only",
        action="store_true",
        help="Skip running A/B chats and judge any unjudged saved conversations in the checkpoint.",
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
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = build_parser().parse_args(argv)
    all_conversations, defaults = parse_question_bank(args.questions)
    rules = parse_answer_bank(args.answers)
    conv_map = {c.conv_id: c for c in all_conversations}

    selected_convs = list(all_conversations)
    if args.conversations:
        wanted = {c.strip().upper() for c in args.conversations.split(",") if c.strip()}
        selected_convs = [c for c in all_conversations if c.conv_id.upper() in wanted]

    if not selected_convs:
        print("Error: No matching conversations found.", file=sys.stderr)
        return 1

    model = args.model or defaults.get("reply_model") or DEFAULT_REPLY_MODEL
    summary_model = args.summary_model or defaults.get("summary_model") or DEFAULT_SUMMARY_MODEL
    concise = not args.verbose
    state_path = Path(args.state_file)
    out_path = Path(args.output)
    meta = {
        "model": model,
        "summary_model": summary_model,
        "judge_model": None if args.skip_judge else args.judge_model,
        "keep_recent": args.keep_recent,
        "num_ctx": args.num_ctx,
        "seed": args.seed,
        "temperature": args.temperature,
        "concise": concise,
    }

    if args.fresh and state_path.exists():
        state_path.unlink()
    results_by_id = {} if args.fresh else load_state(state_path, conv_map)

    if results_by_id:
        done_ids = [c.conv_id for c in all_conversations if c.conv_id in results_by_id]
        print(f"Loaded checkpoint {state_path} with completed: {', '.join(done_ids)}")

    client = OllamaClient(host=args.host)

    try:
        if args.judge_only:
            pending_judge = [
                c
                for c in selected_convs
                if c.conv_id in results_by_id
                and any(
                    t.turn_id not in results_by_id[c.conv_id].verdicts
                    for t in c.turns
                    if t.is_probe and t.turn_id in rules
                )
            ]
            if not pending_judge:
                print("Nothing left to judge in checkpoint.")
            else:
                if args.limit_convs is not None and args.limit_convs > 0:
                    pending_judge = pending_judge[: args.limit_convs]
                print(
                    f"Judging {len(pending_judge)} saved conversation(s) with {args.judge_model}..."
                )
                for conv in pending_judge:
                    cr = results_by_id[conv.conv_id]
                    print(f"\n=== Judge: {conv.conv_id} ({conv.probe_count} probes) ===")
                    map_a = {r.turn.turn_id: r for r in cr.run_a}
                    map_b = {r.turn.turn_id: r for r in cr.run_b}
                    for turn in conv.turns:
                        if not turn.is_probe or turn.turn_id in cr.verdicts:
                            continue
                        rule = rules.get(turn.turn_id)
                        if rule is None:
                            continue
                        ra = map_a[turn.turn_id]
                        rb = map_b[turn.turn_id]
                        verdict = judge_probe(
                            client=client,
                            judge_model=args.judge_model,
                            turn=turn,
                            rule=rule,
                            res_a=ra,
                            res_b=rb,
                            summary_sent=rb.summary_sent,
                            seed=args.seed,
                        )
                        cr.verdicts[turn.turn_id] = verdict
                        print(
                            f"    {turn.turn_id} | A={verdict.score_a} B={verdict.score_b} "
                            f"| Winner={verdict.winner}"
                        )
                    save_state(state_path, results_by_id, meta)
                    _write_live_report(
                        out_path=out_path,
                        all_conversations=all_conversations,
                        results_by_id=results_by_id,
                        rules=rules,
                        model=model,
                        summary_model=summary_model,
                        judge_model=args.judge_model,
                        keep_recent=args.keep_recent,
                        num_ctx=args.num_ctx,
                        seed=args.seed,
                        temperature=args.temperature,
                        concise=concise,
                    )
                    print(f"  [Published] {state_path} & {out_path}")
        else:
            pending = [c for c in selected_convs if c.conv_id not in results_by_id]
            if not pending:
                print("All selected conversations are already completed in checkpoint!")
            else:
                if args.limit_convs is not None and args.limit_convs > 0:
                    pending = pending[: args.limit_convs]
                print(
                    f"Running {len(pending)} pending conversation(s) | Reply: {model} | "
                    f"Summarizer: {summary_model} (keep_recent={args.keep_recent}) | "
                    f"Judge: {'skipped' if args.skip_judge else args.judge_model} | "
                    f"num_ctx={args.num_ctx} | seed={args.seed} | temp={args.temperature}"
                )
                for conv in pending:
                    print(f"\n=== {conv.conv_id}: {conv.title} ({conv.probe_count} probes) ===")
                    run_a = run_conversation(
                        client=client,
                        conv=conv,
                        model=model,
                        summary_enabled=False,
                        summary_model=summary_model,
                        keep_recent=args.keep_recent,
                        num_ctx=args.num_ctx,
                        seed=args.seed,
                        temperature=args.temperature,
                        max_tokens=args.max_tokens,
                        concise=concise,
                        label="A: full",
                    )
                    run_b = run_conversation(
                        client=client,
                        conv=conv,
                        model=model,
                        summary_enabled=True,
                        summary_model=summary_model,
                        keep_recent=args.keep_recent,
                        num_ctx=args.num_ctx,
                        seed=args.seed,
                        temperature=args.temperature,
                        max_tokens=args.max_tokens,
                        concise=concise,
                        label="B: summary",
                    )

                    scores_a: dict[str, ProbeScore] = {}
                    scores_b: dict[str, ProbeScore] = {}
                    verdicts: dict[str, BankJudgeVerdict] = {}
                    if not args.skip_judge:
                        print(f"  [Judge: {args.judge_model}] {conv.conv_id}")
                    for ra, rb in zip(run_a, run_b):
                        if not ra.turn.is_probe:
                            continue
                        rule = rules.get(ra.turn.turn_id)
                        if rule is None:
                            continue
                        scores_a[ra.turn.turn_id] = score_reply(ra.answer, rule)
                        scores_b[rb.turn.turn_id] = score_reply(rb.answer, rule)
                        if not args.skip_judge:
                            verdict = judge_probe(
                                client=client,
                                judge_model=args.judge_model,
                                turn=ra.turn,
                                rule=rule,
                                res_a=ra,
                                res_b=rb,
                                summary_sent=rb.summary_sent,
                                seed=args.seed,
                            )
                            verdicts[ra.turn.turn_id] = verdict
                            print(
                                f"    {ra.turn.turn_id} | A={verdict.score_a} B={verdict.score_b} "
                                f"| Winner={verdict.winner}"
                            )

                    results_by_id[conv.conv_id] = ConversationResult(
                        conv=conv,
                        run_a=run_a,
                        run_b=run_b,
                        scores_a=scores_a,
                        scores_b=scores_b,
                        verdicts=verdicts,
                    )
                    save_state(state_path, results_by_id, meta)
                    _write_live_report(
                        out_path=out_path,
                        all_conversations=all_conversations,
                        results_by_id=results_by_id,
                        rules=rules,
                        model=model,
                        summary_model=summary_model,
                        judge_model=None if args.skip_judge else args.judge_model,
                        keep_recent=args.keep_recent,
                        num_ctx=args.num_ctx,
                        seed=args.seed,
                        temperature=args.temperature,
                        concise=concise,
                    )
                    print(f"  [Published] {state_path} & {out_path}")
    except KeyboardInterrupt:
        print(
            f"\nInterrupted by user. Completed conversations are safely saved in {state_path} and {out_path}.",
            file=sys.stderr,
        )
        return 130

    conv_results = [results_by_id[c.conv_id] for c in all_conversations if c.conv_id in results_by_id]
    if not conv_results:
        return 0

    _write_live_report(
        out_path=out_path,
        all_conversations=all_conversations,
        results_by_id=results_by_id,
        rules=rules,
        model=model,
        summary_model=summary_model,
        judge_model=None if args.skip_judge else args.judge_model,
        keep_recent=args.keep_recent,
        num_ctx=args.num_ctx,
        seed=args.seed,
        temperature=args.temperature,
        concise=concise,
    )

    total_probes = sum(cr.conv.probe_count for cr in conv_results)
    passed_a = sum(cr.passed_a for cr in conv_results)
    passed_b = sum(cr.passed_b for cr in conv_results)
    prompt_a = sum(cr.prompt_tokens_a for cr in conv_results)
    prompt_b = sum(cr.prompt_tokens_b for cr in conv_results)
    sum_b = sum(cr.summarizer_total_tokens_b for cr in conv_results)
    remaining = sum(1 for c in all_conversations if c.conv_id not in results_by_id)
    print(f"\nProgress: {len(conv_results)}/{len(all_conversations)} conversations complete ({remaining} remaining)")
    print(f"Rule A: {passed_a}/{total_probes} | Rule B: {passed_b}/{total_probes}")
    if any(cr.verdicts for cr in conv_results):
        j_a = sum(cr.judge_passed_a for cr in conv_results)
        j_b = sum(cr.judge_passed_b for cr in conv_results)
        s_a = sum(cr.judge_score_a for cr in conv_results)
        s_b = sum(cr.judge_score_b for cr in conv_results)
        print(
            f"Judge ({args.judge_model}): A={j_a}/{total_probes} ({s_a} pts) | "
            f"B={j_b}/{total_probes} ({s_b} pts)"
        )
    print(f"Prompt tokens: A={prompt_a}, B={prompt_b}, Summarizer={sum_b}")
    print(f"Report saved to: {out_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
