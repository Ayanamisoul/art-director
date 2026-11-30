"""Временные диалоги веб-клиента в оперативной памяти."""
import time
import uuid
from datetime import datetime
from config import DEFAULT_BACKEND
from core.temporary import TTL

sessions: dict[str, dict] = {}


def expire():
    cutoff = time.monotonic() - TTL
    for key, state in list(sessions.items()):
        if state.get("_touched", 0) <= cutoff:
            sessions.pop(key, None)


def get(session_id: str) -> dict | None:
    return sessions.get(session_id)


def ensure(session_id: str | None = None) -> dict:
    """Вернуть сессию по id или создать новую."""
    expire()
    session_id = session_id if session_id in sessions else uuid.uuid4().hex
    state = sessions.get(session_id)
    if state is None:
        state = {"id": session_id, "backend": DEFAULT_BACKEND, "skill": "chat",
                 "messages": [], "presentation": None}
        sessions[session_id] = state
    state["_touched"] = time.monotonic()
    return state


def save(state: dict) -> None:
    state["updated"] = datetime.now().isoformat(timespec="seconds")
    state["_touched"] = time.monotonic()
    sessions[state["id"]] = state


def delete(session_id: str) -> bool:
    return sessions.pop(session_id, None) is not None


def summaries() -> list[dict]:
    """Список сессий для панели: свежие сверху."""
    items = []
    for s in sessions.values():
        first_user = next((m["content"] for m in s["messages"]
                           if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
        items.append({"id": s["id"], "presentation": s.get("presentation"),
                      "updated": s.get("updated", ""),
                      "turns": sum(1 for m in s["messages"] if m.get("role") == "user"),
                      "preview": first_user[:120]})
    items.sort(key=lambda x: x["updated"], reverse=True)
    return items


def for_presentation(name: str, backend: str = "") -> dict:
    """Найти свежий чат по презентации или создать новый (кнопка «💬 чат»)."""
    candidates = [s for s in sessions.values() if s.get("presentation") == name]
    if candidates:
        return max(candidates, key=lambda s: s.get("updated", ""))
    sid = uuid.uuid4().hex
    state = {"id": sid, "backend": backend or DEFAULT_BACKEND, "skill": "chat",
             "messages": [], "presentation": name}
    sessions[sid] = state
    save(state)
    return state
