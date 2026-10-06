"""The dashboard asks for DASHBOARD_PASSWORD from any device but this Mac."""
from fastapi.testclient import TestClient

from resumebot.web import auth
from resumebot.web.app import app


def _client(monkeypatch, pw: str, host: str = "10.0.0.7") -> TestClient:
    monkeypatch.setattr(auth, "password", lambda: pw)
    return TestClient(app, base_url="http://testserver", client=(host, 50000), follow_redirects=False)


def test_no_password_means_open(monkeypatch):
    assert _client(monkeypatch, "").get("/login").status_code == 303  # nothing to sign in to


def test_phone_is_redirected_to_login_and_cookie_lets_it_in(monkeypatch):
    c = _client(monkeypatch, "secret-pw")
    r = c.get("/jobs")
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert c.get("/static/app.css").status_code == 200
    assert c.post("/login", data={"password": "nope", "next": "/jobs"}).status_code == 401
    ok = c.post("/login", data={"password": "secret-pw", "next": "/jobs"})
    assert ok.status_code == 303 and ok.headers["location"] == "/jobs" and auth.COOKIE in ok.cookies
    c.cookies.set(auth.COOKIE, ok.cookies[auth.COOKIE])
    assert c.get("/login").status_code == 200  # the form still renders, but protected pages now open
    assert c.get("/jobs").status_code == 200


def test_bearer_header_and_loopback_bypass(monkeypatch):
    c = _client(monkeypatch, "secret-pw")
    assert c.get("/api/automation").status_code == 401
    assert c.get("/api/automation", headers={"authorization": "Bearer secret-pw"}).status_code == 200
    assert _client(monkeypatch, "secret-pw", host="127.0.0.1").get("/jobs").status_code == 200
