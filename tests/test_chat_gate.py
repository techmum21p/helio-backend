"""Auth gate + message limits on the chat routes, and GET /me.

LLM work is always stubbed (app.routers.chat.run_chat / chat_stream).
Authentication always uses real tokens from make_token() verified via the
auth_keys fixture, never dependency overrides.
"""
import importlib

import pytest
from fastapi.testclient import TestClient

from app import config
from tests.auth_helpers import make_token


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HELIO_DB", tmp_path / "gate.db")
    import app.db.store as s
    importlib.reload(s)
    return s


@pytest.fixture
def calls():
    return []


@pytest.fixture
def client(store, auth_keys, monkeypatch, calls):
    import app.routers.chat as chat_router

    def fake_run_chat(message, conversation_id):
        calls.append(("chat", message, conversation_id))
        store.save_chat_message(conversation_id, "user", message)
        store.save_chat_message(conversation_id, "assistant", "ok")
        return "ok", store.load_chat_history(conversation_id)

    def fake_chat_stream(message, conversation_id):
        calls.append(("stream", message, conversation_id))
        yield ("delta", "ok")
        yield ("done", [{"role": "assistant", "content": "ok"}])

    monkeypatch.setattr(chat_router, "run_chat", fake_run_chat)
    monkeypatch.setattr(chat_router, "chat_stream", fake_chat_stream)
    monkeypatch.setattr(config, "ADMIN_EMAILS", frozenset({"boss@example.com"}))
    from app.main import app
    return TestClient(app)


def _h(token, ip=None):
    headers = {"Authorization": f"Bearer {token}"}
    if ip:
        headers["X-Forwarded-For"] = ip
    return headers


def _guest(sub="g1"):
    return make_token(sub=sub, anonymous=True)


def _user(sub="r1", email="user@example.com"):
    return make_token(sub=sub, email=email)


def _admin(sub="a1"):
    return make_token(sub=sub, email="boss@example.com")


def _post(client, token, conv="c1", msg="hi", ip=None, path="/chat"):
    return client.post(path, json={"message": msg, "conversation_id": conv}, headers=_h(token, ip))


def test_gated_routes_require_auth(client, calls):
    body = {"message": "hi", "conversation_id": "c1"}
    responses = [
        client.post("/chat", json=body),
        client.post("/chat/stream", json=body),
        client.post("/chat/summaries"),
        client.get("/chat/c1"),
        client.get("/me"),
    ]
    for r in responses:
        assert r.status_code == 401, r.request.url
        assert r.json()["detail"]["code"] == "unauthenticated"
    assert calls == []


def test_open_routes_need_no_auth(client):
    assert client.get("/health").status_code == 200
    assert client.get("/municipalities").status_code == 200


def test_guest_message_limit_then_429_guest_limit(client, calls, monkeypatch):
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 2)
    tok = _guest()
    assert _post(client, tok).status_code == 200
    assert _post(client, tok).status_code == 200
    r = _post(client, tok)
    assert r.status_code == 429
    assert r.json()["detail"]["code"] == "guest_limit"
    assert isinstance(r.json()["detail"]["message"], str)
    assert len(calls) == 2


def test_stream_429_is_plain_json_before_streaming(client, calls, monkeypatch):
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 1)
    tok = _guest()
    ok = _post(client, tok, path="/chat/stream")
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("text/event-stream")
    r = _post(client, tok, path="/chat/stream")
    assert r.status_code == 429
    assert r.headers["content-type"].startswith("application/json")
    assert r.json()["detail"]["code"] == "guest_limit"
    assert len(calls) == 1


def test_ip_limit_across_two_guests(client, calls, monkeypatch):
    monkeypatch.setattr(config, "GUEST_IP_DAILY_LIMIT", 1)
    assert _post(client, _guest("g1"), conv="c1", ip="9.9.9.9").status_code == 200
    r = _post(client, _guest("g2"), conv="c2", ip="9.9.9.9")
    assert r.status_code == 429
    assert r.json()["detail"]["code"] == "ip_limit"
    assert len(calls) == 1


