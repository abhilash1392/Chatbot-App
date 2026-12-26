#!/usr/bin/env python3
"""Interactive LLM chatbot powered by Ollama.

Logs every conversation to a single Markdown file in the order:
User Input -> Model Thinking -> Output.

Zero external dependencies (Python 3.9+ standard library only).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
from typing import Callable, Optional
import urllib.error
import urllib.request

DEFAULT_HOST = "http://localhost:11434"
DEFAULT_LOG_FILE = "conversations.md"
DEFAULT_KEEP_RECENT = 2
CONCISE_INSTRUCTION = (
    "Respond directly and concisely. Skip greetings, filler, and repetition. "
    "Include only the key points needed to answer accurately."
)
SUMMARY_SYSTEM_PROMPT = (
    "Update the running conversation summary using only concrete facts, questions, "
    "answers, decisions, and key terms. Drop greetings, filler, examples, and repetition. "
    "Keep it under 120 words as short bullet points. Output only the updated summary."
)
THINK_OPEN = "<think>"
THINK_CLOSE = "</think>"
NO_THINKING_PLACEHOLDER = "_(No thinking output returned by this model.)_"
NO_OUTPUT_PLACEHOLDER = "_(No output returned.)_"

_CONV_HEADER_RE = re.compile(r"^## Conversation — (.+?)\s*$", re.MULTILINE)
_TURN_HEADER_RE = re.compile(
    r"^### Turn (\d+) · [^\n]*?(?P<interrupted> _\(interrupted\)_)?\s*$", re.MULTILINE
)
_MODEL_META_RE = re.compile(r"^- \*\*Model:\*\* `([^`]+)`\s*$", re.MULTILINE)
_SUMMARY_MODEL_META_RE = re.compile(r"^- \*\*Summary Model:\*\* `([^`]+)`\s*$", re.MULTILINE)
_HOST_META_RE = re.compile(r"^- \*\*Host:\*\* `([^`]+)`\s*$", re.MULTILINE)
_SYSTEM_META_RE = re.compile(r"^- \*\*System Prompt:\*\* (.+?)\s*$", re.MULTILINE)
_USER_HEADER_RE = re.compile(r"^#### User Input\s*$", re.MULTILINE)
_THINK_HEADER_RE = re.compile(r"^#### Model Thinking\s*$", re.MULTILINE)
_OUTPUT_HEADER_RE = re.compile(r"^#### Output\s*$", re.MULTILINE)
_SUMMARY_HEADER_RE = re.compile(r"^#### Context Summary\s*$", re.MULTILINE)
_SUMMARY_NOTE_RE = re.compile(
    r"^_\(Updated with `([^`]+)` — covers Turn(?:s)? (\d+)(?:–(\d+))?\)_\s*$"
)


def _use_color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _style(text: str, code: str) -> str:
    if not _use_color():
        return text
    return f"\033[{code}m{text}\033[0m"


def _dim(text: str) -> str:
    return _style(text, "2")


def _bold(text: str) -> str:
    return _style(text, "1")


def _cyan(text: str) -> str:
    return _style(text, "36")


def _yellow(text: str) -> str:
    return _style(text, "33")


def _red(text: str) -> str:
    return _style(text, "31")


def _green(text: str) -> str:
    return _style(text, "32")


def _normalize_host(host: str) -> str:
    host = host.strip().rstrip("/")
    if not host.startswith(("http://", "https://")):
        host = f"http://{host}"
    return host


def _longest_suffix_prefix(text: str, token: str) -> int:
    """Return length of longest suffix of `text` that is a prefix of `token`."""
    max_len = min(len(text), len(token) - 1)
    for length in range(max_len, 0, -1):
        if token.startswith(text[-length:]):
            return length
    return 0


class ThinkTagParser:
    """Incremental parser for inline `<think>...</think>` blocks in streamed content."""

    def __init__(self) -> None:
        self._in_think = False
        self._buffer = ""

    def feed(self, chunk: str) -> tuple[str, str]:
        """Process a streamed chunk and return `(thinking_delta, content_delta)`."""
        if not chunk:
            return "", ""

        self._buffer += chunk
        thinking_parts: list[str] = []
        content_parts: list[str] = []

        while self._buffer:
            tag = THINK_CLOSE if self._in_think else THINK_OPEN
            idx = self._buffer.find(tag)
            if idx != -1:
                segment = self._buffer[:idx]
                if segment:
                    if self._in_think:
                        thinking_parts.append(segment)
                    else:
                        content_parts.append(segment)
                self._buffer = self._buffer[idx + len(tag) :]
                self._in_think = not self._in_think
                continue

            # No full tag found; hold back any suffix that might start a split tag.
            keep = _longest_suffix_prefix(self._buffer, tag)
            emit_len = len(self._buffer) - keep
            if emit_len > 0:
                segment = self._buffer[:emit_len]
                if self._in_think:
                    thinking_parts.append(segment)
                else:
                    content_parts.append(segment)
                self._buffer = self._buffer[emit_len:]
            break

        return "".join(thinking_parts), "".join(content_parts)

    def flush(self) -> tuple[str, str]:
        """Emit any remaining buffered text when the stream ends."""
        if not self._buffer:
            return "", ""
        remainder = self._buffer
        self._buffer = ""
        if self._in_think:
            return remainder, ""
        return "", remainder


@dataclass
class ChatResult:
    thinking: str
    content: str
    interrupted: bool = False
    used_think_param: Optional[bool] = None
    prompt_tokens: int = 0
    output_tokens: int = 0


class OllamaError(RuntimeError):
    """Raised when Ollama returns an error or cannot be reached."""


class OllamaClient:
    """Minimal streaming HTTP client for the Ollama API."""

    def __init__(self, host: str = DEFAULT_HOST, timeout: int = 300) -> None:
        self.host = _normalize_host(host)
        self.timeout = timeout
        self._think_unsupported_models: set[str] = set()

    def list_models(self) -> list[str]:
        url = f"{self.host}/api/tags"
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace").strip()
            raise OllamaError(f"Ollama returned HTTP {exc.code}: {body}") from exc
        except urllib.error.URLError as exc:
            raise OllamaError(
                f"Could not connect to Ollama at {self.host}. "
                f"Make sure Ollama is running (`ollama serve`). Details: {exc.reason}"
            ) from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise OllamaError(f"Invalid response from {url}: {exc}") from exc

        models = data.get("models", [])
        return [m["name"] for m in models if isinstance(m, dict) and "name" in m]

    def _build_payload(
        self,
        model: str,
        messages: list[dict[str, str]],
        think_param: Optional[bool],
        temperature: Optional[float],
        max_tokens: Optional[int] = None,
        num_ctx: Optional[int] = None,
        seed: Optional[int] = None,
    ) -> dict:
        payload: dict = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        if think_param is not None:
            payload["think"] = think_param
        options: dict = {}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        if num_ctx is not None:
            options["num_ctx"] = num_ctx
        if seed is not None:
            options["seed"] = seed
        if options:
            payload["options"] = options
        return payload

    def stream_chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        think_mode: str = "auto",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        num_ctx: Optional[int] = None,
        seed: Optional[int] = None,
        on_thinking: Optional[Callable[[str], None]] = None,
        on_content: Optional[Callable[[str], None]] = None,
    ) -> ChatResult:
        if think_mode == "on":
            think_param: Optional[bool] = True
        elif think_mode == "off":
            think_param = False
        else:
            think_param = None if model in self._think_unsupported_models else True

        if think_param is False and model in self._think_unsupported_models:
            think_param = None

        try:
            return self._stream_once(
                model=model,
                messages=messages,
                think_param=think_param,
                temperature=temperature,
                max_tokens=max_tokens,
                num_ctx=num_ctx,
                seed=seed,
                on_thinking=on_thinking,
                on_content=on_content,
            )
        except OllamaError as exc:
            # Older Ollama models reject the `think` field with HTTP 400.
            msg_lower = str(exc).lower()
            if think_param is not None and "http 400" in msg_lower and "think" in msg_lower:
                self._think_unsupported_models.add(model)
                return self._stream_once(
                    model=model,
                    messages=messages,
                    think_param=None,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    num_ctx=num_ctx,
                    seed=seed,
                    on_thinking=on_thinking,
                    on_content=on_content,
                )
            raise

    def _stream_once(
        self,
        model: str,
        messages: list[dict[str, str]],
        think_param: Optional[bool],
        temperature: Optional[float],
        max_tokens: Optional[int],
        num_ctx: Optional[int],
        seed: Optional[int],
        on_thinking: Optional[Callable[[str], None]],
        on_content: Optional[Callable[[str], None]],
    ) -> ChatResult:
        url = f"{self.host}/api/chat"
        payload = self._build_payload(
            model, messages, think_param, temperature, max_tokens, num_ctx, seed
        )
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        parser = ThinkTagParser()
        thinking_chunks: list[str] = []
        content_chunks: list[str] = []
        interrupted = False
        prompt_tokens = 0
        output_tokens = 0

        def emit_thinking(delta: str) -> None:
            if not delta:
                return
            thinking_chunks.append(delta)
            if on_thinking is not None:
                on_thinking(delta)

        def emit_content(delta: str) -> None:
            if not delta:
                return
            content_chunks.append(delta)
            if on_content is not None:
                on_content(delta)

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise OllamaError(f"Malformed stream line from Ollama: {exc}") from exc

                    if "error" in event:
                        raise OllamaError(str(event["error"]))

                    message = event.get("message") or {}
                    native_thinking = message.get("thinking") or ""
                    if native_thinking:
                        emit_thinking(native_thinking)

                    raw_content = message.get("content") or ""
                    if raw_content:
                        parsed_thinking, parsed_content = parser.feed(raw_content)
                        emit_thinking(parsed_thinking)
                        emit_content(parsed_content)

                    if event.get("done"):
                        prompt_tokens = int(event.get("prompt_eval_count") or 0)
                        output_tokens = int(event.get("eval_count") or 0)
                        break
        except KeyboardInterrupt:
            interrupted = True
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace").strip()
            detail = err_body
            try:
                parsed = json.loads(err_body)
                if isinstance(parsed, dict) and "error" in parsed:
                    detail = str(parsed["error"])
            except json.JSONDecodeError:
                pass
            raise OllamaError(f"Ollama returned HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise OllamaError(
                f"Could not connect to Ollama at {self.host}. "
                f"Make sure Ollama is running (`ollama serve`). Details: {exc.reason}"
            ) from exc

        rem_thinking, rem_content = parser.flush()
        emit_thinking(rem_thinking)
        emit_content(rem_content)

        return ChatResult(
            thinking="".join(thinking_chunks).strip(),
            content="".join(content_chunks).strip(),
            interrupted=interrupted,
            used_think_param=think_param,
            prompt_tokens=prompt_tokens,
            output_tokens=output_tokens,
        )


@dataclass
class TurnRecord:
    number: int
    user_input: str
    model_thinking: str
    model_output: str
    interrupted: bool = False
    context_summary: str = ""
    summary_model: str = ""
    summary_up_to_turn: int = 0


@dataclass
class CompactionResult:
    summary: str
    summary_model: str
    covered_from: int
    covered_to: int
    prompt_tokens: int = 0
    output_tokens: int = 0


class ConversationMemory:
    """Hybrid memory: keeps the latest `keep_recent` turns verbatim and summarizes older turns."""

    def __init__(self, keep_recent: int = DEFAULT_KEEP_RECENT, enabled: bool = True) -> None:
        self.keep_recent = max(0, keep_recent)
        self.enabled = enabled
        self.turns: list[TurnRecord] = []
        self.summary: str = ""
        self.summarized_count: int = 0

    def reset(self) -> None:
        self.turns = []
        self.summary = ""
        self.summarized_count = 0

    def add_turn(self, turn: TurnRecord) -> None:
        if turn.user_input and turn.model_output:
            self.turns.append(turn)

    def load_from_conversation(self, conv: "ConversationRecord") -> None:
        self.reset()
        self.turns = [t for t in conv.turns if t.user_input and t.model_output]
        for turn in self.turns:
            if turn.context_summary and turn.summary_up_to_turn > 0:
                self.summary = turn.context_summary
                self.summarized_count = sum(
                    1 for t in self.turns if t.number <= turn.summary_up_to_turn
                )

    def recent_turns(self) -> list[TurnRecord]:
        if not self.enabled:
            return list(self.turns)
        if self.keep_recent == 0:
            return list(self.turns[self.summarized_count :])
        unsummarized = self.turns[self.summarized_count :]
        return unsummarized

    def needs_compaction(self) -> bool:
        return self.enabled and (len(self.turns) - self.summarized_count > self.keep_recent)

    def compact(
        self,
        client: OllamaClient,
        summary_model: str,
        num_ctx: Optional[int] = None,
        seed: Optional[int] = None,
    ) -> Optional[CompactionResult]:
        if not self.needs_compaction():
            return None

        cutoff = len(self.turns) - self.keep_recent
        pending = self.turns[self.summarized_count : cutoff]
        if not pending:
            return None

        prompt_parts: list[str] = []
        if self.summary:
            prompt_parts.append(f"Current summary:\n{self.summary}\n")
        else:
            prompt_parts.append("Current summary:\n(none)\n")

        prompt_parts.append("New turn(s) to fold into the summary:")
        for turn in pending:
            prompt_parts.append(
                f"Turn {turn.number} User: {turn.user_input}\n"
                f"Turn {turn.number} Assistant: {turn.model_output}"
            )

        messages = [
            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(prompt_parts)},
        ]
        result = client.stream_chat(
            model=summary_model,
            messages=messages,
            think_mode="off",
            temperature=0.1,
            max_tokens=200,
            num_ctx=num_ctx,
            seed=seed,
        )
        if result.interrupted:
            raise KeyboardInterrupt
        new_summary = result.content.strip()
        if not new_summary:
            return None

        covered_from = self.turns[0].number
        covered_to = pending[-1].number
        self.summary = new_summary
        self.summarized_count = cutoff
        return CompactionResult(
            summary=new_summary,
            summary_model=summary_model,
            covered_from=covered_from,
            covered_to=covered_to,
            prompt_tokens=result.prompt_tokens,
            output_tokens=result.output_tokens,
        )

    def build_messages(
        self,
        *,
        system_prompt: Optional[str] = None,
        concise: bool = True,
        current_user_input: Optional[str] = None,
    ) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        sys_parts: list[str] = []
        if system_prompt and system_prompt.strip():
            sys_parts.append(system_prompt.strip())
        if concise:
            sys_parts.append(CONCISE_INSTRUCTION)
        if sys_parts:
            messages.append({"role": "system", "content": "\n\n".join(sys_parts)})

        if self.enabled and self.summary:
            messages.append(
                {
                    "role": "system",
                    "content": f"Summary of earlier conversation (use for context):\n{self.summary}",
                }
            )

        for turn in self.recent_turns():
            messages.append({"role": "user", "content": turn.user_input})
            messages.append({"role": "assistant", "content": turn.model_output})

        if current_user_input is not None:
            messages.append({"role": "user", "content": current_user_input})

        return messages

    def describe_context(self) -> str:
        recent_count = len(self.recent_turns())
        turn_word = "turn" if recent_count == 1 else "turns"
        if self.enabled and self.summary:
            return f"1 summary ({self.summarized_count} older) + {recent_count} recent {turn_word}"
        return f"{recent_count} recent {turn_word}"


@dataclass
class ConversationRecord:
    index: int
    timestamp_label: str
    model: str
    host: str
    system_prompt: Optional[str]
    turns: list[TurnRecord]
    summary_model: Optional[str] = None

    def to_messages(self, system_override: Optional[str] = None) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        sys_prompt = system_override if system_override is not None else self.system_prompt
        if sys_prompt:
            messages.append({"role": "system", "content": sys_prompt})
        for turn in self.turns:
            if turn.user_input and turn.model_output:
                messages.append({"role": "user", "content": turn.user_input})
                messages.append({"role": "assistant", "content": turn.model_output})
        return messages

    def preview(self, max_len: int = 60) -> str:
        if not self.turns:
            return "(empty)"
        first_line = " ".join(self.turns[0].user_input.split())
        if len(first_line) <= max_len:
            return first_line
        return first_line[: max_len - 3].rstrip() + "..."


def _strip_trailing_turn_separator(text: str) -> str:
    stripped = text.strip()
    if stripped.endswith("---"):
        raw_before = stripped[:-3]
        if not raw_before or raw_before.endswith("\n"):
            return raw_before.strip()
    return stripped


def _parse_conversations_markdown(text: str) -> list[tuple[ConversationRecord, int, int]]:
    """Parse conversations from the Markdown log file.

    Returns a list of `(record, section_start, section_end)` tuples.
    Only matches our exact top-level `## Conversation — ...` and
    `### Turn N · ...` headers so Markdown headings or `---` rules inside
    model outputs are preserved intact.
    """
    conv_matches = list(_CONV_HEADER_RE.finditer(text))
    results: list[tuple[ConversationRecord, int, int]] = []

    for i, match in enumerate(conv_matches):
        section_start = match.start()
        section_end = conv_matches[i + 1].start() if i + 1 < len(conv_matches) else len(text)
        section_text = text[match.end() : section_end]

        turn_matches = list(_TURN_HEADER_RE.finditer(section_text))
        meta_text = section_text[: turn_matches[0].start()] if turn_matches else section_text

        model_match = _MODEL_META_RE.search(meta_text)
        summary_model_match = _SUMMARY_MODEL_META_RE.search(meta_text)
        host_match = _HOST_META_RE.search(meta_text)
        sys_match = _SYSTEM_META_RE.search(meta_text)

        turns: list[TurnRecord] = []
        for j, tmatch in enumerate(turn_matches):
            t_start = tmatch.end()
            t_end = turn_matches[j + 1].start() if j + 1 < len(turn_matches) else len(section_text)
            turn_body = section_text[t_start:t_end]

            u_match = _USER_HEADER_RE.search(turn_body)
            th_match = _THINK_HEADER_RE.search(turn_body)
            o_match = _OUTPUT_HEADER_RE.search(turn_body)
            if not (u_match and th_match and o_match):
                continue

            s_match = _SUMMARY_HEADER_RE.search(turn_body, o_match.end())
            user_input = turn_body[u_match.end() : th_match.start()].strip()
            thinking_raw = turn_body[th_match.end() : o_match.start()].strip()
            output_end = s_match.start() if s_match else len(turn_body)
            output_raw = _strip_trailing_turn_separator(turn_body[o_match.end() : output_end])

            context_summary = ""
            summary_model = ""
            summary_up_to_turn = 0
            if s_match:
                summary_block = _strip_trailing_turn_separator(turn_body[s_match.end() :])
                lines = summary_block.splitlines()
                if lines:
                    note_match = _SUMMARY_NOTE_RE.match(lines[0].strip())
                    if note_match:
                        summary_model = note_match.group(1)
                        summary_up_to_turn = int(note_match.group(3) or note_match.group(2))
                        context_summary = "\n".join(lines[1:]).strip()
                    else:
                        context_summary = summary_block

            model_thinking = "" if thinking_raw == NO_THINKING_PLACEHOLDER else thinking_raw
            model_output = "" if output_raw == NO_OUTPUT_PLACEHOLDER else output_raw

            turns.append(
                TurnRecord(
                    number=int(tmatch.group(1)),
                    user_input=user_input,
                    model_thinking=model_thinking,
                    model_output=model_output,
                    interrupted=bool(tmatch.group("interrupted")),
                    context_summary=context_summary,
                    summary_model=summary_model,
                    summary_up_to_turn=summary_up_to_turn,
                )
            )

        record = ConversationRecord(
            index=i + 1,
            timestamp_label=match.group(1).strip(),
            model=model_match.group(1).strip() if model_match else "",
            host=host_match.group(1).strip() if host_match else "",
            system_prompt=sys_match.group(1).strip() if sys_match else None,
            turns=turns,
            summary_model=summary_model_match.group(1).strip() if summary_model_match else None,
        )
        results.append((record, section_start, section_end))

    return results


class MarkdownLogger:
    """Appends all conversations to a single Markdown file.

    Each turn is written in the order:
    1. User Input
    2. Model Thinking
    3. Output
    """

    def __init__(self, path: str | Path, host: str) -> None:
        self.path = Path(path)
        self.host = host
        self._session_started = False
        self._turn_count = 0
        self._active_conv_index: Optional[int] = None
        self._active_conv_timestamp: Optional[str] = None

    @property
    def next_turn_number(self) -> int:
        return self._turn_count + 1

    def start_new_session(self) -> None:
        self._session_started = False
        self._turn_count = 0
        self._active_conv_index = None
        self._active_conv_timestamp = None

    def list_conversations(self) -> list[ConversationRecord]:
        if not self.path.exists():
            return []
        text = self.path.read_text(encoding="utf-8")
        return [rec for rec, _, _ in _parse_conversations_markdown(text)]

    def resume_conversation(self, conv: ConversationRecord) -> None:
        self._session_started = True
        self._turn_count = max((t.number for t in conv.turns), default=0)
        self._active_conv_index = conv.index
        self._active_conv_timestamp = conv.timestamp_label

    def _ensure_file_header(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists() or self.path.stat().st_size == 0:
            self.path.write_text("# Ollama Chat Conversations\n\n", encoding="utf-8")

    def log_turn(
        self,
        *,
        model: str,
        user_input: str,
        model_thinking: str,
        model_output: str,
        system_prompt: Optional[str] = None,
        summary_model: Optional[str] = None,
        compaction: Optional[CompactionResult] = None,
        interrupted: bool = False,
        timestamp: Optional[datetime] = None,
    ) -> None:
        now = timestamp or datetime.now()
        self._ensure_file_header()

        parts: list[str] = []
        if not self._session_started:
            self._session_started = True
            self._turn_count = 0
            label = now.strftime("%Y-%m-%d %H:%M:%S")
            self._active_conv_timestamp = label
            existing = _parse_conversations_markdown(self.path.read_text(encoding="utf-8"))
            self._active_conv_index = len(existing) + 1
            parts.append(f"## Conversation — {label}\n\n")
            parts.append(f"- **Model:** `{model}`\n")
            if summary_model:
                parts.append(f"- **Summary Model:** `{summary_model}`\n")
            parts.append(f"- **Host:** `{self.host}`\n")
            if system_prompt:
                parts.append(f"- **System Prompt:** {system_prompt.strip()}\n")
            parts.append("\n")

        self._turn_count += 1
        status_note = " _(interrupted)_" if interrupted else ""
        parts.append(f"### Turn {self._turn_count} · {now.strftime('%H:%M:%S')}{status_note}\n\n")

        parts.append("#### User Input\n\n")
        parts.append(f"{user_input.strip()}\n\n")

        parts.append("#### Model Thinking\n\n")
        if model_thinking.strip():
            parts.append(f"{model_thinking.strip()}\n\n")
        else:
            parts.append(f"{NO_THINKING_PLACEHOLDER}\n\n")

        parts.append("#### Output\n\n")
        if model_output.strip():
            parts.append(f"{model_output.strip()}\n\n")
        else:
            parts.append(f"{NO_OUTPUT_PLACEHOLDER}\n\n")

        if compaction is not None and compaction.summary.strip():
            range_label = (
                f"Turn {compaction.covered_from}"
                if compaction.covered_from == compaction.covered_to
                else f"Turns {compaction.covered_from}–{compaction.covered_to}"
            )
            parts.append("#### Context Summary\n\n")
            parts.append(
                f"_(Updated with `{compaction.summary_model}` — covers {range_label})_\n\n"
            )
            parts.append(f"{compaction.summary.strip()}\n\n")

        parts.append("---\n\n")
        chunk = "".join(parts)

        # If continuing an earlier (non-final) conversation, splice directly into its section.
        if self._active_conv_index is not None and not chunk.startswith("## Conversation — "):
            full_text = self.path.read_text(encoding="utf-8")
            parsed = _parse_conversations_markdown(full_text)
            target = next(
                (
                    (rec, start, end)
                    for rec, start, end in parsed
                    if rec.index == self._active_conv_index
                    and rec.timestamp_label == self._active_conv_timestamp
                ),
                None,
            )
            if target is not None and target[0].index < len(parsed):
                _, _, insert_at = target
                prefix = full_text[:insert_at].rstrip("\n") + "\n\n"
                suffix = full_text[insert_at:].lstrip("\n")
                self.path.write_text(prefix + chunk + suffix, encoding="utf-8")
                return

        with self.path.open("a", encoding="utf-8") as f:
            f.write(chunk)
            f.flush()


def _read_user_input(prompt: str) -> Optional[str]:
    """Read single-line or multi-line (`\"\"\"` block or trailing `\\`) user input."""
    try:
        line = input(prompt)
    except EOFError:
        return None

    if line.strip() == '"""':
        print(_dim("Enter multi-line message. Finish with a line containing only \"\"\""))
        lines: list[str] = []
        while True:
            try:
                next_line = input(_dim("... "))
            except EOFError:
                break
            if next_line.strip() == '"""':
                break
            lines.append(next_line)
        return "\n".join(lines)

    if line.endswith("\\"):
        lines = [line[:-1]]
        while True:
            try:
                next_line = input(_dim("... "))
            except EOFError:
                break
            if next_line.endswith("\\"):
                lines.append(next_line[:-1])
            else:
                lines.append(next_line)
                break
        return "\n".join(lines)

    return line


