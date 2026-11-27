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
