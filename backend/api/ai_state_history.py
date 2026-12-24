"""AI state + chat history file storage (LF-B1 split from api.ai_routes).

backend/data/ai/*.json persistence, the server-stored provider key helpers
(_stored_api_key et al.) and the /ai/state + /ai/history route bodies;
the route shells stay in api.ai_routes.
"""

import json
import logging
from pathlib import Path
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).parent.parent  # identical value to ai_routes.BACKEND_DIR
logger = logging.getLogger("kwc.ai")  # same singleton logger object as api.ai_routes



def _stored_api_key() -> str:
    """The provider key persisted in state.json, or '' when none is set."""
    settings = _load_ai_json(AI_STATE_FILE).get("settings")
    key = settings.get("apiKey") if isinstance(settings, dict) else None
    return key.strip() if isinstance(key, str) else ""




def _stored_provider_settings() -> dict:
    settings = _load_ai_json(AI_STATE_FILE).get("settings")
    return settings if isinstance(settings, dict) else {}




# ── AI state + chat history file storage ─────────────────────────────
# Chat settings, the current in-progress conversation, and saved chat
# history live in gitignored JSON files under backend/data/ai/ so they
# survive browser cache clears and are not pushed to GitHub.

AI_DATA_DIR = BACKEND_DIR / "data" / "ai"


AI_STATE_FILE = AI_DATA_DIR / "state.json"


AI_HISTORY_FILE = AI_DATA_DIR / "history.json"


HISTORY_MAX_CONVERSATIONS = 50  # the SavedConversation cap, enforced where the file is written




def _load_ai_json(file_path: Path) -> dict:
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}




def _save_ai_json(file_path: Path, payload: dict) -> None:
    AI_DATA_DIR.mkdir(parents=True, exist_ok=True)
    file_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )




# ── Server-stored provider key ─────────────────────────────────────────
# The provider key lives ONLY on disk. GET responses replace it with this
# sentinel (plus a hasApiKey flag); every provider call resolves the real
# value server-side via _resolve_api_key. A browser that has seen the
# sentinel can never leak the key value it never received.

API_KEY_STORED_SENTINEL = "server-stored"




def _mask_settings_api_key(payload: dict) -> dict:
    """Mask apiKey inside payload.settings and settings snapshots nested
    in conversation entries (history entries carry a full settings copy)."""
    def _mask(settings):
        if isinstance(settings, dict):
            key = settings.get("apiKey")
            has_key = isinstance(key, str) and bool(key.strip())
            settings["hasApiKey"] = has_key
            if has_key:
                settings["apiKey"] = API_KEY_STORED_SENTINEL
    _mask(payload.get("settings"))
    conversations = payload.get("conversations")
    if isinstance(conversations, list):
        for entry in conversations:
            if isinstance(entry, dict):
                _mask(entry.get("settings"))
    return payload




def _restore_sentinel_api_key(payload: dict) -> dict:
    """A save whose apiKey is the masked GET value round-trips the real
    stored key instead of clobbering it. An explicit '' stays a clear.

    Scoped to the top-level settings ONLY (PR #48 review): rewriting the
    sentinel inside historical conversation snapshots copied the live key
    into every saved conversation and rewrote history to claim a key that
    conversation may never have used. Snapshots keep carrying the
    sentinel; it is resolved at call time like everything else.
    """
    settings = payload.get("settings")
    if isinstance(settings, dict) and \
            settings.get("apiKey") == API_KEY_STORED_SENTINEL:
        settings["apiKey"] = _stored_api_key()
        # Key and URL are ONE credential pair (PR #48 round-2): a save
        # that keeps the masked placeholder may NOT move the pair's URL.
        # Without this, GET /ai/state -> POST /ai/state {sentinel,
        # attacker-url} -> empty-key request handed the stored key to
        # the attacker endpoint (drive-by path: CORS is wildcard and
        # GET+POST need no Host-guard preflight). A URL change must
        # arrive with a real new key in the same save.
        stored_url = _stored_provider_settings().get("apiUrl")
        if isinstance(stored_url, str) and stored_url.strip():
            settings["apiUrl"] = stored_url
        else:
            # No saved URL: the payload's URL is DROPPED, not adopted.
            # Adopting it would CREATE the pair beside the restored key
            # — the exact state _resolve_api_key promises resolves to
            # nothing was being manufactured by a masked save (round-3).
            settings.pop("apiUrl", None)
    return payload


async def get_ai_state() -> dict:
    """Load the saved AI settings and in-progress conversation.

    The stored provider key is never served — see API_KEY_STORED_SENTINEL.
    """
    return _mask_settings_api_key(_load_ai_json(AI_STATE_FILE))