def _print_help() -> None:
    print(
        "\n".join(
            [
                _bold("Commands:"),
                "  /help                  Show this help message",
                "  /history               Show the exact context sent to the LLM (summary + recent turns)",
                "  /summary               Show the current rolling summary",
                "  /summary-model <name>  Switch the model used for summarizing older turns",
                "  /concise <on|off>      Toggle concise, low-fluff responses",
                "  /conversations         List saved conversations in the Markdown file",
                "  /resume [last|<n>]     Resume a saved conversation with context",
                "  /models                List available Ollama models",
                "  /model <name>          Switch model and start a new conversation",
                "  /new                   Start a new conversation session",
                "  /system <text|clear>   Set or clear the system prompt",
                "  /think <auto|on|off>   Control model thinking mode",
                "  /log                   Show path to the Markdown conversation file",
                "  /exit, /quit           Exit the chatbot",
                "",
                _bold("Multi-line input:"),
                '  Start and end with """ on its own line, or end a line with \\.',
                "",
            ]
        )
    )


def _print_conversations(logger: MarkdownLogger) -> list[ConversationRecord]:
    convs = logger.list_conversations()
    if not convs:
        print(f"No saved conversations found in {logger.path}.\n")
        return []
    print(_bold("Saved conversations:"))
    for conv in convs:
        turn_label = "turn" if len(conv.turns) == 1 else "turns"
        model_label = conv.model or "unknown"
        print(
            f"  [{conv.index}] {conv.timestamp_label} | {model_label} | "
            f"{len(conv.turns)} {turn_label} | {conv.preview()}"
        )
    print()
    return convs


