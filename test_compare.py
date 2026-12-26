from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from chatbot import ChatResult, OllamaClient
from compare_flows import (
    _extract_json_object,
    judge_entry,
    load_benchmark_items,
    render_report,
    run_flow,
)


class _FakeHTTPResponse:
    def __init__(self, content: str) -> None:
        line = json.dumps({"message": {"role": "assistant", "content": content}, "done": True})
        self._lines = [(line + "\n").encode("utf-8")]

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


_SAMPLE_QUESTIONS = """## Fluid Mechanics

**1.** Water flows at 2 m/s through a 4 cm pipe narrowing to 2 cm. What is the throat speed?

**2.** Using Question 1, what is the pressure drop?

**3.** Using Question 2, what is the manometer height difference?

## Psychology

**1.** A dog salivates at a bell. What learning is this?
"""

_SAMPLE_ANSWERS = """## Fluid Mechanics
1. 8 m/s.
2. 30,000 Pa.
3. About 0.243 m.
## Psychology
1. Classical conditioning.
"""


class TestCompareFlows(unittest.TestCase):
    def _write_sample_files(self, tmpdir: str) -> tuple[Path, Path]:
        q_path = Path(tmpdir) / "Questions.md"
        a_path = Path(tmpdir) / "Answer_key.md"
        q_path.write_text(_SAMPLE_QUESTIONS, encoding="utf-8")
        a_path.write_text(_SAMPLE_ANSWERS, encoding="utf-8")
        return q_path, a_path

    def test_parses_questions_and_answer_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            q_path, a_path = self._write_sample_files(tmpdir)
            items = load_benchmark_items(q_path, a_path)
        self.assertEqual(len(items), 4)
        self.assertIn("8 m/s", items[0].answer_key)
        self.assertIn("classical conditioning", items[3].answer_key.lower())

    def test_extract_json_object_handles_fences_and_prose(self) -> None:
        raw = (
            "Here is my grading:\n"
            "```json\n"
            '{"no_summary_score": 9, "with_summary_score": 7, "winner": "no_summary", "reason": "Exact number."}\n'
            "```\n"
        )
        parsed = _extract_json_object(raw)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["no_summary_score"], 9)
        self.assertEqual(parsed["with_summary_score"], 7)

    def test_end_to_end_flows_judge_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            q_path, a_path = self._write_sample_files(tmpdir)
            items = load_benchmark_items(q_path, a_path, limit=3)
        calls = []

        def fake_urlopen(req, timeout=0):
            payload = json.loads(req.data.decode("utf-8"))
            calls.append(payload)
            model = payload["model"]
            if model == "smollm2:135m":
                return _FakeHTTPResponse("- Q1: v2 = 8 m/s.")
            if model == "qwen3.5:latest":
                return _FakeHTTPResponse(
                    json.dumps(
                        {
                            "no_summary_score": 9,
                            "with_summary_score": 8,
                            "winner": "no_summary",
                            "reason": "Both are accurate; no_summary is slightly clearer.",
                        }
                    )
                )
            return _FakeHTTPResponse(f"Answer for call {len(calls)}")

        client = OllamaClient("http://localhost:11434")
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            no_sum = run_flow(
                client=client,
                items=items,
                model="gemma4:latest",
                summary_enabled=False,
                keep_recent=2,
                num_ctx=1024,
            )
            with_sum = run_flow(
                client=client,
                items=items,
                model="gemma4:latest",
                summary_enabled=True,
                summary_model="smollm2:135m",
                keep_recent=2,
                num_ctx=1024,
            )
            entries = []
            for item, a, b in zip(items, no_sum, with_sum):
                verdict = judge_entry(
                    client=client,
                    judge_model="qwen3.5:latest",
                    item=item,
                    no_summary=a,
                    with_summary=b,
                )
                entries.append(
                    type(
                        "E",
                        (),
                        {"question": item, "no_summary": a, "with_summary": b, "verdict": verdict},
                    )()
                )

        # Turn 3 in Flow B should trigger compaction of Turn 1 with smollm2:135m.
        self.assertEqual(with_sum[0].context_summary, "")
        self.assertEqual(with_sum[1].context_summary, "")
        self.assertEqual(with_sum[2].context_summary, "- Q1: v2 = 8 m/s.")
        self.assertTrue(any(c["model"] == "smollm2:135m" for c in calls))
        self.assertTrue(
            all(
                c["options"]["num_ctx"] == 1024
                for c in calls
                if c["model"] in ("gemma4:latest", "smollm2:135m")
            )
        )
        self.assertEqual(sum(1 for c in calls if c["model"] == "qwen3.5:latest"), 3)

        report = render_report(
            entries=entries,
            model="gemma4:latest",
            summary_model="smollm2:135m",
            judge_model="qwen3.5:latest",
            keep_recent=2,
            concise=True,
            reset_per_subject=False,
            num_ctx=1024,
            timestamp=datetime(2026, 12, 24, 19, 0, 0),
        )
        self.assertIn("`1024`", report)
        self.assertIn("27 / 30", report)
        self.assertIn("24 / 30", report)
        self.assertIn("- Q1: v2 = 8 m/s.", report)
        self.assertIn("Both are accurate", report)

    def test_interrupted_stream_stops_run_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            q_path, a_path = self._write_sample_files(tmpdir)
            items = load_benchmark_items(q_path, a_path, limit=3)
        client = OllamaClient("http://localhost:11434")
        interrupted_result = ChatResult(thinking="", content="partial", interrupted=True)

        with patch.object(client, "stream_chat", return_value=interrupted_result):
            with self.assertRaises(KeyboardInterrupt):
                run_flow(
                    client=client,
                    items=items,
                    model="gemma4:latest",
                    summary_enabled=False,
                )


if __name__ == "__main__":
    unittest.main()
