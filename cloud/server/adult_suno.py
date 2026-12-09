"""Run one private, explicitly consented adult hardware trial against official Suno MCP."""

from __future__ import annotations

import argparse
import io
import ipaddress
import json
import logging
import os
import secrets
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles

from musepal.generators import SongRequest
from musepal.pipeline import creation_title, to_device_wav
from musepal.suno import SunoGenerator
from musepal.suno_mcp import SunoError

log = logging.getLogger("musepal.adult")
STYLE = ("gentle acoustic Mandarin song, clear Mandarin lead singing the supplied lyrics, "
         "warm piano and light acoustic guitar, preserve the reference melody")


def recording_info(data: bytes) -> dict:
    try:
        audio, rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
        info = sf.info(io.BytesIO(data))
    except (ValueError, sf.LibsndfileError):
        raise HTTPException(422, "invalid recording WAV") from None
    if (info.format, info.subtype, rate, info.channels) != ("WAV", "PCM_16", 16000, 1):
        raise HTTPException(422, "expected 16 kHz mono PCM16 WAV")
    if not 1.5 <= info.duration <= 12.1:
        raise HTTPException(422, "recording is outside the firmware's 1.5–12 second range")
    return {"duration_s": round(info.duration, 3), "bytes": len(data), "sample_rate": rate,
            "channels": info.channels, "format": info.subtype,
            "rms": round(float(np.sqrt(np.mean(audio ** 2))), 5),
            "peak": round(float(np.max(np.abs(audio))), 5)}


