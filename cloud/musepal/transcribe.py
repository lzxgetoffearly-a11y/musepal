"""Step ③: hum recording -> notes, tempo, key, phrases.

Pitch tracking uses pYIN (librosa). Frames are merged into notes, notes into phrases
(split at rests). Tempo comes from note onset spacing; key from a Krumhansl-Schmuckler
profile match on the duration-weighted pitch-class histogram.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import librosa
import numpy as np

SR = 22050
HOP = 256  # ~11.6 ms per frame
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Krumhansl-Kessler key profiles
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


@dataclass
class Note:
    pitch: int        # MIDI note number
    start: float      # seconds
    end: float        # seconds
    pitch_f: float = 0.0  # unrounded median pitch (MIDI units)

    @property
    def dur(self) -> float:
        return self.end - self.start

    @property
    def name(self) -> str:
        return f"{NOTE_NAMES[self.pitch % 12]}{self.pitch // 12 - 1}"


@dataclass
class Transcription:
    notes: list[Note]
    phrases: list[list[Note]]
    bpm: float
    key: str          # e.g. "C Major", "A Minor"
    duration: float
    voiced_ratio: float
    extra: dict = field(default_factory=dict)

    def summary(self) -> str:
        lines = [f"key={self.key} bpm={self.bpm:.0f} notes={len(self.notes)} "
                 f"phrases={len(self.phrases)} dur={self.duration:.1f}s voiced={self.voiced_ratio:.0%}"]
        for i, ph in enumerate(self.phrases, 1):
            lines.append(f"  phrase {i}: " + " ".join(n.name for n in ph))
        return "\n".join(lines)


def _frames_to_notes(midi: np.ndarray, voiced: np.ndarray, t: np.ndarray,
                     min_note_s: float = 0.08, split_semitones: float = 0.7) -> list[Note]:
    notes: list[Note] = []
    seg: list[int] = []

    def flush():
        if not seg:
            return
        vals = midi[seg]
        start, end = t[seg[0]], t[seg[-1]] + HOP / SR
        if end - start >= min_note_s:
            med = float(np.median(vals))
            notes.append(Note(int(round(med)), float(start), float(end), med))
        seg.clear()

    for i in range(len(midi)):
        if not voiced[i] or np.isnan(midi[i]):
            flush()
            continue
        if seg and abs(midi[i] - np.median(midi[seg[-5:]])) > split_semitones:
            flush()
        seg.append(i)
    flush()

    # merge neighbours with same pitch separated by a tiny gap
    merged: list[Note] = []
    for n in notes:
        if merged and merged[-1].pitch == n.pitch and n.start - merged[-1].end < 0.015:
            merged[-1].end = n.end
        else:
            merged.append(n)
    return merged


def _frames_to_notes_v2(midi: np.ndarray, voiced: np.ndarray, t: np.ndarray, rel_rms: np.ndarray,
                        min_note_s: float = 0.10, split_semitones: float = 1.0,
                        hold_frames: int = 4) -> list[Note]:
    """Segment with energy first, then pitch; robust to scoops, glides and breath noise.

    1. Active frames = voiced and loud (rel RMS > 0.55). Runs of active frames are syllables.
    2. Inside a syllable, split only where pitch moves > split_semitones away from the current
       plateau and *stays* there for hold_frames (~46 ms) — a glide is one note, not five.
    3. Each note's pitch = median of its last 60% of frames (skips the scoop at the start).
    4. Drop notes that are too short, too quiet, or > 7 semitones from both neighbours
       (breaths, clicks and octave errors).
    """
    pm = midi.copy()
    active = voiced & ~np.isnan(pm) & (rel_rms > 0.55)
    # fill 1-frame holes so a tiny dropout does not split a note
    for i in range(1, len(active) - 1):
        if not active[i] and active[i - 1] and active[i + 1] and not np.isnan(pm[i]):
            active[i] = True

    segs: list[list[int]] = []
    run: list[int] = []
    for i in range(len(pm)):
        if active[i]:
            run.append(i)
        elif run:
            segs.append(run)
            run = []
    if run:
        segs.append(run)

    pieces: list[list[int]] = []
    for run in segs:
        cur = [run[0]]
        k = 1
        while k < len(run):
            ref = float(np.median(pm[cur]))  # anchor to the whole note so slow glides still split
            ahead = pm[run[k:k + hold_frames]]
            if len(ahead) == hold_frames and np.all(np.abs(ahead - ref) > split_semitones) \
                    and np.all(np.sign(ahead - ref) == np.sign(ahead[0] - ref)):
                # is the new level stable (a real note) or still gliding?
                tail = pm[run[k:k + 2 * hold_frames]]
                if np.ptp(tail[len(tail) // 2:]) < split_semitones:
                    pieces.append(cur)
                    cur = []
            cur.append(run[k])
            k += 1
        pieces.append(cur)

    notes: list[Note] = []
    for seg in pieces:
        start, end = t[seg[0]], t[seg[-1]] + HOP / SR
        if end - start < min_note_s:
            continue
        if float(np.mean(rel_rms[seg])) < 0.6:
            continue
        tail = pm[seg[int(len(seg) * 0.4):]]
        med = float(np.median(tail))
        notes.append(Note(int(round(med)), float(start), float(end), med))

    # outliers: far from both neighbours -> noise / octave error
    keep = []
    for i, n in enumerate(notes):
        nb = [notes[j].pitch_f for j in (i - 1, i + 1) if 0 <= j < len(notes)]
        if nb and all(abs(n.pitch_f - x) > 7 for x in nb):
            continue
        keep.append(n)
    return keep


def _tuning_offset(notes: list[Note]) -> float:
    """Duration-weighted circular mean of the fractional pitch: how sharp/flat the singer is."""
    if not notes:
        return 0.0
    ang = np.array([2 * np.pi * (n.pitch_f - round(n.pitch_f)) for n in notes])
    w = np.array([n.dur for n in notes])
    return float(np.angle(np.sum(w * np.exp(1j * ang))) / (2 * np.pi))


def _requantize_by_phrase(notes: list[Note], rest_s: float = 0.25) -> None:
    """Each phrase gets its own tuning offset: singers drift (often down) after a breath."""
    for ph in _phrases(notes, rest_s):
        off = _tuning_offset(ph)
        for n in ph:
            n.pitch = int(round(n.pitch_f - off))


def _phrases(notes: list[Note], rest_s: float | None = None) -> list[list[Note]]:
    """Split at rests. Default threshold adapts to the singer: a phrase break must be clearly
    longer than the usual gap between syllables (>= 0.25 s, >= 3x median gap, >= half the max gap)."""
    if rest_s is None:
        gaps = [b.start - a.end for a, b in zip(notes, notes[1:])]
        rest_s = max([0.25, 3 * float(np.median(gaps)), 0.5 * max(gaps)]) if gaps else 0.25
    out: list[list[Note]] = []
    for n in notes:
        if not out or n.start - out[-1][-1].end > rest_s:
            out.append([n])
        else:
            out[-1].append(n)
    return out


def _tempo(notes: list[Note]) -> float:
    if len(notes) < 3:
        return 100.0
    iois = np.diff([n.start for n in notes])
    iois = iois[(iois > 0.15) & (iois < 1.5)]
    if len(iois) == 0:
        return 100.0
    beat = float(np.median(iois))          # assume the typical note ≈ one beat
    bpm = 60.0 / beat
    while bpm < 70:
        bpm *= 2
    while bpm > 160:
        bpm /= 2
    return round(bpm)


def _key(notes: list[Note]) -> str:
    hist = np.zeros(12)
    for n in notes:
        hist[n.pitch % 12] += n.dur
    if hist.sum() == 0:
        return "C Major"
    best, best_r = "C Major", -2.0
    for tonic in range(12):
        for prof, mode in ((_MAJOR, "Major"), (_MINOR, "Minor")):
            r = np.corrcoef(hist, np.roll(prof, tonic))[0, 1]
            if r > best_r:
                best_r, best = r, f"{NOTE_NAMES[tonic]} {mode}"
    return best


_SCALES = {"Major": [0, 2, 4, 5, 7, 9, 11], "Minor": [0, 2, 3, 5, 7, 8, 10]}


def _snap_to_key(notes: list[Note], key: str) -> int:
    """Move out-of-key notes to the nearest in-key pitch (hums drift; kids' songs are diatonic).
    Returns how many notes moved."""
    tonic_name, mode = key.split()
    tonic = NOTE_NAMES.index(tonic_name)
    allowed = {(tonic + d) % 12 for d in _SCALES[mode]}
    moved = 0
    for n in notes:
        if n.pitch % 12 in allowed:
            continue
        ref = n.pitch_f or n.pitch
        cands = [p for p in (n.pitch - 1, n.pitch + 1) if p % 12 in allowed]
        if cands:
            n.pitch = min(cands, key=lambda p: abs(p - ref))
            moved += 1
    return moved


def _clean(y: np.ndarray) -> np.ndarray:
    """Board mics give a quiet hum on top of DC drift and a start-up click:
    drop the first 0.2 s, high-pass at 80 Hz, normalise to a robust peak."""
    from scipy.signal import butter, sosfiltfilt
    y = y[int(0.2 * SR):] if len(y) > SR else y
    y = sosfiltfilt(butter(4, 80, "hp", fs=SR, output="sos"), y)
    ref = np.percentile(np.abs(y), 99.9)
    return (y / ref * 0.5).clip(-1, 1).astype(np.float32) if ref > 0 else y


def transcribe(path: str, snap_to_key: bool = True, method: str = "v2") -> Transcription:
    y, _ = librosa.load(path, sr=SR, mono=True)
    y = _clean(y)
    y, _ = librosa.effects.trim(y, top_db=35)
    f0, voiced, _ = librosa.pyin(y, sr=SR, hop_length=HOP,
                                 fmin=librosa.note_to_hz("C2"), fmax=librosa.note_to_hz("C6"))
    t = librosa.times_like(f0, sr=SR, hop_length=HOP)
    midi = librosa.hz_to_midi(f0)
    # Energy dips split repeated notes (e.g. "da da"): treat quiet frames as breaks.
    rms = librosa.feature.rms(y=y, frame_length=512, hop_length=HOP)[0][:len(f0)]
    if method == "v2":
        rel = np.zeros(len(f0))
        rel[:len(rms)] = rms / (np.median(rms[voiced[:len(rms)]]) if voiced.any() else 1.0)
        notes = _frames_to_notes_v2(midi, voiced, t, rel)
        # per-phrase retuning (_requantize_by_phrase) was tried and made the real hum worse
        key = _key(notes)
        moved = _snap_to_key(notes, key) if snap_to_key and notes else 0
        return Transcription(notes=notes, phrases=_phrases(notes), bpm=_tempo(notes), key=key,
                             extra={"snapped_notes": moved, "method": "v2"},
                             duration=len(y) / SR, voiced_ratio=float(np.mean(voiced)))
    if voiced.any():
        loud = np.median(rms[voiced[:len(rms)]])
        voiced = voiced.copy()
        voiced[:len(rms)] &= rms > 0.35 * loud
    notes = _frames_to_notes(midi, voiced, t)
    key = _key(notes)
    moved = _snap_to_key(notes, key) if snap_to_key and notes else 0
    return Transcription(
        notes=notes,
        phrases=_phrases(notes),
        bpm=_tempo(notes),
        key=key,
        extra={"snapped_notes": moved},
        duration=len(y) / SR,
        voiced_ratio=float(np.mean(voiced)) if len(voiced) else 0.0,
    )
