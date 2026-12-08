"""Quick version: the hummed melody on piano + simple chords and bass, made in a few seconds without AI.

The server sends this to the board when fal has not finished within ~30 s, so a child never waits long;
the full AI song follows when it is ready. Uses fluidsynth + a General MIDI soundfont when available
(MUSEPAL_SF2, default /usr/share/sounds/sf2/FluidR3_GM.sf2), else falls back to the built-in synth.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pretty_midi
import soundfile as sf

from .transcribe import NOTE_NAMES, Transcription

log = logging.getLogger("musepal")
SF2_DEFAULT = "/usr/share/sounds/sf2/FluidR3_GM.sf2"

# Diatonic triads as (root offset from tonic, quality); first one is the home chord.
_MAJOR_CHORDS = [(0, "maj"), (5, "maj"), (7, "maj"), (9, "min")]   # I IV V vi
_MINOR_CHORDS = [(0, "min"), (5, "min"), (7, "maj"), (8, "maj")]   # i iv V VI


def _tonic_and_mode(key: str) -> tuple[int, bool]:
    name, _, mode = (key or "C Major").partition(" ")
    tonic = NOTE_NAMES.index(name) if name in NOTE_NAMES else 0
    return tonic, not mode.lower().startswith("min")


def _triad(root_pc: int, quality: str) -> list[int]:
    third = 4 if quality == "maj" else 3
    return [root_pc % 12, (root_pc + third) % 12, (root_pc + 7) % 12]


def choose_chords(tr: Transcription) -> list[tuple[float, float, int, str]]:
    """One chord per bar (4 beats): the diatonic triad covering most of that bar's melody (by duration).
    Returns (start_s, end_s, root_pc, quality)."""
    tonic, major = _tonic_and_mode(tr.key)
    options = _MAJOR_CHORDS if major else _MINOR_CHORDS
    bar = 4 * 60.0 / max(tr.bpm, 40.0)
    start = tr.notes[0].start
    end = tr.notes[-1].end
    chords = []
    t = start
    i = 0
    while t < end - 1e-3:
        t2 = t + bar
        weight = np.zeros(12)
        for n in tr.notes:
            ov = min(n.end, t2) - max(n.start, t)
            if ov > 0:
                weight[n.pitch % 12] += ov
        best, best_score = options[0], -1.0
        for k, (off, q) in enumerate(options):
            score = sum(weight[pc] for pc in _triad(tonic + off, q))
            if k == 0:
                score *= 1.15  # lean towards the home chord
            if score > best_score:
                best, best_score = (off, q), score
        if i == 0 or t2 >= end:
            best = options[0]  # start and end at home
        chords.append((t, t2, (tonic + best[0]) % 12, best[1]))
        t, i = t2, i + 1
    return chords


def build_midi(tr: Transcription) -> pretty_midi.PrettyMIDI:
    pm = pretty_midi.PrettyMIDI(initial_tempo=tr.bpm)
    melody = pretty_midi.Instrument(program=0, name="melody")          # acoustic grand piano
    keys = pretty_midi.Instrument(program=4, name="chords")            # electric piano 1 (soft pad)
    bass = pretty_midi.Instrument(program=32, name="bass")             # acoustic bass
    for n in tr.notes:
        melody.notes.append(pretty_midi.Note(100, n.pitch, n.start, max(n.end, n.start + 0.12)))
    beat = 60.0 / max(tr.bpm, 40.0)
    for s, e, root, q in choose_chords(tr):
        triad = sorted(48 + ((pc - 48) % 12) for pc in _triad(root, q))  # voiced around C3..B3
        for half in (s, s + 2 * beat):                                  # beats 1 and 3
            if half >= e - 1e-3:
                continue
            for p in triad:
                keys.notes.append(pretty_midi.Note(48, p, half, min(e, half + 2 * beat) - 0.02))
        bass.notes.append(pretty_midi.Note(80, 36 + root, s, s + 2 * beat - 0.05))
        if s + 2 * beat < e - 1e-3:
            bass.notes.append(pretty_midi.Note(72, 36 + (root + 7) % 12, s + 2 * beat, e - 0.05))
    pm.instruments.extend([melody, keys, bass])
    return pm


def _sf2() -> str | None:
    path = os.environ.get("MUSEPAL_SF2", SF2_DEFAULT)
    return path if shutil.which("fluidsynth") and Path(path).exists() else None


def render_quick(tr: Transcription, wav_path: str, sr: int = 44100) -> str:
    """Write the quick version as WAV; returns which renderer was used ("fluidsynth" or "builtin")."""
    pm = build_midi(tr)
    sf2 = _sf2()
    if sf2:
        with tempfile.TemporaryDirectory() as d:
            mid = str(Path(d) / "q.mid")
            pm.write(mid)
            subprocess.run(["fluidsynth", "-ni", "-q", "-g", "0.7", "-r", str(sr), "-F", wav_path, sf2, mid],
                           check=True, capture_output=True, timeout=60)
        y, _ = sf.read(wav_path, always_2d=True)
        y = y.mean(axis=1)
        used = "fluidsynth"
    else:
        y = pm.synthesize(fs=sr)  # simple sine-based fallback (no soundfont needed)
        used = "builtin"
    y = y / (np.abs(y).max() + 1e-9) * 0.9
    sf.write(wav_path, y.astype(np.float32), sr)
    log.info("quick version rendered with %s", used)
    return used
