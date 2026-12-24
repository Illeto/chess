"""The parts that make the repository installable and double-clickable."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAC = ROOT / "Start Blunder Lab.command"
WINDOWS = ROOT / "Start Blunder Lab.bat"
UNIX = ROOT / "start-blunder-lab.sh"
PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")


class PyprojectTests(unittest.TestCase):
    def test_versions_agree_with_the_requirements_files(self) -> None:
        for name in ("requirements.txt", "requirements-web.txt", "requirements-lessons.txt", "requirements-ai.txt"):
            for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
                if line.strip() and not line.startswith("#"):
                    self.assertIn(f'"{line.strip()}"', PYPROJECT, name)

    def test_every_package_is_listed(self) -> None:
        listed = set(re.findall(r'"([\w.]+)"', re.search(r"^packages = \[(.*)\]", PYPROJECT, re.M).group(1)))
        found = {
            ".".join(path.parent.relative_to(ROOT).parts)
            for top in ("blab", "web")
            for path in (ROOT / top).rglob("__init__.py")
        }
        self.assertEqual(listed, found)

    def test_licence_is_the_real_gpl(self) -> None:
        text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("GNU GENERAL PUBLIC LICENSE", text[:200])
        self.assertIn("Version 3, 29 June 2007", text[:200])
        self.assertGreater(len(text), 34_000)


class LauncherTests(unittest.TestCase):
    def test_line_endings(self) -> None:
        self.assertEqual(WINDOWS.read_bytes().count(b"\n"), WINDOWS.read_bytes().count(b"\r\n"))
        for path in (MAC, UNIX):
            self.assertNotIn(b"\r", path.read_bytes())
            self.assertTrue(path.read_bytes().startswith(b"#!/bin/sh\n"))
        self.assertTrue(WINDOWS.read_bytes().isascii())

    def test_all_launchers_start_the_same_thing(self) -> None:
        command = "uv run --frozen --no-dev --extra puzzles --python 3.13 python -m blunder_lab gui"
        self.assertIn(command, UNIX.read_text(encoding="ascii"))
        self.assertIn(command, WINDOWS.read_text(encoding="ascii"))
        self.assertIn(UNIX.name, MAC.read_text(encoding="ascii"))


@unittest.skipIf(sys.platform == "win32", "shell launchers")
class UnixLauncherTests(unittest.TestCase):
    """Run the real script with stand-ins for uv and curl, so nothing is downloaded."""

    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.app = self.folder / "My Chess (1)"
        self.app.mkdir()
        for path in (MAC, UNIX, ROOT / "pyproject.toml"):
            shutil.copy2(path, self.app)
        self.home = self.folder / "home"
        self.bin = self.folder / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        for tool in ("sh", "dirname", "mktemp", "rm", "cat", "chmod", "mkdir"):
            (self.bin / tool).symlink_to(shutil.which(tool))

    def tool(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="ascii")
        path.chmod(0o755)

    def start(self, launcher: Path = MAC, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(self.app / launcher.name), *args],
            env={"HOME": str(self.home), "PATH": str(self.bin)},
            cwd=self.folder,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_executable(self) -> None:
        self.assertTrue(os.access(MAC, os.X_OK) and os.access(UNIX, os.X_OK))

    def test_uses_uv_when_present_from_its_own_folder(self) -> None:
        self.tool("uv", 'echo "in $PWD: $*"')
        done = self.start(MAC, "--no-open")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("My Chess (1): run --frozen", done.stdout)
        self.assertIn("gui --no-open", done.stdout)
        self.assertNotIn("installing", done.stdout)

    # A real uv in these fixed places would be found even with our bare PATH.
    @unittest.skipIf(
        any(os.path.exists(f"{place}/uv") for place in ("/opt/homebrew/bin", "/usr/local/bin")),
        "uv is installed system-wide",
    )
    def test_installs_uv_when_missing(self) -> None:
        self.tool(
            "curl",
            'cat > "$4" <<\'SCRIPT\'\n'
            'mkdir -p "$UV_INSTALL_DIR"\n'
            'printf \'#!/bin/sh\\necho "fresh uv: $*"\\n\' > "$UV_INSTALL_DIR/uv"\n'
            'chmod +x "$UV_INSTALL_DIR/uv"\n'
            "SCRIPT",
        )
        done = self.start()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("First start: installing uv", done.stdout)
        self.assertIn("fresh uv: run", done.stdout)

    @unittest.skipIf(
        any(os.path.exists(f"{place}/uv") for place in ("/opt/homebrew/bin", "/usr/local/bin")),
        "uv is installed system-wide",
    )
    def test_offline_says_so(self) -> None:
        self.tool("curl", "exit 6")
        done = self.start()
        self.assertEqual(done.returncode, 1)
        self.assertIn("Check your internet connection", done.stdout)

    def test_errors_and_ctrl_c(self) -> None:
        self.tool("uv", "exit 3")
        done = self.start()
        self.assertEqual(done.returncode, 1)
        self.assertIn("stopped because of a problem", done.stdout)
        self.tool("uv", "exit 130")
        self.assertEqual(self.start().returncode, 0)

    def test_half_unzipped(self) -> None:
        (self.app / "pyproject.toml").unlink()
        done = self.start()
        self.assertEqual(done.returncode, 1)
        self.assertIn("Unzip the whole", done.stdout)


if __name__ == "__main__":
    unittest.main()
