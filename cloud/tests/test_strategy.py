from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from musepal import generators
from musepal.generators import AutoGenerator, GenerationCancelled, SongRequest, SongResult
from musepal.local_lyrics import classify_segments, select_lyrics
from musepal.suno_mcp import SunoError
from test_quick import DEV, HUM, _run_job, srv, stub_reviewer
from test_suno import ASSET, McpFixture, generator


def test_all_generator_names(monkeypatch):
    monkeypatch.setenv("FAL_KEY", "mock-only")
    for name in ("suno", "fal_acestep", "auto", "fake"):
        assert generators.get_generator(name).name == name
    with pytest.raises(ValueError, match="unknown generator"):
        generators.get_generator("unknown")


@pytest.mark.parametrize(("fault", "expected"), [
    (None, "suno"),
    (SunoError("suno_transport", fallback_safe=True), "fal_acestep"),
    (SunoError("suno_submission_unknown"), None),
    (SunoError("suno_copyright_rejected"), None),
    (SunoError("suno_content_rejected"), None),
    (SunoError("suno_oauth_reauthorize"), None),
    (SunoError("suno_quota"), None),
    (SunoError("suno_priority_unsupported"), None),
    (SunoError("suno_download_failed"), None),
    (GenerationCancelled("cancelled"), None),
])
def test_auto_fallback_matrix(monkeypatch, fault, expected):
    calls = []
    checkpoints = []

    def primary(req, path, **_):
        calls.append("suno")
        if fault:
            raise fault
        return SongResult(path, "suno", 0, {})

    def fallback(req, path, **_):
        calls.append("fal_acestep")
        assert req.melody_wav == "safe-render.wav"
        assert req.checkpoint["phase"] == "fallback"
        return SongResult(path, "fal_acestep", 0, {})

    providers = {"suno": primary, "fal_acestep": fallback}
    monkeypatch.setattr(generators, "get_generator", lambda name: SimpleNamespace(generate=providers[name]))
    req = SongRequest("safe-render.wav", "approved", "preset", persist=checkpoints.append)
    if expected is None:
        with pytest.raises(type(fault)):
            AutoGenerator().generate(req, "out.mp3")
    else:
        result = AutoGenerator().generate(req, "out.mp3")
        assert result.provider == expected
    assert calls == (["suno", "fal_acestep"] if expected == "fal_acestep" else ["suno"])
    if expected == "fal_acestep":
        assert checkpoints == [{"provider": "fal_acestep", "phase": "fallback", "fallback_reason": "suno_transport"}]


def test_auto_cancellation_at_fallback_boundary(monkeypatch, tmp_path):
    stop = threading.Event()

    def fail(*_args, **_kwargs):
        stop.set()
        raise SunoError("suno_transport", fallback_safe=True)

    def provider(name):
        assert name == "suno"
        return SimpleNamespace(generate=fail)

    monkeypatch.setattr(generators, "get_generator", provider)
    with pytest.raises(GenerationCancelled):
        AutoGenerator().generate(SongRequest(str(HUM), "safe", "preset"), str(tmp_path / "a.mp3"), cancel=stop)


def test_real_pre_submit_transport_error_is_eligible(monkeypatch, tmp_path):
    mcp = McpFixture()
    gen = generator(monkeypatch, tmp_path, mcp)

    def disconnect(*args, **kwargs):
        raise SunoError("suno_transport")

    monkeypatch.setattr(gen, "_upload", disconnect)
    with pytest.raises(SunoError) as error:
        gen.generate(SongRequest(str(HUM), "safe", "preset"), str(tmp_path / "a.mp3"))
    assert error.value.fallback_safe
    assert not mcp.calls


