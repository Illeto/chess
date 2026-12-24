"""Optional AI rewording of a coaching note.

Language models are unreliable at chess from a FEN, so the model never sees the
position. It gets the facts ``notes.py`` proved on the board and may only reword them.
With no provider, or when one fails, the deterministic note is used as it is.

Results are cached on disk, so a note costs at most one request. Failures are
remembered for a few minutes, so a provider that is down is waited for once and not on
every page.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.request
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

from blab import notes, paths

DEFAULT_MODEL = "claude-haiku-4-5"
OLLAMA_MODEL = "qwen3:8b"
OLLAMA_URL = "http://localhost:11434/api/generate"
ANTHROPIC_TIMEOUT = 15.0
OLLAMA_TIMEOUT = 45.0
RETRY_AFTER_SECONDS = 300.0

SYSTEM = (
    "You are a warm, encouraging chess coach writing for a beginner. "
    "You are given FACTS about a single move that a chess engine already analysed. "
    "Write 2-3 short, plain-English sentences that explain the mistake and the better "
    "idea so the student understands the pattern. CRITICAL RULES: use ONLY the facts "
    "provided; never invent or mention a move, square, threat, piece, or evaluation "
    "that is not in the facts; do not analyse the position yourself; avoid jargon that "
    "the facts do not use; do not mention an engine or give numeric scores. "
    "Be concrete and kind."
)

# Failed provider or note -> when it may be tried again (monotonic clock).
_retry_at: Dict[str, float] = {}
_retry_lock = threading.Lock()


def cache_dir() -> Path:
    return paths.home() / "ai_cache"


def provider_name(provider: Optional[str] = None) -> str:
    return provider or os.environ.get("BLAB_AI_PROVIDER") or "anthropic"


def available(provider: Optional[str] = None) -> bool:
    """Whether it is worth asking the provider right now."""
    name = provider_name(provider)
    if _cooling_down(name):
        return False
    if name == "anthropic":
        return bool(os.environ.get("ANTHROPIC_API_KEY"))
    return name == "ollama"  # assume a local server; a failure starts the cool-down


def coach(finding: Mapping, provider: Optional[str] = None) -> Tuple[str, str]:
    """(text, "ai" | "template") for a finding. Always succeeds."""
    text = explain(finding, provider=provider)
    return (text, "ai") if text else (notes.note(finding), "template")


def explain(
    finding: Mapping, provider: Optional[str] = None, model: Optional[str] = None
) -> Optional[str]:
    """The AI's wording, or None when there is no provider or it failed recently."""
    name = provider_name(provider)
    model = model or (OLLAMA_MODEL if name == "ollama" else DEFAULT_MODEL)
    prompt = facts_to_prompt(finding)
    key = _cache_key(name, model, prompt)
    cached = _cache_get(key)
    if cached:
        return cached
    if not available(name) or _cooling_down(key):
        return None
    try:
        text = _anthropic(prompt, model) if name == "anthropic" else _ollama(prompt, model)
    except Exception:  # a missing package, no network, bad key: the plain note covers all
        _cool_down(name)
        return None
    if not text:
        _cool_down(key)  # this note was refused; the provider itself is fine
        return None
    _cache_put(key, text)
    return text


def _cooling_down(key: str) -> bool:
    with _retry_lock:
        return time.monotonic() < _retry_at.get(key, float("-inf"))


def _cool_down(key: str) -> None:
    with _retry_lock:
        _retry_at[key] = time.monotonic() + RETRY_AFTER_SECONDS


# ---------- providers ----------

def _anthropic(prompt: str, model: str) -> Optional[str]:
    import anthropic

    client = anthropic.Anthropic(timeout=ANTHROPIC_TIMEOUT, max_retries=0)
    response = client.messages.create(
        model=model,
        max_tokens=300,
        system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )
    if getattr(response, "stop_reason", None) == "refusal":
        return None
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    return text or None


def _ollama(prompt: str, model: str) -> Optional[str]:
    body = json.dumps(
        {"model": model, "system": SYSTEM, "prompt": prompt, "stream": False}
    ).encode("utf-8")
    request = urllib.request.Request(
        OLLAMA_URL, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=OLLAMA_TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return (data.get("response") or "").strip() or None


# ---------- prompt ----------

_FACT_FIELDS = [
    ("Mistake type", "category_label"),
    ("The student was playing", "you_play"),
    ("Part of the game", "phase"),
    ("The student's move", "your_move"),
    ("What happened", "what_happened"),
    ("Sign to notice", "warning_sign"),
    ("How the game changed", "verdict"),
    ("The opponent's best answer and what follows", "reply_line"),
    ("Better move", "better_move"),
    ("Better line", "better_line"),
    ("Why the better move helps", "better_idea"),
]


def facts_to_prompt(finding: Mapping) -> str:
    known = notes.facts(finding)
    lines = ["FACTS:"]
    lines += [f"- {label}: {known[key]}" for label, key in _FACT_FIELDS if known.get(key)]
    lines += ["", "Write the coaching note now, using only these facts."]
    return "\n".join(lines)


# ---------- cache ----------

def _cache_key(provider: str, model: str, prompt: str) -> str:
    payload = json.dumps([provider, model, SYSTEM, prompt])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _cache_get(key: str) -> Optional[str]:
    try:
        return (cache_dir() / f"{key}.txt").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _cache_put(key: str, text: str) -> None:
    """Best effort: a full or read-only disk must not lose the note itself."""
    try:
        cache_dir().mkdir(parents=True, exist_ok=True)
        (cache_dir() / f"{key}.txt").write_text(text, encoding="utf-8")
    except OSError:
        pass