def approved_lan(host: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        return False
    return any(ip in ipaddress.IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def trial_app(backend, data_dir: Path, web: Path, device: str):
    trial = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    trial.mount("/app", StaticFiles(directory=web, html=True), name="parent")
    ready = data_dir / "arm-once"
    claimed = data_dir / "claimed"
    approval = data_dir / "approve-download"
    preapproved_jobs: set[str] = set()  # trials armed with "download" in arm-once
    generator = SunoGenerator(model="v6-mini", duration=15, timeout_s=305)

    def run(job: dict, work: Path, info: dict, started: float) -> None:
        jid = job["job_id"]
        events = []
        evidence = work / "report.json"

        def write_report(**fields) -> None:
            report = {"job_id": jid, "input": info, "events": events, **fields}
            temp = evidence.with_suffix(".tmp")
            temp.write_text(json.dumps(report, ensure_ascii=False, indent=2))
            temp.replace(evidence)

        def event(stage, fields) -> None:
            events.append({"stage": stage, **fields})
            write_report(status="processing")
            log.info("%s %s", jid, stage)

        def approve(clip_id, remaining, wait_s) -> bool:
            if job["job_id"] in preapproved_jobs:
                # The operator armed this trial with "download": one official download was approved up front.
                event("download_preapproved", {"clip_id": clip_id, "reported_balance": remaining})
                return True
            event("download_approval_required", {"clip_id": clip_id, "reported_balance": remaining})
            job["stage"] = "download_approval_required"
            deadline = time.monotonic() + wait_s
            while time.monotonic() < deadline:
                if approval.exists() and approval.read_text().strip() == clip_id:
                    approval.unlink()
                    return True
                time.sleep(0.25)
            return False

        def status(stage):
            job.update(stage=stage, progress=0.4 if stage == "fal_queue" else 0.6)

        try:
            job.update(status=backend.JobStatus.processing, stage="suno_upload", progress=0.15,
                       provider_started=True)
            backend._save_job(job)
            event("board_recording_saved", {"seconds_since_http": round(time.monotonic() - started, 3)})
            result = generator.generate_adult(
                SongRequest(str(work / "hum.wav"), "", STYLE), str(work / "cover.mp3"),
                on_status=status, on_event=event, confirm_download=approve,
            )
            job.update(stage="encode", progress=0.9)
            encode_started = time.monotonic()
            wav = str(work / "device.wav")
            duration = to_device_wav(result.path, wav)
            wav_info = sf.info(wav)
            if (wav_info.samplerate, wav_info.channels, wav_info.subtype) != (16000, 1, "PCM_16"):
                raise SunoError("suno_invalid_device_wav")
            sid = "s_" + secrets.token_hex(5)
            song = backend.Song(song_id=sid, device_id=device, title=creation_title(job["created_at"]),
                                duration_s=round(duration, 2), url=f"/v1/songs/{sid}/audio",
                                created_at=job["created_at"], kind="full", job_id=jid)
            timings = result.meta["timings"] | {"encode_s": round(time.monotonic() - encode_started, 3),
                                                "http_to_song_s": round(time.monotonic() - started, 3)}
            backend._store_song(song, result.path, wav, {
                "provider": result.provider, "provider_meta": result.meta, "lyrics_source": "suno_adult_asr",
                "lyrics": result.meta["params"]["lyrics"], "timings": timings,
            })
            job.update(status=backend.JobStatus.done, stage="done", progress=1, song_id=sid)
            write_report(status="done", song_id=sid, title=song.title, duration_s=duration,
                         provider_meta=result.meta, timings=timings)
            log.info("%s complete, poll delivery %s", jid, sid)
        except SunoError as exc:
            job.update(status=backend.JobStatus.failed, stage="failed", error=exc.code)
            write_report(status="failed", error=exc.code)
            log.warning("%s failed: %s", jid, exc.code)
        except Exception:
            job.update(status=backend.JobStatus.failed, stage="failed", error="local_trial_failed")
            write_report(status="failed", error="local_trial_failed")
            log.exception("%s failed", jid)
        finally:
            backend._save_job(job)

    @trial.post("/v1/hums", response_model=backend.HumCreated, status_code=202, dependencies=backend.dev)
    async def adult_recording(device_id: str = Form(...), audio: UploadFile = File(...)):
        started = time.monotonic()
        if device_id != device:
            raise HTTPException(403, "not the authorized board")
        if not ready.is_file() or claimed.exists():
            raise HTTPException(409, "adult trial is unarmed or already used")
        data = await audio.read(backend.MAX_UPLOAD + 1)
        if len(data) > backend.MAX_UPLOAD:
            raise HTTPException(413, "recording too long")
        info = recording_info(data)
        jid = "j_" + secrets.token_hex(5)
        try:
            fd = os.open(claimed, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise HTTPException(409, "adult trial already used") from None
        with os.fdopen(fd, "w") as fp:
            fp.write(jid)
        try:
            preapproved = ready.read_text().strip().lower() == "download"
        except OSError:
            preapproved = False
        ready.unlink(missing_ok=True)
        work = data_dir / "work" / jid
        work.mkdir(mode=0o700, parents=True)
        (work / "hum.wav").write_bytes(data)
        job = {"job_id": jid, "device_id": device, "created_at": backend._now(),
               "status": backend.JobStatus.queued, "progress": 0.0, "generator": "suno_adult_once"}
        if preapproved:
            preapproved_jobs.add(jid)
        backend._jobs[jid] = job
        backend._device(device)
        backend._save_job(job)
        backend._pool.submit(run, job, work, info, started)
        log.info("%s received from the authorized ESP32: %d bytes, %.2f s, RMS %.5f",
                 jid, info["bytes"], info["duration_s"], info["rms"])
        return backend.HumCreated(job_id=jid)

    trial.mount("/", backend.app)
    return trial


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8768)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--web", type=Path, default=Path(__file__).resolve().parents[2] / "app" / "web")
    parser.add_argument("--local-config", type=Path, required=True)
    parser.add_argument("--authorized-adult-recording", action="store_true", required=True)
    args = parser.parse_args()
    if not approved_lan(args.host):
        parser.error("bind to an RFC 1918 LAN address")
    if args.data_dir.stat().st_mode & 0o077 or args.local_config.stat().st_mode & 0o077:
        parser.error("use a private data directory and a private local config")
    if any((args.data_dir / filename).exists() for filename in ("work", "arm-once", "claimed", "approve-download")):
        parser.error("use a new data directory for each authorized trial")
    config = json.loads(args.local_config.read_text())
    if len(config["device_token"]) < 24 or len(config["app_token"]) < 24:
        parser.error("use strong, independent local tokens")
    os.umask(0o077)
    os.environ.update(GENERATOR="suno", STORAGE="local", IOT_ENDPOINT="", SSM_PREFIX="", KEEP_WARM_S="0",
                      DATA_DIR=str(args.data_dir.resolve()), MUSEPAL_DEVICE_TOKEN=config["device_token"],
                      MUSEPAL_APP_TOKEN=config["app_token"], QUICK_AFTER_S="0")
    import uvicorn
    from server import app as backend

    uvicorn.run(trial_app(backend, args.data_dir.resolve(), args.web, config["device_id"]),
                host=args.host, port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