def test_registered_daily_limit(client, calls, monkeypatch):
    monkeypatch.setattr(config, "USER_DAILY_LIMIT", 1)
    tok = _user()
    assert _post(client, tok).status_code == 200
    r = _post(client, tok)
    assert r.status_code == 429
    assert r.json()["detail"]["code"] == "daily_limit"
    assert len(calls) == 1


def test_admin_is_exempt(client, calls, monkeypatch, store):
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 1)
    monkeypatch.setattr(config, "GUEST_IP_DAILY_LIMIT", 1)
    monkeypatch.setattr(config, "USER_DAILY_LIMIT", 1)
    tok = _admin()
    for _ in range(3):
        assert _post(client, tok, ip="8.8.8.8").status_code == 200
        assert _post(client, tok, ip="8.8.8.8", path="/chat/stream").status_code == 200
    assert len(calls) == 6
    assert store.get_usage("a1", False) == 0


def test_other_user_cannot_write_or_read_conversation(client, calls, store):
    a, b = _user("ua", "a@example.com"), _user("ub", "b@example.com")
    assert _post(client, a, conv="c1").status_code == 200
    r = _post(client, b, conv="c1")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "forbidden_conversation"
    r = _post(client, b, conv="c1", path="/chat/stream")
    assert r.status_code == 403
    assert store.get_usage("ub", False) == 0
    assert client.get("/chat/c1", headers=_h(b)).status_code == 404
    assert len(calls) == 1
    assert store.conversation_owner("c1") == "ua"


def test_legacy_null_owner_conversation_is_forbidden(client, calls, store):
    store.create_conversation("legacy")  # user_id NULL, as pre-auth rows are
    store.save_chat_message("legacy", "user", "old")
    tok = _user()
    r = _post(client, tok, conv="legacy")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "forbidden_conversation"
    assert client.get("/chat/legacy", headers=_h(tok)).status_code == 404
    assert store.conversation_owner("legacy") is None
    assert calls == []


def test_get_unknown_conversation_is_empty_and_does_not_claim(client, store):
    a, b = _user("ua", "a@example.com"), _user("ub", "b@example.com")
    r = client.get("/chat/fresh", headers=_h(a))
    assert r.status_code == 200
    assert r.json() == {"history": []}
    assert store.conversation_owner("fresh") is None  # GET created/claimed nothing
    # So a different user can still claim it by posting first.
    assert _post(client, b, conv="fresh").status_code == 200
    assert store.conversation_owner("fresh") == "ub"
    assert client.get("/chat/fresh", headers=_h(a)).status_code == 404


def test_legacy_null_owner_without_messages_reads_empty(client, store):
    store.create_conversation("legacy-empty")
    r = client.get("/chat/legacy-empty", headers=_h(_user()))
    assert r.status_code == 200 and r.json() == {"history": []}


def test_owner_reads_history(client):
    tok = _user()
    _post(client, tok, conv="mine", msg="hello")
    r = client.get("/chat/mine", headers=_h(tok))
    assert r.status_code == 200
    assert r.json()["history"] == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "ok"},
    ]


def test_summaries_returns_only_own_and_needs_no_body(client):
    a, b = _user("ua", "a@example.com"), _user("ub", "b@example.com")
    _post(client, a, conv="a1", msg="from a")
    _post(client, b, conv="b1", msg="from b")
    r = client.post("/chat/summaries", headers=_h(a))
    assert r.status_code == 200
    convs = r.json()["conversations"]
    assert [c["conversation_id"] for c in convs] == ["a1"]
    assert convs[0]["title"] == "from a"
    # An old-style body is ignored, not honoured: it can't widen the list.
    r = client.post("/chat/summaries", json={"conversation_ids": ["b1"]}, headers=_h(a))
    assert r.status_code == 200
    assert [c["conversation_id"] for c in r.json()["conversations"]] == ["a1"]


