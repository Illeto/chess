# Blunder Lab

Blunder Lab turns your own chess games into a few minutes of practice a day.

It fetches your recent games from **Chess.com** or **Lichess**, finds the moves that cost you
the most, explains each one in plain words, and lets you replay those positions until you
find the better move. Everything runs on your own computer. There is no account, and it is free.

![Today's practice](docs/images/today.png)

## Start

1. **Download:** [get the ZIP file](https://github.com/Illeto/chess/archive/refs/heads/main.zip)
   and unzip it (on Windows: right-click it, then **Extract All**).
2. **Open it:** in the unzipped folder, double-click
   - **Windows:** `Start Blunder Lab.bat`
   - **Mac:** `Start Blunder Lab.command`
   - **Linux:** run `./start-blunder-lab.sh` in a terminal
3. **Type your username** on the page that opens in your browser.

The first start needs the internet and takes a few minutes: it installs a small tool
([uv](https://docs.astral.sh/uv/)) that brings Python, then downloads the
[Stockfish](https://stockfishchess.org/) chess engine, then checks your last 25 games.
Later starts take seconds.

Keep the small text window open while you use Blunder Lab. Close it to stop.

### If your computer asks whether you trust it

The start files are not signed, so your system may warn you the first time.

- **Mac:** close the warning, open **System Settings → Privacy & Security**, scroll down and
  click **Open Anyway**. On older versions of macOS, right-click the file and choose **Open**.
- **Windows:** click **More info**, then **Run anyway**.

## What you get

- **Today:** ten positions, mostly from your own games. The ones you miss come back after a few
  days, until you know them.
- **Weaknesses:** what kind of mistake costs you most, such as pieces left hanging or missed
  checkmates, with one habit to practise for each.
- **Games:** each game with its big mistakes, what went wrong and a better move.
- **Winning positions that got away:** play them again from the turning point, against the
  computer.
- **Opening mistakes you repeat:** the same wrong move in the same position, found across
  your games.
- **Progress:** whether you are making fewer big mistakes, and which positions you now know.

![A practice position, explained](docs/images/practice.png)

Moves are judged by Stockfish, so any good move counts, not only the engine's favourite.

## Your data

Your games, practice history and the engine are kept in one folder on your computer:
`.blunder_lab` in your home folder. Blunder Lab only contacts the internet to fetch games, the
engine, more puzzles, or its own parts on the first start. To move to another computer, copy
that folder. To remove everything, delete that folder and the one you unzipped.

To **update** Blunder Lab, download the ZIP again. Your data stays where it is.

## If something goes wrong

| What you see | What to do |
|---|---|
| "Could not reach Chess.com" | Check your internet connection. If the site is busy, wait a minute. |
| No games found | Check the spelling of your username, and that you chose the right site. |
| The browser did not open | Copy the address from the text window (such as `http://127.0.0.1:8000`) into your browser. |
| The engine does not work | Open **Settings** and install it again. |
| "Some files are missing here" | You opened the file inside the ZIP. Unzip it first. |

Still stuck? [Open an issue](https://github.com/Illeto/chess/issues) and paste the text from the
small window.

---

## Using it from a terminal

You need Python 3.10 or newer.

```bash
python3 -m pip install -r requirements.txt -r requirements-web.txt
python3 blunder_lab.py install-engine
python3 blunder_lab.py
```

The last line opens the app in your browser. These do the same work without it:

```bash
python3 blunder_lab.py analyze --username your-username
python3 blunder_lab.py analyze --username your-username --site lichess --max-games 50
python3 blunder_lab.py analyze --username your-username --pgn my_games.pgn
python3 blunder_lab.py solve
```

`analyze` stores the games in the same library as the app, and also writes a folder with
`report.md`, `blunders.csv`, `puzzles.csv`, `puzzles.pgn` and `raw_games.pgn`. `solve` is
today's practice in the terminal: type a move (`Nf3` or `g1f3`), `hint`, `show`, `skip` or
`quit`. Add `--help` to any command for its options.

Already have Stockfish? Skip `install-engine`: it is found on your `PATH`. To choose one, set
`STOCKFISH_EXECUTABLE`, or use `analyze --engine /path/to/stockfish`.

### Optional extras

- **More puzzles.** About 11,000 Lichess puzzles are included. For many more, use **Settings**,
  or install `requirements-lessons.txt` and run `python3 blunder_lab.py install-puzzles`
  (a download of about 300 MB).
- **Notes rewritten by an AI model.** The built-in explanations need nothing. To have a model
  rephrase them, install `requirements-ai.txt` and set `ANTHROPIC_API_KEY`, or set
  `BLAB_AI_PROVIDER=ollama` to use a local [Ollama](https://ollama.com/). The model only gets
  facts the engine has checked. With an Anthropic key, those facts are sent to Anthropic.
- **Another data folder:** set `BLAB_HOME`.

### Working on the code

```bash
python3 -m unittest discover
```

[docs/design-v2.md](docs/design-v2.md) explains how it is built and [docs/api.md](docs/api.md)
describes the local API. `tests/e2e/run.cjs` walks through the whole app in a real browser.

## Licence and thanks

Blunder Lab is free software under the [GPL, version 3 or later](LICENSE). It stands on
Stockfish, python-chess, cm-chessboard and the Lichess puzzle database; see
[THIRD_PARTY.md](THIRD_PARTY.md). It is not affiliated with Chess.com or Lichess.
