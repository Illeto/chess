# Third-party work

Blunder Lab is free software under the GNU General Public License, version 3 or (at your
option) any later version; see `LICENSE`. It builds on the work below.

## Included in this repository

| What | Where | Licence |
|---|---|---|
| [cm-chessboard](https://github.com/shaack/cm-chessboard) 8.12.12, by Stefan Haack | `web/static/vendor/cm-chessboard/` | MIT |
| "Standard" chess pieces by Colin M.L. Burnett (Cburnett), [from Wikimedia Commons](https://commons.wikimedia.org/wiki/Category:SVG_chess_pieces/Standard) | `web/static/vendor/cm-chessboard/assets/pieces/standard.svg` | [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) |
| [Schibsted Grotesk](https://github.com/schibsted/schibsted-grotesk) typeface, by the Schibsted-Grotesk Project Authors | `web/static/fonts/` | [SIL OFL 1.1](https://openfontlicense.org/) |
| A selection of [Lichess puzzles](https://database.lichess.org/#puzzles), with the opponent's first move already played | `blab/pack/starter.tsv.gz` | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) (public domain) |

## Downloaded or installed separately

| What | When | Licence |
|---|---|---|
| [Stockfish](https://stockfishchess.org/) | when you install the engine; an unmodified official build, run as a separate program | GPL-3.0 |
| [python-chess](https://github.com/niklasf/python-chess) | always | GPL-3.0-or-later |
| [Flask](https://flask.palletsprojects.com/) | always | BSD-3-Clause |
| [python-zstandard](https://github.com/indygreg/python-zstandard) | for the larger puzzle download | BSD-3-Clause |
| [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) | only if you add AI coaching notes | MIT |
| [The full Lichess puzzle database](https://database.lichess.org/#puzzles) | only if you ask for more puzzles | CC0 1.0 |

Games come from the public [Chess.com](https://www.chess.com/news/view/published-data-api) and
[Lichess](https://lichess.org/api) APIs. Blunder Lab is not affiliated with either site.
