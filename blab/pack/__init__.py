"""The bundled starter pack: a small, evenly spread selection of Lichess puzzles (CC0).

``starter.tsv.gz`` is made by ``scripts/build_starter_pack.py``. It is stored column by
column (all ids, then all positions, ...) because that compresses clearly better than
row by row: line 1 is the format version, then one tab separated line per column.
"""

from __future__ import annotations

import gzip
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Iterator, List, Sequence, Tuple

PACK_FILE = Path(__file__).resolve().parent / "starter.tsv.gz"
FORMAT = "blunder-lab-pack-1"


@lru_cache(maxsize=1)
def fingerprint() -> str:
    """Short name for this exact pack, used to notice when an update brings a new one."""
    return f"{zlib.crc32(PACK_FILE.read_bytes()):08x}"


def read() -> Iterator[Tuple[str, str, str, int, str]]:
    """Yield (puzzle_id, fen, solution_uci, rating, themes)."""
    with gzip.open(PACK_FILE, "rt", encoding="ascii", newline="\n") as handle:
        header, *columns = handle.read().splitlines()
    if header != FORMAT or len(columns) != 5:
        raise ValueError(f"Not a Blunder Lab puzzle pack: {PACK_FILE}")
    ids, fens, solutions, ratings, themes = (column.split("\t") for column in columns)
    for row in zip(ids, fens, solutions, ratings, themes):
        yield row[0], f"{row[1]} 0 1", row[2], int(row[3]), row[4]


def write(path: Path, puzzles: Sequence[Tuple[str, str, str, int, str]]) -> int:
    """Write a pack and return its size in bytes. The same puzzles give the same file."""
    columns: List[List[str]] = [[], [], [], [], []]
    for puzzle_id, fen, solution, rating, themes in puzzles:
        position = " ".join(fen.split()[:4])  # the move counters are always "0 1"
        for column, value in zip(columns, (puzzle_id, position, solution, str(rating), themes)):
            column.append(value)
    text = "\n".join([FORMAT, *("\t".join(column) for column in columns)]) + "\n"
    data = gzip.compress(text.encode("ascii"), compresslevel=9, mtime=0)
    path.write_bytes(data)
    return len(data)
