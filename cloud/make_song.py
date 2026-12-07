"""Hum WAV -> song, end to end on this Mac (steps ③ ③b ③c ④), with per-stage timings.

Usage (from cloud/):
  .venv/bin/python make_song.py path/to/hum.wav [--theme star|animal] [--strength 0.8]
        [--style "..."] [--generator fal_acestep|fake] [--out out/]
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv

from musepal.generators import SongRequest, get_generator
from musepal.lyrics import write_lyrics
from musepal.render import render_wav, repeat_melody, write_midi
from musepal.transcribe import transcribe

DEFAULT_STYLE = ("cheerful children's song, bright female vocal, ukulele, glockenspiel, "
                 "soft drums, warm, playful")


def main() -> None:
    load_dotenv(Path(__file__).with_name(".env"))
    ap = argparse.ArgumentParser()
    ap.add_argument("hum")
    ap.add_argument("--theme", default="star")
    ap.add_argument("--style", default=DEFAULT_STYLE)
    ap.add_argument("--strength", type=float, default=0.8)
    ap.add_argument("--generator", default=None)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--out", default="out")
    ap.add_argument("--repeat", type=int, default=3, help="repeat melody: verse/chorus/verse")
    ap.add_argument("--tag", default="")
    a = ap.parse_args()

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = Path(a.hum).stem
    timings: dict[str, float] = {}

    t = time.time()
    tr = transcribe(a.hum)
    timings["3_transcribe_s"] = round(time.time() - t, 2)
    print(tr.summary())

    t = time.time()
    hummed = tr
    tr = repeat_melody(tr, a.repeat)
    stem = stem + a.tag
    melody = out / f"{stem}_melody.wav"
    render_wav(tr, str(melody))
    write_midi(tr, str(out / f"{stem}_melody.mid"))
    timings["3b_render_s"] = round(time.time() - t, 2)

    t = time.time()
    lyrics = write_lyrics(hummed, theme=a.theme, repeats=a.repeat)
    timings["3c_lyrics_s"] = round(time.time() - t, 2)
    print("\n" + lyrics + "\n")

    gen = get_generator(a.generator)
    req = SongRequest(str(melody), lyrics, a.style, bpm=tr.bpm, key=tr.key,
                      cover_strength=a.strength, seed=a.seed)
    ext = ".wav" if gen.name == "fake" else ".mp3"
    res = gen.generate(req, str(out / f"{stem}_song_{gen.name}{ext}"))
    timings["4_generate_total_s"] = round(res.seconds, 2)

    report = {
        "input": a.hum, "song": res.path, "provider": res.provider,
        "key": tr.key, "bpm": tr.bpm, "notes": len(tr.notes), "phrases": len(tr.phrases),
        "timings": timings, "provider_meta": res.meta,
    }
    (out / f"{stem}_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
