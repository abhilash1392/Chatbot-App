from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark_bank import (
    ConversationResult,
    judge_probe,
    load_state,
    parse_answer_bank,
    parse_question_bank,
    render_bank_report,
    run_conversation,
    save_state,
    score_reply,
)
from chatbot import OllamaClient


class _FakeHTTPResponse:
    def __init__(self, content: str, prompt_eval: int = 100, eval_count: int = 20) -> None:
        line = json.dumps(
            {
                "message": {"role": "assistant", "content": content},
                "done": True,
                "prompt_eval_count": prompt_eval,
                "eval_count": eval_count,
            }
        )
        self._lines = [(line + "\n").encode("utf-8")]

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestBenchmarkBank(unittest.TestCase):
    def test_parses_real_question_and_answer_banks(self) -> None:
        root = Path(__file__).parent
        convs, defaults = parse_question_bank(root / "question_bank.md")
        rules = parse_answer_bank(root / "answer_bank.md")

        self.assertEqual(defaults["reply_model"], "gemma4:latest")
        self.assertEqual(defaults["summary_model"], "lfm3:1.7b")
        self.assertEqual(len(convs), 7)
        self.assertEqual([c.conv_id for c in convs], ["C1", "C2", "C3", "C4", "C5", "C6", "C7"])

        probe_ids = [t.turn_id for c in convs for t in c.turns if t.is_probe]
        self.assertEqual(len(probe_ids), 27)
        self.assertEqual(set(probe_ids), set(rules.keys()))

        # Ensure escaped `|` alternatives inside markdown table cells parsed properly.
        self.assertIn("1000g", rules["C5-T4"].must[0])
        self.assertIn("1 kg", rules["C5-T4"].must[0])
        self.assertTrue(rules["C1-T7"].manual_check)
        self.assertEqual(rules["C6-T6"].must, [])
        self.assertEqual(rules["C1-T6"].must_not, [["22900"]])

    def test_score_reply_normalization_and_flags(self) -> None:
        rules = parse_answer_bank(Path(__file__).parent / "answer_bank.md")

        s_pass = score_reply("You have ₹21,400 left.", rules["C1-T6"])
        self.assertTrue(s_pass.passed)
        self.assertFalse(s_pass.needs_manual_review)

        s_hit_old = score_reply("Down from ₹22,900 to ₹21,400.", rules["C1-T6"])
        self.assertFalse(s_hit_old.passed)
        self.assertEqual(s_hit_old.hit_must_not, ["22900"])
        self.assertTrue(s_hit_old.needs_manual_review)

        s_manual = score_reply("No, that hurts her knee.", rules["C1-T7"])
        self.assertTrue(s_manual.passed)
        self.assertTrue(s_manual.needs_manual_review)

    def test_run_conversation_tracks_tokens_seed_num_ctx_and_report(self) -> None:
        root = Path(__file__).parent
        convs, _ = parse_question_bank(root / "question_bank.md")
        rules = parse_answer_bank(root / "answer_bank.md")
        c1 = convs[0]
        calls = []

        def fake_urlopen(req, timeout=0):
            payload = json.loads(req.data.decode("utf-8"))
            calls.append(payload)
            if payload["model"] == "lfm3:1.7b":
                return _FakeHTTPResponse("- Arjun & Meera, Kerala, budget 60000.", 80, 15)
            if payload["model"] == "qwen3.5:latest":
                return _FakeHTTPResponse(
                    json.dumps(
                        {
                            "passed_a": True,
                            "passed_b": True,
                            "score_a": 9,
                            "score_b": 8,
                            "winner": "A",
                            "reason": "Both got the core answer; A was clearer.",
                        }
                    ),
                    150,
                    30,
                )
            return _FakeHTTPResponse("Remaining: ₹22,900 / ₹21,400 / ₹4,280. Knee & allergy.", 120, 25)

        client = OllamaClient("http://localhost:11434")
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            run_a = run_conversation(
                client=client,
                conv=c1,
                model="gemma4:latest",
                summary_enabled=False,
                summary_model="lfm3:1.7b",
                keep_recent=2,
                num_ctx=8192,
                seed=42,
                temperature=0.0,
                max_tokens=None,
                concise=True,
                label="A: full",
            )
            run_b = run_conversation(
                client=client,
                conv=c1,
                model="gemma4:latest",
                summary_enabled=True,
                summary_model="lfm3:1.7b",
                keep_recent=2,
                num_ctx=8192,
                seed=42,
                temperature=0.0,
                max_tokens=None,
                concise=True,
                label="B: summary",
            )

        self.assertTrue(all(c["options"]["num_ctx"] == 8192 for c in calls))
        self.assertTrue(all(c["options"]["seed"] == 42 for c in calls))
        self.assertTrue(any(c["model"] == "lfm3:1.7b" for c in calls))

        scores_a = {r.turn.turn_id: score_reply(r.answer, rules[r.turn.turn_id]) for r in run_a if r.turn.is_probe}
        scores_b = {r.turn.turn_id: score_reply(r.answer, rules[r.turn.turn_id]) for r in run_b if r.turn.is_probe}
        verdicts = {}
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            for ra, rb in zip(run_a, run_b):
                if ra.turn.is_probe:
                    verdicts[ra.turn.turn_id] = judge_probe(
                        client=client,
                        judge_model="qwen3.5:latest",
                        turn=ra.turn,
                        rule=rules[ra.turn.turn_id],
                        res_a=ra,
                        res_b=rb,
                        summary_sent=rb.summary_sent,
                        seed=42,
                    )
        cr = ConversationResult(
            conv=c1,
            run_a=run_a,
            run_b=run_b,
            scores_a=scores_a,
            scores_b=scores_b,
            verdicts=verdicts,
        )

        report = render_bank_report(
            conv_results=[cr],
            rules=rules,
            model="gemma4:latest",
            summary_model="lfm3:1.7b",
            judge_model="qwen3.5:latest",
            keep_recent=2,
            num_ctx=8192,
            seed=42,
            temperature=0.0,
            concise=True,
            timestamp=datetime(2026, 12, 26, 13, 0, 0),
        )
        self.assertIn("Judge Passed (A / B)", report)
        self.assertIn("Judge Verdict (`qwen3.5:latest`)", report)
        self.assertIn("Both got the core answer; A was clearer.", report)
        self.assertIn("Reply model saving (%)", report)

        # Round-trip checkpoint save/load.
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "bank_state.json"
            save_state(state_path, {c1.conv_id: cr}, {"model": "gemma4:latest"})
            loaded = load_state(state_path, {c.conv_id: c for c in convs})
            self.assertIn("C1", loaded)
            self.assertEqual(loaded["C1"].prompt_tokens_a, cr.prompt_tokens_a)
            self.assertEqual(len(loaded["C1"].verdicts), 5)
            self.assertEqual(loaded["C1"].verdicts["C1-T4"].score_a, 9)
        self.assertIn("Net saving (%)", report)
        self.assertIn("Accuracy drop", report)
        self.assertIn("Summary sent to B on this turn:", report)
        self.assertIn("Arjun & Meera, Kerala, budget 60000.", report)


if __name__ == "__main__":
    unittest.main()