def _break_db(store, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("connection dropped")
    monkeypatch.setattr(store, "_execute", boom)


def test_summaries_db_error_is_503(client, store, monkeypatch):
    """A DB error must not look like "no conversations" (the client treats
    an empty list as authoritative). Breaks the DB layer itself: no store
    function is stubbed, so list_conversation_ids_for_user's own path runs."""
    tok = _user()
    _post(client, tok, conv="c1")
    _break_db(store, monkeypatch)
    r = client.post("/chat/summaries", headers=_h(tok))
    assert r.status_code == 503


def test_summaries_db_error_in_summary_query_is_503(client, store, monkeypatch):
    tok = _user()
    _post(client, tok, conv="c1")
    real_execute = store._execute

    def fail_on_summaries(conn, sql, params=()):
        if "GROUP BY conversation_id" in sql:  # get_conversation_summaries only
            raise RuntimeError("connection dropped")
        return real_execute(conn, sql, params)

    monkeypatch.setattr(store, "_execute", fail_on_summaries)
    assert client.post("/chat/summaries", headers=_h(tok)).status_code == 503


def test_me_reports_usage_and_remaining(client, monkeypatch):
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 5)
    monkeypatch.setattr(config, "USER_DAILY_LIMIT", 30)
    g = _guest("g1")
    _post(client, g, conv="g-c")
    _post(client, g, conv="g-c")
    me = client.get("/me", headers=_h(g)).json()
    assert me == {"user_id": "g1", "email": None, "is_anonymous": True, "is_admin": False,
                  "used": 2, "limit": 5, "remaining": 3}

    r = _user("r1", "user@example.com")
    _post(client, r, conv="r-c")
    me = client.get("/me", headers=_h(r)).json()
    assert me == {"user_id": "r1", "email": "user@example.com", "is_anonymous": False,
                  "is_admin": False, "used": 1, "limit": 30, "remaining": 29}

    a = _admin()
    _post(client, a, conv="a-c")
    me = client.get("/me", headers=_h(a)).json()
    assert me["is_admin"] is True
    assert me["limit"] is None and me["remaining"] is None
    assert me["email"] == "boss@example.com"


def test_me_remaining_never_negative(client, monkeypatch):
    tok = _guest()
    _post(client, tok)
    _post(client, tok)
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 1)
    me = client.get("/me", headers=_h(tok)).json()
    assert me["used"] == 2 and me["limit"] == 1 and me["remaining"] == 0


def test_upgraded_guest_keeps_conversation_and_uses_daily_limit(client, monkeypatch):
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 5)
    guest = make_token(sub="same", anonymous=True)
    for i in range(5):
        assert _post(client, guest, conv="up", msg=f"m{i}").status_code == 200
    assert _post(client, guest, conv="up").json()["detail"]["code"] == "guest_limit"

    upgraded = make_token(sub="same", email="new@example.com", anonymous=False)
    r = client.get("/chat/up", headers=_h(upgraded))
    assert r.status_code == 200
    assert len(r.json()["history"]) == 10
    assert _post(client, upgraded, conv="up", msg="after").status_code == 200
    me = client.get("/me", headers=_h(upgraded)).json()
    assert me["is_anonymous"] is False and me["limit"] == config.USER_DAILY_LIMIT


def test_limit_rejected_first_message_leaves_no_conversation_row(client, calls, store, monkeypatch):
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 1)
    g = _guest("g1")
    assert _post(client, g, conv="first").status_code == 200
    for path in ("/chat", "/chat/stream"):
        r = _post(client, g, conv="unclaimed", path=path)
        assert r.status_code == 429
        assert store.conversation_owner("unclaimed") is None
        assert not store.conversation_exists("unclaimed")
    # A different, un-limited user can still claim the id.
    assert _post(client, _user("r1"), conv="unclaimed").status_code == 200
    assert store.conversation_owner("unclaimed") == "r1"
    assert len(calls) == 2


def test_existing_unowned_row_is_forbidden_and_consumes_nothing(client, calls, store):
    store.create_conversation("legacy-empty")  # NULL owner, no messages
    tok = _user("r1")
    r = _post(client, tok, conv="legacy-empty")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "forbidden_conversation"
    assert store.get_usage("r1", False) == 0
    assert store.conversation_owner("legacy-empty") is None
    assert calls == []
