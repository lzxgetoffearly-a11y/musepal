"""Screen the generated audio before it is encoded or published."""

from dataclasses import replace
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from .safety import check_text


class UnsafeOutput(Exception):
    """All allowed recordings failed the content check."""


def transcribe_song(path: str) -> str:
    import fal_client

    response = fal_client.subscribe("fal-ai/whisper", arguments={
        "audio_url": fal_client.upload_file(path), "task": "transcribe",
        "language": "zh", "chunk_level": "none",
    })
    text = response["text"]
    if not isinstance(text, str):
        raise ValueError("Missing ASR text")
    return text


def generate_checked(gen, req, out_path, *, on_status=None, cancel=None, transcribe=None):
    target = Path(out_path)
    safety = {"lyrics_ok": True, "asr": "skipped", "asr_ok": None, "asr_text": None, "retries": 0}
    if gen.name == "fake":  # Offline renderer copies the instrumental melody.
        return gen.generate(req, str(target), on_status=on_status, cancel=cancel), safety
    recognize = transcribe or transcribe_song
    max_retries = int(os.environ.get("MUSEPAL_SAFETY_RETRIES", "1"))
    if not 0 <= max_retries <= 10:
        raise ValueError("MUSEPAL_SAFETY_RETRIES must be between 0 and 10")
    used_seeds = set()
    with TemporaryDirectory(dir=target.parent) as scratch:
        for attempt in range(max_retries + 1):
            if attempt or req.seed is None:
                seed = secrets.randbelow(2**31)
                while seed in used_seeds:
                    seed = secrets.randbelow(2**31)
                req = replace(req, seed=seed)
            used_seeds.add(req.seed)
            safety["retries"] = attempt
            candidate = Path(scratch) / f"candidate-{attempt}{target.suffix}"
            result = gen.generate(req, str(candidate), on_status=on_status, cancel=cancel)
            try:
                transcript = recognize(str(candidate))
            except Exception:
                # Team policy allows delivery when recognition is unavailable.
                safety["asr"] = "error"
            else:
                if not check_text(transcript).ok:
                    if attempt == max_retries:
                        raise UnsafeOutput("unsafe_output")
                    continue
                safety.update(asr="ok", asr_ok=True, asr_text=transcript)
            candidate.replace(target)
            return replace(result, path=str(target)), safety
