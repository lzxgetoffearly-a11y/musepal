"""Slow AI -> the board gets a no-AI quick version first, then the full song; fast AI -> no quick version."""
import os
import tempfile
import time
from pathlib import Path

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
