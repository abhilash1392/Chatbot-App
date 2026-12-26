from datetime import datetime
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from chatbot import (
    CompactionResult,
    ConversationMemory,
    MarkdownLogger,
    OllamaClient,
    ThinkTagParser,
    TurnRecord,
)


class _FakeHTTPResponse:
    def __init__(self, lines: list[dict]) -> None:
        self._lines = [(json.dumps(item) + "\n").encode("utf-8") for item in lines]

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestThinkTagParser(unittest.TestCase):
    def test_split_tags_across_chunks(self) -> None:
        parser = ThinkTagParser()
        chunks = [
            "Pre ",
            "<th",
            "ink>Step 1. ",
            "Step 2.</thi",
            "nk>Final answer",
        ]
        thinking = []
        content = []
        for chunk in chunks:
            t, c = parser.feed(chunk)
            thinking.append(t)
            content.append(c)
        t, c = parser.flush()
        thinking.append(t)
        content.append(c)

        self.assertEqual("".join(thinking), "Step 1. Step 2.")
        self.assertEqual("".join(content), "Pre Final answer")

    def test_plain_content_without_tags(self) -> None:
        parser = ThinkTagParser()
        t1, c1 = parser.feed("Hello <world>!")
        t2, c2 = parser.flush()
        self.assertEqual(t1 + t2, "")
        self.assertEqual(c1 + c2, "Hello <world>!")

    def test_unclosed_think_tag_flushes_as_thinking(self) -> None:
        parser = ThinkTagParser()
        t1, c1 = parser.feed("<think>Still reasoning")
        t2, c2 = parser.flush()
        self.assertEqual(t1 + t2, "Still reasoning")
        self.assertEqual(c1 + c2, "")


class TestOllamaClient(unittest.TestCase):
    def test_streams_native_thinking_and_content(self) -> None:
        events = [
            {"message": {"role": "assistant", "thinking": "Let me think. ", "content": ""}, "done": False},
            {"message": {"role": "assistant", "thinking": "Done.", "content": ""}, "done": False},
            {"message": {"role": "assistant", "thinking": "", "content": "Hello "}, "done": False},
            {"message": {"role": "assistant", "thinking": "", "content": "world!"}, "done": True},
        ]
        captured_payloads = []
        streamed_thinking = []
        streamed_content = []

        def fake_urlopen(req, timeout=0):
            captured_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(events)

        client = OllamaClient("http://localhost:11434")
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.stream_chat(
                model="qwen3:4b",
                messages=[{"role": "user", "content": "Hi"}],
                think_mode="auto",
                on_thinking=streamed_thinking.append,
                on_content=streamed_content.append,
            )

        self.assertEqual(result.thinking, "Let me think. Done.")
        self.assertEqual(result.content, "Hello world!")
        self.assertEqual("".join(streamed_thinking), "Let me think. Done.")
        self.assertEqual("".join(streamed_content), "Hello world!")
        self.assertTrue(captured_payloads[0]["think"])

    def test_streams_inline_think_tags(self) -> None:
        events = [
            {"message": {"role": "assistant", "content": "<think>Draft "}, "done": False},
            {"message": {"role": "assistant", "content": "thought</think>Answer."}, "done": True},
        ]
        client = OllamaClient("http://localhost:11434")
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(events)):
            result = client.stream_chat(
                model="deepseek-r1:1.5b",
                messages=[{"role": "user", "content": "Hi"}],
            )

        self.assertEqual(result.thinking, "Draft thought")
        self.assertEqual(result.content, "Answer.")

    def test_retries_without_think_when_model_rejects_it(self) -> None:
        payloads = []
        events = [
            {"message": {"role": "assistant", "content": "Plain reply."}, "done": True},
        ]

        def fake_urlopen(req, timeout=0):
            payload = json.loads(req.data.decode("utf-8"))
            payloads.append(payload)
            if "think" in payload:
                raise urllib.error.HTTPError(
                    url=req.full_url,
                    code=400,
                    msg="Bad Request",
                    hdrs=None,
                    fp=io.BytesIO(b'{"error":"llama3.2 does not support thinking"}'),
                )
            return _FakeHTTPResponse(events)

        client = OllamaClient("http://localhost:11434")
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res1 = client.stream_chat(
                model="llama3.2",
                messages=[{"role": "user", "content": "First"}],
                think_mode="auto",
            )
            res2 = client.stream_chat(
                model="llama3.2",
                messages=[{"role": "user", "content": "Second"}],
                think_mode="auto",
            )

        self.assertEqual(res1.content, "Plain reply.")
        self.assertEqual(res2.content, "Plain reply.")
        self.assertEqual(len(payloads), 3)
        self.assertIn("think", payloads[0])
        self.assertNotIn("think", payloads[1])
        self.assertNotIn("think", payloads[2])


