"""MusePal mock API server.

Same routes and JSON shapes as the planned real backend, but with fake data:
- A hum upload creates a job that goes queued -> processing -> done in about 6 seconds.
- Finished songs are a generated short melody (WAV, 16 kHz, mono, 16-bit).
- Everything lives in memory and resets on restart.

Run:  uvicorn mock_server.app:app --reload --port 8000   (from the cloud/ folder)
Docs: http://localhost:8000/docs
"""

from __future__ import annotations

import io
from pathlib import Path
import math
import struct
import time
import uuid
import wave
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

app = FastAPI(
    title="MusePal API (mock)",
    version="0.1.0",
    description=(
        "Mock version of the MusePal backend: the device uploads a hum, the "
        "server turns it into a song, and the app lists and plays songs. "
        "Data is fake and in memory."
    ),
)

SAMPLE_RATE = 16000
QUEUED_S = 2.0      # seconds a job stays "queued"
PROCESSING_S = 4.0  # seconds a job stays "processing" before "done"


# ---------- models ----------

class JobStatus(str, Enum):
    queued = "queued"
    processing = "processing"
    done = "done"
    failed = "failed"


class Mode(str, Enum):
    play = "play"      # free play on the pads
    hum = "hum"        # hum-to-song
    sleep = "sleep"    # quiet mode


class HumCreated(BaseModel):
    job_id: str
    status: JobStatus = JobStatus.queued


class Job(BaseModel):
    job_id: str
    device_id: str
    status: JobStatus
    progress: float = Field(..., ge=0, le=1, description="0..1")
    song_id: Optional[str] = Field(None, description="Set when status is done")
    error: Optional[str] = Field(None, description="Set when status is failed")
    created_at: datetime
    stage: Optional[str] = Field(None, description="transcribe | render | generate | fal_queue | generating | "
                                                  "encode | done | failed. fal_queue = waiting in the AI provider's line")
    preview_song_id: Optional[str] = Field(None, description="Quick no-AI version, sent when the AI takes > ~30 s")


class JobList(BaseModel):
    items: list[Job]


def recent_jobs(records, device_id: str, limit: int):
    matches = (j for j in records if j["device_id"] == device_id)
    return sorted(matches, key=lambda j: j["created_at"], reverse=True)[:limit]


class Song(BaseModel):
    song_id: str
    device_id: str
    title: str
    duration_s: float
    url: str = Field(..., description="WAV, 16 kHz, mono, 16-bit")
    created_at: datetime
    kind: str = Field("full", description="full = AI song; quick = instant piano version sent while the AI is slow")
    job_id: Optional[str] = None
    lyrics: Optional[str] = None
    key: Optional[str] = None
    bpm: Optional[float] = None
    safety: Optional[dict] = None


class SongList(BaseModel):
    items: list[Song]


class DeviceDesired(BaseModel):
    volume: int = Field(60, ge=0, le=100)
    mode: Mode = Mode.play
    vocals: bool = True


class DeviceReported(BaseModel):
    fw: str = "0.1.0"
    battery: int = Field(87, ge=0, le=100, description="percent")
    rssi: int = Field(-55, description="Wi-Fi signal, dBm")
    online: bool = True


class Device(BaseModel):
    device_id: str
    desired: DeviceDesired
    reported: DeviceReported


class DevicePatch(BaseModel):
    volume: Optional[int] = Field(None, ge=0, le=100)
    mode: Optional[Mode] = None
    vocals: Optional[bool] = None


# ---------- in-memory store ----------

_jobs: dict[str, dict] = {}
_request_keys: dict[tuple[str, str], str] = {}
_songs: dict[str, Song] = {}
_devices: dict[str, Device] = {}

