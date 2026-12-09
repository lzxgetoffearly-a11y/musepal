from pathlib import Path

from fastapi.testclient import TestClient


def test_demo_creates_and_reuses_private_config(tmp_path, monkeypatch):
    from server import demo

    folder = tmp_path / "demo"
    monkeypatch.setattr(demo, "DEMO_DATA", folder)
    monkeypatch.setattr(demo, "CONFIG", folder / "local-config.json")
    config = demo.local_config()
    assert config["device_id"] == "musepal-001"
    assert len(config["device_token"]) >= 24 and config["device_token"] != config["app_token"]
    assert demo.local_config() == config
    assert folder.stat().st_mode & 0o077 == demo.CONFIG.stat().st_mode & 0o077 == 0


def test_rehearsal_imports_and_replays_existing_song(tmp_path, monkeypatch):
    from server import app as backend, demo

    monkeypatch.setattr(backend, "DATA", tmp_path)
    monkeypatch.setattr(backend, "store", backend.LocalStore(tmp_path / "store"))
    monkeypatch.setattr(backend, "_songs", {})
    monkeypatch.setattr(backend, "_jobs", {})
    monkeypatch.setattr(backend, "TOKEN", "test-device")
    monkeypatch.setattr(backend, "APP_TOKEN", "test-parent")

    async def no_delay(_duration):
        return None

    monkeypatch.setattr(demo, "sleep", no_delay)
    source = Path(__file__).with_name("fake_hum.wav")
    song = demo.select_song(backend, "musepal-001", source)
    assert demo.select_song(backend, "musepal-001", source).song_id == song.song_id
    assert demo.select_song(backend, "musepal-001", None).song_id == song.song_id

    client = TestClient(demo.rehearsal_app(backend, "musepal-001", song.song_id))
    audio = ("test.wav", source.read_bytes(), "audio/wav")
    board = {"X-Device-Token": "test-device"}
    parent = {"X-App-Token": "test-parent"}
    identifier = {"device_id": "musepal-001"}
    assert client.post("/v1/hums", headers=parent, data=identifier, files={"audio": audio}).status_code == 401
    assert client.post("/v1/hums", headers=board, data=identifier,
                       files={"audio": ("bad.wav", b"bad-audio", "audio/wav")}).status_code == 422
    result = client.post("/v1/hums", headers=board, data=identifier, files={"audio": audio})
    assert result.status_code == 202
    job = client.get("/v1/jobs/" + result.json()["job_id"], headers=parent).json()
    assert job["status"] == "done" and job["song_id"] == song.song_id
    assert not (tmp_path / "work").exists()
    assert client.get("/app/").status_code == 200
    assert client.get(song.url, headers=board).content.startswith(b"RIFF")
    assert client.get(song.url + "?format=mp3", headers=parent).status_code == 200
