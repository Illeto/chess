"""Fetching and loading games. No test here touches the network."""

import http.client
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

from blab import sources
from blab.errors import UserFacingError

FIXTURE = Path(__file__).parent / "fixtures" / "sample_games.pgn"


def pgn(white="Hero", black="Rival", moves="1. e4 e5 2. Nf3 Nc6", result="1-0", **headers):
    tags = {"Event": "Test", "White": white, "Black": black, "Result": result, **headers}
    lines = "".join(f'[{key} "{value}"]\n' for key, value in tags.items())
    return f"{lines}\n{moves} {result}\n\n"


def chesscom_game(number, end_time, time_class="rapid", rules="chess", **headers):
    return {
        "url": f"https://www.chess.com/game/live/{number}",
        "pgn": pgn(Link=f"https://www.chess.com/game/live/other-{number}", **headers),
        "end_time": end_time,
        "time_class": time_class,
        "rules": rules,
        "white": {"username": "Hero", "rating": 800, "result": "win"},
        "black": {"username": "Rival", "rating": 810, "result": "resigned"},
    }


def lichess_game(number, minute, **headers):
    return pgn(
        Site=f"https://lichess.org/game/abcd{number:04d}",
        UTCDate="2026.05.01",
        UTCTime=f"10:{minute:02d}:00",
        **{"TimeControl": "600+0", "WhiteElo": "900", "BlackElo": "?", "ECO": "C44",
           "Opening": "King's Pawn", "Termination": "Time forfeit", **headers},
    )


class FakeWeb:
    """Answers by address prefix and remembers what was asked."""

    def __init__(self, answers):
        self.answers = answers
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        best = max(
            (key for key in self.answers if request.full_url.startswith(key)),
            key=len,
            default=None,
        )
        answer = self.answers.get(best, 404)
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "", {}, io.BytesIO())
        if isinstance(answer, Exception):
            raise answer
        body = answer if isinstance(answer, str) else json.dumps(answer)
        return io.BytesIO(body.encode("utf-8"))

    @property
    def urls(self):
        return [request.full_url for request in self.requests]


PLAYER = "https://api.chess.com/pub/player/hero"
MONTH = PLAYER + "/games/2026/{:02d}"


class CheckPlayerTests(unittest.TestCase):
    def test_a_name_is_checked_with_one_small_request(self) -> None:
        web = FakeWeb({PLAYER: {"username": "hero"}, PLAYER + "x": {"status": "closed"}})
        with mock.patch.object(sources, "urlopen", web):
            sources.check_player("chesscom", "Hero")
            self.assertEqual(web.urls, [PLAYER])
            with self.assertRaisesRegex(UserFacingError, "no Chess.com player called 'typo'"):
                sources.check_player("chesscom", "typo")
            with self.assertRaisesRegex(UserFacingError, "closed"):
                sources.check_player("chesscom", "herox")
            with self.assertRaisesRegex(UserFacingError, "no Lichess player"):
                sources.check_player("lichess", "typo")

    def test_a_name_in_a_file(self) -> None:
        text = pgn() + pgn(white="Third")
        sources.check_player("pgn", "hero", text)
        with self.assertRaisesRegex(UserFacingError, "No games by 'typo'.*by: Rival, Hero, Third"):
            sources.check_player("pgn", "typo", text)


