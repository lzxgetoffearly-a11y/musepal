"""Step ④: pluggable song generators.

GENERATOR=fal_acestep -> ACE-Step 1.5 Cover on fal.ai (needs FAL_KEY in cloud/.env)
GENERATOR=fake        -> returns the clean melody itself (offline testing)
GENERATOR=suno        -> official Suno MCP
GENERATOR=auto        -> Suno with a pre-submission technical fallback to ACE-Step
"""

from __future__ import annotations

import os
import tempfile
import shutil
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol

# on_status(stage) is called with "fal_queue" while fal has not started our request yet,
# and "generating" once it is running. Lets the server tell the board "waiting in line".
StatusCallback = Callable[[str], None]


class GenerationCancelled(RuntimeError):
    pass


class GenerationError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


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
    vocals: bool = True
    checkpoint: dict = field(default_factory=dict)
    persist: Callable[[dict], None] | None = field(default=None, repr=False)

    def save(self, **state) -> None:
        if self.persist:
            self.persist(state)
        self.checkpoint = state


@dataclass
class SongResult:
    path: str
    provider: str
    seconds: float           # wall time spent in the provider
    meta: dict


class SongGenerator(Protocol):
    name: str

    def generate(self, req: SongRequest, out_path: str, *, on_status: Optional[StatusCallback] = None,
                 priority: str = "normal", cancel: Optional[threading.Event] = None) -> SongResult: ...


class FakeGenerator:
    """Returns the clean melody itself. FAKE_QUEUE_S / FAKE_RUN_S simulate a slow provider in tests."""
    name = "fake"

    def generate(self, req: SongRequest, out_path: str, *, on_status: Optional[StatusCallback] = None,
                 priority: str = "normal", cancel: Optional[threading.Event] = None) -> SongResult:
        t0 = time.time()
        for stage, secs in (("fal_queue", float(os.environ.get("FAKE_QUEUE_S", "0"))),
                            ("generating", float(os.environ.get("FAKE_RUN_S", "0")))):
            if on_status:
                on_status(stage)
            if cancel is not None and cancel.wait(secs):
                raise GenerationCancelled("cancelled")
            elif cancel is None:
                time.sleep(secs)
        shutil.copy(req.melody_wav, out_path)
        return SongResult(out_path, self.name, time.time() - t0,
                          {"queue_s": float(os.environ.get("FAKE_QUEUE_S", "0"))})


