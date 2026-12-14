import os
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from core import admin
from tool_names import ARTIFACT_TOOLS, BROWSER_TOOLS


def authorize(credentials: HTTPBasicCredentials = Depends(HTTPBasic())):
    password = os.getenv("ART_DIRECTOR_ADMIN_PASSWORD")
    if not password:
        raise HTTPException(503, "Задайте ART_DIRECTOR_ADMIN_PASSWORD в .env и перезапустите сайт.")
    if credentials.username != "admin" or not secrets.compare_digest(credentials.password.encode(), password.encode()):
        raise HTTPException(401, "Неверные данные входа", headers={"WWW-Authenticate": "Basic"})


def _mask(key: str) -> str:
    """Ключ для браузера: только «***» и последние 4 символа."""
    return ("***" + (key[-4:] if len(key) > 8 else "")) if key else ""


def _masked_payload(settings) -> dict:
    payload = settings.model_dump()
    for model in payload["models"]:
        model["api_key"] = _mask(model["api_key"])
    return payload


def routes():
    router = APIRouter(dependencies=[Depends(authorize)])

    @router.get("/admin")
    def page():
        return FileResponse(Path(__file__).resolve().parents[1] / "web" / "admin.html")

    @router.get("/api/admin")
    async def read():
        return {"settings": _masked_payload(admin.load()),
                "tools": BROWSER_TOOLS}

    @router.put("/api/admin")
    async def update(settings: admin.Settings):
        stored = admin.load()
        if settings.revision != stored.revision:
            raise HTTPException(409, "Настройки изменились. Обновите страницу.")
        if {c.name for c in settings.connections} & set(ARTIFACT_TOOLS):
            raise HTTPException(422, "Такое имя уже есть у встроенного инструмента.")
        enabled = {m.name for m in settings.models if m.enabled}
        for selected in (settings.chat_model, settings.judge_model):
            if selected and selected not in enabled:
                raise HTTPException(422, "Выберите включённую модель или очистите поле выбора.")
        stored_models = {m.name: m for m in stored.models}
        for model in settings.models:
            old = stored_models.get(model.name)
            if old and (not model.api_key or model.api_key == _mask(old.api_key)):
                if old.base_url != model.base_url and old.api_key:
                    raise HTTPException(422, "При смене адреса создайте новую карточку или введите новый ключ.")
                model.api_key = old.api_key
        settings.revision += 1
        admin.save(settings)
        return _masked_payload(settings)
    return router
