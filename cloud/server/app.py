"""MusePal real backend. Same routes and JSON shapes as mock_server/app.py (docs/API.md).

POST /v1/hums runs the real pipeline in a worker thread:
  hum -> notes -> lyrics -> fal ACE-Step cover -> 16 kHz WAV -> storage (local folder or S3)

Env (cloud/.env locally; /etc/musepal.env on EC2):
  FAL_KEY               fal.ai key (required for fal_acestep)
  GENERATOR             fal_acestep (default) | suno | auto | fake
  STORAGE               local (default) | s3
  S3_BUCKET             bucket name when STORAGE=s3
  DATA_DIR              local data folder (default cloud/data)
  MUSEPAL_DEVICE_TOKEN  if set, every /v1 request must send header X-Device-Token with it
  DAILY_SONG_LIMIT      songs per device per UTC day (default 30) -- caps fal spend

Run locally:  .venv/bin/uvicorn server.app:app --host 0.0.0.0 --port 8000   (from cloud/)
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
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
    Device, DevicePatch, DeviceDesired, DeviceReported, HumCreated, Job, JobList, JobStatus, Song, SongList, recent_jobs,
)
from musepal.generators import GenerationCancelled, GenerationError  # noqa: E402
from musepal.pipeline import HumTooQuiet, Prepared, SongOutput, generate_song, prepare, quick_song  # noqa: E402
from musepal.suno import DOWNLOAD_RECOVERY_ERRORS  # noqa: E402

log = logging.getLogger("musepal")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
# HTTPX request logs include full signed audio URLs returned by the provider.
logging.getLogger("httpx").setLevel(logging.WARNING)

DATA = Path(os.environ.get("DATA_DIR", CLOUD / "data"))
DATA.mkdir(parents=True, exist_ok=True)
MAX_UPLOAD = 2_000_000  # ~60 s of 16 kHz 16-bit mono
DAILY_LIMIT = int(os.environ.get("DAILY_SONG_LIMIT", "30"))
TOKEN = os.environ.get("MUSEPAL_DEVICE_TOKEN", "")
APP_TOKEN = os.environ.get("MUSEPAL_APP_TOKEN", "")  # parent app: read + settings only


# ---------- storage ----------

def _atomic_write(path: Path, write) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            write(file)
            file.flush()
            os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _atomic_json(path: Path, data: dict) -> None:
    _atomic_write(path, lambda file: file.write(json.dumps(data, ensure_ascii=False, default=str).encode()))


class LocalStore:
    def __init__(self, root: Path):
        self.root = root

    def put(self, key: str, path: str, content_type: str) -> None:
        dst = self.root / key
        dst.parent.mkdir(parents=True, exist_ok=True)
        if Path(path).resolve() != dst.resolve():
            with Path(path).open("rb") as source:
                _atomic_write(dst, lambda file: shutil.copyfileobj(source, file))

    def put_json(self, key: str, obj: dict) -> None:
        dst = self.root / key
        dst.parent.mkdir(parents=True, exist_ok=True)
        _atomic_json(dst, obj)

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
_request_keys: dict[tuple[str, str], str] = {}
_songs: dict[str, Song] = {}
_devices: dict[str, Device] = {}
_pool = ThreadPoolExecutor(max_workers=2)
_last_seen: dict[str, float] = {}     # device_id -> last request time (heartbeat or any call)
_last_fal = {"t": 0.0}                 # last time fal did any work
KEEP_WARM_S = int(os.environ.get("KEEP_WARM_S", "0"))       # ping fal this often...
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
    from musepal.child_safety import load_reviewer
    try:
        load_reviewer()
    except GenerationError:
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
    _atomic_json(DATA / "work" / job["job_id"] / "job.json", job)


QUICK_AFTER_S = float(os.environ.get("QUICK_AFTER_S", "0"))  # >0: send a no-AI quick version after this many s.
# Off by default (Austin 2026-12-07: AI songs only).


def _store_song(song: Song, full_path: str, device_wav: str, meta: dict) -> None:
    full_path = _to_mp3(full_path)
    store.put(f"songs/{song.song_id}.wav", device_wav, "audio/wav")
    store.put(f"songs/{song.song_id}.mp3", full_path, "audio/mpeg")
    # The manifest is the publication point. Audio without a manifest is invisible to clients.
    record = song.model_dump(mode="json") | meta
    song = Song.model_validate(record)
    store.put_json(f"meta/songs/{song.song_id}.json", record)
    with _lock:
        _songs[song.song_id] = song


def _to_mp3(audio: str) -> str:
    import soundfile as sf

    if sf.info(audio).format == "MP3":
        return audio
    samples, rate = sf.read(audio)
    mp3 = str(Path(audio).with_suffix(".mp3"))
    _atomic_write(Path(mp3), lambda file: sf.write(file, samples, rate, format="MP3"))
    return mp3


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
    work = Path(hum_path).parent
    with (work / "worker.lock").open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        job = _read_job(work / "job.json")
        _jobs[job_id] = job
        if job["status"] in (JobStatus.queued, JobStatus.processing):
            _generate_job(job, hum_path)


def _generate_job(job: dict, hum_path: str) -> None:
    job_id = job["job_id"]
    generator = job.get("generator") or "fal_acestep"
    with _lock:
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
                sid = "s_q_" + job_id.removeprefix("j_")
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

    def save_provider(state: dict) -> None:
        job["provider_checkpoint"] = state
        _save_job(job)

    try:
        if job.get("result"):
            out = SongOutput(**(job["result"] | {
                "song_path": str(work / job["result"]["song_path"]),
                "device_wav": str(work / job["result"]["device_wav"]),
            }))
        else:
            if job.get("prepared"):
                prep = Prepared.from_checkpoint(work, job["prepared"])
            else:
                prep = prepare(hum_path, str(work), stem="p_" + job_id, progress=progress,
                               created_at=job["created_at"], local_lyrics=generator != "fake",
                               vocals=job.get("vocals", True))
                if generator != "fake":
                    job["prepared"] = prep.checkpoint()
                    _save_job(job)
            Path(hum_path).unlink(missing_ok=True)
            if QUICK_AFTER_S > 0 and generator == "fake" and not job.get("preview_song_id"):
                threading.Thread(target=send_quick, args=(prep,), daemon=True, name=f"quick-{job_id}").start()
            _last_fal["t"] = time.time()
            try:
                out = generate_song(prep, generator=generator, progress=progress,
                                    on_status=lambda st: _set_stage(job_id, st),
                                    checkpoint=job.get("provider_checkpoint"), persist=save_provider)
            except Exception:
                with quick_lock:
                    full_done.set()
                if quick:  # Preserve the existing offline preview behavior.
                    job.update(status=JobStatus.done, progress=1.0, song_id=quick["song_id"], stage="done",
                               error=None)
                    _save_job(job)
                    return
                raise
            job["result"] = asdict(out) | {"song_path": Path(out.song_path).name,
                                         "device_wav": Path(out.device_wav).name}
            _save_job(job)
        _last_fal["t"] = time.time()
        with quick_lock:
            full_done.set()
        song_id = "s_" + job_id.removeprefix("j_")
        song = Song(song_id=song_id, device_id=job["device_id"], title=out.title,
                    duration_s=out.duration_s, url=f"/v1/songs/{song_id}/audio", created_at=job["created_at"],
                    kind="full", job_id=job_id)
        timings = out.timings | {"total_s": round(time.time() - t0, 2), "quick_used": bool(quick)}
        if quick:
            timings |= {"quick_sent_at_s": quick["at_s"], "quick_render_s": quick["render_s"]}
        try:
            _store_song(song, out.song_path, out.device_wav, {
                "lyrics": out.lyrics, "key": out.key, "bpm": out.bpm, "notes": out.notes,
                "timings": timings, "provider": out.provider, "preview_song_id": job.get("preview_song_id"),
                "provider_meta": out.provider_meta, "lyrics_source": out.lyrics_source,
                "vocals": job.get("vocals", True),
            })
        except Exception:
            raise GenerationError("delivery_pending") from None
        job.update(status=JobStatus.done, progress=1.0, song_id=song_id, stage="done", error=None)
        _save_job(job)
        log.info("job %s done in %.1fs: %s", job_id, time.time() - t0, timings)
        _publish(job["device_id"], "song_ready", {"job_id": job_id, "song_id": song_id, "title": song.title,
                                                  "duration_s": song.duration_s, "kind": "full"})
    except HumTooQuiet:
        _fail_job(job, "hum_not_heard")
    except GenerationCancelled:
        _fail_job(job, "generation_cancelled")
    except GenerationError as error:
        _fail_job(job, error.code)
    except Exception:
        # Provider or storage exceptions can contain URLs or filesystem paths.
        _fail_job(job, "generation_failed")
    finally:
        full_done.set()
        with _lock:
            _active_jobs["n"] -= 1
        Path(hum_path).unlink(missing_ok=True)


def _fail_job(job: dict, code: str, *, notify: bool = True) -> None:
    job.update(status=JobStatus.failed, error=code, stage="failed")
    _save_job(job)
    if notify:
        _publish(job["device_id"], "job_failed", {"job_id": job["job_id"], "error": code})
    log.warning("job %s failed: %s", job["job_id"], code)


def _read_job(path: Path) -> dict:
    job = json.loads(path.read_text())
    job["status"] = JobStatus(job["status"])
    job["created_at"] = datetime.fromisoformat(str(job["created_at"]))
    return job


def _restore_jobs() -> None:
    """Recover unpublished work without submitting any possibly accepted operation again."""
    published = {song.job_id: song for song in _songs.values() if song.kind == "full"}
    for path in sorted((DATA / "work").glob("*/job.json")):
        try:
            job = _read_job(path)
            jid = job["job_id"]
            _jobs[jid] = job
            if job.get("request_key"):
                _request_keys[job["device_id"], job["request_key"]] = jid
            hum = path.parent / "hum.wav"
            state = job.get("provider_checkpoint", {})
            provider = state.get("provider")
            phase = state.get("phase")
            pending = job["status"] in (JobStatus.queued, JobStatus.processing)
            recoverable = (job.get("error") == "delivery_pending" or
                           (provider == "suno" and phase in ("accepted", "selected")
                            and job.get("error") in DOWNLOAD_RECOVERY_ERRORS))
            if jid in published and job["status"] != JobStatus.done:
                job.update(status=JobStatus.done, stage="done", progress=1.0, error=None,
                           song_id=published[jid].song_id)
                _save_job(job)
            elif pending and job.get("generator") == "suno_adult_once":
                _fail_job(job, "adult_trial_interrupted", notify=False)
            elif pending and job.get("provider_started") and not state:
                _fail_job(job, "suno_interrupted", notify=False)
            elif (pending and job["status"] == JobStatus.processing and not state and not job.get("prepared")
                  and job.get("generator", "fal_acestep") != "fake"):
                _fail_job(job, "generation_interrupted", notify=False)
            elif pending or (recoverable and not job.get("recovery_attempted")):
                if recoverable:
                    job.update(recovery_attempted=True, status=JobStatus.queued, stage="queued", error=None)
                    _save_job(job)
                if job.get("result") or job.get("prepared") or hum.is_file():
                    # _run validates the provider checkpoint before any new paid call.
                    _pool.submit(_run, jid, str(hum))
                    continue
                _fail_job(job, "generation_interrupted", notify=False)
            hum.unlink(missing_ok=True)
        except Exception:
            log.warning("could not restore job at %s", path.parent.name)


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
              description="Real backend: hum to song with a configured provider. See docs/API.md.")
dev = [Depends(device_only)]     # board only
v1 = [Depends(device_or_app)]   # board or parent app


@app.get("/healthz", tags=["meta"])
def healthz():
    return {"ok": True, "storage": type(store).__name__, "songs": len(_songs)}


@app.post("/v1/hums", response_model=HumCreated, status_code=202, tags=["hums"], dependencies=dev)
async def create_hum(device_id: str = Form(...), audio: UploadFile = File(...),
                     idempotency_key: str | None = Header(None, min_length=1, max_length=128)):
    data = await audio.read()
    if not data:
        raise HTTPException(400, "empty audio")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "audio too long (max ~60 s)")
    key = hashlib.sha256(idempotency_key.encode()).hexdigest() if idempotency_key is not None else None
    with _lock:
        if key is not None and (device_id, key) in _request_keys:
            return HumCreated(job_id=_request_keys[device_id, key])
        if _songs_today(device_id) >= DAILY_LIMIT:
            raise HTTPException(429, f"daily limit of {DAILY_LIMIT} songs reached")
        _last_seen[device_id] = time.time()
        job_id = "j_" + uuid.uuid4().hex[:10]
        hum = DATA / "work" / job_id / "hum.wav"
        generator = os.environ.get("GENERATOR", "fal_acestep")
        hum.parent.mkdir(mode=0o700, parents=True)
        _atomic_write(hum, lambda file: file.write(data))
        job = {"job_id": job_id, "device_id": device_id, "created_at": _now(),
               "status": JobStatus.queued, "progress": 0.0, "generator": generator,
               "vocals": _device(device_id).desired.vocals}
        if key is not None:
            job["request_key"] = key
        _save_job(job)
        _jobs[job_id] = job
        if key is not None:
            _request_keys[device_id, key] = job_id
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


@app.get("/v1/devices/{device_id}/jobs", response_model=JobList, tags=["devices"], dependencies=v1)
def list_device_jobs(device_id: str, limit: int = Query(10, ge=1, le=100)):
    jobs = recent_jobs(list(_jobs.values()), device_id, limit)
    return JobList(items=[Job.model_validate(job) for job in jobs])


@app.get("/v1/songs", response_model=SongList, tags=["songs"], dependencies=v1)
def list_songs(device_id: str = Query(...)):
    items = sorted((s for s in list(_songs.values()) if s.device_id == device_id),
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
    if body.vocals is not None:
        d.desired.vocals = body.vocals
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
