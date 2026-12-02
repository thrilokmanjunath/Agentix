"""Chat correctness regressions found in the AI audit.

* history must contain the most recent turns (previously the OLDEST 12);
* regenerate must not send the user turn twice;
* an empty generation must surface as an error event, never as an answer.
"""
import json
import uuid
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from core.api.main import app
from core.models.models import ChatMessage, Conversation
from core.repositories.database import SessionLocal

client = TestClient(app)


def _conversation_with(n_pairs: int, trailing_user: bool = False) -> str:
    db = SessionLocal()
    try:
        conv = Conversation(id=str(uuid.uuid4()), title="t", owner_id="test-user-id", tenant_id="default")
        db.add(conv)
        t0 = datetime(2026, 1, 1)
        k = 0
        for i in range(n_pairs):
            db.add(ChatMessage(conversation_id=conv.id, role="user", content=f"q{i}", created_at=t0 + timedelta(seconds=k)))
            k += 1
            db.add(ChatMessage(conversation_id=conv.id, role="agent", content=f"a{i}", created_at=t0 + timedelta(seconds=k)))
            k += 1
        if trailing_user:
            db.add(ChatMessage(conversation_id=conv.id, role="user", content="last-q", created_at=t0 + timedelta(seconds=k)))
        db.commit()
        return conv.id
    finally:
        db.close()


def test_history_uses_most_recent_turns_in_order():
    from core.api.v1.routes_platform import CHAT_HISTORY_TURNS, _load_prior_messages

    cid = _conversation_with(20)
    db = SessionLocal()
    try:
        hist = _load_prior_messages(db, cid, None)
    finally:
        db.close()
    assert len(hist) == CHAT_HISTORY_TURNS
    assert hist[-1]["content"] == "a19" and hist[-2]["content"] == "q19"
    assert all(m["content"] != "q0" for m in hist)


def test_regenerate_does_not_duplicate_user_turn():
    from core.api.v1.routes_platform import _load_prior_messages

    cid = _conversation_with(3, trailing_user=True)  # agent answer already deleted
    db = SessionLocal()
    try:
        hist = _load_prior_messages(db, cid, regenerate_message_id="deleted-agent-msg")
    finally:
        db.close()
    assert hist[-1]["content"] == "a2"  # the re-asked user turn is appended by the caller, not here
    assert sum(1 for m in hist if m["content"] == "last-q") == 0


def test_empty_generation_is_an_error_not_an_answer(monkeypatch):
    import core.api.v1.routes_platform as rp
    import core.services.llm_service as ls

    monkeypatch.setattr(rp, "_resolve_active_llm", lambda *a, **k: ("ollama", "probe-model"))
    monkeypatch.setattr(ls, "stream_generate", lambda **k: iter([{"type": "done", "text": ""}]))
    r = client.post("/api/v1/platform/chat/stream", json={"query": "hello"})
    events = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]
    assert events[-1]["type"] == "error"
    assert not any(e.get("type") == "done" and e.get("response") for e in events)
