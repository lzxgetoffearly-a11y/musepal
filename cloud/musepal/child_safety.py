"""Fail-closed boundary for the public generation pipeline."""

from __future__ import annotations

import os
from importlib import import_module
from pathlib import Path

from .generators import GenerationError
from .local_lyrics import REVIEWED_LINES


def load_reviewer():
    """Load the reviewed, local T3 adapter when it has been integrated."""
    module = os.environ.get("MUSEPAL_CHILD_SAFETY_MODULE")
    if not module:
        raise GenerationError("safety_unavailable")
    try:
        reviewer = import_module(module)
        if callable(reviewer.review_input) and callable(reviewer.review_output):
            return reviewer
    except Exception:
        # Import failures may include deployment paths or configuration.
        pass
    raise GenerationError("safety_unavailable")


def review_input(reviewer, *, title: str, lyrics: str, melody: str, vocals: bool) -> None:
    lines = [line.strip() for line in lyrics.splitlines() if line.strip()]
    if vocals:
        text = [line for line in lines if line not in ("[Verse]", "[Chorus]")]
        approved = bool(text) and all(line in REVIEWED_LINES for line in text)
    else:
        approved = lines == ["[Instrumental]"]
    if not approved or not Path(melody).is_file():
        raise GenerationError("unsafe_input")
    _check(reviewer.review_input, "unsafe_input", title=title, lyrics=lyrics,
           melody_wav=melody, vocals=vocals)


def review_output(reviewer, *, audio: str, vocals: bool) -> None:
    _check(reviewer.review_output, "unsafe_output", audio_path=audio, vocals=vocals)


def _check(review, error: str, **details) -> None:
    try:
        approved = review(**details)
    except Exception:
        raise GenerationError("safety_unavailable") from None
    if approved is not True:
        raise GenerationError(error)
