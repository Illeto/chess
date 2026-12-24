import os
import tempfile
import unittest
from unittest import mock

from blab import aiwriter, notes

FINDING = {
    "category": "hung_piece",
    "fen": "r1bq1b1r/pppp2pp/2nk4/4pQ2/2B1n3/1P6/PBPP1PPP/RN2K1NR b KQ - 0 8",
    "your_move_uci": "c6b4",
    "best_move_uci": "e4c5",
    "pv_uci": "e4c5 d2d4",
    "reply_uci": "f5e4 d8e8",
    "eval_before_cp": "-357",
    "eval_after_cp": "-797",
}


class AIWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "BLAB_AI_PROVIDER")}
        env["BLAB_HOME"] = self.tmp.name
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        aiwriter._retry_at.clear()
        self.addCleanup(aiwriter._retry_at.clear)

    def test_plain_note_without_a_provider(self) -> None:
        self.assertEqual(aiwriter.coach(FINDING), (notes.note(FINDING), "template"))

    def test_available_reflects_key(self) -> None:
        self.assertFalse(aiwriter.available("anthropic"))
        os.environ["ANTHROPIC_API_KEY"] = "test"
        self.assertTrue(aiwriter.available("anthropic"))
        self.assertFalse(aiwriter.available("something-else"))

    def test_result_is_cached_under_home(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = "test"
        with mock.patch.object(aiwriter, "_anthropic", return_value="Grounded note.") as call:
            self.assertEqual(aiwriter.coach(FINDING), ("Grounded note.", "ai"))
            self.assertEqual(aiwriter.coach(FINDING), ("Grounded note.", "ai"))
        self.assertEqual(call.call_count, 1)
        self.assertEqual(len(os.listdir(os.path.join(self.tmp.name, "ai_cache"))), 1)
        del os.environ["ANTHROPIC_API_KEY"]
        self.assertEqual(aiwriter.coach(FINDING)[1], "ai")

    def test_failed_provider_is_left_alone_for_a_while(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = "test"
        other = dict(FINDING, eval_after_cp="-300")
        with mock.patch.object(aiwriter, "_anthropic", side_effect=TimeoutError) as call:
            self.assertEqual(aiwriter.coach(FINDING)[1], "template")
            self.assertEqual(aiwriter.coach(other)[1], "template")
            self.assertEqual(call.call_count, 1)
            self.assertFalse(aiwriter.available())
            later = aiwriter.time.monotonic() + aiwriter.RETRY_AFTER_SECONDS + 1
            with mock.patch.object(aiwriter.time, "monotonic", return_value=later):
                aiwriter.coach(FINDING)
            self.assertEqual(call.call_count, 2)

    def test_refusal_only_blocks_that_note(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = "test"
        with mock.patch.object(aiwriter, "_anthropic", return_value=None) as call:
            aiwriter.coach(FINDING)
            aiwriter.coach(FINDING)
        self.assertEqual(call.call_count, 1)
        self.assertTrue(aiwriter.available())

    def test_unwritable_cache_does_not_lose_the_note(self) -> None:
        blocker = os.path.join(self.tmp.name, "file")
        open(blocker, "w", encoding="utf-8").close()
        os.environ.update(ANTHROPIC_API_KEY="test", BLAB_HOME=blocker)
        with mock.patch.object(aiwriter, "_anthropic", return_value="Note."):
            self.assertEqual(aiwriter.coach(FINDING), ("Note.", "ai"))

    def test_prompt_is_grounded(self) -> None:
        prompt = aiwriter.facts_to_prompt(FINDING)
        self.assertIn("wins your knight on e4", prompt)
        self.assertIn("only these facts", prompt)
        self.assertNotIn("r1bq1b1r", prompt)  # the position itself is never sent
        self.assertNotIn("-797", prompt)
        self.assertIn("ONLY the facts", aiwriter.SYSTEM)


if __name__ == "__main__":
    unittest.main()
