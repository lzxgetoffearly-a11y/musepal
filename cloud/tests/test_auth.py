"""Permission isolation: the board token can do everything; the parent-app token can only read
songs/jobs and change settings (no uploads, no heartbeats). Run: .venv/bin/python -m pytest tests"""
import os
import tempfile

os.environ.update(MUSEPAL_DEVICE_TOKEN="devtok", MUSEPAL_APP_TOKEN="apptok", GENERATOR="fake",
                  STORAGE="local", DATA_DIR=tempfile.mkdtemp(), KEEP_WARM_S="0")
os.environ.pop("SSM_PREFIX", None)

from fastapi.testclient import TestClient  # noqa: E402

from server.app import app  # noqa: E402

c = TestClient(app)
DEV, APP = {"X-Device-Token": "devtok"}, {"X-App-Token": "apptok"}
EMPTY_WAV = ("h.wav", b"")


def test_app_token_cannot_upload_or_heartbeat():
    assert c.post("/v1/hums", headers=APP, data={"device_id": "t"}, files={"audio": EMPTY_WAV}).status_code == 401
    assert c.put("/v1/devices/t/reported", headers=APP, json={}).status_code == 401


def test_device_token_reaches_upload():  # 400 = past auth, rejected only because the audio is empty
    assert c.post("/v1/hums", headers=DEV, data={"device_id": "t"}, files={"audio": EMPTY_WAV}).status_code == 400
    assert c.put("/v1/devices/t/reported", headers=DEV, json={}).status_code == 200


def test_app_token_reads_and_sets():
    assert c.get("/v1/songs?device_id=t", headers=APP).status_code == 200
    assert c.patch("/v1/devices/t", headers=APP, json={"volume": 30}).status_code == 200


def test_missing_or_swapped_token_rejected():
    assert c.get("/v1/songs?device_id=t").status_code == 401
    assert c.get("/v1/songs?device_id=t", headers={"X-App-Token": "devtok"}).status_code == 401
    assert c.get("/healthz").status_code == 200
