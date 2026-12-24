"""Find, download and sanity-check a Stockfish binary.

The release is pinned (tag + SHA-256) because Stockfish renames its download files
between releases, which would otherwise break installs without any change here. To
move to a new release: update ``STOCKFISH_TAG`` and every entry in ``ASSETS``.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from blab import paths
from blab.errors import UserFacingError

USER_AGENT = "chess-blunder-lab/1.0 (local personal analysis tool)"
STOCKFISH_TAG = "sf_19"
DOWNLOAD_URL = (
    "https://github.com/official-stockfish/Stockfish/releases/download/{tag}/{asset}"
)
# (sys.platform family, arm?) -> (file name, SHA-256). "universal" builds pick the
# right CPU features at run time, so older machines are covered too.
_MACOS = (
    "stockfish-macos-universal.tar.gz",
    "a1f0e3bcc5a6927a11fe6fc8e54a779754645f3c2bae2cf13420fd1957adaa77",
)
ASSETS = {
    ("darwin", False): _MACOS,
    ("darwin", True): _MACOS,
    ("linux", False): (
        "stockfish-linux-x86-64-universal.tar.gz",
        "9defc0d4e55d49c65a6d042f3e571a39fcea499ade6dbe741b53b8c65e03611f",
    ),
    ("linux", True): (
        "stockfish-linux-arm64-universal.tar.gz",
        "fe26cfd1d9db4c8af3d21e24d9ff34cacb31c1f940085a7583da11796f2bac01",
    ),
    ("win32", False): (
        "stockfish-windows-x86-64-universal.zip",
        "3c8bf1f9ea66a09350a40df4f632288285ac206d99f33ab5842c408fc30b48a7",
    ),
    ("win32", True): (
        "stockfish-windows-arm64-universal.zip",
        "8372ad3f0d7276deb2c70f801f541ec7db463219fc6d9c7592864e542aa4f401",
    ),
}

ProgressFn = Callable[[int, int], None]


# ---------- finding an engine ----------

def resolve_engine(explicit: Optional[Path] = None) -> Path:
    """--engine, then $STOCKFISH_EXECUTABLE, then our own install, then PATH.

    Our own comes before PATH so that installing it from the app helps when the other one
    does not work.
    """
    if explicit:
        engine = Path(explicit).expanduser().resolve()
        if not engine.exists():
            raise UserFacingError(f"Engine path does not exist: {engine}")
        return engine

    env_path = os.environ.get("STOCKFISH_EXECUTABLE")
    if env_path:
        engine = Path(env_path).expanduser().resolve()
        if engine.exists():
            return engine

    for root in local_engine_roots():
        local = find_local_engine(root)
        if local:
            return local.resolve()

    which = shutil.which("stockfish")
    if which:
        return Path(which).resolve()

    raise UserFacingError(
        "The Stockfish chess engine is not installed yet. Install it with:\n"
        "  blunder-lab install-engine      (or: python3 blunder_lab.py install-engine)\n"
        "or use the 'Set up chess engine' button in the app."
    )


def local_engine_roots() -> List[Path]:
    roots = [paths.engine_dir()]
    roots += [p for p in paths.legacy_dirs("engines/stockfish") if p not in roots]
    return roots


def binary_name() -> str:
    return "stockfish.exe" if sys.platform == "win32" else "stockfish"


def find_local_engine(root: Path) -> Optional[Path]:
    direct = root / binary_name()
    if direct.is_file() and os.access(direct, os.X_OK):
        return direct
    if not root.exists():
        return None
    return choose_engine_binary(root)


def choose_engine_binary(root: Path) -> Optional[Path]:
    """The engine executable inside an extracted Stockfish archive."""
    skip = {".txt", ".md", ".nnue", ".json", ".tar", ".gz", ".zip", ".cff", ".sh", ".part"}
    candidates: List[Path] = []
    for path in root.rglob("*"):
        name = path.name.lower()
        suffix = path.suffix.lower()
        if not path.is_file() or "stockfish" not in name or suffix in skip:
            continue
        if sys.platform == "win32" and suffix != ".exe":
            continue
        candidates.append(path)
    if not candidates:
        return None
    chosen = min(candidates, key=lambda p: (len(p.parts), str(p)))
    chosen.chmod(chosen.stat().st_mode | 0o755)
    return chosen


def stockfish_asset() -> Tuple[str, str]:
    """(file name, sha256) of the pinned download for this computer."""
    machine = platform.machine().lower()
    arm = machine in {"arm64", "aarch64"}
    system = "linux" if sys.platform.startswith("linux") else sys.platform
    asset = ASSETS.get((system, arm))
    if asset is None or not (arm or machine in {"x86_64", "amd64"}):
        raise UserFacingError(
            f"No ready-made Stockfish for this computer ({sys.platform}/{machine}). "
            "Install Stockfish yourself and pass --engine /path/to/stockfish."
        )
    return asset


# ---------- installing ----------

def install(
    dest: Optional[Path] = None,
    force: bool = False,
    progress_cb: Optional[ProgressFn] = None,
) -> Path:
    """Install the pinned Stockfish into ``dest``. Returns the binary's path.

    Work happens in a temporary sibling folder that only replaces ``dest`` once the
    engine has answered UCI, so a failed download can always simply be retried.
    """
    dest = Path(dest or paths.engine_dir()).expanduser().resolve()
    if not force:
        existing = find_local_engine(dest)
        if existing and _responds(existing):
            return existing
    if dest.exists() and any(dest.iterdir()) and not _looks_like_engine_dir(dest):
        raise UserFacingError(
            f"{dest} already has other files in it; choose an empty --dest folder."
        )

    asset, digest = stockfish_asset()
    url = DOWNLOAD_URL.format(tag=STOCKFISH_TAG, asset=asset)
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".stockfish-", dir=str(dest.parent)))
    try:
        archive_path = work / asset
        download_file(url, archive_path, progress_cb)
        if _sha256(archive_path) != digest:
            raise UserFacingError(
                "The Stockfish download was incomplete or damaged. Please try again."
            )
        extract_dir = work / "extracted"
        extract_dir.mkdir()
        if archive_path.suffix == ".zip":
            with zipfile.ZipFile(archive_path) as zf:
                safe_extract_zip(zf, extract_dir)
        else:
            with tarfile.open(archive_path) as tf:
                safe_extract_tar(tf, extract_dir)
        binary = choose_engine_binary(extract_dir)
        if not binary:
            raise UserFacingError(f"Could not find a Stockfish binary in {asset}.")

        ready = work / "ready"
        ready.mkdir()
        engine = ready / binary_name()
        shutil.move(str(binary), str(engine))
        licence = next(extract_dir.rglob("Copying.txt"), None)
        if licence:
            shutil.copy2(licence, ready / "Copying.txt")
        engine.chmod(engine.stat().st_mode | 0o755)
        remove_quarantine(engine)
        test_uci_engine(engine)
        (ready / "ENGINE.txt").write_text(
            f"Stockfish release: {STOCKFISH_TAG}\nAsset: {asset}\nSource: {url}\n",
            encoding="utf-8",
        )
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(ready, dest)
    except OSError as exc:
        raise UserFacingError(f"Could not install Stockfish: {exc}") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return dest / binary_name()


def _looks_like_engine_dir(dest: Path) -> bool:
    return any("stockfish" in p.name.lower() or p.name in {"ENGINE.txt", "extracted"}
               for p in dest.iterdir())


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_file(
    url: str, output_path: Path, progress_cb: Optional[ProgressFn] = None
) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            with output_path.open("wb") as handle:
                while True:
                    chunk = response.read(1 << 18)
                    if not chunk:
                        break
                    handle.write(chunk)
                    done += len(chunk)
                    if progress_cb:
                        progress_cb(done, total)
    except urllib.error.HTTPError as exc:
        raise UserFacingError(f"Download failed (HTTP {exc.code}): {url}") from exc
    except OSError as exc:  # URLError, timeouts, dropped connections
        reason = getattr(exc, "reason", exc)
        raise UserFacingError(
            f"Download failed: {reason}. Check your internet connection and try again."
        ) from exc


def test_uci_engine(engine: Path) -> None:
    try:
        proc = subprocess.run(
            [str(engine)],
            input="uci\nisready\nquit\n",
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UserFacingError(f"The engine at {engine} does not run here: {exc}") from exc
    if proc.returncode != 0 or "uciok" not in proc.stdout or "readyok" not in proc.stdout:
        raise UserFacingError(
            f"The engine at {engine} did not respond as a chess engine.\n"
            f"{(proc.stderr or proc.stdout).strip()[:500]}"
        )


def _responds(engine: Path) -> bool:
    try:
        test_uci_engine(engine)
        return True
    except UserFacingError:
        return False


def remove_quarantine(path: Path) -> None:
    if sys.platform != "darwin":
        return
    xattr = shutil.which("xattr")
    if xattr:
        subprocess.run(
            [xattr, "-dr", "com.apple.quarantine", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def safe_extract_tar(archive: tarfile.TarFile, dest: Path) -> None:
    dest = dest.resolve()
    for member in archive.getmembers():
        target = (dest / member.name).resolve()
        if not str(target).startswith(str(dest) + os.sep):
            raise UserFacingError(f"Refusing unsafe tar path: {member.name}")
        # A symlink member can redirect a later file write outside dest; the
        # name check above cannot see that. Stockfish archives are plain files.
        if member.issym() or member.islnk():
            raise UserFacingError(f"Refusing tar link member: {member.name}")
    if hasattr(tarfile, "data_filter"):
        try:
            archive.extractall(dest, filter="data")
        except tarfile.FilterError as exc:
            raise UserFacingError(f"Refusing unsafe tar member: {exc}") from exc
    else:
        archive.extractall(dest)


def safe_extract_zip(archive: zipfile.ZipFile, dest: Path) -> None:
    dest = dest.resolve()
    for member in archive.infolist():
        target = (dest / member.filename).resolve()
        if not str(target).startswith(str(dest) + os.sep):
            raise UserFacingError(f"Refusing unsafe zip path: {member.filename}")
    archive.extractall(dest)