def _print_history(
    memory: ConversationMemory,
    system_prompt: Optional[str],
    concise: bool,
) -> None:
    messages = memory.build_messages(system_prompt=system_prompt, concise=concise)
    if not messages:
        print("Current conversation context is empty.\n")
        return
    print(_bold(f"Active LLM context ({memory.describe_context()}):"))
    for msg in messages:
        role = msg["role"]
        preview = " ".join(msg["content"].split())
        if len(preview) > 120:
            preview = preview[:117].rstrip() + "..."
        if role == "system":
            print(f"  [system] {preview}")
        elif role == "user":
            print(f"  [user] {preview}")
        else:
            print(f"  [assistant] {preview}")
    total_chars = sum(len(m["content"]) for m in messages)
    print(_dim(f"  Approx context size: ~{total_chars} chars (~{total_chars // 4} tokens)\n"))


def _select_conversation_to_resume(
    logger: MarkdownLogger, target: str
) -> Optional[ConversationRecord]:
    convs = logger.list_conversations()
    if not convs:
        return None
    if target == "last":
        return convs[-1]
    try:
        idx = int(target)
    except ValueError:
        return None
    for conv in convs:
        if conv.index == idx:
            return conv
    return None


def _select_initial_model(client: OllamaClient, requested: Optional[str]) -> str:
    if requested:
        return requested

    models = client.list_models()
    if not models:
        raise OllamaError(
            "No Ollama models are installed yet. Pull one first, for example:\n"
            "  ollama pull deepseek-r1:1.5b\n"
            "  ollama pull qwen3:4b"
        )
    return models[0]


