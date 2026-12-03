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


def routes():
    router = APIRouter(dependencies=[Depends(authorize)])

    @router.get("/admin")
    def page():
        return FileResponse(Path(__file__).resolve().parents[1] / "web" / "admin.html")

    @router.get("/api/admin")
    async def read():
        return {"settings": admin.load(), "tools": BROWSER_TOOLS}

    @router.put("/api/admin")
    async def update(settings: admin.Settings):
        if settings.revision != admin.load().revision:
            raise HTTPException(409, "Настройки изменились. Обновите страницу.")
        if {c.name for c in settings.connections} & set(ARTIFACT_TOOLS):
            raise HTTPException(422, "Такое имя уже есть у встроенного инструмента.")
        settings.revision += 1
        admin.save(settings)
        return settings
    return router
