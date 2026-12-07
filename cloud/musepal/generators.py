"""Step ④: pluggable song generators.

GENERATOR=fal_acestep -> ACE-Step 1.5 Cover on fal.ai (needs FAL_KEY in cloud/.env)
GENERATOR=fake        -> returns the clean melody itself (offline testing)
Later: self-hosted ACE-Step on AWS g4dn can be added as another class.
"""

from __future__ import annotations

import os
import shutil
import time
import urllib.request
from dataclasses import dataclass
from typing import Protocol


@dataclass
class SongRequest:
    melody_wav: str          # path to clean melody audio
    lyrics: str
    style: str               # caption, e.g. "cheerful children's song, ukulele, bright"
    bpm: float | None = None
    key: str | None = None   # e.g. "C Major"
    cover_strength: float = 0.8
    seed: int | None = None
    vocal_language: str = "zh"  # without this fal treats lyrics as "unknown" and barely sings


@dataclass
class SongResult:
    path: str
    provider: str
    seconds: float           # wall time spent in the provider
    meta: dict


class SongGenerator(Protocol):
    name: str

    def generate(self, req: SongRequest, out_path: str) -> SongResult: ...


class FakeGenerator:
    name = "fake"

    def generate(self, req: SongRequest, out_path: str) -> SongResult:
        t0 = time.time()
        shutil.copy(req.melody_wav, out_path)
        return SongResult(out_path, self.name, time.time() - t0, {})


class FalAceStepCover:
    """fal.ai endpoint fal-ai/ace-step-1.5/cover (params checked against fal's llms.txt, 2026-12-07)."""

    name = "fal_acestep"
    endpoint = "fal-ai/ace-step-1.5/cover"

    def __init__(self) -> None:
        if not os.environ.get("FAL_KEY"):
            raise RuntimeError("FAL_KEY is empty: paste your fal.ai key into cloud/.env")
        import fal_client  # imported lazily so offline tests don't need it configured
        self._fal = fal_client

    def generate(self, req: SongRequest, out_path: str) -> SongResult:
        t0 = time.time()
        src_url = self._fal.upload_file(req.melody_wav)
        t_up = time.time()
        args = {
            "source_audio_url": src_url,
            "prompt": req.style,
            "lyrics": req.lyrics,
            "cover_strength": req.cover_strength,
            "vocal_language": req.vocal_language,
        }
        if req.bpm:
            args["bpm"] = int(round(req.bpm))
        if req.key:
            args["key_scale"] = req.key
        if req.seed is not None:
            args["seed"] = req.seed
        result = self._fal.subscribe(self.endpoint, arguments=args)
        t_gen = time.time()
        url = result["audio"]["url"]
        urllib.request.urlretrieve(url, out_path)
        t_dl = time.time()
        return SongResult(out_path, self.name, t_dl - t0, {
            "upload_s": round(t_up - t0, 2),
            "generate_s": round(t_gen - t_up, 2),
            "download_s": round(t_dl - t_gen, 2),
            "args": {k: v for k, v in args.items() if k != "source_audio_url"},
            "result_keys": list(result.keys()),
        })


def get_generator(name: str | None = None) -> SongGenerator:
    name = name or os.environ.get("GENERATOR", "fal_acestep")
    if name == "fake":
        return FakeGenerator()
    if name == "fal_acestep":
        return FalAceStepCover()
    raise ValueError(f"unknown generator {name}")