_TITLES = ["Moonlight Hop", "Puddle Parade", "Sleepy Cloud", "Rocket Snack",
           "Tiny Thunder", "Banana Waltz", "Starfish Song", "Rainy Window"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _device(device_id: str) -> Device:
    if device_id not in _devices:
        _devices[device_id] = Device(device_id=device_id,
                                     desired=DeviceDesired(),
                                     reported=DeviceReported())
    return _devices[device_id]


def _melody_wav(seed: int, seconds: float = 8.0) -> bytes:
    """A simple pentatonic melody so the app has real audio to play."""
    scale = [261.63, 293.66, 329.63, 392.00, 440.00, 523.25]
    note_len = 0.4
    n = int(SAMPLE_RATE * seconds)
    frames = bytearray()
    for i in range(n):
        t = i / SAMPLE_RATE
        k = int(t / note_len)
        f = scale[(k * 7 + seed) % len(scale)]
        tn = t - k * note_len
        env = min(1.0, tn * 40) * math.exp(-3 * tn)
        s = 0.35 * env * math.sin(2 * math.pi * f * t)
        frames += struct.pack("<h", int(s * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(bytes(frames))
    return buf.getvalue()


def _advance(job: dict) -> None:
    """Move a job forward based on how long ago it was created."""
    if job["status"] in (JobStatus.done, JobStatus.failed):
        return
    age = time.time() - job["t0"]
    if job.get("fail") and age >= QUEUED_S:
        job["status"], job["error"], job["progress"] = JobStatus.failed, "generation_failed", 0.0
    elif age < QUEUED_S:
        job["status"], job["progress"] = JobStatus.queued, 0.0
    elif age < QUEUED_S + PROCESSING_S:
        job["status"] = JobStatus.processing
        job["progress"] = round((age - QUEUED_S) / PROCESSING_S, 2)
    else:
        song_id = "s_" + uuid.uuid4().hex[:10]
        seed = len(_songs)
        _songs[song_id] = Song(
            song_id=song_id,
            device_id=job["device_id"],
            title=_TITLES[seed % len(_TITLES)],
            duration_s=8.0, job_id=job["job_id"], key="C major", bpm=150,
            lyrics="Twinkle softly, little star",
            url=f"/v1/songs/{song_id}/audio",
            created_at=_now(),
        )
        job["status"], job["progress"], job["song_id"] = JobStatus.done, 1.0, song_id


def _job_out(job: dict) -> Job:
    return Job(job_id=job["job_id"], device_id=job["device_id"], status=job["status"],
               progress=job["progress"], song_id=job.get("song_id"),
               error=job.get("error"), created_at=job["created_at"],
               stage="generating" if job["status"] == JobStatus.processing else job["status"].value)


# ---------- routes ----------

@app.get("/healthz", tags=["meta"])
def healthz():
    return {"ok": True}


@app.post("/v1/hums", response_model=HumCreated, status_code=202, tags=["hums"],
          summary="Upload a hum recording and start a song job")
async def create_hum(
    device_id: str = Form(..., examples=["musepal-001"]),
    audio: UploadFile = File(..., description="WAV, 16 kHz, mono, 16-bit, up to 15 s"),
    simulate_failure: bool = Form(False, description="Mock only: make this job fail"),
    idempotency_key: str | None = Header(None, min_length=1, max_length=128),
):
    data = await audio.read()
    if len(data) == 0:
        raise HTTPException(400, "empty audio")
    key = (device_id, idempotency_key) if idempotency_key is not None else None
    if key is not None and key in _request_keys:
        return HumCreated(job_id=_request_keys[key])
    job_id = "j_" + uuid.uuid4().hex[:10]
    if key is not None:
        _request_keys[key] = job_id
    _jobs[job_id] = {"job_id": job_id, "device_id": device_id, "t0": time.time(),
                     "created_at": _now(), "status": JobStatus.queued,
                     "progress": 0.0, "fail": simulate_failure}
    _device(device_id)
    return HumCreated(job_id=job_id)


@app.get("/v1/jobs/{job_id}", response_model=Job, tags=["hums"],
         summary="Poll a job (queued -> processing -> done/failed)")
def get_job(job_id: str):
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    _advance(job)
    return _job_out(job)


@app.get("/v1/devices/{device_id}/jobs", response_model=JobList, tags=["devices"])
def list_device_jobs(device_id: str, limit: int = Query(10, ge=1, le=100)):
    jobs = recent_jobs(list(_jobs.values()), device_id, limit)
    for job in jobs:
        _advance(job)
    return JobList(items=[_job_out(job) for job in jobs])


@app.get("/v1/songs", response_model=SongList, tags=["songs"],
         summary="List a device's songs, newest first")
def list_songs(device_id: str = Query(..., examples=["musepal-001"])):
    for j in _jobs.values():
        _advance(j)
    items = sorted((s for s in _songs.values() if s.device_id == device_id),
                   key=lambda s: s.created_at, reverse=True)
    return SongList(items=items)


@app.get("/v1/songs/{song_id}", response_model=Song, tags=["songs"])
def get_song(song_id: str):
    s = _songs.get(song_id)
    if not s:
        raise HTTPException(404, "song not found")
    return s


@app.get("/v1/songs/{song_id}/audio", tags=["songs"],
         responses={200: {"content": {"audio/wav": {}}}},
         summary="Song audio (WAV). Real backend will redirect to an S3 link.")
def get_song_audio(song_id: str):
    if song_id not in _songs:
        raise HTTPException(404, "song not found")
    seed = list(_songs).index(song_id)
    return Response(_melody_wav(seed), media_type="audio/wav")


@app.get("/v1/devices/{device_id}", response_model=Device, tags=["devices"],
         summary="Device settings (desired) and status (reported)")
def get_device(device_id: str):
    return _device(device_id)


@app.patch("/v1/devices/{device_id}", response_model=Device, tags=["devices"],
           summary="Change volume or mode (real backend pushes this via Device Shadow)")
def patch_device(device_id: str, body: DevicePatch):
    d = _device(device_id)
    if body.volume is not None:
        d.desired.volume = body.volume
    if body.mode is not None:
        d.desired.mode = body.mode
    if body.vocals is not None:
        d.desired.vocals = body.vocals
    return d


# Seed one device with two finished songs so the app has data on first launch.
def _seed() -> None:
    _device("musepal-001")
    for _ in range(2):
        jid = "j_seed" + uuid.uuid4().hex[:4]
        _jobs[jid] = {"job_id": jid, "device_id": "musepal-001", "t0": 0.0,
                      "created_at": _now(), "status": JobStatus.queued, "progress": 0.0}
        _advance(_jobs[jid])


_seed()


# Parent web app (app/web) is served from the same origin at /app/, so the browser needs no CORS.
_WEB = Path(__file__).resolve().parent.parent.parent / "app" / "web"
if _WEB.is_dir():
    from fastapi.staticfiles import StaticFiles
    app.mount("/app", StaticFiles(directory=_WEB, html=True), name="web")