class ChesscomTests(unittest.TestCase):
    def fetch(self, answers, *args, **kwargs):
        self.web = FakeWeb(answers)
        with mock.patch.object(sources, "urlopen", self.web):
            return sources.fetch_games("chesscom", *args, **kwargs)

    def site(self):
        return {
            PLAYER + "/games/archives": {"archives": [MONTH.format(m) for m in (3, 4, 5)]},
            MONTH.format(3): {"games": [chesscom_game(1, 100), chesscom_game(2, 200)]},
            MONTH.format(4): {
                "games": [
                    chesscom_game(3, 300),
                    chesscom_game(4, 400, rules="chess960"),
                    chesscom_game(5, 500, time_class="blitz"),
                ]
            },
            MONTH.format(5): {"games": [chesscom_game(6, 600), chesscom_game(7, 700, rules="threecheck")]},
        }

    def numbers(self, result):
        return [int(s.raw_game["url"].rsplit("/", 1)[1]) for s in result.sources]

    def test_newest_games_without_variants_and_no_needless_requests(self):
        result = self.fetch(self.site(), "hero", 3)
        self.assertEqual(self.numbers(result), [6, 5, 3])
        self.assertEqual(result.skipped_variants, 2)
        self.assertEqual(result.display_name, "Hero")
        self.assertNotIn(MONTH.format(3), self.web.urls)

    def test_known_games_fill_the_window(self):
        known = {"https://www.chess.com/game/live/5", "https://www.chess.com/game/live/3"}
        result = self.fetch(self.site(), "hero", 3, skip_keys=known)
        self.assertEqual(self.numbers(result), [6])  # not the older games 1 and 2
        self.assertEqual(result.already_known, 2)
        everything = known | {"https://www.chess.com/game/live/6"}
        self.assertEqual(self.fetch(self.site(), "hero", 3, skip_keys=everything).sources, [])

    def test_filters(self):
        self.assertEqual(self.numbers(self.fetch(self.site(), "hero", None)), [6, 5, 3, 2, 1])
        self.assertEqual(self.numbers(self.fetch(self.site(), "hero", 9, time_class="blitz")), [5])
        self.assertEqual(self.numbers(self.fetch(self.site(), "hero", 9, months=2)), [6, 5, 3])
        got = self.fetch(self.site(), "hero", 9, since="2026-3", until="2026-04")
        self.assertEqual(self.numbers(got), [5, 3, 2, 1])
        got = self.fetch(self.site(), "hero", 2, newest_first=False)
        self.assertEqual(self.numbers(got), [1, 2])

    def test_link_header_matches_the_site_so_exports_are_recognised(self):
        source = self.fetch(self.site(), "hero", 1).sources[0]
        self.assertEqual(source.game.headers["Link"], source.raw_game["url"])
        for exported in (str(source.game), source.raw_game["pgn"]):
            reloaded = sources.load_pgn(exported, "hero").sources[0]
            self.assertEqual(sources.game_key(reloaded), sources.game_key(source))

    def test_opening_name_from_address(self):
        site = self.site()
        url = "https://www.chess.com/openings/Four-Knights-Game-Glek-Variation-4...Bc5-5.Bg2"
        site[MONTH.format(5)] = {"games": [chesscom_game(8, 800, ECOUrl=url)]}
        source = self.fetch(site, "hero", 1).sources[0]
        self.assertEqual(source.game.headers["Opening"], "Four Knights Game Glek Variation")

    def test_only_the_username_is_sent(self):
        self.fetch(self.site(), "hero", 1)
        for request in self.web.requests:
            self.assertEqual(set(request.headers), {"User-agent", "Accept"})
            self.assertEqual(request.headers["User-agent"], sources.USER_AGENT)

    def assertFails(self, words, answers, *args, **kwargs):
        with self.assertRaises(UserFacingError) as caught:
            self.fetch(answers, *args, **kwargs)
        self.assertIn(words, str(caught.exception))
        self.assertNotIn("http", str(caught.exception))

    def test_friendly_errors(self):
        archives = PLAYER + "/games/archives"
        self.assertFails("no Chess.com player called 'hero'", {}, "hero", 5)
        self.assertFails("closed", {archives: 410}, "hero", 5)
        self.assertFails("Wait a minute", {archives: 429}, "hero", 5)
        self.assertFails("having trouble", {archives: 503}, "hero", 5)
        self.assertFails("makes no sense", {archives: "<html>"}, "hero", 5)
        for error in (urllib.error.URLError("x"), TimeoutError(), http.client.IncompleteRead(b"")):
            self.assertFails("internet connection", {archives: error}, "hero", 5)
        self.assertFails(
            "closed", {archives: {"archives": []}, PLAYER: {"status": "closed"}}, "hero", 5
        )

    def test_no_games_suggests_a_wider_filter(self):
        self.assertFails("any time control", self.site(), "hero", 5, time_class="bullet")
        self.assertFails("look further back", self.site(), "hero", 5, until="2020-01")
        empty = {PLAYER + "/games/archives": {"archives": []}, PLAYER: {"status": "basic"}}
        self.assertFails("load a PGN", empty, "hero", 5)

    def test_bad_input_is_refused_before_any_request(self):
        for kwargs in ({"since": "May"}, {"time_class": "hyper"}, {"max_games": 0}):
            with self.subTest(kwargs):
                args = {"username": "hero", "max_games": 5, **kwargs}
                with self.assertRaises(UserFacingError):
                    self.fetch(self.site(), **args)
                self.assertEqual(self.web.requests, [])