def _run_chat_loop(
    client: OllamaClient,
    logger: MarkdownLogger,
    model: str,
    system_prompt: Optional[str],
    think_mode: str,
    temperature: Optional[float],
    hide_thinking: bool,
    summary_model: Optional[str] = None,
    keep_recent: int = DEFAULT_KEEP_RECENT,
    summary_enabled: bool = True,
    concise: bool = True,
    max_tokens: Optional[int] = None,
    num_ctx: Optional[int] = None,
    resumed_conv: Optional[ConversationRecord] = None,
) -> int:
    memory = ConversationMemory(keep_recent=keep_recent, enabled=summary_enabled)
    active_summary_model = summary_model or model

    if resumed_conv is not None:
        logger.resume_conversation(resumed_conv)
        memory.load_from_conversation(resumed_conv)
        if system_prompt is None:
            system_prompt = resumed_conv.system_prompt
        if summary_model is None and resumed_conv.summary_model:
            active_summary_model = resumed_conv.summary_model

    print(_bold("Ollama Markdown Chatbot"))
    ctx_info = f" | num_ctx: {num_ctx}" if num_ctx is not None else ""
    print(f"Model: {_cyan(model)} | Host: {client.host} | Think: {think_mode}{ctx_info}")
    if summary_enabled:
        print(
            f"Memory: hybrid (keep last {keep_recent} turns + summary via {_cyan(active_summary_model)}) "
            f"| Concise: {'on' if concise else 'off'}"
        )
    else:
        print(f"Memory: full raw history | Concise: {'on' if concise else 'off'}")
    print(f"Saving all conversations to: {_green(str(logger.path.resolve()))}")
    if resumed_conv is not None:
        print(
            _green(
                f"Resumed conversation #{resumed_conv.index} ({resumed_conv.timestamp_label}) "
                f"with {len(resumed_conv.turns)} previous turn(s) loaded."
            )
        )
    else:
        print(_dim("Multi-turn context is active — older turns are automatically summarized."))
    print(_dim("Type /help for commands, /resume last to continue a past chat, /exit to quit.\n"))

    while True:
        try:
            prompt_label = f"You [Turn {logger.next_turn_number}] > "
            user_text = _read_user_input(_bold(_cyan(prompt_label)))
        except KeyboardInterrupt:
            print("\nExiting.")
            return 0

        if user_text is None:
            print("\nExiting.")
            return 0

        stripped = user_text.strip()
        if not stripped:
            continue

        if stripped.startswith("/"):
            parts = stripped.split(maxsplit=1)
            cmd = parts[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""

            if cmd in ("/exit", "/quit"):
                print("Goodbye!")
                return 0
            if cmd == "/help":
                _print_help()
                continue
            if cmd == "/history":
                _print_history(memory, system_prompt, concise)
                continue
            if cmd == "/summary":
                if memory.summary:
                    print(
                        _bold(
                            f"Rolling summary ({memory.summarized_count} older turn(s), "
                            f"model: {active_summary_model}):"
                        )
                    )
                    print(f"{memory.summary}\n")
                else:
                    print(
                        f"No summary yet (will summarize once more than {memory.keep_recent} "
                        "turns accumulate).\n"
                    )
                continue
            if cmd == "/summary-model":
                if not arg:
                    print(
                        f"Summary model: {active_summary_model}. "
                        "Usage: /summary-model <name>\n"
                    )
                    continue
                active_summary_model = arg
                print(f"Summary model set to {_cyan(active_summary_model)}.\n")
                continue
            if cmd == "/concise":
                if arg not in ("on", "off"):
                    print(
                        f"Concise mode is '{'on' if concise else 'off'}'. "
                        "Usage: /concise <on|off>\n"
                    )
                    continue
                concise = arg == "on"
                print(f"Concise mode set to '{arg}'.\n")
                continue
            if cmd == "/conversations":
                _print_conversations(logger)
                continue
            if cmd == "/resume":
                target = arg or "last"
                conv = _select_conversation_to_resume(logger, target)
                if conv is None:
                    print(
                        _yellow(
                            f"Could not find conversation '{target}'. "
                            "Use /conversations to see available IDs.\n"
                        )
                    )
                    continue
                logger.resume_conversation(conv)
                memory.load_from_conversation(conv)
                system_prompt = conv.system_prompt
                if conv.model:
                    model = conv.model
                if summary_model is None and conv.summary_model:
                    active_summary_model = conv.summary_model
                print(
                    _green(
                        f"Resumed conversation #{conv.index} ({conv.timestamp_label}, "
                        f"model: {model}) with {len(conv.turns)} previous turn(s).\n"
                    )
                )
                continue
            if cmd == "/log":
                print(f"Markdown log: {logger.path.resolve()}\n")
                continue
            if cmd == "/models":
                try:
                    models = client.list_models()
                    if not models:
                        print("No models installed.\n")
                    else:
                        print(_bold("Installed models:"))
                        for name in models:
                            marker = " (active)" if name == model else ""
                            print(f"  - {name}{marker}")
                        print()
                except OllamaError as exc:
                    print(_red(f"Error: {exc}\n"))
                continue
            if cmd == "/model":
                if not arg:
                    print(f"Current model: {model}. Usage: /model <name>\n")
                    continue
                model = arg
                if summary_model is None:
                    active_summary_model = model
                memory.reset()
                logger.start_new_session()
                print(f"Switched to model {_cyan(model)} and started a new conversation.\n")
                continue
            if cmd == "/new":
                memory.reset()
                logger.start_new_session()
                print("Started a new conversation session.\n")
                continue
            if cmd == "/system":
                if not arg:
                    current = system_prompt if system_prompt else "(none)"
                    print(f"System prompt: {current}\nUsage: /system <text> or /system clear\n")
                    continue
                if arg.lower() == "clear":
                    system_prompt = None
                    print("Cleared system prompt.\n")
                else:
                    system_prompt = arg
                    print("Updated system prompt.\n")
                continue
            if cmd == "/think":
                if arg not in ("auto", "on", "off"):
                    print(f"Think mode is '{think_mode}'. Usage: /think <auto|on|off>\n")
                    continue
                think_mode = arg
                print(f"Think mode set to '{think_mode}'.\n")
                continue

            print(_yellow(f"Unknown command: {cmd}. Type /help for available commands.\n"))
            continue

        messages = memory.build_messages(
            system_prompt=system_prompt,
            concise=concise,
            current_user_input=stripped,
        )
        sent_chars = sum(len(m["content"]) for m in messages)

        printed_thinking_header = False
        printed_output_header = False

        def on_thinking(delta: str) -> None:
            nonlocal printed_thinking_header
            if hide_thinking:
                return
            if not printed_thinking_header:
                printed_thinking_header = True
                print(_dim("\n[Model Thinking]"))
            print(_dim(delta), end="", flush=True)

        def on_content(delta: str) -> None:
            nonlocal printed_output_header
            if not printed_output_header:
                printed_output_header = True
                prefix = "\n\n" if (printed_thinking_header and not hide_thinking) else "\n"
                print(f"{prefix}{_bold('[Output]')}")
            print(delta, end="", flush=True)

        try:
            result = client.stream_chat(
                model=model,
                messages=messages,
                think_mode=think_mode,
                temperature=temperature,
                max_tokens=max_tokens,
                num_ctx=num_ctx,
                on_thinking=on_thinking,
                on_content=on_content,
            )
        except OllamaError as exc:
            print(_red(f"\nError: {exc}\n"))
            continue

        if result.interrupted:
            print(_yellow("\n[Generation interrupted]"))

        print("\n")

        turn_number = logger.next_turn_number
        turn_record = TurnRecord(
            number=turn_number,
            user_input=stripped,
            model_thinking=result.thinking,
            model_output=result.content,
            interrupted=result.interrupted,
        )
        memory.add_turn(turn_record)

        compaction: Optional[CompactionResult] = None
        if memory.needs_compaction():
            try:
                compaction = memory.compact(client, active_summary_model, num_ctx=num_ctx)
            except OllamaError as exc:
                print(_yellow(f"Summary skipped ({active_summary_model}): {exc}"))

        logger.log_turn(
            model=model,
            user_input=stripped,
            model_thinking=result.thinking,
            model_output=result.content,
            system_prompt=system_prompt,
            summary_model=active_summary_model if summary_enabled else None,
            compaction=compaction,
            interrupted=result.interrupted,
        )

        status_parts = [
            f"Saved turn to {logger.path}",
            f"context sent: ~{sent_chars} chars ({memory.describe_context()})",
        ]
        if compaction is not None:
            label = (
                f"Turn {compaction.covered_from}"
                if compaction.covered_from == compaction.covered_to
                else f"Turns {compaction.covered_from}–{compaction.covered_to}"
            )
            status_parts.append(f"summarized {label} with {compaction.summary_model}")
        print(_dim(" | ".join(status_parts) + "\n"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Chat with a local Ollama LLM and log user input, model thinking, and output to a Markdown file."
    )
    parser.add_argument(
        "-m",
        "--model",
        default=os.environ.get("OLLAMA_MODEL"),
        help="Ollama model name (defaults to OLLAMA_MODEL or the first installed model).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("OLLAMA_HOST", DEFAULT_HOST),
        help=f"Ollama server URL (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "-f",
        "--log-file",
        default=os.environ.get("OLLAMA_CHAT_LOG", DEFAULT_LOG_FILE),
        help=f"Markdown file to append all conversations to (default: {DEFAULT_LOG_FILE}).",
    )
    parser.add_argument(
        "-s",
        "--system",
        default=None,
        help="Optional system prompt.",
    )
    parser.add_argument(
        "--think",
        choices=("auto", "on", "off"),
        default="auto",
        help="Request model thinking tokens (default: auto, falls back if unsupported).",
    )
    parser.add_argument(
        "--hide-thinking",
        action="store_true",
        help="Do not print thinking tokens in the terminal (still saved to the Markdown file).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=None,
        help="Optional sampling temperature passed to Ollama.",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Optional max output tokens (Ollama num_predict) to cap response length.",
    )
    parser.add_argument(
        "--num-ctx",
        type=int,
        default=None,
        help="Optional Ollama context window size (options.num_ctx, e.g. 1024 or 2048).",
    )
    parser.add_argument(
        "--summary-model",
        default=os.environ.get("OLLAMA_SUMMARY_MODEL"),
        help="Model used to summarize older turns (e.g. smollm2:360m). Defaults to the chat model.",
    )
    parser.add_argument(
        "--keep-recent",
        type=int,
        default=DEFAULT_KEEP_RECENT,
        help=f"Number of most recent turns kept verbatim before summarizing older turns (default: {DEFAULT_KEEP_RECENT}).",
    )
    parser.add_argument(
        "--no-summary",
        action="store_true",
        help="Disable rolling summarization and send full raw history.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Disable the default concise-response instruction.",
    )
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="List installed Ollama models and exit.",
    )
    parser.add_argument(
        "--list-conversations",
        action="store_true",
        help="List saved conversations in the Markdown log file and exit.",
    )
    resume_group = parser.add_mutually_exclusive_group()
    resume_group.add_argument(
        "--resume",
        action="store_true",
        help="Resume the most recent conversation in the Markdown log file.",
    )
    resume_group.add_argument(
        "--resume-id",
        type=int,
        default=None,
        help="Resume a specific conversation number from --list-conversations.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")

    args = build_parser().parse_args(argv)
    logger = MarkdownLogger(path=args.log_file, host=_normalize_host(args.host))

    if args.list_conversations:
        _print_conversations(logger)
        return 0

    client = OllamaClient(host=args.host)

    if args.list_models:
        try:
            models = client.list_models()
        except OllamaError as exc:
            print(_red(f"Error: {exc}"), file=sys.stderr)
            return 1
        if not models:
            print("No Ollama models installed.")
        else:
            for name in models:
                print(name)
        return 0

    resumed_conv: Optional[ConversationRecord] = None
    if args.resume or args.resume_id is not None:
        target = "last" if args.resume else str(args.resume_id)
        resumed_conv = _select_conversation_to_resume(logger, target)
        if resumed_conv is None:
            print(
                _red(
                    f"Error: Could not find conversation '{target}' in {logger.path}. "
                    "Use --list-conversations to see available conversations."
                ),
                file=sys.stderr,
            )
            return 1

    requested_model = args.model or (resumed_conv.model if resumed_conv and resumed_conv.model else None)
    try:
        model = _select_initial_model(client, requested_model)
    except OllamaError as exc:
        print(_red(f"Error: {exc}"), file=sys.stderr)
        return 1

    return _run_chat_loop(
        client=client,
        logger=logger,
        model=model,
        system_prompt=args.system,
        think_mode=args.think,
        temperature=args.temperature,
        hide_thinking=args.hide_thinking,
        summary_model=args.summary_model,
        keep_recent=args.keep_recent,
        summary_enabled=not args.no_summary,
        concise=not args.verbose,
        max_tokens=args.max_tokens,
        num_ctx=args.num_ctx,
        resumed_conv=resumed_conv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
