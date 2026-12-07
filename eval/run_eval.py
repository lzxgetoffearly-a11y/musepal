"""Hum-transcription benchmark: python eval/run_eval.py  (from the musepal folder).

Scores every case in eval/cases.json with both transcription methods and writes
eval/results.json. Add a recording by putting the file in cloud/hums/ and a line in cases.json.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "cloud"))
from musepal.evaluate import REFERENCES, score  # noqa: E402
from musepal.transcribe import transcribe  # noqa: E402

rows = []
for case in json.loads((ROOT / "eval" / "cases.json").read_text()):
    for method in ("v1", "v2"):
        tr = transcribe(str(ROOT / case["file"]), method=method)
        s = score([n.pitch for n in tr.notes], REFERENCES[case["ref"]])
        rows.append({"file": case["file"], "method": method, "key": tr.key,
                     "notes": " ".join(n.name for n in tr.notes), **s})

print(f"{'file':32} {'m':3} {'det':>4} {'note_acc':>8} {'f1':>6} {'contour':>8} {'c_f1':>6}")
for r in rows:
    print(f"{Path(r['file']).name:32} {r['method']:3} {r['notes_detected']:>4} "
          f"{r['note_acc']:>8.0%} {r['note_f1']:>6.0%} {r['contour_acc']:>8.0%} {r['contour_f1']:>6.0%}   {r['notes']}")
(ROOT / "eval" / "results.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
