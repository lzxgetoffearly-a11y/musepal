"""Optional Suno Cover generator over the official MCP. Only downloads complete files."""

from __future__ import annotations

import os
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import soundfile as sf

from .generators import GenerationCancelled, SongRequest, SongResult
from .suno_mcp import McpClient, SunoError, TokenFile, open_http, safe_error

MAX_MP3_BYTES = 32 * 1024 * 1024
PRE_SUBMIT_FAILURES = {"suno_transport", "suno_timeout", "suno_unavailable", "suno_upload_transport"}
UNKNOWN_SUBMIT_FAILURES = PRE_SUBMIT_FAILURES | {"suno_mcp_response", "suno_generation_failed"}
DOWNLOAD_RECOVERY_ERRORS = {
    "suno_timeout", "suno_transport", "suno_unavailable", "suno_download_failed",
    "suno_download_expired", "suno_invalid_mp3", "suno_incomplete_mp3",
}
POLICY_REFUSALS = {"suno_copyright_rejected", "suno_content_rejected"}


def _signed_url(url: str) -> str:
    if not isinstance(url, str):
        raise SunoError("suno_asset_url")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise SunoError("suno_asset_url")
    return url


class SunoGenerator:
    name = "suno"

    def __init__(self, *, token_file=None, model=None, duration=None, audio_influence=None,
                 timeout_s=240, approve_download=False):
        self.token_file = Path(token_file or os.environ.get("SUNO_TOKEN_FILE", "~/.config/musepal/suno.json"))
        self.model = model or os.environ.get("SUNO_MODEL", "v6-mini")
        self.duration = duration
        self.audio_influence = audio_influence
        self.timeout_s = timeout_s
        self.approve_download = approve_download
        if not 1 <= timeout_s <= 900:
            raise ValueError("Suno timeout must be 1–900 seconds")
        if duration is not None and not 15 <= duration <= 360:
            raise ValueError("Suno duration must be 15–360 seconds")
        if audio_influence is not None and not 0 <= audio_influence <= 1:
            raise ValueError("Suno audio influence must be 0–1")

    @classmethod
    def from_env(cls):
        length = os.environ.get("SUNO_DURATION_S")
        influence = os.environ.get("SUNO_AUDIO_INFLUENCE")
        return cls(duration=float(length) if length else None,
                   audio_influence=float(influence) if influence else None,
                   timeout_s=float(os.environ.get("SUNO_TIMEOUT_S", "240")),
                   approve_download=os.environ.get("SUNO_APPROVE_DOWNLOAD_CREDIT") == "1")

    def generate(self, req: SongRequest, out_path: str, *, on_status=None,
                 priority="normal", cancel=None) -> SongResult:
        if priority != "normal":
            raise SunoError("suno_priority_unsupported")
        try:
            return self._cover(req, out_path, adult_audio=False, on_status=on_status, cancel=cancel)
        except SunoError as error:
            if not req.checkpoint and error.code in PRE_SUBMIT_FAILURES:
                raise SunoError(error.code, fallback_safe=True) from None
            raise

    def generate_adult(self, req: SongRequest, out_path: str, *, on_status=None,
                       on_event=None, confirm_download=None) -> SongResult:
        """Used only by the explicitly authorized local adult test and CLI."""
        return self._cover(req, out_path, adult_audio=True, on_status=on_status, cancel=None,
                           on_event=on_event, confirm_download=confirm_download)

    def _cover(self, req, out_path, *, adult_audio, on_status, cancel, on_event=None,
               confirm_download=None) -> SongResult:
        started = time.monotonic()
        deadline = started + self.timeout_s
        timings = {}
        state = req.checkpoint

        def remaining(limit: float) -> float:
            if cancel is not None and cancel.is_set():
                raise GenerationCancelled("cancelled")
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise SunoError("suno_timeout")
            return min(limit, seconds)

        def pause() -> None:
            seconds = remaining(2)
            if cancel is None:
                time.sleep(seconds)
            elif cancel.wait(seconds):
                raise GenerationCancelled("cancelled")

        def emit(name: str, **evidence) -> None:
            if on_event:
                on_event(name, {"elapsed_s": round(time.monotonic() - started, 3), **evidence})

        def advance(**fields) -> None:
            nonlocal state
            state = state | fields
            req.save(**state)

        if state and (state.get("provider") != self.name or state.get("phase") not in ("accepted", "selected")):
            raise SunoError("suno_submission_unknown")
        remaining(1)
        with open_http() as http:
            client = McpClient(http, TokenFile(self.token_file.expanduser(), http))

            def call(name: str, args: dict, limit=20) -> dict:
                for attempt in range(10):
                    try:
                        return client.call(name, args, timeout=remaining(limit))
                    except SunoError as busy:
                        # rate_limited is refused before processing (no credit used), so resending is safe.
                        if busy.code != "suno_rate_limited" or attempt == 9:
                            raise
                        time.sleep(remaining(4))

            def credit_snapshot() -> dict[str, int]:
                # Best effort; never treat missing statistics as evidence of no spend.
                try:
                    account = call("account-usage", {}, limit=3).get("suno_account") or {}
                except SunoError:
                    return {}
                return {k: account[k] for k in ("credits_remaining", "download_credits_remaining")
                        if isinstance(account, dict) and type(account.get(k)) is int}

            lyrics = req.lyrics
            credits_before = {}
            if not state:
                source_id, uploaded = self._upload(http, req.melody_wav, call, pause, remaining, emit, timings)
                if adult_audio:
                    lyrics = (uploaded.get("metadata") or {}).get("lyrics")
                    if not isinstance(lyrics, str) or not lyrics.strip():
                        raise SunoError("suno_lyrics_unrecognized")
                args = {"id": source_id, "idempotency_key": uuid.uuid4().hex,
                        "model": self.model, "style": req.style}
                if lyrics:
                    args["lyrics"] = lyrics
                if self.duration is not None:
                    args["duration"] = self.duration
                if self.audio_influence is not None:
                    args["controls"] = {"audio_influence": self.audio_influence}
                if not req.vocals:
                    # The official Cover schema exposes negative_style, but no instrumental flag.
                    args["negative_style"] = "vocals, singing, spoken words"
                params = {k: v for k, v in args.items() if k not in ("idempotency_key", "lyrics", "id")}
                params["lyrics_supplied"] = bool(lyrics)
                if adult_audio:
                    credits_before = credit_snapshot()
                    emit("cover_parameters", recognized_lyrics=lyrics, submitted_lyrics=lyrics,
                         parameters={"id": source_id, **{k: v for k, v in params.items()
                                                        if k != "lyrics_supplied"}},
                         observed_credits=credits_before, review_s=timings["upload_review_s"])
                if on_status:
                    on_status("fal_queue")  # Existing board waiting LED uses this stage.
                # Initialize before the paid request so loss of the handshake is clearly pre-submit.
                client.initialize(remaining(20))
                remaining(1)
                advance(provider=self.name, phase="submit_pending", source_audio_id=source_id,
                        params=params, idempotency_key=args["idempotency_key"])
                before = time.monotonic()
                try:
                    for attempt in range(30):  # Suno answers not_ready while the uploaded source is finishing
                        try:
                            cover = call("audio-covers-create", args)
                            break
                        except SunoError as busy:
                            if busy.code != "suno_not_ready" or attempt == 29:
                                raise
                            time.sleep(remaining(3))
                    _check_clip(cover, "suno_generation_failed")
                    clip_ids = cover.get("clip_ids") or [_clip_id(cover)]
                    if not isinstance(clip_ids, list) or any(not isinstance(i, str) or not i for i in clip_ids):
                        raise SunoError("suno_mcp_response")
                except SunoError as error:
                    if error.code in UNKNOWN_SUBMIT_FAILURES:
                        raise SunoError("suno_submission_unknown") from None
                    raise
                timings["cover_submit_s"] = round(time.monotonic() - before, 3)
                advance(phase="accepted", request_id=cover.get("request_id") or cover.get("job_id"),
                        clip_ids=list(dict.fromkeys(clip_ids)), generation_credits=cover.get("credits_used"))
                emit("cover_accepted", clip_ids=state["clip_ids"], seconds=timings["cover_submit_s"])

            if state["phase"] == "accepted":
                if on_status:
                    on_status("generating")
                before = time.monotonic()
                selected = self._wait_for_cover(call, pause, state["clip_ids"])
                metadata = selected.get("metadata") or {}
                timings["cover_wait_s"] = round(time.monotonic() - before, 3)
                advance(phase="selected", clip_id=_clip_id(selected),
                        model=metadata.get("model") or state["params"]["model"],
                        duration=selected.get("duration") or metadata.get("duration"))
                emit("cover_complete", clip_id=state["clip_id"], seconds=timings["cover_wait_s"])

            download = {}
            if not Path(out_path).is_file():
                before = time.monotonic()
                approved = self.approve_download
                if adult_audio and confirm_download:
                    balance = credit_snapshot().get("download_credits_remaining")
                    approved = confirm_download(state["clip_id"], balance, remaining(100))
                if adult_audio and not approved:
                    raise SunoError("suno_download_not_approved")
                if on_status:
                    on_status("suno_download")
                download = self._download_selected(call, pause, remaining, advance, state, approved)
                url = _signed_url(download.get("url"))
                try:
                    _download_mp3(http, url, out_path, remaining(35), deadline, state["duration"], cancel=cancel)
                except SunoError as error:
                    if error.code != "suno_download_failed":
                        raise
                    # GET of the same asset is safe to retry. Never replay the credit confirmation.
                    _download_mp3(http, url, out_path, remaining(35), deadline, state["duration"], cancel=cancel)
                timings["download_s"] = round(time.monotonic() - before, 3)
                emit("mp3_downloaded", clip_id=state["clip_id"], seconds=timings["download_s"])
            else:
                _validate_mp3(Path(out_path), state["duration"])
            credits_after = credit_snapshot() if adult_audio else {}

        params = state["params"]
        if adult_audio:
            params = params | {"lyrics": lyrics}
        return SongResult(out_path, self.name, time.monotonic() - started, {
            "model": state["model"], "source_audio_id": state["source_audio_id"],
            "request_id": state["request_id"], "clip_ids": state["clip_ids"],
            "song_id": state["clip_id"], "params": params, "timings": timings,
            "generation_credits": state["generation_credits"],
            "download_credit_confirmed": bool(state.get("confirmation_acknowledged")),
            "download_confirmation_attempted": bool(state.get("confirmation_started")),
            "download_credits_remaining": download.get("credits_remaining"),
            "observed_account_credits": {"before": credits_before, "after": credits_after},
        })

    @staticmethod
    def _upload(http, melody_wav, call, pause, remaining, emit, timings):
        started = time.monotonic()
        ticket = call("audio-upload-create", {"title": "MusePal reference melody"})
        source_id = _clip_id(ticket)
        try:
            with Path(melody_wav).open("rb") as fp:
                response = http.put(_signed_url(ticket.get("upload_url")), content=fp,
                                    headers={"Content-Length": str(os.fstat(fp.fileno()).st_size)},
                                    timeout=remaining(25))
                response.raise_for_status()
        except httpx.TimeoutException:
            raise SunoError("suno_timeout") from None
        except httpx.RequestError:
            raise SunoError("suno_upload_transport") from None
        except httpx.HTTPStatusError as error:
            code = safe_error({"code": error.response.status_code})
            raise SunoError("suno_upload_failed" if code == "suno_generation_failed" else code) from None
        timings["upload_s"] = round(time.monotonic() - started, 3)
        emit("uploaded", source_audio_id=source_id, seconds=timings["upload_s"])
        started = time.monotonic()
        uploaded = call("audio-upload-complete", {"id": source_id})
        while True:
            _check_clip(uploaded, "suno_upload_failed")
            if uploaded.get("status") == "complete":
                break
            pause()
            uploaded = call("audio-retrieve", {"id": source_id})
        timings["upload_review_s"] = round(time.monotonic() - started, 3)
        return source_id, uploaded

    @staticmethod
    def _wait_for_cover(call, pause, clip_ids):
        while True:
            status = call("audio-wait", {"ids": clip_ids, "until": "complete"}, limit=55)
            clips = status.get("clips") or [status]
            if not isinstance(clips, list) or any(not isinstance(item, dict) for item in clips):
                raise SunoError("suno_mcp_response")
            for item in clips:
                reason = safe_error(item)
                if reason in POLICY_REFUSALS:
                    raise SunoError(reason)
            finished = {item.get("id"): item for item in clips if item.get("status") == "complete"}
            for clip_id in clip_ids:
                if clip_id in finished:
                    return finished[clip_id]
            if len(clips) == len(clip_ids) and all(_failed(item) for item in clips):
                _check_clip(clips[0], "suno_generation_failed")
            pause()

    def _download_selected(self, call, pause, remaining, advance, state, approved):
        clip_id = state["clip_id"]
        args = {"id": clip_id, "format": "mp3"}
        confirmed = state.get("confirmation_started", False)
        while True:
            download = call("audio-download", args, limit=55)
            if download.get("status") == "requires_credit":
                if confirmed:
                    raise SunoError("suno_download_confirmation_unknown")
                if not approved:
                    raise SunoError("suno_download_requires_credit")
                remaining(1)
                advance(confirmation_started=True)
                confirmed = True
                download = call("audio-download", args | {"confirm": True}, limit=55)
                if download.get("status") in ("ok", "processing"):
                    advance(confirmation_acknowledged=True)
            if download.get("status") == "ok":
                return download
            if download.get("status") != "processing":
                reason = safe_error(download)
                raise SunoError("suno_download_failed" if reason == "suno_generation_failed" else reason)
            pause()