async def save_ai_state(payload: dict) -> dict:
    """Persist AI settings and the in-progress conversation to disk."""
    _save_ai_json(AI_STATE_FILE, _restore_sentinel_api_key(payload))
    return {"status": "saved"}


async def get_ai_history(full: bool = False) -> dict:
    """Load the saved chat history (list of conversations).

    DEFAULT = SLIM: metadata only (id/title/timestamp + message counts).
    The archive's message bodies are mostly tool traces and edit-diff text
    (multi-MB on a well-used printer) and a page load only renders the
    History list — shipping bodies there made every refresh download the
    whole archive. Use ?full=1 for the complete payload (one-time
    localStorage migration) or GET /history/{id} to lazily open ONE
    conversation.

    Conversation entries snapshot settings, so full payloads mask the
    provider key here too — history is otherwise a second cleartext
    channel. Slim entries carry no settings at all, so the default path
    cannot leak one even in principle.
    """
    data = _load_ai_json(AI_HISTORY_FILE)
    if full:
        return _mask_settings_api_key(data)
    conversations = data.get("conversations")
    if not isinstance(conversations, list):
        return {}
    meta = []
    for entry in conversations:
        if not isinstance(entry, dict) or not isinstance(entry.get("messages"), list):
            continue
        messages = entry["messages"]

        def _role(m: object, role: str) -> bool:
            return isinstance(m, dict) and m.get("role") == role

        meta.append({
            "id": entry.get("id"),
            "title": entry.get("title", ""),
            "timestamp": entry.get("timestamp", 0),
            "messageCount": len(messages),
            # Mirrors getMessageSummary in ChatHistoryDialog (visible-user
            # excludes hiddenFromUser splices) so the list never re-derives
            # counts differently from the loaded body.
            "userCount": sum(
                1 for m in messages if _role(m, "user") and not m.get("hiddenFromUser")
            ),
            "assistantCount": sum(1 for m in messages if _role(m, "assistant")),
        })
    return {"conversations": meta, "slim": True}


async def get_ai_history_conversation(conversation_id: str) -> dict:
    """One conversation's full body, fetched lazily when it is opened."""
    data = _load_ai_json(AI_HISTORY_FILE)
    for entry in data.get("conversations", []):
        if isinstance(entry, dict) and entry.get("id") == conversation_id:
            # Same masking law as the list route: a body is a settings copy.
            masked = _mask_settings_api_key({"conversations": [entry]})
            return {"conversation": masked["conversations"][0]}
    raise HTTPException(status_code=404, detail="Conversation not found")


async def append_ai_history_conversation(payload: dict) -> dict:
    """Prepend one conversation server-side.

    The meta-only client can no longer rewrite the whole archive (it does
    not hold the other bodies), so saves mutate the file here. The cap is
    enforced on this side too — the client cannot grow the file past it.
    """
    entry = payload.get("conversation")
    if (
        not isinstance(entry, dict)
        or not isinstance(entry.get("id"), str)
        or not isinstance(entry.get("messages"), list)
    ):
        raise HTTPException(status_code=400, detail="Malformed conversation")
    data = _load_ai_json(AI_HISTORY_FILE)
    existing = data.get("conversations")
    existing = [c for c in existing if isinstance(c, dict)] if isinstance(existing, list) else []
    # Re-save of an id we already hold (or race between tabs): newest wins.
    kept = [c for c in existing if c.get("id") != entry["id"]]
    conversations = [entry] + kept
    _save_ai_json(AI_HISTORY_FILE, {"conversations": conversations[:HISTORY_MAX_CONVERSATIONS]})
    return {"status": "saved", "count": min(len(conversations), HISTORY_MAX_CONVERSATIONS)}


async def delete_ai_history_conversation(payload: dict) -> dict:
    cid = payload.get("id")
    data = _load_ai_json(AI_HISTORY_FILE)
    existing = data.get("conversations")
    existing = [c for c in existing if isinstance(c, dict)] if isinstance(existing, list) else []
    kept = [c for c in existing if c.get("id") != cid]
    if len(kept) == len(existing):
        raise HTTPException(status_code=404, detail="Conversation not found")
    _save_ai_json(AI_HISTORY_FILE, {"conversations": kept})
    return {"status": "deleted"}


async def clear_ai_history() -> dict:
    _save_ai_json(AI_HISTORY_FILE, {"conversations": []})
    return {"status": "cleared"}


async def save_ai_history(payload: dict) -> dict:
    """Persist the saved chat history to disk."""
    _save_ai_json(AI_HISTORY_FILE, _restore_sentinel_api_key(payload))
    return {"status": "saved"}
