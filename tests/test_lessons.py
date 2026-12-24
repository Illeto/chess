import unittest

from blab import lessons
from blab.models import CATEGORIES, CATEGORY_LABELS


class LessonTests(unittest.TestCase):
    def test_every_category_is_explained(self) -> None:
        self.assertEqual(set(lessons.CATEGORY_CONCEPTS), set(CATEGORIES))
        for category, text in lessons.CATEGORY_CONCEPTS.items():
            with self.subTest(category=category):
                self.assertEqual(set(text), {"what", "why", "fix", "habit"})
                self.assertTrue(all(part.strip() for part in text.values()))
                self.assertLessEqual(len(text["habit"]), 60)

    def test_beginner_language(self) -> None:
        for text in lessons.CATEGORY_CONCEPTS.values():
            joined = " ".join(text.values()).lower()
            for word in ("centipawn", "eval", "engine", "luft", "en prise", "tempo", "prophyla"):
                self.assertNotIn(word, joined)

    def test_unknown_category_falls_back(self) -> None:
        self.assertEqual(lessons.concept("nonsense")["label"], CATEGORY_LABELS["positional_other"])
        self.assertEqual(lessons.concept("hung_piece")["label"], "Left a piece hanging")


if __name__ == "__main__":
    unittest.main()
