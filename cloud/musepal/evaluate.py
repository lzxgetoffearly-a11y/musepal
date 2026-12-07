"""Score a transcription against the notes the person meant to hum.

Humming is never in the reference key, so every metric is transposition-invariant:
we try all 12 shifts (and nearby octaves) and keep the best one.

Metrics (all 0-1, higher is better):
  note_acc     notes whose pitch matches the reference after alignment / reference notes
  contour_acc  up/down/same steps that match the reference melody's steps
  note_f1      harmonic mean of note_acc and (matches / detected notes): punishes extra notes
  contour_f1   same, but extra steps from extra notes count against it
  count_err    |detected notes - reference notes| / reference notes (lower is better)
"""

from __future__ import annotations

import json
from pathlib import Path

REFERENCES = {
    # 一闪一闪亮晶晶 / 满天都是小星星 — C C G G A A G | F F E E D D C
    "twinkle": [60, 60, 67, 67, 69, 69, 67, 65, 65, 64, 64, 62, 62, 60],
    # 祝你生日快乐 x2 — G G A G C B | G G A G D C
    "birthday": [55, 55, 57, 55, 60, 59, 55, 55, 57, 55, 62, 60],
}


def _align(ref: list[int], hyp: list[int]) -> int:
    """Needleman-Wunsch: max number of exactly-matching aligned notes."""
    n, m = len(ref), len(hyp)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = max(d[i - 1][j], d[i][j - 1],
                          d[i - 1][j - 1] + (1 if ref[i - 1] == hyp[j - 1] else 0))
    return d[n][m]


def _steps(seq: list[int]) -> list[int]:
    return [(b > a) - (b < a) for a, b in zip(seq, seq[1:])]


def score(pitches: list[int], ref: list[int]) -> dict:
    best = 0
    for shift in range(-48, 49):
        best = max(best, _align(ref, [p + shift for p in pitches]))
    cont = _align(_steps(ref), _steps(pitches)) if len(pitches) > 1 else 0
    prec = best / len(pitches) if pitches else 0.0
    rec = best / len(ref)
    return {
        "note_f1": round(2 * prec * rec / (prec + rec), 3) if best else 0.0,
        "notes_detected": len(pitches),
        "notes_reference": len(ref),
        "note_acc": round(best / len(ref), 3),
        "contour_acc": round(cont / (len(ref) - 1), 3),
        "contour_f1": round(2 * cont / ((len(ref) - 1) + max(len(pitches) - 1, 1)), 3),
        "count_err": round(abs(len(pitches) - len(ref)) / len(ref), 3),
    }


def load_cases(path: str | Path) -> list[dict]:
    return json.loads(Path(path).read_text())
