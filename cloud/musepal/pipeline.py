"""Hum WAV -> finished song files, as one function the server and the CLI both call."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from .generators import SongRequest, get_generator
from .lyrics import write_lyrics
from .render import render_wav, repeat_melody
from .transcribe import transcribe

DEFAULT_STYLE = ("cheerful children's song, bright female vocal, ukulele, glockenspiel, "
                 "soft drums, warm, playful")
DEVICE_SR = 16000


class HumTooQuiet(ValueError):
    pass


@dataclass
class SongOutput:
    song_path: str           # provider output (mp3 or wav)
    device_wav: str          # 16 kHz mono 16-bit, what the board plays
    duration_s: float
    title: str
    lyrics: str
    key: str
    bpm: float
    notes: list[str]
    timings: dict = field(default_factory=dict)
    provider: str = ""
    provider_meta: dict = field(default_factory=dict)


_TITLES = {"star": "小星星之歌", "animal": "动物派对"}


def to_device_wav(src: str, dst: str, peak: float = 0.9) -> float:
    y, _ = librosa.load(src, sr=DEVICE_SR, mono=True)
    m = float(np.max(np.abs(y))) or 1.0
    sf.write(dst, (y / m * peak).astype(np.float32), DEVICE_SR, subtype="PCM_16")
    return len(y) / DEVICE_SR


def hum_to_song(hum_path: str, out_dir: str, *, theme: str = "star", style: str = DEFAULT_STYLE,
                strength: float = 0.8, repeat: int = 3, seed: int | None = None,
                generator: str | None = None, stem: str | None = None,
                progress=lambda stage, frac: None) -> SongOutput:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = stem or Path(hum_path).stem
    timings: dict[str, float] = {}

    progress("transcribe", 0.1)
    t = time.time()
    hummed = transcribe(hum_path)
    timings["3_transcribe_s"] = round(time.time() - t, 2)
    if len(hummed.notes) < 3:
        raise HumTooQuiet(f"only {len(hummed.notes)} notes heard")

    progress("render", 0.2)
    t = time.time()
    tr = repeat_melody(hummed, repeat)
    melody = out / f"{stem}_melody.wav"
    render_wav(tr, str(melody))
    lyrics = write_lyrics(hummed, theme=theme, repeats=repeat)
    timings["3bc_render_lyrics_s"] = round(time.time() - t, 2)

    progress("generate", 0.3)
    gen = get_generator(generator)
    req = SongRequest(str(melody), lyrics, style, bpm=tr.bpm, key=tr.key,
                      cover_strength=strength, seed=seed)
    ext = ".wav" if gen.name == "fake" else ".mp3"
    res = gen.generate(req, str(out / f"{stem}_song{ext}"))
    timings["4_generate_s"] = round(res.seconds, 2)

    progress("encode", 0.9)
    t = time.time()
    dev = out / f"{stem}_device.wav"
    dur = to_device_wav(res.path, str(dev))
    timings["encode_s"] = round(time.time() - t, 2)

    return SongOutput(res.path, str(dev), round(dur, 2), _TITLES.get(theme, "我的歌"), lyrics,
                      tr.key, tr.bpm, [n.name for n in hummed.notes], timings,
                      res.provider, res.meta)