class FalAceStepCover:
    """fal.ai endpoint fal-ai/ace-step-1.5/cover (params checked against fal's llms.txt, 2026-12-07)."""

    name = "fal_acestep"
    endpoint = "fal-ai/ace-step-1.5/cover"

    def __init__(self) -> None:
        if not os.environ.get("FAL_KEY"):
            raise GenerationError("fal_not_configured")
        import fal_client  # imported lazily so offline tests don't need it configured
        self._fal = fal_client

    def generate(self, req: SongRequest, out_path: str, *, on_status: Optional[StatusCallback] = None,
                 priority: str = "normal", cancel: Optional[threading.Event] = None) -> SongResult:
        """priority="low" (keep-warm pings) lets real songs from our account go first.
        Setting `cancel` withdraws the request from fal's queue."""
        if cancel is not None and cancel.is_set():
            raise GenerationCancelled("cancelled")
        if req.checkpoint.get("phase") in ("submit_pending", "accepted"):
            raise GenerationError("fal_submission_unknown")
        try:
            return self._generate(req, out_path, on_status=on_status, priority=priority, cancel=cancel)
        except (GenerationError, GenerationCancelled):
            raise
        except Exception:
            # fal-client exceptions may include signed URLs or request details.
            phase = req.checkpoint.get("phase")
            code = "fal_submission_unknown" if phase == "submit_pending" else "fal_generation_failed"
            raise GenerationError(code) from None

    def _generate(self, req, out_path, *, on_status, priority, cancel):
        t0 = time.time()
        deadline = time.monotonic() + 300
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
        if cancel is not None and cancel.is_set():
            raise GenerationCancelled("cancelled")
        state = {"provider": self.name, "fallback_reason": req.checkpoint.get("fallback_reason")}
        req.save(**state, phase="submit_pending")
        handle = self._fal.submit(self.endpoint, arguments=args, priority=priority)
        request_id = getattr(handle, "request_id", None)
        req.save(**state, phase="accepted", request_id=request_id)
        stage, t_start, last_pos = "", None, None
        while True:
            if cancel is not None and cancel.is_set():
                try:
                    handle.cancel()
                finally:
                    raise GenerationCancelled(f"cancelled after {time.time() - t_up:.1f}s")
            if time.monotonic() >= deadline:
                raise GenerationError("fal_timeout")
            st = handle.status()
            if isinstance(st, self._fal.Queued):
                last_pos = st.position
                new = "fal_queue"
            elif isinstance(st, self._fal.InProgress):
                new = "generating"
            else:  # Completed
                break
            if new != stage:
                stage = new
                if new == "generating" and t_start is None:
                    t_start = time.time()
                if on_status:
                    on_status(new)
            time.sleep(0.5)
        t_gen = time.time()
        t_start = t_start or t_gen
        result = handle.get()
        url = result["audio"]["url"]
        with tempfile.NamedTemporaryFile(dir=Path(out_path).parent, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                with urllib.request.urlopen(url, timeout=30) as audio:
                    remaining = 32 * 1024 * 1024
                    while chunk := audio.read(64 * 1024):
                        remaining -= len(chunk)
                        if remaining < 0 or time.monotonic() >= deadline:
                            raise GenerationError("fal_download_failed")
                        if cancel is not None and cancel.is_set():
                            raise GenerationCancelled("cancelled")
                        temporary.write(chunk)
                temporary.flush()
                path.replace(out_path)
            finally:
                path.unlink(missing_ok=True)
        t_dl = time.time()
        return SongResult(out_path, self.name, t_dl - t0, {
            "request_id": request_id,
            "upload_s": round(t_up - t0, 2),
            "queue_s": round(t_start - t_up, 2),      # waiting behind other fal users
            "run_s": round(t_gen - t_start, 2),       # fal actually computing
            "generate_s": round(t_gen - t_up, 2),
            "download_s": round(t_dl - t_gen, 2),
            "queue_position_last": last_pos,
            "priority": priority,
            "args": {k: v for k, v in args.items() if k != "source_audio_url"},
            "result_keys": list(result.keys()),
        })



class AutoGenerator:
    name = "auto"

    def generate(self, req: SongRequest, out_path: str, *, on_status=None,
                 priority="normal", cancel=None) -> SongResult:
        from .suno_mcp import SunoError

        options = {"on_status": on_status, "priority": priority, "cancel": cancel}
        reason = req.checkpoint.get("fallback_reason")
        if req.checkpoint.get("provider") != "fal_acestep":
            try:
                return get_generator("suno").generate(req, out_path, **options)
            except SunoError as error:
                if not error.fallback_safe or req.checkpoint:
                    raise
                if cancel is not None and cancel.is_set():
                    raise GenerationCancelled("cancelled") from None
                reason = error.code
                req.save(provider="fal_acestep", phase="fallback", fallback_reason=reason)
        result = get_generator("fal_acestep").generate(req, out_path, **options)
        return SongResult(result.path, result.provider, result.seconds,
                          result.meta | {"fallback_from": "suno", "fallback_reason": reason})


def get_generator(name: str | None = None) -> SongGenerator:
    name = name or os.environ.get("GENERATOR", "fal_acestep")
    if name == "auto":
        return AutoGenerator()
    if name == "fake":
        return FakeGenerator()
    if name == "fal_acestep":
        return FalAceStepCover()
    if name == "suno":
        from .suno import SunoGenerator

        return SunoGenerator.from_env()
    raise ValueError(f"unknown generator {name}")
