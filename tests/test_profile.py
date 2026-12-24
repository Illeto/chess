import unittest

from blab.profile import build_error_profile, format_profile_lines


def row(category, win_loss, **extra):
    return {"category": category, "win_loss": win_loss, "url": "g1", **extra}


class ProfileTests(unittest.TestCase):
    def test_ranks_by_winning_chances_lost(self) -> None:
        profile = build_error_profile(
            [
                row("hung_piece", "30.0", phase="opening", motifs="hangingPiece"),
                row("hung_piece", 20.0, url="g2", phase="opening"),
                row("allowed_fork", 40.0, phase="middlegame", motifs="fork, pin"),
            ],
            games=2,
        )
        self.assertEqual([g["category"] for g in profile], ["hung_piece", "allowed_fork"])
        first = profile[0]
        self.assertEqual((first["count"], first["games_affected"]), (2, 2))
        self.assertEqual((first["win_loss"], first["avg_win_loss"], first["per_game"]), (50.0, 25.0, 25.0))
        self.assertAlmostEqual(first["share"], 50 / 90)
        self.assertEqual(first["phases"], [("opening", 2)])
        self.assertEqual(profile[1]["motifs"], [("fork", 1), ("pin", 1)])

    def test_small_slips_do_not_count_but_missed_mates_do(self) -> None:
        profile = build_error_profile([row("hung_piece", 9.9), row("missed_mate", 0.0)])
        self.assertEqual([g["category"] for g in profile], ["missed_mate"])
        self.assertEqual(profile[0]["share"], 0.0)

    def test_quiet_mistakes_come_last(self) -> None:
        profile = build_error_profile([row("positional_other", 90), row("dropped_pawn", 11)])
        self.assertEqual([g["category"] for g in profile], ["dropped_pawn", "positional_other"])

    def test_examples_are_the_worst_three(self) -> None:
        rows = [row("hung_piece", loss, id=loss) for loss in (12, 50, 20, 30)]
        examples = build_error_profile(rows)[0]["examples"]
        self.assertEqual([e["id"] for e in examples], [50, 30, 20])

    def test_report_lines(self) -> None:
        text = "\n".join(format_profile_lines(build_error_profile([row("hung_piece", 30, phase="opening")])))
        self.assertIn("**Left a piece hanging**: once in 1 game, 100% of the winning chances", text)
        self.assertEqual(format_profile_lines([]), [])


if __name__ == "__main__":
    unittest.main()