@pytest.mark.parametrize(("model_in", "model_out", "error", "expects_mcp"), [
    (None, None, "safety_unavailable", False),
    (False, True, "unsafe_input", False),
    (True, False, "unsafe_output", True),
])
def test_public_job_fails_closed(monkeypatch, tmp_path, model_in, model_out, error, expects_mcp):
    import sys

    monkeypatch.setenv("GENERATOR", "auto")
    if model_in is None:
        monkeypatch.delenv("MUSEPAL_CHILD_SAFETY_MODULE", raising=False)
    else:
        monkeypatch.setenv("MUSEPAL_CHILD_SAFETY_MODULE", "test_musepal_policy")
        monkeypatch.setitem(sys.modules, "test_musepal_policy", SimpleNamespace(
            review_input=lambda **_: model_in, review_output=lambda **_: model_out,
        ))

    mcp = McpFixture(download={"status": "ok", "url": ASSET})
    suno = generator(monkeypatch, tmp_path, mcp)
    monkeypatch.setattr("musepal.suno.SunoGenerator.from_env", lambda: suno)
    monkeypatch.setattr(generators.FalAceStepCover, "generate", lambda *a, **kw: pytest.fail("unexpected fallback"))
    client, job, events = _run_job(monkeypatch, 0, 0.001, device=f"policy-{error}")
    assert job["status"] == "failed" and job["error"] == error
    assert not any(event == "song_ready" for event, _ in events)
    assert bool(mcp.calls) == expects_mcp
    assert client.get("/v1/songs", headers=DEV, params={"device_id": job["device_id"]}).json() == {"items": []}
    assert not (srv.DATA / "work" / job["job_id"] / "hum.wav").exists()


def test_vocals_setting_snapshot_and_instrumental_cover(monkeypatch, tmp_path):
    monkeypatch.setenv("GENERATOR", "suno")
    stub_reviewer(monkeypatch)
    monkeypatch.setattr("musepal.local_lyrics.recognize_lyrics", lambda _: pytest.fail("instrumental input uses ASR"))
    mcp = McpFixture(download={"status": "ok", "url": ASSET})
    suno = generator(monkeypatch, tmp_path, mcp)
    monkeypatch.setattr("musepal.suno.SunoGenerator.from_env", lambda: suno)
    client = TestClient(srv.app)
    url = "/v1/devices/instrumental"
    assert client.get(url, headers=DEV).json()["desired"]["vocals"] is True
    assert client.patch(url, headers=DEV, json={"vocals": False}).json()["desired"]["vocals"] is False
    _, job, _ = _run_job(monkeypatch, 0, 0, device="instrumental")
    assert job["status"] == "done"
    args = next(args for name, args in mcp.calls if name == "audio-covers-create")
    assert args["lyrics"] == "[Instrumental]"
    assert "no singing" in args["style"] and "vocals" in args["negative_style"]
    assert client.patch(url, headers=DEV, json={"volume": 34}).json()["desired"]["vocals"] is False


@pytest.mark.parametrize(("silence", "confidence", "status"), [
    (0.1, -0.25, "recognized"),
    (0.1, -1.1, "lyrics_uncertain"),
    (0.50, -0.25, "lyrics_uncertain"),
    (0.99, -0.25, "no_lyrics_detected"),
])
def test_asr_requires_both_lyric_confidence_and_reviewed_text(silence, confidence, status):
    recognition = classify_segments([SimpleNamespace(
        text="满天都是小星星", no_speech_prob=silence, avg_logprob=confidence, compression_ratio=1.4,
    )])
    lyrics, source = select_lyrics(recognition, "reviewed bank")
    assert recognition.status == status
    if status == "recognized":
        assert lyrics == "[Verse]\n满天都是小星星"
        assert source == "local_asr_approved"
    else:
        assert lyrics == "reviewed bank" and recognition.text == ""


@pytest.fixture
def clean_server(monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "DATA", tmp_path)
    monkeypatch.setattr(srv, "store", srv.LocalStore(tmp_path / "store"))
    for state in ("_jobs", "_request_keys", "_songs", "_devices"):
        monkeypatch.setattr(srv, state, {})
    monkeypatch.setattr(srv, "QUICK_AFTER_S", 0)
    events = []
    monkeypatch.setattr(srv, "_publish", lambda d, topic, payload: events.append((topic, payload)))
    return events


