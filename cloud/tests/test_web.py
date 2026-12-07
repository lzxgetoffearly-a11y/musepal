from fastapi.testclient import TestClient


def test_mock_serves_parent_web_same_origin():
    from mock_server.app import app
    r = TestClient(app).get("/app/")
    assert r.status_code == 200 and "MusePal" in r.text


def test_real_serves_parent_web_same_origin():
    from server.app import app
    r = TestClient(app).get("/app/")
    assert r.status_code == 200 and "MusePal" in r.text
