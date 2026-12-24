import io
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from blab import engine_install as ei
from blab.errors import UserFacingError

GOOD = b"#!/bin/sh\necho uciok\necho readyok\n"


def fake_archive(script: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("stockfish/stockfish-linux-x86-64-universal")
        info.size, info.mode = len(script), 0o755
        archive.addfile(info, io.BytesIO(script))
    return buffer.getvalue()


@unittest.skipIf(sys.platform == "win32", "uses a shell script as the fake engine")
class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = Path(self.tmp.name) / "engines" / "stockfish"

    def install(self, payload, digest=None):
        def download(url, output_path, progress_cb=None):
            if isinstance(payload, Exception):
                raise payload
            output_path.write_bytes(payload)

        import hashlib

        if digest is None and not isinstance(payload, Exception):
            digest = hashlib.sha256(payload).hexdigest()
        with mock.patch.object(ei, "download_file", download), mock.patch.object(
            ei, "stockfish_asset", lambda: ("stockfish-x.tar.gz", digest)
        ):
            return ei.install(self.dest)

    def test_install_then_reuse(self) -> None:
        engine = self.install(fake_archive(GOOD))
        self.assertTrue(engine.exists())
        self.assertEqual(self.install(RuntimeError("must not download")), engine)

    def test_failed_download_can_be_retried(self) -> None:
        with self.assertRaises(UserFacingError):
            self.install(UserFacingError("offline"))
        self.assertFalse(self.dest.exists())
        self.assertEqual(os.listdir(self.dest.parent), [])
        self.assertTrue(self.install(fake_archive(GOOD)).exists())

    def test_damaged_download_is_refused(self) -> None:
        with self.assertRaisesRegex(UserFacingError, "damaged"):
            self.install(b"truncated", digest="0" * 64)

    def test_binary_that_does_not_run_is_not_installed(self) -> None:
        with self.assertRaises(UserFacingError):
            self.install(fake_archive(b"\x00not a program"))
        self.assertFalse(self.dest.exists())

    def test_broken_existing_install_is_replaced(self) -> None:
        self.dest.mkdir(parents=True)
        (self.dest / "stockfish").write_bytes(b"\x00broken")
        (self.dest / "stockfish").chmod(0o755)
        self.assertEqual(self.install(fake_archive(GOOD)).read_bytes(), GOOD)

    def test_unrelated_folder_is_left_alone(self) -> None:
        self.dest.mkdir(parents=True)
        (self.dest / "thesis.doc").write_text("precious")
        with self.assertRaises(UserFacingError):
            self.install(fake_archive(GOOD))
        self.assertTrue((self.dest / "thesis.doc").exists())


class ResolveTests(unittest.TestCase):
    def test_our_own_engine_comes_before_the_one_on_the_path(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            other = Path(home) / "other" / "stockfish"
            own = Path(home) / "engines" / "stockfish" / ei.binary_name()
            for path in (other, own):
                path.parent.mkdir(parents=True)
                path.write_bytes(GOOD)
                path.chmod(0o755)
            with mock.patch.dict(os.environ, {"BLAB_HOME": home}), mock.patch.object(
                ei.shutil, "which", return_value=str(other)
            ):
                os.environ.pop("STOCKFISH_EXECUTABLE", None)
                self.assertEqual(ei.resolve_engine(), own.resolve())
                os.environ["STOCKFISH_EXECUTABLE"] = str(other)
                self.assertEqual(ei.resolve_engine(), other.resolve())


class AssetTests(unittest.TestCase):
    def test_every_supported_platform_has_an_asset(self) -> None:
        for system, machine, expected in [
            ("darwin", "arm64", "macos-universal"),
            ("darwin", "x86_64", "macos-universal"),
            ("linux", "x86_64", "linux-x86-64"),
            ("linux", "aarch64", "linux-arm64"),
            ("win32", "AMD64", "windows-x86-64"),
            ("win32", "ARM64", "windows-arm64"),
        ]:
            with mock.patch.object(ei.sys, "platform", system), mock.patch.object(
                ei.platform, "machine", lambda m=machine: m
            ):
                self.assertIn(expected, ei.stockfish_asset()[0])

    def test_unknown_platform_is_a_clear_error(self) -> None:
        with mock.patch.object(ei.platform, "machine", lambda: "riscv64"):
            with self.assertRaises(UserFacingError):
                ei.stockfish_asset()


if __name__ == "__main__":
    unittest.main()
