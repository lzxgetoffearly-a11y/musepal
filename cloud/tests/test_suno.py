import io
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from musepal import suno
from musepal.generators import SongRequest, get_generator
from musepal.local_lyrics import Recognition, select_lyrics
from musepal.pipeline import creation_title
from musepal.suno_mcp import ISSUER, McpClient, SunoError, TokenFile, _private_json

HUM = Path(__file__).with_name("fake_hum.wav")
ASSET = "https://example.test/object?private=signature"
LYRICS = "[Verse]\n一閃一閃亮晶晶\n滿天都是小星星"


def mp3_fixture() -> bytes:
    data = io.BytesIO()
    sf.write(data, np.sin(np.arange(4800) * 0.1).astype("float32"), 16000, format="MP3")
    return data.getvalue()


def private_token(path, *, ttl=500) -> Path:
    _private_json(path, {"client_id": "local-test-client", "token_endpoint": ISSUER + "/token/",
                         "access_token": "test-token", "refresh_token": "test-refresh",
                         "expires_at": time.time() + ttl})
    return path


class McpFixture:
    def __init__(self, *, upload=None, cover=None, wait=None, download=None,
                 audio=None, lose_cover_reply=False, asset_status=200, lose_confirmation=False):
        self.calls = []
        self.uploaded = None
        self.upload = upload if upload is not None else {"status": "complete", "metadata": {"lyrics": LYRICS}}
        self.cover = cover if cover is not None else {"clip_ids": ["first", "second"], "credits_used": 10}
        self.wait = wait if wait is not None else {
            "clips": [{"id": "first", "status": "complete", "metadata": {"model": "v6-mini", "duration": 0.3}},
                      {"id": "second", "status": "complete"}],
        }
        self.download = download
        self.audio = audio if audio is not None else mp3_fixture()
        self.lose_cover_reply = lose_cover_reply
        self.asset_status = asset_status
        self.lose_confirmation = lose_confirmation

    def http(self):
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        if str(request.url) == ASSET:
            assert "Authorization" not in request.headers
            if request.method == "PUT":
                self.uploaded = request.read()
                assert int(request.headers["Content-Length"]) == len(self.uploaded)
                return httpx.Response(200)
            return httpx.Response(self.asset_status, content=self.audio)
        assert request.url.host == "api.suno.com"
        assert request.headers["Authorization"] == "Bearer test-token"
        rpc = json.loads(request.read())
        method = rpc["method"]
        if method == "initialize":
            return httpx.Response(200, headers={"Mcp-Session-Id": "test-session"},
                                  json={"result": {"protocolVersion": "2025-06-18"}})
        assert request.headers["Mcp-Session-Id"] == "test-session"
        if method == "notifications/initialized":
            return httpx.Response(202)
        name = rpc["params"]["name"]
        args = rpc["params"]["arguments"]
        self.calls.append((name, args))
        if name == "audio-covers-create" and self.lose_cover_reply:
            self.lose_cover_reply = False
            raise httpx.ReadTimeout("lost reply")
        if name == "audio-download" and self.lose_confirmation and args.get("confirm"):
            raise httpx.ReadTimeout("lost confirmation")
        answers = {
            "account-usage": {"suno_account": {"credits_remaining": 100, "download_credits_remaining": 20}},
            "audio-upload-create": {"id": "source", "upload_url": ASSET},
            "audio-upload-complete": self.upload,
            "audio-retrieve": self.upload,
            "audio-covers-create": self.cover,
            "audio-wait": self.wait,
            "audio-download": self.download or (
                {"status": "ok", "url": ASSET, "credits_remaining": 19} if args.get("confirm") else
                {"status": "requires_credit", "credits_remaining": 20}
            ),
        }
        result = {"id": rpc["id"], "result": {"content": [{"type": "text",
                                                         "text": json.dumps(answers[name])}]}}
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              content=f"data: {json.dumps(result)}\n\n")


def generator(monkeypatch, tmp_path, fixture, **kwargs):
    monkeypatch.setattr(suno, "open_http", fixture.http)
    return suno.SunoGenerator(token_file=private_token(tmp_path / "token.json"), **kwargs)


def test_adult_source_uses_provider_lyrics_and_download_is_official(monkeypatch, tmp_path):
    mcp = McpFixture()
    gen = generator(monkeypatch, tmp_path, mcp, model="v6", duration=18, audio_influence=.85,
                    approve_download=True)
    path = tmp_path / "cover.mp3"
    result = gen.generate_adult(SongRequest(str(HUM), "ignored", "acoustic"), str(path))
    assert mcp.uploaded == HUM.read_bytes()
    covers = [args for name, args in mcp.calls if name == "audio-covers-create"]
    assert len(covers) == 1
    assert {k: v for k, v in covers[0].items() if k != "idempotency_key"} == {
        "id": "source", "lyrics": LYRICS, "style": "acoustic", "model": "v6",
        "duration": 18, "controls": {"audio_influence": .85},
    }
    assert [(name, args) for name, args in mcp.calls if name == "audio-download"] == [
        ("audio-download", {"id": "first", "format": "mp3"}),
        ("audio-download", {"id": "first", "format": "mp3", "confirm": True}),
    ]
    assert path.read_bytes() == mcp.audio
    assert result.meta["song_id"] == "first"
    assert result.meta["model"] == "v6-mini"  # Provider-reported model vs requested v6.
    assert result.meta["generation_credits"] == 10
    assert result.meta["observed_account_credits"]["before"]["download_credits_remaining"] == 20
    assert "private" not in json.dumps(result.meta)


