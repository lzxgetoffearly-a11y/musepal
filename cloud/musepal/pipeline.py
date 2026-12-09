"""Hum WAV -> finished song files, as one function the server and the CLI both call."""

from __future__ import annotations

import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import librosa
import numpy as np
import soundfile as sf

from .generators import GenerationCancelled, GenerationError, SongRequest, get_generator
from .lyrics import write_lyrics
from .render import render_wav, repeat_melody
from .transcribe import Note, Transcription, transcribe

DEFAULT_STYLE = ("cheerful children's song, clear Mandarin lead singing the supplied lyrics, "
                 "ukulele, glockenspiel, soft drums, warm, playful, preserve the reference melody")
INSTRUMENTAL_STYLE = ("instrumental children's song, no singing or spoken words, "
                      "warm acoustic instruments, preserve the reference melody")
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
    lyrics_source: str = "preset"


def creation_title(when: datetime) -> str:
    local = when.astimezone(ZoneInfo("America/New_York"))
    return f"My melody · {local:%b} {local.day}, {local:%H:%M}"


def to_device_wav(src: str, dst: str, peak: float = 0.9) -> float:
    y, _ = librosa.load(src, sr=DEVICE_SR, mono=True)
    if not y.size or not np.isfinite(y).all():
        raise GenerationError("invalid_audio")
    m = float(np.max(np.abs(y))) or 1.0
    sf.write(dst, (y / m * peak).astype(np.float32), DEVICE_SR, subtype="PCM_16")
    return len(y) / DEVICE_SR


@dataclass
class Prepared:
    """Everything up to (not including) the AI call: notes, clean melody, lyrics."""
    hummed: Transcription
    tr: Transcription
    melody_wav: str
    lyrics: str
    title: str
    stem: str
    out: Path
    timings: dict
    lyrics_source: str = "preset"

    vocals: bool = True

    def checkpoint(self) -> dict:
        # The source WAV and raw ASR text are never part of this record.
        return {"hummed": asdict(self.hummed), "tr": asdict(self.tr), "lyrics": self.lyrics,
                "title": self.title, "stem": self.stem, "timings": self.timings,
                "lyrics_source": self.lyrics_source, "vocals": self.vocals}

    @classmethod
    def from_checkpoint(cls, work: Path, record: dict):
        def transcription(raw: dict) -> Transcription:
            return Transcription(**(raw | {
                "notes": [Note(**note) for note in raw["notes"]],
                "phrases": [[Note(**note) for note in phrase] for phrase in raw["phrases"]],
            }))

        return cls(transcription(record["hummed"]), transcription(record["tr"]),
                   str(work / f'{record["stem"]}_melody.wav'), record["lyrics"], record["title"],
                   record["stem"], work, record["timings"], record["lyrics_source"], record["vocals"])


def prepare(hum_path: str, out_dir: str, *, theme: str = "star", repeat: int = 3,
            stem: str | None = None, progress=lambda stage, frac: None,
            created_at: datetime | None = None, local_lyrics: bool = False,
            vocals: bool = True) -> Prepared:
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

    source = "instrumental" if not vocals else "preset"
    lyrics = write_lyrics(hummed, theme=theme, repeats=repeat) if vocals else "[Instrumental]"
    if vocals and local_lyrics:
        from .local_lyrics import recognize_lyrics, select_lyrics

        t = time.monotonic()
        lyrics, source = select_lyrics(recognize_lyrics(hum_path), lyrics)
        timings["3_local_asr_s"] = round(time.monotonic() - t, 2)
    progress("render", 0.2)
    t = time.monotonic()
    # Keep a recognized verse paired with a single pass of its reference melody.
    tr = repeat_melody(hummed, 1 if source == "local_asr_approved" else repeat)
    melody = out / f"{stem}_melody.wav"
    render_wav(tr, str(melody))
    timings["3bc_render_lyrics_s"] = round(time.monotonic() - t, 2)
    title = creation_title(created_at or datetime.now(timezone.utc))
    return Prepared(hummed, tr, str(melody), lyrics, title, stem, out, timings, source, vocals)


def quick_song(prep: Prepared) -> tuple[str, str, float]:
    """No-AI quick version: (full-quality wav, 16 kHz device wav, duration_s)."""
    from .quick import render_quick
    full = prep.out / f"{prep.stem}_quick.wav"
    render_quick(prep.tr, str(full))
    dev = prep.out / f"{prep.stem}_quick_device.wav"
    return str(full), str(dev), round(to_device_wav(str(full), str(dev)), 2)


def generate_song(prep: Prepared, *, style: str = DEFAULT_STYLE, strength: float = 0.8,
                  seed: int | None = None, generator: str | None = None,
                  progress=lambda stage, frac: None, on_status=None, cancel=None,
                  checkpoint=None, persist=None) -> SongOutput:
    timings = dict(prep.timings)
    progress("generate", 0.3)
    name = generator or os.environ.get("GENERATOR", "fal_acestep")
    reviewer = None
    if name in ("suno", "fal_acestep", "auto"):
        from .child_safety import load_reviewer, review_input, review_output

        reviewer = load_reviewer()
        review_input(reviewer, title=prep.title, lyrics=prep.lyrics,
                     melody=prep.melody_wav, vocals=prep.vocals)
    gen = get_generator(name)
    req = SongRequest(prep.melody_wav, prep.lyrics, style if prep.vocals else INSTRUMENTAL_STYLE,
                      bpm=prep.tr.bpm, key=prep.tr.key, cover_strength=strength, seed=seed,
                      vocals=prep.vocals, checkpoint=checkpoint or {}, persist=persist)
    ext = ".wav" if gen.name == "fake" else ".mp3"
    res = gen.generate(req, str(prep.out / f"{prep.stem}_song{ext}"), on_status=on_status, cancel=cancel)
    if cancel is not None and cancel.is_set():
        raise GenerationCancelled("cancelled")
    if reviewer is not None:
        progress("safety_review", 0.85)
        try:
            review_output(reviewer, audio=res.path, vocals=prep.vocals)
        except GenerationError as error:
            if error.code == "unsafe_output":
                Path(res.path).unlink(missing_ok=True)
            raise
    timings["4_generate_s"] = round(res.seconds, 2)
    for k in ("queue_s", "run_s"):
        if k in res.meta:
            timings[f"4_fal_{k}"] = res.meta[k]

    progress("encode", 0.9)
    t = time.time()
    dev = prep.out / f"{prep.stem}_device.wav"
    dur = to_device_wav(res.path, str(dev))
    timings["encode_s"] = round(time.time() - t, 2)

    return SongOutput(res.path, str(dev), round(dur, 2), prep.title, prep.lyrics,
                      prep.tr.key, prep.tr.bpm, [n.name for n in prep.hummed.notes], timings,
                      res.provider, res.meta, prep.lyrics_source)


def hum_to_song(hum_path: str, out_dir: str, *, theme: str = "star", style: str = DEFAULT_STYLE,
                strength: float = 0.8, repeat: int = 3, seed: int | None = None,
                generator: str | None = None, stem: str | None = None,
                progress=lambda stage, frac: None, vocals: bool = True) -> SongOutput:
    name = generator or os.environ.get("GENERATOR", "fal_acestep")
    prep = prepare(hum_path, out_dir, theme=theme, repeat=repeat, stem=stem, progress=progress,
                   local_lyrics=name in ("suno", "fal_acestep", "auto"), vocals=vocals)
    return generate_song(prep, style=style, strength=strength, seed=seed, generator=generator,
                         progress=progress)
