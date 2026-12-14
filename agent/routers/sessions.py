"""Роутер сессий чатов: список, чтение, удаление, привязка к презентации."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from core import decks, sessions
from core.artifacts import saved_results

router = APIRouter()


class ForPresentation(BaseModel):
    name: str


@router.get("/api/sessions")
async def list_sessions():
    return {"sessions": sessions.summaries()}


@router.get("/api/session/{session_id}")
async def get_session(session_id: str):
    state = sessions.get(session_id)
    if state is None:
        raise HTTPException(404, "сессия не найдена")
    messages = []
    turns = state.get("user_turns", [])
    for index, message in enumerate(state["messages"]):
        if message["role"] == "user" and index in turns:
            text = message["content"]
            if index == turns[0] and state.get("display_brief"):
                text = state["display_brief"]
            messages.append({"role": "user", "content": text})
        if message["role"] == "assistant" and not message.get("tool_calls") and message.get("content"):
            messages.append({"role": "assistant", "content": message["content"]})
    return {"id": state["id"], "presentation": state.get("presentation"),
            "backend": state.get("backend"), "messages": messages, "validation": state.get("validation"),
            "saved": saved_results(state["messages"]),
            **{key: state.get(key, "") for key in ("chosen_format", "chosen_template",
                                                   "chosen_template_images", "chosen_landing_profile")}}


@router.delete("/api/session/{session_id}")
async def delete_session(session_id: str):
    if not sessions.delete(session_id):
        raise HTTPException(404, "сессия не найдена")
    return {"ok": True}


@router.post("/api/session/for-presentation")
async def session_for_presentation(body: ForPresentation):
    """Найти свежий чат по презентации или создать новый (кнопка «💬 чат»)."""
    if not decks.pptx_path(body.name).is_file():
        raise HTTPException(404, "Презентация недоступна в этой вкладке.")
    state = sessions.for_presentation(body.name)
    return {"id": state["id"], "created": not state["messages"]}
