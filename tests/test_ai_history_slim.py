"""Slim chat-history reads (page-load payload diet).

GET /ai/history shipped the FULL archive (every conversation with every
tool trace + full before/after edit-diff text — 4.6 MB measured on the Pi)
on EVERY page load, while the UI only ever shows id/title/timestamp/counts.
Contract now:
  GET  /ai/history              -> metadata only (no message bodies)
  GET  /ai/history?full=1       -> legacy full payload (migration/tests)
  GET  /ai/history/{id}         -> one conversation body, lazily
  POST /ai/history/append       -> prepend one conversation server-side
  POST /ai/history/delete       -> remove one conversation by id
  POST /ai/history/clear        -> drop all
The client's meta-only store can no longer rewrite the whole file safely
(it does not hold the bodies), so archive mutations became server-side
operations. POST /ai/history (full-file write) stays for the one-time
localStorage migration.
"""
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from api import ai_routes  # noqa: E402
from main import app  # noqa: E402
import api.ai_state_history as ai_state_history  # noqa: E402 (LF-B1 seam repoint)

client = TestClient(app)


def _msg(role, content="x", **extra):
    return {"role": role, "content": content, **extra}


def _conversation(cid, ts=1, messages=None, settings=None):
    return {
        "id": cid,
        "title": f"conv {cid}",
        "timestamp": ts,
        "messages": messages if messages is not None else [_msg("user")],
        "settings": settings if settings is not None else {},
    }


def test_default_get_returns_metadata_only(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_state_history, "AI_DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(ai_state_history, "AI_HISTORY_FILE", tmp_path / "history.json")
    body_marker = "SECRET-MESSAGE-CONTENT-SHOULD-NOT-TRAVEL"
    client.post("/ai/history", json={"conversations": [
        _conversation("chat_a", ts=1, messages=[
            _msg("user", body_marker),
            _msg("assistant", "y"),
            _msg("user", "z", hiddenFromUser=True),
        ]),
    ]})

    resp = client.get("/ai/history")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("slim") is True
    entry = data["conversations"][0]
    assert entry["id"] == "chat_a"
    assert entry["title"] == "conv chat_a"
    assert entry["timestamp"] == 1
    assert "messages" not in entry
    assert "settings" not in entry
    # The list summary the dialog renders: total + visible-user + assistant.
    assert entry["messageCount"] == 3
    assert entry["userCount"] == 1  # hiddenFromUser excluded
    assert entry["assistantCount"] == 1
    assert body_marker not in resp.text


def test_full_param_returns_the_legacy_whole_file(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_state_history, "AI_DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(ai_state_history, "AI_HISTORY_FILE", tmp_path / "history.json")
    entry = _conversation("chat_a")
    client.post("/ai/history", json={"conversations": [entry]})

    resp = client.get("/ai/history", params={"full": "1"})
    # The masked read annotates every settings copy with hasApiKey (the
    # sentinel contract) — bodies themselves come back byte-identical.
    entry["settings"] = {"hasApiKey": False}
    assert resp.json() == {"conversations": [entry]}


def test_get_by_id_lazily_returns_one_body_masked(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_state_history, "AI_DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(ai_state_history, "AI_HISTORY_FILE", tmp_path / "history.json")
    secret = "sk-" + "real-secret"
    client.post("/ai/history", json={"conversations": [
        _conversation("chat_a", messages=[_msg("user", "hello")],
                      settings={"apiKey": secret, "provider": "chatgpt"}),
        _conversation("chat_b"),
    ]})

    resp = client.get("/ai/history/chat_a")
    assert resp.status_code == 200
    conv = resp.json()["conversation"]
    assert conv["id"] == "chat_a"
    assert conv["messages"][0]["content"] == "hello"
    # The body route is a settings-snapshot channel — same masking law.
    assert conv["settings"]["apiKey"] == ai_state_history.API_KEY_STORED_SENTINEL
    assert secret not in resp.text

    assert client.get("/ai/history/chat_missing").status_code == 404


def test_append_prepends_and_trims_server_side(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_state_history, "AI_DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(ai_state_history, "AI_HISTORY_FILE", tmp_path / "history.json")
    existing = [_conversation(f"chat_{i}", ts=i) for i in range(3)]
    client.post("/ai/history", json={"conversations": existing})

    resp = client.post("/ai/history/append", json={"conversation": _conversation("chat_new", ts=99)})
    assert resp.status_code == 200

    data = client.get("/ai/history", params={"full": "1"}).json()
    ids = [c["id"] for c in data["conversations"]]
    assert ids == ["chat_new", "chat_0", "chat_1", "chat_2"]

    # Cap enforced server-side too: the client can never grow the file past it.
    for i in range(60):
        client.post("/ai/history/append", json={"conversation": _conversation(f"cap_{i}", ts=200 + i)})
    data = client.get("/ai/history", params={"full": "1"}).json()
    assert len(data["conversations"]) == ai_state_history.HISTORY_MAX_CONVERSATIONS == 50
    assert data["conversations"][0]["id"] == "cap_59"


def test_append_rejects_a_malformed_conversation(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_state_history, "AI_DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(ai_state_history, "AI_HISTORY_FILE", tmp_path / "history.json")
    assert client.post("/ai/history/append", json={"conversation": {"id": 1}}).status_code == 400
    assert client.post("/ai/history/append", json={}).status_code == 400


def test_delete_and_clear_are_server_side(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_state_history, "AI_DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(ai_state_history, "AI_HISTORY_FILE", tmp_path / "history.json")
    client.post("/ai/history", json={"conversations": [_conversation("chat_a"), _conversation("chat_b")]})

    assert client.post("/ai/history/delete", json={"id": "chat_a"}).status_code == 200
    data = client.get("/ai/history", params={"full": "1"}).json()
    assert [c["id"] for c in data["conversations"]] == ["chat_b"]

    assert client.post("/ai/history/delete", json={"id": "chat_nope"}).status_code == 404
    assert client.post("/ai/history/clear", json={}).status_code == 200
    assert client.get("/ai/history", params={"full": "1"}).json()["conversations"] == []
