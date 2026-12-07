"""Make a synthetic 'hum' (Twinkle Twinkle, first two phrases) to test step ③ without a real recording.

Imperfect on purpose: vibrato, slow pitch drift, slightly uneven timing, breath noise, 16 kHz mono.
"""

import sys

import numpy as np
import soundfile as sf

SR = 16000
# (midi, beats) — C C G G A A G- | F F E E D D C-
MELODY = [(60, 1), (60, 1), (67, 1), (67, 1), (69, 1), (69, 1), (67, 2), ("rest", 0.6),
          (65, 1), (65, 1), (64, 1), (64, 1), (62, 1), (62, 1), (60, 2)]
BPM = 100


def main(path: str) -> None:
    rng = np.random.default_rng(0)
    beat = 60 / BPM
    out = []
    drift = 0.0
    for p, beats in MELODY:
        dur = beats * beat * rng.uniform(0.9, 1.1)
        n = int(dur * SR)
        if p == "rest":
            out.append(0.01 * rng.standard_normal(n))
            continue
        t = np.arange(n) / SR
        drift += rng.normal(0, 0.08)               # semitones
        semis = p - 3 + drift + 0.15 * np.sin(2 * np.pi * 5.5 * t)   # sung lower + vibrato
        f = 440 * 2 ** ((semis - 69) / 12)
        phase = 2 * np.pi * np.cumsum(f) / SR
        voice = np.sin(phase) + 0.5 * np.sin(2 * phase) + 0.25 * np.sin(3 * phase)
        env = np.minimum(1, t / 0.04) * np.minimum(1, (dur - t) / 0.06).clip(0, 1)
        gap = int(0.04 * SR)                         # short articulation gap
        note = 0.3 * voice * env + 0.01 * rng.standard_normal(n)
        note[-gap:] *= 0.05
        out.append(note)
    y = np.concatenate([np.zeros(SR // 4), *out, np.zeros(SR // 4)])
    sf.write(path, y.astype(np.float32), SR, subtype="PCM_16")
    print(f"wrote {path} ({len(y) / SR:.1f}s)")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "tests/fake_hum.wav")