def test_adult_download_requires_approval_before_calling_suno(monkeypatch, tmp_path):
    mcp = McpFixture(download={"status": "ok", "url": ASSET})
    gen = generator(monkeypatch, tmp_path, mcp)
    path = tmp_path / "cover.mp3"

    def decline(clip_id, balance, wait_s):
        assert clip_id == "first" and balance == 20 and wait_s > 0
        assert all(name != "audio-download" for name, _ in mcp.calls)
        return False

    with pytest.raises(SunoError, match="suno_download_not_approved"):
        gen.generate_adult(SongRequest(str(HUM), "", "acoustic"), str(path), confirm_download=decline)
    assert not path.exists()
    assert all(name != "audio-download" for name, _ in mcp.calls)


@pytest.mark.parametrize("name", ["audio-covers-create", "audio-download"])
def test_paid_calls_are_not_replayed_after_401(tmp_path, name):
    calls = []

    def handler(request):
        rpc = json.loads(request.read())
        assert rpc["method"] == "tools/call"
        calls.append(rpc["params"]["name"])
        return httpx.Response(401)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        mcp = McpClient(http, TokenFile(private_token(tmp_path / "token.json"), http))
        mcp.ready = True
        with pytest.raises(SunoError, match="suno_permission"):
            mcp.call(name, {})
    assert calls == [name]


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ({"upload": {"status": "error", "error": "Uploaded audio rejected due to copyright restrictions"}},
         "suno_copyright_rejected"),
        ({"wait": {"clips": [{"status": "failed"}, {"status": "error"}]}}, "suno_generation_failed"),
        ({"download": {"reason": "quota_exhausted", "code": "insufficient_credits", "error": "out"}},
         "suno_quota"),
        ({}, "suno_download_requires_credit"),
        ({"download": {"status": "ok", "url": ASSET}, "audio": b"not an MP3"}, "suno_invalid_mp3"),
        ({"wait": {"status": "queued"}}, "suno_timeout"),
        ({"wait": {"clips": [{"status": "complete", "id": "first", "duration": 15}]}}, "suno_incomplete_mp3"),
    ],
)
def test_failures_never_leave_audio_or_change_model(monkeypatch, tmp_path, fixture, expected):
    if expected == "suno_incomplete_mp3":
        fixture = fixture | {"download": {"status": "ok", "url": ASSET}}
    mcp = McpFixture(**fixture)
    gen = generator(monkeypatch, tmp_path, mcp, timeout_s=1)
    path = tmp_path / "cover.mp3"
    with pytest.raises(SunoError, match=f"^{expected}$"):
        gen.generate(SongRequest(str(HUM), "safe", "acoustic"), str(path))
    assert not path.exists()
    covers = [args["model"] for name, args in mcp.calls if name == "audio-covers-create"]
    assert covers == ([] if expected == "suno_copyright_rejected" else ["v6-mini"])
    assert not any(args.get("confirm") for _, args in mcp.calls)


def test_adult_empty_recognition_stops_before_cover(monkeypatch, tmp_path):
    mcp = McpFixture(upload={"status": "complete", "metadata": {"lyrics": " "}})
    gen = generator(monkeypatch, tmp_path, mcp)
    with pytest.raises(SunoError, match="suno_lyrics_unrecognized"):
        gen.generate_adult(SongRequest(str(HUM), "", "acoustic"), str(tmp_path / "cover.mp3"))
    assert [name for name, _ in mcp.calls] == ["audio-upload-create", "audio-upload-complete"]


@pytest.mark.parametrize(("recognition", "expected", "source"), [
    (Recognition("recognized", "一闪一闪亮晶晶，满天都是小星星"),
     "[Verse]\n一闪一闪亮晶晶\n满天都是小星星", "local_asr_approved"),
    (Recognition("no_lyrics_detected"), "bank", "no_lyrics_detected"),
    (Recognition("lyrics_uncertain", "我听不清"), "bank", "lyrics_uncertain"),
    (Recognition("recognized", "一闪一闪亮晶晶\n我是小明"), "bank", "lyrics_not_approved"),
    (Recognition("asr_disabled"), "bank", "asr_disabled"),
])
def test_local_lyric_policy(recognition, expected, source):
    assert select_lyrics(recognition, "bank") == (expected, source)