class LichessTests(unittest.TestCase):
    GAMES = "https://lichess.org/api/games/user/hero"

    def fetch(self, answer, *args, **kwargs):
        self.web = FakeWeb({self.GAMES: answer, "https://lichess.org/api/user/hero": kwargs.pop("user", {})})
        with mock.patch.object(sources, "urlopen", self.web):
            return sources.fetch_games("lichess", *args, **kwargs)

    def params(self, index=0):
        query = urllib.parse.urlsplit(self.web.urls[index]).query
        return {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}

    def test_same_shape_as_chesscom(self):
        source = self.fetch(lichess_game(1, 5), "hero", 1).sources[0]
        raw = source.raw_game
        self.assertEqual(raw["url"], "https://lichess.org/abcd0001")
        self.assertEqual(sources.game_key(source), raw["url"])
        self.assertEqual(raw["time_class"], "rapid")
        self.assertEqual(raw["end_time"], 1777629900)
        self.assertEqual(raw["white"], {"username": "Hero", "rating": 900, "result": "win"})
        self.assertEqual(raw["black"], {"username": "Rival", "result": "timeout"})
        self.assertEqual(source.game.headers["Link"], raw["url"])
        self.assertEqual(source.site, "lichess")

    def test_request(self):
        self.fetch(lichess_game(1, 5), "hero", 7, time_class="daily", since="2026-01", until="2026-02")
        params = self.params()
        self.assertEqual(params["perfType"], "correspondence")
        self.assertEqual((params["max"], params["clocks"], params["opening"]), ("7", "true", "true"))
        self.assertEqual((params["since"], params["until"]), ("1767225600000", "1772323199999"))
        self.assertEqual(self.web.requests[0].headers["Accept"], "application/x-chess-pgn")
        self.fetch(lichess_game(1, 5), "hero", 7)
        self.assertNotIn("chess960", self.params()["perfType"])

    def test_custom_positions_do_not_use_up_the_window(self):
        def answer(request):
            if "until=" in request.full_url:
                return lichess_game(3, 1)
            return lichess_game(1, 9) + lichess_game(2, 8, Variant="From Position")

        result = self.fetch(answer, "hero", 2)
        self.assertEqual([s.raw_game["url"][-1] for s in result.sources], ["1", "3"])
        self.assertEqual(result.skipped_variants, 1)
        self.assertEqual(self.params(1)["until"], str(1777630080 * 1000 - 1))

    def test_known_games(self):
        text = lichess_game(1, 9) + lichess_game(2, 8)
        result = self.fetch(text, "hero", 2, skip_keys={"https://lichess.org/abcd0002"})
        self.assertEqual((len(result.sources), result.already_known), (1, 1))

    def test_closed_account_and_no_games(self):
        with self.assertRaisesRegex(UserFacingError, "closed"):
            self.fetch("", "hero", 2, user={"disabled": True})
        with self.assertRaisesRegex(UserFacingError, "no blitz games on Lichess"):
            self.fetch("", "hero", 2, time_class="blitz")


