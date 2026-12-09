"""Local Demo launcher and rehearsal with already acquired audio."""

from __future__ import annotations

import argparse
from asyncio import sleep
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile

from server.adult_suno import approved_lan, recording_info

CLOUD = Path(__file__).resolve().parents[1]
DEMO_DATA = CLOUD / "data" / "demo"
CONFIG = DEMO_DATA / "local-config.json"
OAUTH_FILE = DEMO_DATA / "oauth" / "suno.json"
REHEARSAL = DEMO_DATA / "rehearsal"
ADULT = DEMO_DATA / "adult"
DEMO_PORT = 8768


def private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError(f"Expected a private directory owned by this user (chmod 700): {path}")


def local_config() -> dict[str, str]:
    private_dir(DEMO_DATA)
    if not CONFIG.exists():
        with NamedTemporaryFile("w", dir=DEMO_DATA, delete=False) as file:
            temporary = Path(file.name)
            json.dump({"device_id": "musepal-001", "device_token": secrets.token_hex(24),
                       "app_token": secrets.token_hex(24)}, file, indent=2)
            file.write("\n")
        try:
            os.link(temporary, CONFIG)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
    info = CONFIG.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private file owned by this user (chmod 600): {CONFIG}")
    config = json.loads(CONFIG.read_text())
    if not isinstance(config, dict) or config.get("device_id") != "musepal-001":
        raise ValueError(f"Invalid local Demo configuration: {CONFIG}")
    tokens = [config.get(key) for key in ("device_token", "app_token")]
    if not all(isinstance(token, str) and token.isascii() and token.isalnum()
               and len(token) >= 24 for token in tokens) or tokens[0] == tokens[1]:
        raise ValueError(f"Invalid local Demo configuration: {CONFIG}")
    return config


def local_host() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            # Inspect the OS route without sending a packet.
            route.connect(("192.0.2.1", 9))
            ip = route.getsockname()[0]
            if approved_lan(ip):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def select_song(backend, device: str, source: Path | None):
    if source is None:
        history = backend.list_songs(device).items
        if history:
            return history[0]

    suffix = source.suffix.lower() if source else ".wav"
    if source and (not source.is_file() or suffix not in {".mp3", ".wav", ".flac", ".m4a"}):
        raise ValueError("--song expects a local MP3, WAV, FLAC or M4A file")

    if source:
        with source.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        song_id = f"s_demo_{digest[:20]}"
        title = source.stem
        if song_id in backend._songs:
            return backend._songs[song_id]
    else:
        song_id = "s_demo_sample"
        title = "离线示例旋律"

    with TemporaryDirectory(dir=backend.DATA) as directory:
        folder = Path(directory)
        if source is None:
            from mock_server.app import _melody_wav
            source = folder / "sample.wav"
            source.write_bytes(_melody_wav(seed=0))
        elif suffix == ".m4a":
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise ValueError("M4A playback needs FFmpeg, or pass an already-downloaded MP3/WAV")
            converted = folder / "source.wav"
            subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-i", str(source.resolve()),
                            "-vn", str(converted)], check=True)
            source = converted
        else:
            # The shared store creates an MP3 alongside its input when needed.
            private_copy = folder / ("source" + suffix)
            shutil.copyfile(source, private_copy)
            source = private_copy

        from musepal.pipeline import to_device_wav
        wav = str(folder / "device.wav")
        duration = to_device_wav(str(source), wav)
        song = backend.Song(song_id=song_id, device_id=device, title=title, duration_s=round(duration, 2),
                            url=f"/v1/songs/{song_id}/audio", created_at=backend._now())
        backend._store_song(song, str(source), wav, {"provider": "local_rehearsal"})
    return song


