from fastapi.testclient import TestClient


def test_mock_serves_parent_web_same_origin():
    from mock_server.app import app
    r = TestClient(app).get("/app/")
    assert r.status_code == 200 and "MusePal" in r.text


def test_real_serves_parent_web_same_origin():
    from server.app import app
    r = TestClient(app).get("/app/")
    assert r.status_code == 200 and "MusePal" in r.text


def test_recent_jobs_on_both_servers(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from mock_server import app as mock
    from server import app as real

    now = datetime.now(timezone.utc)
    for server in (mock, real):
        jobs = {}
        for number, device in enumerate(["family", "other", "family"]):
            jid = f"test-{number}"
            jobs[jid] = dict(job_id=jid, device_id=device, progress=1, stage="done",
                             status=mock.JobStatus.done, created_at=now + timedelta(seconds=number))
        monkeypatch.setattr(server, "_jobs", jobs)
        headers = {}
        if server is real:
            monkeypatch.setattr(real, "TOKEN", "test-board")
            monkeypatch.setattr(real, "APP_TOKEN", "test-parent")
            headers = {"X-App-Token": "test-parent"}
        client = TestClient(server.app)
        url = "/v1/devices/family/jobs"
        if server is real:
            assert client.get(url).status_code == 401
        rows = client.get(url, headers=headers).json()["items"]
        assert [row["job_id"] for row in rows] == ["test-2", "test-0"]
        assert rows[0]["stage"] == "done"
        assert client.get(url + "?limit=1", headers=headers).json()["items"] == rows[:1]
        assert client.get(url + "?limit=0", headers=headers).status_code == 422
        assert client.get("/v1/devices/missing/jobs", headers=headers).json()["items"] == []


def test_song_detail_reads_generated_and_legacy_metadata(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from server import app as real

    monkeypatch.setattr(real, "_songs", {})
    monkeypatch.setattr(real, "store", real.LocalStore(tmp_path))
    monkeypatch.setattr(real, "TOKEN", "")
    song = real.Song(song_id="demo", device_id="family", title="Moon", duration_s=8,
                     url="/v1/songs/demo/audio", created_at=datetime.now(timezone.utc))
    audio = tmp_path / "source.wav"
    from pathlib import Path
    audio.write_bytes(Path(__file__).with_name("fake_hum.wav").read_bytes())
    client = TestClient(real.app)
    for meta in ({}, {"lyrics":"Moon", "key":"C", "bpm":110, "safety":{"lyrics_ok": True}}):
        real._store_song(song, str(audio), str(audio), meta)
        result = client.get("/v1/songs/demo").json()
        assert result["lyrics"] == meta.get("lyrics")
        assert result["safety"] == meta.get("safety")
        assert client.get("/v1/songs?device_id=family").json()["items"] == [result]