class TestMarkdownLogger(unittest.TestCase):
    def test_logs_user_thinking_output_in_order_across_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "conversations.md"
            logger = MarkdownLogger(log_path, host="http://localhost:11434")

            logger.log_turn(
                model="qwen3:4b",
                user_input="What is 2 + 2?",
                model_thinking="Add two and two to get four.",
                model_output="4",
                system_prompt="Be concise.",
                timestamp=datetime(2026, 12, 24, 14, 50, 0),
            )
            logger.log_turn(
                model="qwen3:4b",
                user_input="And times 3?",
                model_thinking="",
                model_output="12",
                timestamp=datetime(2026, 12, 24, 14, 50, 15),
            )
            logger.start_new_session()
            logger.log_turn(
                model="deepseek-r1:1.5b",
                user_input="Say hi",
                model_thinking="Greet the user.",
                model_output="Hi!",
                timestamp=datetime(2026, 12, 24, 15, 0, 0),
            )

            text = log_path.read_text(encoding="utf-8")

        self.assertEqual(text.count("# Ollama Chat Conversations"), 1)
        self.assertEqual(text.count("## Conversation — "), 2)

        idx_user = text.index("#### User Input\n\nWhat is 2 + 2?")
        idx_think = text.index("#### Model Thinking\n\nAdd two and two to get four.")
        idx_output = text.index("#### Output\n\n4")
        self.assertLess(idx_user, idx_think)
        self.assertLess(idx_think, idx_output)

        self.assertIn("_(No thinking output returned by this model.)_", text)
        self.assertIn("- **System Prompt:** Be concise.", text)
        self.assertIn("- **Model:** `deepseek-r1:1.5b`", text)

    def test_parses_embedded_headings_and_rules_and_resumes_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "conversations.md"
            logger = MarkdownLogger(log_path, host="http://localhost:11434")

            logger.log_turn(
                model="gemma3:1b",
                user_input="First question",
                model_thinking="",
                model_output="First answer",
                system_prompt="Be clear.",
                timestamp=datetime(2026, 12, 24, 15, 0, 0),
            )
            logger.start_new_session()
            rich_output = (
                "Intro\n\n---\n\n### 1. Section One\n\nDetails here.\n\n### Summary\n\nDone."
            )
            logger.log_turn(
                model="gemma4:latest",
                user_input="Second convo question",
                model_thinking="Think step by step.",
                model_output=rich_output,
                timestamp=datetime(2026, 12, 24, 15, 10, 0),
            )

            convs = logger.list_conversations()
            self.assertEqual(len(convs), 2)
            self.assertEqual(convs[0].model, "gemma3:1b")
            self.assertEqual(convs[0].system_prompt, "Be clear.")
            self.assertEqual(convs[0].turns[0].model_thinking, "")
            self.assertEqual(convs[1].model, "gemma4:latest")
            self.assertEqual(convs[1].turns[0].model_thinking, "Think step by step.")
            self.assertEqual(convs[1].turns[0].model_output, rich_output)

            self.assertEqual(
                convs[0].to_messages(),
                [
                    {"role": "system", "content": "Be clear."},
                    {"role": "user", "content": "First question"},
                    {"role": "assistant", "content": "First answer"},
                ],
            )

            # Resume the earlier conversation (index 1) and ensure Turn 2 stays inside it.
            logger.resume_conversation(convs[0])
            logger.log_turn(
                model="gemma3:1b",
                user_input="Follow up 1",
                model_thinking="",
                model_output="Follow up answer 1",
                timestamp=datetime(2026, 12, 24, 15, 15, 0),
            )

            updated = logger.list_conversations()
            self.assertEqual(len(updated), 2)
            self.assertEqual([t.number for t in updated[0].turns], [1, 2])
            self.assertEqual(updated[0].turns[1].user_input, "Follow up 1")
            self.assertEqual([t.number for t in updated[1].turns], [1])
            self.assertEqual(updated[1].turns[0].model_output, rich_output)

            # Resume the last conversation (index 2) and ensure Turn 2 appends at the end.
            logger.resume_conversation(updated[1])
            logger.log_turn(
                model="gemma4:latest",
                user_input="Follow up 2",
                model_thinking="More thought.",
                model_output="Follow up answer 2",
                timestamp=datetime(2026, 12, 24, 15, 20, 0),
            )

            final_convs = logger.list_conversations()
            self.assertEqual(len(final_convs), 2)
            self.assertEqual([t.number for t in final_convs[0].turns], [1, 2])
            self.assertEqual([t.number for t in final_convs[1].turns], [1, 2])
            self.assertEqual(final_convs[1].turns[1].model_output, "Follow up answer 2")

    def test_logs_and_parses_context_summary_for_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "conversations.md"
            logger = MarkdownLogger(log_path, host="http://localhost:11434")
            compaction = CompactionResult(
                summary="- Discussed qubits vs bits.\n- Qubits use superposition.",
                summary_model="smollm2:360m",
                covered_from=1,
                covered_to=1,
            )
            logger.log_turn(
                model="gemma4:latest",
                summary_model="smollm2:360m",
                user_input="Follow up 3",
                model_thinking="Brief check.",
                model_output="Short answer.",
                compaction=compaction,
                timestamp=datetime(2026, 12, 24, 17, 45, 0),
            )

            convs = logger.list_conversations()
            self.assertEqual(len(convs), 1)
            self.assertEqual(convs[0].summary_model, "smollm2:360m")
            turn = convs[0].turns[0]
            self.assertEqual(turn.model_output, "Short answer.")
            self.assertEqual(turn.summary_model, "smollm2:360m")
            self.assertEqual(turn.summary_up_to_turn, 1)
            self.assertEqual(turn.context_summary, compaction.summary)