def test_provider_choice_and_creation_title(monkeypatch):
    monkeypatch.setenv("GENERATOR", "suno")
    assert get_generator().name == "suno"
    assert get_generator("fake").name == "fake"
    assert creation_title(datetime(2026, 12, 8, 22, 50, tzinfo=timezone.utc)) == "My melody · Dec 8, 17:50"


def test_expired_token_refresh_and_rotated_token_persistence(tmp_path):
    path = private_token(tmp_path / "token.json", ttl=-60)
    requests = []

    def handler(req):
        requests.append(req)
        if req.url.host == "studio-api-prod.suno.com":
            assert b"grant_type=refresh_token" in req.read()
            assert b"refresh_token=test-refresh" in req.read()
            return httpx.Response(200, json={"access_token": "fresh", "refresh_token": "rotated", "expires_in": 3600})
        assert req.headers["Authorization"] == "Bearer fresh"
        method = json.loads(req.read())["method"]
        return httpx.Response(202) if method.startswith("notifications/") else httpx.Response(
            200, json={"result": {"protocolVersion": "2025-06-18", "tools": []}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert McpClient(http, TokenFile(path, http)).list_tools() == []
        assert TokenFile(path, http).access() == "fresh"
    assert len(requests) == 4
    assert json.loads(path.read_text())["refresh_token"] == "rotated"
    assert path.stat().st_mode & 0o777 == 0o600



def test_submit_reply_loss_stops_and_keeps_checkpoint(monkeypatch, tmp_path):
    mcp = McpFixture(lose_cover_reply=True)
    gen = generator(monkeypatch, tmp_path, mcp)
    req = SongRequest(str(HUM), "safe", "acoustic")
    for _ in range(2):
        with pytest.raises(SunoError, match="^suno_submission_unknown$") as error:
            gen.generate(req, str(tmp_path / "cover.mp3"))
        assert not error.value.fallback_safe
        assert req.checkpoint["phase"] == "submit_pending"
    assert [name for name, _ in mcp.calls].count("audio-covers-create") == 1


def test_missing_confirmation_response_never_replays_paid_request(monkeypatch, tmp_path):
    mcp = McpFixture(lose_confirmation=True)
    gen = generator(monkeypatch, tmp_path, mcp, approve_download=True)
    req = SongRequest(str(HUM), "safe", "acoustic")
    path = str(tmp_path / "cover.mp3")
    with pytest.raises(SunoError, match="suno_timeout"):
        gen.generate(req, path)
    assert req.checkpoint["phase"] == "selected"
    assert req.checkpoint["confirmation_started"]
    with pytest.raises(SunoError, match="suno_download_confirmation_unknown"):
        gen.generate(req, path)
    assert sum(args.get("confirm", False) for _, args in mcp.calls) == 1
    mcp.download = {"status": "ok", "url": ASSET}
    result = gen.generate(req, path)
    assert result.meta["song_id"] == "first"
    assert result.meta["download_confirmation_attempted"]
    assert not result.meta["download_credit_confirmed"]
    assert [name for name, _ in mcp.calls].count("audio-covers-create") == 1


def test_rights_or_safety_rejection_of_other_take_blocks_whole_job(monkeypatch, tmp_path):
    mcp = McpFixture(wait={"clips": [
        {"id": "first", "status": "complete"},
        {"id": "second", "status": "rejected", "message": "provider content policy"},
    ]})
    gen = generator(monkeypatch, tmp_path, mcp)
    with pytest.raises(SunoError, match="suno_content_rejected") as error:
        gen.generate(SongRequest(str(HUM), "safe", "acoustic"), str(tmp_path / "cover.mp3"))
    assert not error.value.fallback_safe
    assert not any(name == "audio-download" for name, _ in mcp.calls)


def test_simultaneous_401_refreshes_once_and_new_process_uses_rotated_token(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    path = private_token(tmp_path / "token.json")
    both_rejected = threading.Barrier(2)
    refreshes = []

    def handler(req):
        if req.url.host == "studio-api-prod.suno.com":
            refreshes.append(req)
            return httpx.Response(200, json={"access_token": "fresh", "refresh_token": "rotated", "expires_in": 3600})
        if req.headers["Authorization"] == "Bearer test-token":
            both_rejected.wait(5)
            return httpx.Response(401)
        assert req.headers["Authorization"] == "Bearer fresh"
        method = json.loads(req.read())["method"]
        if method.startswith("notifications/"):
            return httpx.Response(202)
        return httpx.Response(200, json={"result": {"protocolVersion": "2025-06-18", "tools": []}})

    def list_tools():
        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            return McpClient(http, TokenFile(path, http)).list_tools()

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda _: list_tools(), range(2))) == [[], []]
    assert len(refreshes) == 1
    assert json.loads(path.read_text())["refresh_token"] == "rotated"
    assert list_tools() == []
    assert len(refreshes) == 1
