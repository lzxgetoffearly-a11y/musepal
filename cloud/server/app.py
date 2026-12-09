"""MusePal real backend. Same routes and JSON shapes as mock_server/app.py (docs/API.md).

POST /v1/hums runs the real pipeline in a worker thread:
  hum -> notes -> lyrics -> fal ACE-Step cover -> 16 kHz WAV -> storage (local folder or S3)

Env (cloud/.env locally; /etc/musepal.env on EC2):
  FAL_KEY               fal.ai key (required unless GENERATOR=fake)
  GENERATOR             fal_acestep (default) | fake
  STORAGE               local (default) | s3
  S3_BUCKET             bucket name when STORAGE=s3
  DATA_DIR              local data folder (default cloud/data)
  MUSEPAL_DEVICE_TOKEN  if set, every /v1 request must send header X-Device-Token with it
  DAILY_SONG_LIMIT      songs per device per UTC day (default 30) -- caps fal spend

Run locally:  .venv/bin/uvicorn server.app:app --host 0.0.0.0 --port 8000   (from cloud/)
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

CLOUD = Path(__file__).resolve().parent.parent
load_dotenv(CLOUD / ".env")


def _load_ssm_secrets() -> None:
    """On EC2: secrets live in SSM Parameter Store (encrypted), never in files or code."""
    prefix = os.environ.get("SSM_PREFIX")
    if not prefix:
        return
    import boto3
    ssm = boto3.client("ssm", region_name=os.environ.get("AWS_REGION", "us-east-1"))
    for name, env in (("fal_key", "FAL_KEY"), ("device_token", "MUSEPAL_DEVICE_TOKEN"),
                      ("app_token", "MUSEPAL_APP_TOKEN")):
        try:
            os.environ[env] = ssm.get_parameter(Name=f"{prefix}/{name}", WithDecryption=True)["Parameter"]["Value"]
        except ssm.exceptions.ParameterNotFound:
            pass


_load_ssm_secrets()

from mock_server.app import (  # noqa: E402  reuse the exact API models
    Device, DevicePatch, DeviceDesired, DeviceReported, HumCreated, Job, JobStatus, Song, SongList,
)
from musepal.generators import GenerationCancelled  # noqa: E402
from musepal.output_safety import UnsafeOutput
from musepal.pipeline import HumTooQuiet, generate_song, prepare, quick_song  # noqa: E402

log = logging.getLogger("musepal")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

DATA = Path(os.environ.get("DATA_DIR", CLOUD / "data"))
DATA.mkdir(parents=True, exist_ok=True)
MAX_UPLOAD = 2_000_000  # ~60 s of 16 kHz 16-bit mono
DAILY_LIMIT = int(os.environ.get("DAILY_SONG_LIMIT", "30"))
TOKEN = os.environ.get("MUSEPAL_DEVICE_TOKEN", "")
APP_TOKEN = os.environ.get("MUSEPAL_APP_TOKEN", "")  # parent app: read + settings only


# ---------- storage ----------

class LocalStore:
    def __init__(self, root: Path):
        self.root = root

    def put(self, key: str, path: str, content_type: str) -> None:
        dst = self.root / key
        dst.parent.mkdir(parents=True, exist_ok=True)
        if Path(path).resolve() != dst.resolve():
            dst.write_bytes(Path(path).read_bytes())

    def put_json(self, key: str, obj: dict) -> None:
        dst = self.root / key
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(obj, ensure_ascii=False, default=str))

    def list_json(self, prefix: str) -> list[dict]:
        d = self.root / prefix
        return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []

    def response(self, key: str, media_type: str):
        p = self.root / key
        if not p.exists():
            raise HTTPException(404, "audio missing")
        return FileResponse(p, media_type=media_type)


class S3Store:
    def __init__(self, bucket: str):
        import boto3
        self.s3 = boto3.client("s3")
        self.bucket = bucket

    def put(self, key: str, path: str, content_type: str) -> None:
        self.s3.upload_file(path, self.bucket, key, ExtraArgs={"ContentType": content_type})

    def put_json(self, key: str, obj: dict) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, ContentType="application/json",
                           Body=json.dumps(obj, ensure_ascii=False, default=str).encode())

    def list_json(self, prefix: str) -> list[dict]:
        out = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            for o in page.get("Contents", []):
                if o["Key"].endswith(".json"):
                    body = self.s3.get_object(Bucket=self.bucket, Key=o["Key"])["Body"].read()
                    out.append(json.loads(body))
        return out

    def response(self, key: str, media_type: str):
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=key)
        except self.s3.exceptions.NoSuchKey:
            raise HTTPException(404, "audio missing")
        return StreamingResponse(obj["Body"].iter_chunks(32768), media_type=media_type,
                                 headers={"Content-Length": str(obj["ContentLength"])})


store = S3Store(os.environ["S3_BUCKET"]) if os.environ.get("STORAGE") == "s3" else LocalStore(DATA / "store")


# ---------- state ----------

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_songs: dict[str, Song] = {}
_devices: dict[str, Device] = {}
_pool = ThreadPoolExecutor(max_workers=2)
_last_seen: dict[str, float] = {}     # device_id -> last request time (heartbeat or any call)
_last_fal = {"t": 0.0}                 # last time fal did any work
KEEP_WARM_S = int(os.environ.get("KEEP_WARM_S", "240"))       # ping fal this often...
ACTIVE_WINDOW_S = int(os.environ.get("ACTIVE_WINDOW_S", "1800"))  # ...while a device was seen in the last 30 min


IOT_ENDPOINT = os.environ.get("IOT_ENDPOINT", "")
_iot = None


def _publish(device_id: str, topic: str, payload: dict) -> None:
    """Push a message to the board over AWS IoT Core MQTT (topic musepal/<device>/<topic>)."""
    global _iot
    if not IOT_ENDPOINT:
        return
    try:
        if _iot is None:
            import boto3
            _iot = boto3.client("iot-data", endpoint_url=f"https://{IOT_ENDPOINT}",
                                region_name=os.environ.get("AWS_REGION", "us-east-1"))
        _iot.publish(topic=f"musepal/{device_id}/{topic}", qos=1,
                     payload=json.dumps(payload, ensure_ascii=False).encode())
        log.info("mqtt -> musepal/%s/%s %s", device_id, topic, payload)
    except Exception:  # noqa: BLE001
        log.exception("mqtt publish failed")


_active_jobs = {"n": 0}                # jobs currently in the pipeline
_ping_cancel = threading.Event()      # set when a real job arrives: withdraws a queued keep-warm ping


def _ping() -> None:
    """Keep-warm ping at LOW priority, skipped while a real song is being made, cancelled when one arrives."""
    from musepal.warm import fal_ping
    if _active_jobs["n"]:
        return
    _ping_cancel.clear()
    _last_fal["t"] = time.time()
    try:
        log.info("fal keep-warm ping took %.1fs", fal_ping(cancel=_ping_cancel))
    except GenerationCancelled:
        log.info("fal keep-warm ping cancelled: a real song came in")
    except Exception:  # noqa: BLE001
        log.exception("fal keep-warm ping failed")


def _keep_warm_loop() -> None:
    from musepal.warm import warm_transcriber
    try:
        log.info("transcriber warm-up took %.1fs", warm_transcriber())
    except Exception:  # noqa: BLE001
        log.exception("transcriber warm-up failed")
    if os.environ.get("GENERATOR", "fal_acestep") != "fal_acestep" or KEEP_WARM_S <= 0:
        return
    # Restarts (deploys) wipe _last_seen; warm fal once right away so the next
    # hum after a deploy doesn't hit a ~60 s cold start. Costs ~$0.0006.
    _ping()
    while True:
        time.sleep(30)
        now = time.time()
        active = any(now - t < ACTIVE_WINDOW_S for t in _last_seen.values())
        if active and now - _last_fal["t"] > KEEP_WARM_S:
            _ping()


threading.Thread(target=_keep_warm_loop, daemon=True, name="keep-warm").start()

for raw in store.list_json("meta/songs/"):
    s = Song(**{k: raw[k] for k in Song.model_fields if k in raw})
    _songs[s.song_id] = s
for raw in store.list_json("meta/devices/"):
    d = Device(**raw)
    _devices[d.device_id] = d
log.info("loaded %d songs, %d devices from %s", len(_songs), len(_devices), type(store).__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _device(device_id: str) -> Device:
    if device_id not in _devices:
        _devices[device_id] = Device(device_id=device_id, desired=DeviceDesired(),
                                     reported=DeviceReported(online=False))
    return _devices[device_id]


def _save_device(d: Device) -> None:
    store.put_json(f"meta/devices/{d.device_id}.json", d.model_dump(mode="json"))


def _songs_today(device_id: str) -> int:
    today = _now().date()
    n = sum(1 for s in _songs.values() if s.device_id == device_id and s.created_at.date() == today)
    n += sum(1 for j in _jobs.values() if j["device_id"] == device_id
             and j["status"] in (JobStatus.queued, JobStatus.processing))
    return n


def _save_job(job: dict) -> None:
    """Jobs survive a server restart: state lives next to the hum in DATA/work/<job_id>/job.json."""
    p = DATA / "work" / job["job_id"] / "job.json"
    p.write_text(json.dumps({k: (v.value if isinstance(v, JobStatus) else v) for k, v in job.items()}, default=str))


QUICK_AFTER_S = float(os.environ.get("QUICK_AFTER_S", "0"))  # >0: send a no-AI quick version after this many s.
# Off by default (Austin 2026-12-07: AI songs only).


def _store_song(song: Song, full_path: str, device_wav: str, meta: dict) -> None:
    store.put(f"songs/{song.song_id}.wav", device_wav, "audio/wav")
    if full_path.endswith(".mp3"):
        store.put(f"songs/{song.song_id}.mp3", full_path, "audio/mpeg")
    store.put_json(f"meta/songs/{song.song_id}.json", song.model_dump(mode="json") | meta)
    with _lock:
        _songs[song.song_id] = song


def _to_mp3(wav: str) -> str:
    """Best effort: an mp3 for the parent app (?format=mp3). Returns the wav path if ffmpeg is missing."""
    mp3 = str(Path(wav).with_suffix(".mp3"))
    try:
        import subprocess
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-b:a", "128k", mp3],
                       check=True, timeout=60)
        return mp3
    except Exception:  # noqa: BLE001
        return wav


def _set_stage(job_id: str, stage: str) -> None:
    job = _jobs[job_id]
    if job.get("stage") == stage:
        return
    job["stage"] = stage
    if stage in ("fal_queue", "generating"):
        job["status"] = JobStatus.processing
        _publish(job["device_id"], "job_status", {"job_id": job_id, "stage": stage})
    log.info("job %s stage -> %s", job_id, stage)


def _run(job_id: str, hum_path: str) -> None:
    job = _jobs[job_id]
    _active_jobs["n"] += 1
    _ping_cancel.set()  # a queued keep-warm ping must not sit in front of a real song

    def progress(stage: str, frac: float) -> None:
        job["status"], job["progress"], job["stage"] = JobStatus.processing, frac, stage

    t0 = time.time()
    work = DATA / "work" / job_id
    full_done = threading.Event()
    quick_lock = threading.Lock()
    quick: dict = {}

    def send_quick(prep) -> None:
        """Runs QUICK_AFTER_S after the job started, unless the AI song is already done."""
        if full_done.wait(max(0.0, QUICK_AFTER_S - (time.time() - t0))):
            return
        try:
            tq = time.time()
            full, dev, dur = quick_song(prep)
            full = _to_mp3(full)
            with quick_lock:
                if full_done.is_set():
                    return
                sid = "s_" + uuid.uuid4().hex[:10]
                song = Song(song_id=sid, device_id=job["device_id"], title=prep.title + "（快速版）",
                            duration_s=dur, url=f"/v1/songs/{sid}/audio", created_at=_now(),
                            kind="quick", job_id=job_id)
                _store_song(song, full, dev, {"lyrics": "", "key": prep.tr.key, "bpm": prep.tr.bpm,
                                              "provider": "quick", "made_after_s": round(time.time() - t0, 2)})
                quick.update(song_id=sid, at_s=round(time.time() - t0, 2), render_s=round(time.time() - tq, 2))
                job["preview_song_id"] = sid
                _save_job(job)
            log.info("job %s: AI slow, sent quick version %s at %.1fs", job_id, sid, time.time() - t0)
            _publish(job["device_id"], "song_ready", {"job_id": job_id, "song_id": sid, "title": song.title,
                                                      "duration_s": dur, "kind": "quick"})
        except Exception:  # noqa: BLE001
            log.exception("job %s: quick version failed", job_id)

    try:
        prep = prepare(hum_path, str(work), stem="p_" + job_id, progress=progress)
        if QUICK_AFTER_S > 0:
            threading.Thread(target=send_quick, args=(prep,), daemon=True, name=f"quick-{job_id}").start()
        _last_fal["t"] = time.time()
        try:
            out = generate_song(prep, progress=progress, on_status=lambda st: _set_stage(job_id, st))
        except UnsafeOutput:
            with quick_lock:
                full_done.set()
            raise
        except Exception:
            with quick_lock:
                full_done.set()
            if quick:  # the child already heard the quick version: finish with that instead of an error
                job.update(status=JobStatus.done, progress=1.0, song_id=quick["song_id"], stage="done",
                           error=None)
                _save_job(job)
                log.exception("job %s: AI failed, keeping quick version %s", job_id, quick["song_id"])
                return
            raise
        _last_fal["t"] = time.time()
        with quick_lock:
            full_done.set()
        song_id = "s_" + uuid.uuid4().hex[:10]
        song = Song(song_id=song_id, device_id=job["device_id"], title=out.title,
                    duration_s=out.duration_s, url=f"/v1/songs/{song_id}/audio", created_at=_now(),
                    kind="full", job_id=job_id)
        timings = out.timings | {"total_s": round(time.time() - t0, 2), "quick_used": bool(quick)}
        if quick:
            timings |= {"quick_sent_at_s": quick["at_s"], "quick_render_s": quick["render_s"]}
        _store_song(song, out.song_path, out.device_wav, {
            "lyrics": out.lyrics, "key": out.key, "bpm": out.bpm, "notes": out.notes, "safety": out.safety,
            "timings": timings, "provider": out.provider, "preview_song_id": quick.get("song_id"),
        })
        store.put(f"hums/{job_id}.wav", hum_path, "audio/wav")
        job.update(status=JobStatus.done, progress=1.0, song_id=song_id, stage="done")
        _save_job(job)
        log.info("job %s done in %.1fs: %s", job_id, time.time() - t0, timings)
        _publish(job["device_id"], "song_ready", {"job_id": job_id, "song_id": song_id, "title": song.title,
                                                  "duration_s": song.duration_s, "kind": "full"})
    except UnsafeOutput:
        job.update(status=JobStatus.failed, error="unsafe_output", stage="failed")
        _save_job(job)
        _publish(job["device_id"], "job_failed", {"job_id": job_id, "error": "unsafe_output"})
    except HumTooQuiet as e:
        job.update(status=JobStatus.failed, error="hum_not_heard", stage="failed")
        _save_job(job)
        _publish(job["device_id"], "job_failed", {"job_id": job_id, "error": "hum_not_heard"})
        log.warning("job %s: %s", job_id, e)
    except Exception:  # noqa: BLE001
        job.update(status=JobStatus.failed, error="generation_failed", stage="failed")
        _save_job(job)
        log.exception("job %s failed", job_id)
        _publish(job["device_id"], "job_failed", {"job_id": job_id, "error": "generation_failed"})
    finally:
        full_done.set()
        _active_jobs["n"] -= 1


def _restore_jobs() -> None:
    """Reload jobs from disk; re-run any that a restart interrupted."""
    for jf in sorted((DATA / "work").glob("*/job.json")):
        try:
            j = json.loads(jf.read_text())
            j["status"] = JobStatus(j["status"])
            j["created_at"] = datetime.fromisoformat(str(j["created_at"]))
            _jobs[j["job_id"]] = j
            if j["status"] in (JobStatus.queued, JobStatus.processing):
                log.info("resuming interrupted job %s", j["job_id"])
                _pool.submit(_run, j["job_id"], str(jf.parent / "hum.wav"))
        except Exception:  # noqa: BLE001
            log.exception("could not restore %s", jf)


_restore_jobs()


# ---------- app ----------

def _match(given: Optional[str], expected: str) -> bool:
    return bool(expected and given and secrets.compare_digest(given, expected))


def device_only(x_device_token: Optional[str] = Header(None)) -> None:
    """Board-only routes (upload a hum, heartbeat). The app token is NOT accepted here."""
    if TOKEN and not _match(x_device_token, TOKEN):
        raise HTTPException(401, "bad or missing X-Device-Token")


def device_or_app(x_device_token: Optional[str] = Header(None),
                  x_app_token: Optional[str] = Header(None)) -> None:
    """Read songs/jobs and change settings: the board or the parent app."""
    if TOKEN and not (_match(x_device_token, TOKEN) or _match(x_app_token, APP_TOKEN)):
        raise HTTPException(401, "bad or missing X-Device-Token / X-App-Token")


app = FastAPI(title="MusePal API", version="1.0.0",
              description="Real backend: hum -> song with fal ACE-Step. See docs/API.md.")
dev = [Depends(device_only)]     # board only
v1 = [Depends(device_or_app)]   # board or parent app


@app.get("/healthz", tags=["meta"])
def healthz():
    return {"ok": True, "storage": type(store).__name__, "songs": len(_songs)}


@app.post("/v1/hums", response_model=HumCreated, status_code=202, tags=["hums"], dependencies=dev)
async def create_hum(device_id: str = Form(...), audio: UploadFile = File(...)):
    data = await audio.read()
    if not data:
        raise HTTPException(400, "empty audio")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "audio too long (max ~60 s)")
    if _songs_today(device_id) >= DAILY_LIMIT:
        raise HTTPException(429, f"daily limit of {DAILY_LIMIT} songs reached")
    _last_seen[device_id] = time.time()
    job_id = "j_" + uuid.uuid4().hex[:10]
    hum = DATA / "work" / job_id / "hum.wav"
    hum.parent.mkdir(parents=True, exist_ok=True)
    hum.write_bytes(data)
    _jobs[job_id] = {"job_id": job_id, "device_id": device_id, "created_at": _now(),
                     "status": JobStatus.queued, "progress": 0.0}
    _device(device_id)
    _save_job(_jobs[job_id])
    _pool.submit(_run, job_id, str(hum))
    log.info("job %s queued: device=%s bytes=%d", job_id, device_id, len(data))
    return HumCreated(job_id=job_id)


@app.get("/v1/jobs/{job_id}", response_model=Job, tags=["hums"], dependencies=v1)
def get_job(job_id: str):
    j = _jobs.get(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    return Job(job_id=j["job_id"], device_id=j["device_id"], status=j["status"],
               progress=j["progress"], song_id=j.get("song_id"), error=j.get("error"),
               created_at=j["created_at"], stage=j.get("stage"), preview_song_id=j.get("preview_song_id"))


@app.get("/v1/songs", response_model=SongList, tags=["songs"], dependencies=v1)
def list_songs(device_id: str = Query(...)):
    items = sorted((s for s in _songs.values() if s.device_id == device_id),
                   key=lambda s: s.created_at, reverse=True)
    return SongList(items=items)


@app.get("/v1/songs/{song_id}", response_model=Song, tags=["songs"], dependencies=v1)
def get_song(song_id: str):
    if song_id not in _songs:
        raise HTTPException(404, "song not found")
    return _songs[song_id]


@app.get("/v1/songs/{song_id}/audio", tags=["songs"], dependencies=v1,
         summary="16 kHz mono WAV for the device; ?format=mp3 for the full-quality file")
def get_song_audio(song_id: str, format: str = Query("wav", pattern="^(wav|mp3)$")):
    if song_id not in _songs:
        raise HTTPException(404, "song not found")
    return store.response(f"songs/{song_id}.{format}", "audio/wav" if format == "wav" else "audio/mpeg")


@app.get("/v1/devices/{device_id}", response_model=Device, tags=["devices"], dependencies=v1)
def get_device(device_id: str):
    return _device(device_id)


@app.patch("/v1/devices/{device_id}", response_model=Device, tags=["devices"], dependencies=v1)
def patch_device(device_id: str, body: DevicePatch):
    d = _device(device_id)
    if body.volume is not None:
        d.desired.volume = body.volume
    if body.mode is not None:
        d.desired.mode = body.mode
    _save_device(d)
    _publish(device_id, "settings", d.desired.model_dump(mode="json"))
    return d


@app.put("/v1/devices/{device_id}/reported", response_model=Device, tags=["devices"],
         dependencies=dev, summary="Device reports fw/battery/rssi (heartbeat)")
def put_reported(device_id: str, body: DeviceReported):
    d = _device(device_id)
    _last_seen[device_id] = time.time()
    d.reported = body
    _save_device(d)
    return d


# Parent web app (app/web) is served from the same origin at /app/, so the browser needs no CORS.
_WEB = CLOUD.parent / "app" / "web"
if _WEB.is_dir():
    from fastapi.staticfiles import StaticFiles
    app.mount("/app", StaticFiles(directory=_WEB, html=True), name="web")