def test_http_retry_worker_retry_and_restore_create_one_final(monkeypatch, clean_server):
    scheduled = []
    monkeypatch.setattr(srv._pool, "submit", lambda *args: scheduled.append(args))
    monkeypatch.setenv("GENERATOR", "fake")

    def upload(_):
        return TestClient(srv.app).post(
            "/v1/hums", headers=DEV | {"Idempotency-Key": "client-attempt"},
            data={"device_id": "repeat-test"}, files={"audio": ("synthetic.wav", HUM.read_bytes())},
        )

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(upload, range(2)))
    assert [response.status_code for response in responses] == [202, 202]
    assert responses[0].json() == responses[1].json()
    [(run, *args)] = scheduled
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: run(*args), range(2)))
    srv._jobs.clear()
    srv._request_keys.clear()
    srv._restore_jobs()
    assert upload(None).json() == responses[0].json()
    assert len(scheduled) == 1
    assert len([p for topic, p in clean_server if topic == "song_ready"]) == 1
    assert len(srv.store.list_json("meta/songs/")) == 1
    sid = next(iter(srv._songs))
    assert TestClient(srv.app).get(f"/v1/songs/{sid}/audio?format=mp3", headers=DEV).status_code == 200


def test_restart_recovers_same_suno_clip_after_asset_failure(monkeypatch, tmp_path, clean_server):
    monkeypatch.setenv("GENERATOR", "suno")
    stub_reviewer(monkeypatch)
    mcp = McpFixture(asset_status=403)
    suno = generator(monkeypatch, tmp_path, mcp, approve_download=True)
    monkeypatch.setattr("musepal.suno.SunoGenerator.from_env", lambda: suno)
    _, first, _ = _run_job(monkeypatch, 0, 0, device="download-recovery")
    assert first["status"] == "failed" and first["error"] == "suno_download_expired"
    jid = first["job_id"]
    assert srv._jobs[jid]["provider_checkpoint"]["clip_id"] == "first"
    assert not srv._songs
    mcp.asset_status = 200
    mcp.download = {"status": "ok", "url": ASSET}
    monkeypatch.setattr(srv._pool, "submit", lambda work, *args: work(*args))
    # Count only success notifications from the restoration pass.
    monkeypatch.setattr(srv, "_publish", lambda d, topic, payload: clean_server.append((topic, payload)))
    srv._jobs.clear()
    srv._restore_jobs()
    srv._restore_jobs()
    assert srv._jobs[jid]["status"] == "done"
    assert [name for name, _ in mcp.calls].count("audio-covers-create") == 1
    assert sum(args.get("confirm", False) for _, args in mcp.calls) == 1
    assert len([p for topic, p in clean_server if topic == "song_ready"]) == 1
    assert len(srv.store.list_json("meta/songs/")) == 1


@pytest.mark.parametrize("lose_reply", [False, True])
def test_ace_step_keeps_its_own_provider_boundary(monkeypatch, tmp_path, lose_reply):
    import io

    from musepal.generators import GenerationError
    from test_suno import mp3_fixture

    events = []
    media = mp3_fixture()
    checkpoint = []
    handle = SimpleNamespace(request_id="fal-request", status=lambda: object(),
                             get=lambda: {"audio": {"url": ASSET}})

    def upload(path):
        assert path == str(HUM)
        events.append("upload")
        return "https://example.test/clean.wav"

    def submit(endpoint, *, arguments, priority):
        assert endpoint == "fal-ai/ace-step-1.5/cover"
        assert arguments["lyrics"] == "[Instrumental]"
        assert "no singing" in arguments["prompt"]
        events.append("submit")
        if lose_reply:
            raise OSError("simulated lost reply")
        return handle

    provider = generators.FalAceStepCover.__new__(generators.FalAceStepCover)
    provider._fal = SimpleNamespace(upload_file=upload, submit=submit,
                                   Queued=type("Queued", (), {}), InProgress=type("InProgress", (), {}))
    monkeypatch.setattr(generators.urllib.request, "urlopen", lambda *_args, **_kwargs: io.BytesIO(media))
    request = SongRequest(str(HUM), "[Instrumental]", "instrumental, no singing", vocals=False,
                          persist=checkpoint.append)
    output = tmp_path / "fal.mp3"
    if lose_reply:
        for _ in range(2):
            with pytest.raises(GenerationError, match="^fal_submission_unknown$"):
                provider.generate(request, str(output))
        assert not output.exists()
        assert [state["phase"] for state in checkpoint] == ["submit_pending"]
    else:
        result = provider.generate(request, str(output))
        assert output.read_bytes() == media
        assert result.meta["request_id"] == "fal-request"
        assert [state["phase"] for state in checkpoint] == ["submit_pending", "accepted"]
    assert events == ["upload", "submit"]