def rehearsal_app(backend, device: str, song_id: str):
    rehearsal = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    async def playback_ready(job: dict) -> None:
        await sleep(2)
        job.update(status=backend.JobStatus.processing, stage="generating", progress=0.5)
        await sleep(3)
        job.update(status=backend.JobStatus.done, stage="done", progress=1.0, song_id=song_id)

    @rehearsal.post("/v1/hums", response_model=backend.HumCreated, status_code=202, dependencies=backend.dev)
    async def queue_playback(background: BackgroundTasks, device_id: str = Form(...),
                             audio: UploadFile = File(...)):
        try:
            if device_id != device:
                raise HTTPException(403, "wrong Demo device ID")
            data = await audio.read(backend.MAX_UPLOAD + 1)
            if len(data) > backend.MAX_UPLOAD:
                raise HTTPException(413, "recording too long")
            recording_info(data)
        finally:
            await audio.close()

        job_id = f"j_{secrets.token_hex(5)}"
        job = {"job_id": job_id, "device_id": device_id, "created_at": backend._now(),
               "status": backend.JobStatus.queued, "stage": "fal_queue", "progress": 0.0}
        with backend._lock:
            backend._jobs[job_id] = job
        background.add_task(playback_ready, job)
        return backend.HumCreated(job_id=job_id)

    rehearsal.mount("/", backend.app)
    return rehearsal


def show_addresses(host: str, port: int, config: dict[str, str]) -> None:
    print(f"Parent dashboard: http://{host}:{port}/app/", flush=True)
    print(f"ESP32 API_BASE:   http://{host}:{port}", flush=True)
    print(f"Device ID:        {config['device_id']}", flush=True)
    print("Parent token:     ./demo.sh parent-token", flush=True)
    if host == "127.0.0.1":
        print("Loopback only. Use --host with the Mac's Wi-Fi IPv4 for the ESP32.", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    start = commands.add_parser("start", help="serve the local rehearsal song and parent app")
    start.add_argument("--song", type=Path, help="an already acquired local MP3, WAV, FLAC or M4A")
    adult = commands.add_parser("adult", help="run the explicitly armed adult Suno demo")
    for cmd in (start, adult):
        cmd.add_argument("--host", help="LAN IPv4 (automatic by default)")
        cmd.add_argument("--port", type=int, default=DEMO_PORT)
    commands.add_parser("authorize", help="open Suno OAuth for the account owner")
    commands.add_parser("usage", help="read Suno account usage with the local OAuth file")
    commands.add_parser("parent-token", help="display this checkout's T4 token")
    args = parser.parse_args()
    os.umask(0o077)

    try:
        if args.mode in {"authorize", "usage"}:
            private_dir(OAUTH_FILE.parent)
            cli = [sys.executable, str(CLOUD / "suno_local.py"), "--token-file", str(OAUTH_FILE), args.mode]
            if args.mode == "authorize":
                cli.append("--generation")
            os.execv(sys.executable, cli)

        config = local_config()
        if args.mode == "parent-token":
            print(config["app_token"])
            return

        host = args.host or local_host()
        if not approved_lan(host) and (host != "127.0.0.1" or args.mode == "adult"):
            parser.error("specify the computer's private LAN IPv4 with --host")
        if not 1 <= args.port <= 65535:
            parser.error("--port must be between 1 and 65535")

        if args.mode == "adult":
            private_dir(ADULT)
            private_dir(OAUTH_FILE.parent)
            if not OAUTH_FILE.is_file():
                parser.error("Suno account owner: run ./demo.sh authorize on this computer first")
            show_addresses(host, args.port, config)
            print(f"Adult run directory: {ADULT}", flush=True)
            os.environ["SUNO_TOKEN_FILE"] = str(OAUTH_FILE)
            os.execv(sys.executable, [sys.executable, "-m", "server.adult_suno", "--host", host,
                                     "--port", str(args.port), "--data-dir", str(ADULT),
                                     "--local-config", str(CONFIG), "--authorized-adult-recording"])

        private_dir(REHEARSAL)
        os.environ.update(GENERATOR="fake", STORAGE="local", IOT_ENDPOINT="", SSM_PREFIX="",
                          KEEP_WARM_S="0", QUICK_AFTER_S="0", DATA_DIR=str(REHEARSAL),
                          MUSEPAL_DEVICE_TOKEN=config["device_token"], MUSEPAL_APP_TOKEN=config["app_token"])
        import uvicorn
        from server import app as backend

        device = config["device_id"]
        song = select_song(backend, device, args.song)
        show_addresses(host, args.port, config)
        print(f"Local rehearsal song: {song.title} ({song.duration_s:g} s)", flush=True)
        uvicorn.run(rehearsal_app(backend, device, song.song_id), host=host, port=args.port, proxy_headers=False)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"MusePal Demo: {exc}\n")


if __name__ == "__main__":
    main()
