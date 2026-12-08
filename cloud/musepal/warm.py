"""Keep things warm so a child never waits for a cold start.

- warm_transcriber(): run librosa/pYIN once at server start (first call pays ~10 s of JIT compile).
- fal_ping(): a 2-second ACE-Step cover request (~$0.0006) keeps fal's GPU machine from going cold.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 22050


def _tone_wav(path: str, seconds: float = 2.0) -> str:
    t = np.arange(int(SR * seconds)) / SR
    notes = [261.63, 329.63, 392.0, 329.63]
    f = np.repeat(notes, len(t) // len(notes) + 1)[: len(t)]
    y = 0.3 * np.sin(2 * np.pi * np.cumsum(f) / SR) * np.minimum(1, (t % 0.5) * 20)
    sf.write(path, y.astype(np.float32), SR)
    return path


def warm_transcriber() -> float:
    from .transcribe import transcribe
    t0 = time.time()
    with tempfile.TemporaryDirectory() as d:
        transcribe(_tone_wav(str(Path(d) / "warm.wav")))
    return time.time() - t0


def fal_ping(cancel=None) -> float:
    """Low priority, so real songs from our account are served first; `cancel` withdraws it from the queue."""
    from .generators import SongRequest, get_generator
    gen = get_generator("fal_acestep")
    with tempfile.TemporaryDirectory() as d:
        src = _tone_wav(str(Path(d) / "ping.wav"))
        res = gen.generate(SongRequest(src, "[Verse]\n啦啦啦", "soft piano", cover_strength=0.5),
                           str(Path(d) / "ping_out.mp3"), priority="low", cancel=cancel)
    return res.seconds
