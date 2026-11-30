"""Внутренняя точка входа для управления агентом Актиона."""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

import config  # загружает .env этой установки
from mcp_client import MCPToolbox
from routers.admin import routes

ROOT = Path(__file__).resolve().parent
toolbox = MCPToolbox(ROOT / "mcp_servers" / "artifacts.py")


@asynccontextmanager
async def lifespan(app):
    await toolbox.connect()
    try:
        yield
    finally:
        await toolbox.close()


app = FastAPI(title="Управление Арт-директором", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(routes(toolbox))
app.mount("/static", StaticFiles(directory=ROOT / "web" / "static"), name="static")
