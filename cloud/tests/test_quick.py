"""Slow AI -> the board gets a no-AI quick version first, then the full song; fast AI -> no quick version."""
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

for k, v in dict(MUSEPAL_DEVICE_TOKEN="devtok", MUSEPAL_APP_TOKEN="apptok", GENERATOR="fake",
                 STORAGE="local", DATA_DIR=tempfile.mkdtemp(), KEEP_WARM_S="0").items():
    os.environ.setdefault(k, v)
os.environ.pop("SSM_PREFIX", None)

from fastapi.testclient import TestClient  # noqa: E402

import server.app as srv  # noqa: E402
from musepal.pipeline import prepare  # noqa: E402
from musepal.quick import choose_chords, render_quick  # noqa: E402

HUM = Path(__file__).parent / "fake_hum.wav"
DEV = {"X-Device-Token": os.environ["MUSEPAL_DEVICE_TOKEN"]}



def stub_reviewer(monkeypatch, *, approved=True):
    monkeypatch.setenv("MUSEPAL_CHILD_SAFETY_MODULE", "stub_musepal_reviewer")
    monkeypatch.setitem(sys.modules, "stub_musepal_reviewer", SimpleNamespace(
        review_input=lambda **_: True,
        review_output=lambda **_: approved,
    ))

def _run_job(monkeypatch, queue_s: float, quick_after: float, device="qtest"):
    sent = []
    monkeypatch.setattr(srv, "_publish", lambda d, topic, payload: sent.append((topic, payload)))
    monkeypatch.setattr(srv, "QUICK_AFTER_S", quick_after)
    monkeypatch.setenv("FAKE_QUEUE_S", str(queue_s))
    c = TestClient(srv.app)
    r = c.post("/v1/hums", headers=DEV, data={"device_id": device},
               files={"audio": ("h.wav", HUM.read_bytes(), "audio/wav")})
    assert r.status_code == 202
    jid = r.json()["job_id"]
    for _ in range(300):
        j = c.get(f"/v1/jobs/{jid}", headers=DEV).json()
        if j["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    return c, j, sent


def test_slow_ai_sends_quick_then_full(monkeypatch):
    c, job, sent = _run_job(monkeypatch, queue_s=3.0, quick_after=0.5)
    assert job["status"] == "done" and job["preview_song_id"]
    ready = [p for t, p in sent if t == "song_ready"]
    assert [p["kind"] for p in ready] == ["quick", "full"]
    assert ("job_status", {"job_id": job["job_id"], "stage": "fal_queue"}) in sent
    quick = c.get(f"/v1/songs/{job['preview_song_id']}", headers=DEV).json()
    assert quick["kind"] == "quick" and "快速版" in quick["title"]
    assert c.get(f"/v1/songs/{job['song_id']}", headers=DEV).json()["kind"] == "full"
    assert c.get(f"/v1/songs/{job['preview_song_id']}/audio", headers=DEV).status_code == 200


def test_fast_ai_skips_quick(monkeypatch):
    _, job, sent = _run_job(monkeypatch, queue_s=0.0, quick_after=5.0)
    assert job["status"] == "done" and not job.get("preview_song_id")
    assert [p["kind"] for t, p in sent if t == "song_ready"] == ["full"]


def test_quick_render_without_soundfont(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEPAL_SF2", str(tmp_path / "missing.sf2"))
    prep = prepare(str(HUM), str(tmp_path))
    assert choose_chords(prep.tr)
    assert render_quick(prep.tr, str(tmp_path / "q.wav")) == "builtin"
    assert (tmp_path / "q.wav").stat().st_size > 10000


def test_suno_server_to_board_and_parent(monkeypatch, tmp_path):
    import io

    import soundfile as sf

    from musepal.local_lyrics import Recognition
    from test_suno import LYRICS, McpFixture, generator

    # Use the real pipeline and server with the MCP transport and MQTT broker simulated.
    mcp = McpFixture()
    suno = generator(monkeypatch, tmp_path, mcp, approve_download=True)
    monkeypatch.setenv("GENERATOR", "suno")
    stub_reviewer(monkeypatch)
    monkeypatch.setattr("musepal.suno.SunoGenerator.from_env", lambda: suno)
    monkeypatch.setattr("musepal.local_lyrics.recognize_lyrics", lambda _: Recognition("recognized", LYRICS.split("\n", 1)[1]))
    c, job, sent = _run_job(monkeypatch, queue_s=0, quick_after=0.01, device="suno-test")
    assert job["status"] == "done" and not job["preview_song_id"]
    sid = job["song_id"]
    directory = srv.DATA / "work" / job["job_id"]
    assert mcp.uploaded == (directory / f'p_{job["job_id"]}_melody.wav').read_bytes()
    assert mcp.uploaded != HUM.read_bytes()
    assert not (directory / "hum.wav").exists()
    assert not (srv.DATA / "store" / "hums" / f'{job["job_id"]}.wav').exists()
    covers = [args for name, args in mcp.calls if name == "audio-covers-create"]
    assert covers[0]["lyrics"] == LYRICS
    assert [p["song_id"] for t, p in sent if t == "song_ready"] == [sid]
    device_wav = c.get(f"/v1/songs/{sid}/audio", headers=DEV)
    assert device_wav.status_code == 200
    info = sf.info(io.BytesIO(device_wav.content))
    assert (info.samplerate, info.channels, info.subtype) == (16000, 1, "PCM_16")
    app_headers = {"X-App-Token": os.environ["MUSEPAL_APP_TOKEN"]}
    playlist = c.get("/v1/songs", headers=app_headers, params={"device_id": "suno-test"}).json()["items"]
    assert playlist[0]["song_id"] == sid
    assert playlist[0]["title"].startswith("My melody · ")
    parent_mp3 = c.get(f"/v1/songs/{sid}/audio?format=mp3", headers=app_headers)
    assert parent_mp3.status_code == 200 and parent_mp3.content == mcp.audio
    meta = next(m for m in srv.store.list_json("meta/songs/") if m["song_id"] == sid)
    assert meta["provider"] == "suno" and meta["provider_meta"]["song_id"] == "first"
    assert meta["lyrics_source"] == "local_asr_approved"


def test_suno_copyright_refusal_never_publishes_quick_song(monkeypatch, tmp_path):
    from test_suno import McpFixture, generator

    mcp = McpFixture(upload={"status": "error", "error": "upload refused due to copyright restrictions"})
    suno = generator(monkeypatch, tmp_path, mcp)
    monkeypatch.setenv("GENERATOR", "suno")
    stub_reviewer(monkeypatch)
    monkeypatch.setattr("musepal.suno.SunoGenerator.from_env", lambda: suno)
    _, job, sent = _run_job(monkeypatch, queue_s=0, quick_after=0.01, device="copyright-test")
    assert job["status"] == "failed" and job["error"] == "suno_copyright_rejected"
    assert not (srv.DATA / "work" / job["job_id"] / "hum.wav").exists()
    assert [name for name, _ in mcp.calls] == ["audio-upload-create", "audio-upload-complete"]
    assert ("job_failed", {"job_id": job["job_id"], "error": "suno_copyright_rejected"}) in sent
    assert not any(topic == "song_ready" for topic, _ in sent)


def test_interrupted_suno_job_is_marked_failed_without_resubmitting(monkeypatch, tmp_path):
    from datetime import datetime, timezone

    monkeypatch.setattr(srv, "DATA", tmp_path)
    monkeypatch.setattr(srv, "_jobs", {})
    def unexpected_submit(*args):
        raise AssertionError("interrupted Suno job was resubmitted")

    monkeypatch.setattr(srv._pool, "submit", unexpected_submit)
    directory = tmp_path / "work" / "j_interrupted"
    directory.mkdir(parents=True)
    (directory / "hum.wav").write_bytes(b"transient test sample")
    srv._save_job({"job_id": directory.name, "device_id": "restart-test", "status": srv.JobStatus.processing,
                   "generator": "suno", "provider_started": True, "created_at": datetime.now(timezone.utc)})
    srv._restore_jobs()
    assert srv._jobs[directory.name]["status"] == srv.JobStatus.failed
    assert srv._jobs[directory.name]["error"] == "suno_interrupted"
    assert not (directory / "hum.wav").exists()