class PgnTests(unittest.TestCase):
    def test_fixture_and_text_agree(self):
        from_path = sources.load_pgn(FIXTURE, "SAMPLE_player")
        from_text = sources.load_pgn(FIXTURE.read_text(encoding="utf-8"), "sample_player")
        self.assertTrue(from_path.sources)
        self.assertEqual(from_path.display_name, "sample_player")
        self.assertEqual(
            [sources.game_key(s) for s in from_path.sources],
            [sources.game_key(s) for s in from_text.sources],
        )
        self.assertEqual({s.site for s in from_path.sources}, {"pgn"})

    def test_encodings(self):
        text = pgn(white="Hero", black="Jos\u00e9 M\u00fcller")
        for encoding in ("utf-8", "utf-8-sig", "cp1252", "utf-16"):
            with self.subTest(encoding), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "games.pgn"
                path.write_bytes(text.encode(encoding))
                game = sources.load_pgn(str(path), "hero").sources[0].game
                self.assertEqual(game.headers["Black"], "Jos\u00e9 M\u00fcller")

    def test_variants_and_empty_games_are_left_out(self):
        text = pgn() + pgn(Variant="Chess960") + pgn(moves="") + pgn(Variant="Standard", Date="2026.01.02")
        result = sources.load_pgn(text, "hero")
        self.assertEqual((len(result.sources), result.skipped_variants), (2, 1))

    def test_errors(self):
        cases = {
            "does not exist": "nowhere.pgn",
            "is empty": "  \n",
            "no chess games": "hello\nworld",
            "Rival": pgn(white="Someone"),
            "variants": pgn(Variant="Atomic"),
        }
        for words, value in cases.items():
            with self.subTest(words), self.assertRaisesRegex(UserFacingError, words):
                sources.load_pgn(value, "hero")
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(UserFacingError):
            sources.load_pgn(folder, "hero")


class HelperTests(unittest.TestCase):
    def test_usernames(self):
        good = {
            ("chesscom", " Hero_1 "): "Hero_1",
            ("chesscom", "https://www.chess.com/member/Hero"): "Hero",
            ("lichess", "https://lichess.org/@/Hero/perf/blitz"): "Hero",
            ("lichess", "@Hero"): "Hero",
            ("pgn", "Hero, Harry"): "Hero, Harry",
        }
        for (site, name), expected in good.items():
            self.assertEqual(sources.validate_username(site, name), expected)
        for name in ("", "bad name", "a@b.com", "x/../y z", "\u00e9mile", "../etc"):
            with self.subTest(name), self.assertRaises(UserFacingError):
                sources.validate_username("chesscom", name)
        with self.assertRaises(UserFacingError):
            sources.validate_username("fics", "hero")

    def test_game_addresses(self):
        same = "https://lichess.org/abcd1234"
        cases = {
            "https://lichess.org/abcd1234": same,
            "https://lichess.org/abcd1234/black#12": same,
            "https://lichess.org/abcd1234wxyz": same,
            "http://lichess.org/game/export/abcd1234": same,
            "https://lichess.org/analysis": "",
            "https://lichess.org/training/abcde": "",
            "https://www.chess.com/live/game/12?username=x": "https://www.chess.com/game/live/12",
            "https://www.chess.com/": "",
            "Chess.com": "",
            "javascript:alert(1)": "",
            "http://[bad": "",
        }
        for value, expected in cases.items():
            self.assertEqual(sources._game_url(value), expected, value)

    def test_game_key_without_an_address(self):
        def key(**kwargs):
            return sources.game_key(sources.load_pgn(pgn(**kwargs), "hero").sources[0])

        self.assertEqual(key(Event="A"), key(Event="B"))
        self.assertNotEqual(key(), key(moves="1. e4 e5"))
        self.assertNotEqual(key(), key(black="Other"))

    def test_time_class(self):
        self.assertEqual(sources._time_class("600", "", ""), "rapid")
        self.assertEqual(sources._time_class("300+5", "", ""), "blitz")
        self.assertEqual(sources._time_class("300+5", "", "https://lichess.org/x"), "rapid")
        self.assertEqual(sources._time_class("60", "", ""), "bullet")
        self.assertEqual(sources._time_class("1/86400", "", ""), "daily")
        self.assertEqual(sources._time_class("-", "Rated Correspondence game", ""), "daily")
        self.assertEqual(sources._time_class("?", "", ""), "")


if __name__ == "__main__":
    unittest.main()