class TestConversationMemory(unittest.TestCase):
    def test_hybrid_memory_keeps_two_recent_and_summarizes_older(self) -> None:
        events = [
            {"message": {"role": "assistant", "content": "- T1: qubits vs bits."}, "done": True}
        ]
        captured = []

        def fake_urlopen(req, timeout=0):
            captured.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(events)

        client = OllamaClient("http://localhost:11434")
        memory = ConversationMemory(keep_recent=2, enabled=True)

        memory.add_turn(TurnRecord(1, "Q1", "", "A1"))
        self.assertFalse(memory.needs_compaction())
        memory.add_turn(TurnRecord(2, "Q2", "", "A2"))
        self.assertFalse(memory.needs_compaction())

        # Adding Turn 3 triggers compaction of Turn 1 while keeping Turns 2 and 3 verbatim.
        memory.add_turn(TurnRecord(3, "Q3", "", "A3"))
        self.assertTrue(memory.needs_compaction())

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            compaction = memory.compact(client, "smollm2:360m", num_ctx=1024)

        self.assertIsNotNone(compaction)
        self.assertEqual(captured[0]["model"], "smollm2:360m")
        self.assertEqual(captured[0]["options"]["num_predict"], 200)
        self.assertEqual(captured[0]["options"]["num_ctx"], 1024)
        self.assertEqual(compaction.covered_from, 1)
        self.assertEqual(compaction.covered_to, 1)
        self.assertFalse(memory.needs_compaction())

        messages = memory.build_messages(concise=True, current_user_input="Q4")
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("concisely", messages[0]["content"].lower())
        self.assertEqual(messages[1]["role"], "system")
        self.assertIn("T1: qubits vs bits.", messages[1]["content"])
        self.assertEqual(
            [m["content"] for m in messages[2:]],
            ["Q2", "A2", "Q3", "A3", "Q4"],
        )


if __name__ == "__main__":
    unittest.main()
