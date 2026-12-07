"""Step ③b: notes -> clean melody audio (and MIDI).

The clean melody is what we send to the song generator instead of the child's voice:
it protects privacy and gives the model an in-tune, steady reference.
"""

from __future__ import annotations

import numpy as np
import pretty_midi
import soundfile as sf

from .transcribe import Note, Transcription

SR = 44100


def _tone(freq: float, dur: float) -> np.ndarray:
    n = max(1, int(dur * SR))
    t = np.arange(n) / SR
    # soft piano-like: a few harmonics with decaying envelope
    wave = (np.sin(2 * np.pi * freq * t)
            + 0.4 * np.sin(2 * np.pi * 2 * freq * t)
            + 0.15 * np.sin(2 * np.pi * 3 * freq * t))
    attack = np.minimum(1.0, t / 0.01)
    decay = np.exp(-2.5 * t)
    release = np.minimum(1.0, (dur - t) / 0.03).clip(0, 1)
    return wave * attack * decay * release


def repeat_melody(tr: Transcription, times: int, gap_beats: float = 1.0) -> Transcription:
    """Repeat the hummed melody (verse / chorus / verse) so the song is long enough to sing."""
    if times <= 1 or not tr.notes:
        return tr
    period = tr.notes[-1].end + gap_beats * 60.0 / tr.bpm
    notes, phrases = [], []
    for k in range(times):
        off = k * period
        for ph in tr.phrases:
            new = [Note(n.pitch, n.start + off, n.end + off, n.pitch_f) for n in ph]
            phrases.append(new)
            notes.extend(new)
    return Transcription(notes, phrases, tr.bpm, tr.key, period * times, tr.voiced_ratio,
                         {**tr.extra, "repeated": times})


def render_wav(tr: Transcription, path: str, lead_in: float = 0.0) -> float:
    """Write the melody as a WAV; returns its duration in seconds."""
    if not tr.notes:
        raise ValueError("no notes to render")
    total = tr.notes[-1].end + lead_in + 0.5
    out = np.zeros(int(total * SR))
    for n in tr.notes:
        s = int((n.start + lead_in) * SR)
        tone = _tone(pretty_midi.note_number_to_hz(n.pitch), n.dur)
        out[s:s + len(tone)] += tone
    out = 0.8 * out / (np.abs(out).max() + 1e-9)
    sf.write(path, out.astype(np.float32), SR)
    return total


def write_midi(tr: Transcription, path: str) -> None:
    pm = pretty_midi.PrettyMIDI(initial_tempo=tr.bpm)
    inst = pretty_midi.Instrument(program=0)  # acoustic grand piano
    for n in tr.notes:
        inst.notes.append(pretty_midi.Note(velocity=90, pitch=n.pitch, start=n.start, end=n.end))
    pm.instruments.append(inst)
    pm.write(path)
