"""chatbot.chat() persistence behavior — the Anthropic gateway call itself
is mocked; this only verifies the conversation_id-keyed persistence wiring."""
from unittest.mock import patch

import pytest

from app import config


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    db_path = tmp_path / "test_helio.db"
    monkeypatch.setattr(config, "HELIO_DB", db_path)
    import importlib
    import app.db.store as store
    importlib.reload(store)
    yield db_path


def test_chat_persists_both_turns_and_returns_full_history(fresh_db):
    from app.db.store import create_conversation
    from app.services import chatbot

    create_conversation("conv1")

    with patch.object(chatbot, "_agent_loop", return_value="Biñan is the top pick."):
        reply, history = chatbot.chat("What's the top municipality?", "conv1")

    assert reply == "Biñan is the top pick."
    assert history == [
        {"role": "user", "content": "What's the top municipality?"},
        {"role": "assistant", "content": "Biñan is the top pick."},
    ]


def test_chat_includes_prior_turns_in_agent_loop_input(fresh_db):
    from app.db.store import create_conversation, save_chat_message
    from app.services import chatbot

    create_conversation("conv1")
    save_chat_message("conv1", "user", "earlier question")
    save_chat_message("conv1", "assistant", "earlier answer")

    with patch.object(chatbot, "_agent_loop", return_value="new answer") as mock_loop:
        chatbot.chat("new question", "conv1")

    sent_messages = mock_loop.call_args[0][0]
    assert sent_messages[0] == {"role": "user", "content": "earlier question"}
    assert sent_messages[1] == {"role": "assistant", "content": "earlier answer"}
    assert sent_messages[2] == {"role": "user", "content": "new question"}


def test_get_chat_history_returns_persisted_messages(fresh_db):
    from app.db.store import create_conversation, save_chat_message
    from fastapi.testclient import TestClient
    from app.main import app

    create_conversation("conv-history-test")
    save_chat_message("conv-history-test", "user", "hello")
    save_chat_message("conv-history-test", "assistant", "hi there")

    client = TestClient(app)
    response = client.get("/chat/conv-history-test")

    assert response.status_code == 200
    assert response.json() == {
        "history": [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi there"},
        ]
    }


