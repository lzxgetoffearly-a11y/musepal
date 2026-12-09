"""Offline input ASR and conservative lyric selection for device jobs."""

from __future__ import annotations

import logging
import os
import math
import threading
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import librosa

from .lyrics import BANK

log = logging.getLogger(__name__)
_asr_lock = threading.Lock()

# Exact reviewed lines only. Never send an unreviewed ASR transcript, name, address or spoken phrase.
REVIEWED_LINES = frozenset(
    line for theme in BANK.values() for lines in theme.values() for line in lines
) | {"满天都是小星星", "一閃一閃亮晶晶", "滿天都是小星星"}


@dataclass(frozen=True)
class Recognition:
    status: str
    text: str = ""


@lru_cache(maxsize=1)
def _local_model(model_path: str):
    from faster_whisper import WhisperModel

    return WhisperModel(model_path, device="cpu", compute_type="int8", cpu_threads=2, local_files_only=True)


def recognize_lyrics(recording_path: str) -> Recognition:
    configured = os.environ.get("SUNO_LOCAL_ASR_MODEL")
    if not configured:
        return Recognition("asr_disabled")
    model = Path(configured).expanduser()
    if not model.is_dir():
        return Recognition("asr_unavailable")
    try:
        samples, _ = librosa.load(recording_path, sr=16000, mono=True)
        with _asr_lock:
            segments, _ = _local_model(str(model)).transcribe(
                samples, language="zh", condition_on_previous_text=False, no_speech_threshold=None,
            )
            return classify_segments(list(segments))
    except Exception:
        # No upstream fallback. The transcript and local file aren't logged.
        log.warning("Local MusePal lyric recognition failed")
        return Recognition("asr_error")


def classify_segments(segments) -> Recognition:
    """Only pass complete, plausible vocal phrases to the reviewed lyric selector."""
    if any(not math.isfinite(segment.no_speech_prob) for segment in segments):
        return Recognition("lyrics_uncertain")
    heard = [segment for segment in segments if segment.no_speech_prob < 0.6]
    if not heard:
        return Recognition("no_lyrics_detected")
    if any(not s.text.strip() or s.no_speech_prob > 0.45
           or not math.isfinite(s.avg_logprob) or s.avg_logprob < -0.65
           or not math.isfinite(s.compression_ratio) or s.compression_ratio > 2.4
           for s in heard):
        return Recognition("lyrics_uncertain")
    return Recognition("recognized", "\n".join(s.text.strip() for s in heard))


def select_lyrics(recognition: Recognition, fallback: str) -> tuple[str, str]:
    """Accept only exact, approved Chinese lines; discard the full excerpt if any line differs."""
    if recognition.status != "recognized":
        return fallback, recognition.status
    if len(recognition.text) > 240:
        return fallback, "lyrics_not_approved"
    normalized = unicodedata.normalize("NFKC", recognition.text)
    for separator in "，。？！,!?":
        normalized = normalized.replace(separator, "\n")
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    if not lines or any(line not in REVIEWED_LINES for line in lines):
        return fallback, "lyrics_not_approved"
    return "[Verse]\n" + "\n".join(lines), "local_asr_approved"
