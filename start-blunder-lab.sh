#!/bin/sh
# Starts Blunder Lab: gets uv (which brings its own Python) if needed, then opens the app
# in your browser. macOS: double-click "Start Blunder Lab.command", which calls this.

fail() {
    printf '\n%s\n' "$1"
    if [ -t 0 ]; then
        printf 'Press Enter to close this window. '
        read -r _
    fi
    exit 1
}

cd "$(dirname "$0")" || fail "Could not open the Blunder Lab folder."
[ -f pyproject.toml ] || fail "Some files are missing here. Unzip the whole Blunder Lab download, then start it from that folder."

# A double-click does not always get the PATH your terminal has.
PATH="$PATH:${UV_INSTALL_DIR:-$HOME/.local/bin}:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin"
export PATH

if ! command -v uv >/dev/null 2>&1; then
    echo "First start: installing uv, a free tool from astral.sh that fetches Python and the few parts Blunder Lab needs."
    installer=$(mktemp) || fail "Could not create a temporary file. Is the disk full?"
    url=https://astral.sh/uv/install.sh
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf "$url" -o "$installer"
    else
        wget -qO "$installer" "$url"
    fi || { rm -f "$installer"; fail "Could not download uv. Check your internet connection, then start Blunder Lab again."; }
    UV_INSTALL_DIR="${UV_INSTALL_DIR:-$HOME/.local/bin}" UV_NO_MODIFY_PATH=1 sh "$installer"
    rm -f "$installer"
    command -v uv >/dev/null 2>&1 || fail "Installing uv did not work. See https://docs.astral.sh/uv/ for other ways to install it, then start Blunder Lab again."
fi

echo "Starting Blunder Lab. Your browser will open. Keep this window open while you use it; close it to stop."
# "python -m" rather than the blunder-lab command, so that moving the folder is harmless.
uv run --frozen --no-dev --extra puzzles --python 3.13 python -m blunder_lab gui "$@"
status=$?
case $status in
    0 | 129 | 130 | 143) exit 0 ;; # stopped on purpose
    *) fail "Blunder Lab stopped because of a problem (see the message above). If this is the first start, check your internet connection and try again." ;;
esac