def test_get_chat_history_empty_for_unknown_conversation(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    response = client.get("/chat/unknown-conversation-id")

    assert response.status_code == 200
    assert response.json() == {"history": []}


def test_post_chat_summaries_returns_known_and_drops_unknown(fresh_db):
    from app.db.store import create_conversation, save_chat_message
    from fastapi.testclient import TestClient
    from app.main import app

    create_conversation("conv-a")
    save_chat_message("conv-a", "user", "hello there")
    save_chat_message("conv-a", "assistant", "hi")

    client = TestClient(app)
    response = client.post("/chat/summaries", json={"conversation_ids": ["conv-a", "ghost"]})

    assert response.status_code == 200
    conversations = response.json()["conversations"]
    assert [c["conversation_id"] for c in conversations] == ["conv-a"]
    assert conversations[0]["title"] == "hello there"
    assert conversations[0]["message_count"] == 2
    assert isinstance(conversations[0]["last_message_at"], str)


def test_post_chat_summaries_empty_list_returns_empty(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app

    response = TestClient(app).post("/chat/summaries", json={"conversation_ids": []})
    assert response.status_code == 200
    assert response.json() == {"conversations": []}


def test_post_chat_summaries_accepts_50_ids_and_rejects_51(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    ok = client.post("/chat/summaries", json={"conversation_ids": [f"id-{i}" for i in range(50)]})
    too_many = client.post("/chat/summaries", json={"conversation_ids": [f"id-{i}" for i in range(51)]})
    assert ok.status_code == 200
    assert too_many.status_code == 422


def test_post_chat_summaries_rejects_malformed_body(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    assert client.post("/chat/summaries", json={}).status_code == 422
    assert client.post("/chat/summaries", json={"conversation_ids": "not-a-list"}).status_code == 422


def test_post_chat_summaries_very_long_id_is_a_miss_not_an_error(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app

    response = TestClient(app).post("/chat/summaries", json={"conversation_ids": ["x" * 10_000]})
    assert response.status_code == 200
    assert response.json() == {"conversations": []}


def test_post_chat_summaries_duplicate_and_blank_ids_yield_one_result(fresh_db):
    from app.db.store import create_conversation, save_chat_message
    from fastapi.testclient import TestClient
    from app.main import app

    create_conversation("dup")
    save_chat_message("dup", "user", "question")

    response = TestClient(app).post(
        "/chat/summaries", json={"conversation_ids": ["dup", "dup", "", "dup"]}
    )
    assert response.status_code == 200
    assert [c["conversation_id"] for c in response.json()["conversations"]] == ["dup"]


def test_post_chat_summaries_db_error_is_503_not_empty_list(fresh_db, monkeypatch):
    """A mid-query DB error must not look like "no such conversations": the
    browser prunes ids the server reports as empty, so [] would wipe history."""
    from fastapi.testclient import TestClient
    from app.main import app
    import app.db.store as store

    def boom(*args, **kwargs):
        raise RuntimeError("connection dropped")

    monkeypatch.setattr(store, "_execute", boom)
    response = TestClient(app).post("/chat/summaries", json={"conversation_ids": ["conv-a"]})
    assert response.status_code == 503


from types import SimpleNamespace


class _FakeStream:
    def __init__(self, texts, content):
        self.text_stream = iter(texts)
        self._final = SimpleNamespace(content=content)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self._final


class _FakeClient:
    """messages.stream(**kw) returns the next scripted round."""
    def __init__(self, rounds):
        self._rounds = iter(rounds)
        self.messages = SimpleNamespace(stream=lambda **kw: next(self._rounds))


def _text(t):
    return SimpleNamespace(type="text", text=t)


def _tool(name="get_top_municipalities", id="t1"):
    return SimpleNamespace(type="tool_use", name=name, id=id, input={})


def test_agent_events_streams_text_without_tools(fresh_db):
    from app.services import chatbot
    fake = _FakeClient([_FakeStream(["Hel", "lo"], [_text("Hello")])])
    with patch.object(chatbot, "client", fake):
        events = list(chatbot._agent_events([{"role": "user", "content": "hi"}]))
    assert events == [("delta", "Hel"), ("delta", "lo"), ("final", "Hello")]


def test_agent_events_tool_round_emits_status_then_final_answer(fresh_db):
    from app.services import chatbot
    fake = _FakeClient([
        _FakeStream(["Let me check. "], [_text("Let me check. "), _tool()]),
        _FakeStream(["Biñan", " wins."], [_text("Biñan wins.")]),
    ])
    with patch.object(chatbot, "client", fake), \
         patch.object(chatbot, "execute_tool", return_value="{}"):
        events = list(chatbot._agent_events([{"role": "user", "content": "top?"}]))
    assert events == [
        ("delta", "Let me check. "),
        ("status", "get_top_municipalities"),
        ("delta", "Biñan"),
        ("delta", " wins."),
        ("final", "Biñan wins."),
    ]


def test_agent_loop_wrapper_returns_final_text(fresh_db):
    from app.services import chatbot
    fake = _FakeClient([_FakeStream(["ok"], [_text("ok")])])
    with patch.object(chatbot, "client", fake):
        assert chatbot._agent_loop([{"role": "user", "content": "hi"}]) == "ok"


def test_agent_events_round_cap_forces_a_final_streamed_answer(fresh_db):
    from app.services import chatbot
    rounds = [_FakeStream([], [_tool(id=f"t{i}")]) for i in range(chatbot.MAX_TOOL_ROUNDS)]
    rounds.append(_FakeStream(["Done."], [_text("Done.")]))
    with patch.object(chatbot, "client", _FakeClient(rounds)), \
         patch.object(chatbot, "execute_tool", return_value="{}"):
        events = list(chatbot._agent_events([{"role": "user", "content": "loop"}]))
    assert events[-2:] == [("delta", "Done."), ("final", "Done.")]
    assert [e for e in events if e[0] == "status"] == [("status", "get_top_municipalities")] * chatbot.MAX_TOOL_ROUNDS


def test_agent_events_empty_answer_uses_placeholder(fresh_db):
    from app.services import chatbot
    fake = _FakeClient([_FakeStream([], [])])
    with patch.object(chatbot, "client", fake):
        events = list(chatbot._agent_events([{"role": "user", "content": "x"}]))
    assert events[-1][0] == "final" and "rephrasing" in events[-1][1]


def _events(*items):
    def gen(messages):
        for it in items:
            if isinstance(it, Exception):
                raise it
            yield it
    return gen


def test_chat_stream_saves_turn_and_ends_with_done(fresh_db):
    from app.services import chatbot
    from app.db.store import create_conversation, load_chat_history
    create_conversation("c1")
    fake = _events(("delta", "Hi"), ("final", "Hi"))
    with patch.object(chatbot, "_agent_events", fake):
        events = list(chatbot.chat_stream("hello", "c1"))
    assert events[0] == ("delta", "Hi")
    assert events[-1] == ("done", [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "Hi"},
    ])
    assert load_chat_history("c1") == events[-1][1]


def test_chat_stream_saved_reply_is_final_text_not_provisional_deltas(fresh_db):
    from app.services import chatbot
    from app.db.store import create_conversation, load_chat_history
    create_conversation("c1")
    fake = _events(("delta", "Let me check. "), ("status", "search_kb"),
                   ("delta", "Answer."), ("final", "Answer."))
    with patch.object(chatbot, "_agent_events", fake):
        list(chatbot.chat_stream("q", "c1"))
    assert load_chat_history("c1")[-1]["content"] == "Answer."


def test_chat_stream_abort_mid_stream_saves_nothing(fresh_db):
    from app.services import chatbot
    from app.db.store import create_conversation, load_chat_history
    create_conversation("c1")
    fake = _events(("delta", "Hi"), ("delta", " there"), ("final", "Hi there"))
    with patch.object(chatbot, "_agent_events", fake):
        gen = chatbot.chat_stream("hello", "c1")
        assert next(gen) == ("delta", "Hi")
        gen.close()
    assert load_chat_history("c1") == []


def test_chat_stream_agent_failure_resets_then_falls_back_without_duplication(fresh_db):
    from app.services import chatbot
    from app.db.store import create_conversation, load_chat_history
    create_conversation("c1")
    fake = _events(("delta", "Partial"), RuntimeError("gateway down"))
    with patch.object(chatbot, "_agent_events", fake), \
         patch.object(chatbot, "_toolless_fallback", return_value="Fallback answer"):
        events = list(chatbot.chat_stream("q", "c1"))
    assert events[:3] == [("delta", "Partial"), ("status", None), ("delta", "Fallback answer")]
    assert events[-1][0] == "done"
    assert load_chat_history("c1")[-1]["content"] == "Fallback answer"


def test_chat_stream_both_paths_fail_emits_error_and_saves_nothing(fresh_db):
    from app.services import chatbot
    from app.db.store import create_conversation, load_chat_history
    create_conversation("c1")
    with patch.object(chatbot, "_agent_events", _events(RuntimeError("down"))), \
         patch.object(chatbot, "_toolless_fallback", side_effect=RuntimeError("still down")):
        events = list(chatbot.chat_stream("q", "c1"))
    assert events[-1][0] == "error" and "still down" in events[-1][1]
    assert not any(e[0] == "done" for e in events)
    assert load_chat_history("c1") == []


import json as _json


def _parse_sse(body: str):
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(l.split(": ", 1) for l in block.splitlines())
        out.append((lines["event"], _json.loads(lines["data"])))
    return out


def test_post_chat_stream_emits_sse_events_and_headers(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services import chatbot
    fake = _events(("status", "search_kb"), ("delta", "Hi"), ("final", "Hi"))
    with patch.object(chatbot, "_agent_events", fake):
        r = TestClient(app).post("/chat/stream", json={"message": "hello", "conversation_id": "s1"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["x-accel-buffering"] == "no"
    events = _parse_sse(r.text)
    assert events[0] == ("status", {"tool": "search_kb"})
    assert events[1] == ("delta", {"text": "Hi"})
    assert events[-1][0] == "done"
    assert events[-1][1]["history"][-1] == {"role": "assistant", "content": "Hi"}


def test_post_chat_stream_error_event(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services import chatbot
    with patch.object(chatbot, "_agent_events", _events(RuntimeError("x"))), \
         patch.object(chatbot, "_toolless_fallback", side_effect=RuntimeError("y")):
        r = TestClient(app).post("/chat/stream", json={"message": "q", "conversation_id": "s2"})
    events = _parse_sse(r.text)
    assert events[-1][0] == "error" and "y" in events[-1][1]["message"]


def test_post_chat_stream_rejects_bad_body(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app
    assert TestClient(app).post("/chat/stream", json={"message": "x"}).status_code == 422


def test_post_chat_still_returns_same_shape(fresh_db):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services import chatbot
    with patch.object(chatbot, "_agent_loop", return_value="plain"):
        r = TestClient(app).post("/chat", json={"message": "q", "conversation_id": "s3"})
    assert r.json()["reply"] == "plain"
    assert r.json()["history"][-1] == {"role": "assistant", "content": "plain"}
