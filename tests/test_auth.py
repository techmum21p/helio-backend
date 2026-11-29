import dataclasses
import importlib

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from app import config
from app.auth import CurrentUser, client_ip, current_user, require_admin_user
from tests.auth_helpers import make_token

app = FastAPI()


@app.get("/me")
def me(user: CurrentUser = Depends(current_user)):
    return dataclasses.asdict(user)


@app.get("/admin-only")
def admin_only(user: CurrentUser = Depends(require_admin_user)):
    return dataclasses.asdict(user)


@app.get("/ip")
def ip(request: Request):
    return {"ip": client_ip(request)}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HELIO_DB", tmp_path / "auth.db")
    import app.db.store as s
    importlib.reload(s)
    return s


@pytest.fixture
def client(store, auth_keys):
    return TestClient(app)


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _assert_401(resp):
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "unauthenticated"
    assert isinstance(resp.json()["detail"]["message"], str)


def test_missing_header_is_401(client):
    _assert_401(client.get("/me"))


def test_garbage_token_is_401(client):
    _assert_401(client.get("/me", headers=_bearer("not-a-jwt")))
    _assert_401(client.get("/me", headers={"Authorization": "Basic abc"}))


def test_expired_token_is_401(client):
    _assert_401(client.get("/me", headers=_bearer(make_token(expired=True))))


def test_small_clock_skew_is_tolerated(client):
    # iat a few seconds in our future (issuer clock ahead) must still verify
    r = client.get("/me", headers=_bearer(make_token(iat_offset=10)))
    assert r.status_code == 200


def test_large_clock_skew_is_401(client):
    _assert_401(client.get("/me", headers=_bearer(make_token(iat_offset=120))))


def test_wrong_audience_is_401(client):
    _assert_401(client.get("/me", headers=_bearer(make_token(aud="anon"))))


def test_wrong_issuer_is_401(client, monkeypatch):
    token = make_token()
    monkeypatch.setattr(config, "SUPABASE_URL", "https://other.supabase.co")
    _assert_401(client.get("/me", headers=_bearer(token)))


def test_signing_key_failure_is_401(client, monkeypatch):
    import app.auth as auth

    def boom(token):
        raise auth.jwt.PyJWKClientError("no key")

    monkeypatch.setattr(auth, "_signing_key", boom)
    _assert_401(client.get("/me", headers=_bearer(make_token())))


def test_anonymous_token_is_guest(client):
    resp = client.get("/me", headers=_bearer(make_token(sub="g1", anonymous=True)))
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_id"] == "g1"
    assert body["is_anonymous"] is True
    assert body["email"] is None
    assert body["is_admin"] is False


def test_admin_email_match_is_case_insensitive(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_EMAILS", config.parse_admin_emails("Boss@Example.com"))
    resp = client.get("/me", headers=_bearer(make_token(email="boss@example.com")))
    assert resp.json()["is_admin"] is True
    resp = client.get("/me", headers=_bearer(make_token(email="someone@example.com")))
    assert resp.json()["is_admin"] is False


def test_require_admin_user_404s_for_guest_and_missing_token(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_EMAILS", {"boss@example.com"})
    for resp in (
        client.get("/admin-only"),
        client.get("/admin-only", headers=_bearer("garbage")),
        client.get("/admin-only", headers=_bearer(make_token(anonymous=True))),
        client.get("/admin-only", headers=_bearer(make_token(email="x@example.com"))),
    ):
        assert resp.status_code == 404
        assert resp.json() == {"detail": "Not Found"}
    ok = client.get("/admin-only", headers=_bearer(make_token(email="boss@example.com")))
    assert ok.status_code == 200
    assert ok.json()["is_admin"] is True


def test_client_ip_trusts_rightmost_by_hops(monkeypatch):
    c = TestClient(app)
    monkeypatch.setattr(config, "TRUSTED_PROXY_HOPS", 1)
    assert c.get("/ip", headers={"X-Forwarded-For": "9.9.9.9, 2.2.2.2"}).json()["ip"] == "2.2.2.2"
    monkeypatch.setattr(config, "TRUSTED_PROXY_HOPS", 2)
    assert c.get("/ip", headers={"X-Forwarded-For": "1.1.1.1, 2.2.2.2"}).json()["ip"] == "1.1.1.1"
    assert c.get("/ip").json()["ip"] == "testclient"


def test_current_user_records_last_seen(client, store):
    resp = client.get("/me", headers=_bearer(make_token(sub="u-seen", email="a@b.com")))
    assert resp.status_code == 200
    ids = [u["user_id"] for u in store.list_user_usage()]
    assert "u-seen" in ids


def test_foreign_key_and_alg_confusion_are_401(client):
    import time

    import jwt as pyjwt
    from cryptography.hazmat.primitives.asymmetric import ec

    from tests.auth_helpers import TEST_ISSUER

    claims = {"sub": "evil", "aud": "authenticated", "iss": TEST_ISSUER,
              "exp": int(time.time()) + 3600}
    other = ec.generate_private_key(ec.SECP256R1())
    _assert_401(client.get("/me", headers=_bearer(pyjwt.encode(claims, other, algorithm="ES256"))))
    _assert_401(client.get("/me", headers=_bearer(pyjwt.encode(claims, None, algorithm="none"))))
    _assert_401(client.get("/me", headers=_bearer(pyjwt.encode(claims, "secret" * 6, algorithm="HS256"))))


def test_unconfigured_supabase_url_is_401(client, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_URL", None)
    _assert_401(client.get("/me", headers=_bearer(make_token())))


def test_client_ip_joins_multiple_xff_header_lines(monkeypatch):
    monkeypatch.setattr(config, "TRUSTED_PROXY_HOPS", 1)
    scope = {
        "type": "http", "method": "GET", "path": "/", "query_string": b"",
        "headers": [(b"x-forwarded-for", b"9.9.9.9"), (b"x-forwarded-for", b"2.2.2.2")],
        "client": ("10.0.0.1", 1234),
    }
    assert client_ip(Request(scope)) == "2.2.2.2"
    monkeypatch.setattr(config, "TRUSTED_PROXY_HOPS", 2)
    assert client_ip(Request(scope)) == "9.9.9.9"