def _clip_id(data: dict) -> str:
    identifier = data.get("id")
    if not isinstance(identifier, str) or not identifier:
        raise SunoError("suno_mcp_response")
    return identifier


def _failed(data: dict) -> bool:
    return data.get("status") in ("error", "failed", "rejected") or bool(data.get("error"))


def _check_clip(data: dict, fallback: str) -> None:
    error = safe_error(data)
    if error != "suno_generation_failed":
        raise SunoError(error)
    if _failed(data):
        raise SunoError(fallback)


def _download_mp3(http, url: str, out_path: str, timeout: float, deadline: float, expected_s, *, cancel=None) -> None:
    destination = Path(out_path)
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".mp3", delete=False) as fp:
        path = Path(fp.name)
        try:
            # The presigned asset gets no MCP Authorization header.
            with http.stream("GET", url, timeout=timeout) as response:
                response.raise_for_status()
                count = 0
                for chunk in response.iter_bytes():
                    if cancel is not None and cancel.is_set():
                        raise GenerationCancelled("cancelled")
                    if time.monotonic() >= deadline:
                        raise SunoError("suno_timeout")
                    count += len(chunk)
                    if count > MAX_MP3_BYTES:
                        raise SunoError("suno_invalid_mp3")
                    fp.write(chunk)
            fp.flush()
            _validate_mp3(path, expected_s)
            path.replace(destination)
        except httpx.TimeoutException:
            raise SunoError("suno_timeout") from None
        except httpx.HTTPStatusError as error:
            code = "suno_download_expired" if error.response.status_code in (403, 404, 410) else "suno_download_failed"
            raise SunoError(code) from None
        except httpx.HTTPError:
            raise SunoError("suno_download_failed") from None
        finally:
            path.unlink(missing_ok=True)



def _validate_mp3(path: Path, expected_s) -> None:
    try:
        info = sf.info(path)
    except sf.LibsndfileError:
        raise SunoError("suno_invalid_mp3") from None
    if info.format != "MP3" or info.frames <= 0:
        raise SunoError("suno_invalid_mp3")
    if isinstance(expected_s, (int, float)) and expected_s > 0:
        if abs(info.duration - expected_s) > max(0.75, expected_s * 0.03):
            raise SunoError("suno_incomplete_mp3")
