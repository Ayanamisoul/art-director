"""Раздача клиентского приложения и прокси текстовой модели."""
import asyncio
import io
import os
import time
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import config  # загружает настройки хоста
from core import admin, codex_backend
from llm import complete
from core.long_deck import PlanError
from tool_names import BROWSER_TOOLS

ROOT = Path(__file__).resolve().parent
SITE = ROOT / 'web'
REPO = ROOT.parent
RUNTIME = REPO / 'data/browser'
NPM = REPO / 'node_modules'
app = FastAPI(title='Арт-директор', docs_url=None, redoc_url=None, openapi_url=None)
app.mount('/static', StaticFiles(directory=SITE / 'static'), name='static')
app.mount('/runtime/python', StaticFiles(directory=RUNTIME / 'python', check_dir=False), name='python')
app.mount('/runtime/ppt', StaticFiles(directory=NPM / '@web-ppt/core/dist', check_dir=False), name='ppt')


MAX_BODY = 2 * 1024 * 1024
MAX_PARALLEL = max(1, int(os.getenv("ART_DIRECTOR_PARALLEL", "8")))
PER_MINUTE = max(1, int(os.getenv("ART_DIRECTOR_PER_MINUTE", "60")))
requests_by_ip = {}
active_requests = 0


@app.middleware("http")
async def limit_calls(request: Request, call_next):
    global active_requests
    if not request.url.path.startswith("/api/client/"):
        return await call_next(request)
    headers = {"Cache-Control": "no-store"}
    if request.method != "POST":
        response = await call_next(request)
        response.headers.update(headers)
        return response

    def reject(code, detail):
        return JSONResponse({"detail": detail}, status_code=code, headers=headers)

    now = time.monotonic()
    ip = request.client.host if request.client else "local"
    if len(requests_by_ip) >= 1024 and ip not in requests_by_ip:
        for host, history in list(requests_by_ip.items()):
            if not history or history[-1] <= now - 60:
                del requests_by_ip[host]
    if len(requests_by_ip) >= 10000 and ip not in requests_by_ip:
        return reject(429, "Сервис занят. Повторите запрос через минуту.")
    history = requests_by_ip.setdefault(ip, deque())
    while history and history[0] <= now - 60:
        history.popleft()
    if len(history) >= PER_MINUTE or active_requests >= MAX_PARALLEL:
        return reject(429, "Сервис занят. Повторите запрос через минуту.")
    history.append(now)
    active_requests += 1
    try:
        # Принимаем только конечные JSON-запросы от веб-клиента.
        length = request.headers.get("content-length", "")
        if not length.isdecimal():
            return reject(411, "Укажите размер запроса.")
        if int(length) > MAX_BODY:
            return reject(413, "Слишком большой запрос. Сократите текст или начните новый чат.")
        response = await call_next(request)
        response.headers.update(headers)
        return response
    finally:
        active_requests -= 1


@lru_cache(maxsize=1)
def client_archive():
    result = io.BytesIO()
    sources = [ROOT / f'{name}.py' for name in (
        'browser', 'workspace', 'config', 'main', 'llm', 'mcp_client', 'judge', 'prompts',
        'pdf_template', 'pptx_builder', 'slide_content', 'slide_layout', 'slide_table', 'slide_exhibits',
        'subsections', 'template_palette', 'tool_names', 'validation')]
    for folder in ('core', 'routers', 'mcp_servers'):
        sources.extend((ROOT / folder).glob('*.py'))
    sources.extend(path for path in (ROOT / 'core/landing_styles').rglob('*') if path.is_file())
    with ZipFile(result, 'w', ZIP_DEFLATED) as archive:
        for source in sources:
            archive.write(source, source.relative_to(ROOT).as_posix())
    return result.getvalue()


@app.get('/')
async def index(session: str | None = None):
    return FileResponse(SITE / ('index.html' if session else 'create.html'))


@app.get('/workspace')
async def workspace():
    return FileResponse(SITE / 'index.html')


@app.get('/editor/{name}')
async def editor(name: str):
    return FileResponse(SITE / 'editor.html')


@app.get('/runtime/packages.json')
async def packages():
    path = RUNTIME / 'packages.json'
    if not path.is_file():
        raise HTTPException(503, 'На хосте не подготовлены компоненты браузера.')
    return FileResponse(path)


@app.get('/runtime/fflate.mjs')
async def fflate():
    return FileResponse(NPM / 'fflate/esm/browser.js', media_type='text/javascript')


@app.get('/runtime/workspace.zip')
async def workspace_archive():
    return Response(client_archive(), media_type='application/zip')


@app.get('/api/client/settings')
async def client_settings():
    settings = admin.load().model_dump(exclude={'revision', 'models', 'chat_model', 'judge_model'})
    for connection in settings['connections']:
        connection.pop('url')
    return settings


class ModelCall(BaseModel):
    purpose: Literal['chat', 'judge', 'design'] = 'chat'
    messages: list[dict] = Field(min_length=1)
    tools: list[dict] = Field(default_factory=list)
    output_format: Literal['', 'presentation', 'landing'] = ''


class ToolCall(BaseModel):
    query: str
    output_format: Literal['', 'presentation', 'landing'] = ''


def permitted(settings, output_format):
    names = list(BROWSER_TOOLS)
    names.extend(connection.name for connection in settings.connections if connection.enabled)
    tools = [{'function': {'name': name}} for name in names if name not in settings.disabled]
    return {tool['function']['name'] for tool in admin.permitted_tools(settings, output_format, tools)}


@app.post('/api/client/model')
async def model(call: ModelCall, request: Request):
    settings = admin.load()
    allowed = permitted(settings, call.output_format)
    tools = [tool for tool in call.tools if isinstance(tool.get('function'), dict)
             and isinstance(tool['function'].get('name'), str) and tool['function']['name'] in allowed]
    try:
        backend = admin.backend(settings, judge=call.purpose == 'judge')
    except admin.ModelUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    if backend["base_url"] == codex_backend.ENDPOINT:
        loopback = {"127.0.0.1", "::1"}
        forwarded = any(name == "forwarded" or name.startswith("x-forwarded-") for name in request.headers)
        if (not request.client or request.client.host not in loopback
                or request.url.hostname not in loopback | {"localhost"} or forwarded):
            raise HTTPException(403, "Локальный Codex доступен только на компьютере, где запущен сайт.")
    if call.purpose != 'chat':
        tools = []
    try:
        return await asyncio.to_thread(complete, backend['base_url'], backend['api_key'],
                                       backend['model'], call.messages, tools)
    except PlanError as exc:
        raise HTTPException(422, str(exc)) from exc
    except codex_backend.CodexUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except HTTPError as exc:
        if exc.code == 429:
            raise HTTPException(429, "Модель исчерпала лимит запросов или баланс. Проверьте тариф или выберите другую модель.") from exc
        raise HTTPException(502, 'Модель не ответила. Проверьте настройки подключения.') from exc
    except Exception as exc:
        raise HTTPException(502, 'Модель не ответила. Проверьте настройки подключения.') from exc


@app.post('/api/client/tool/{name}')
async def external_tool(name: str, call: ToolCall):
    settings = admin.load()
    if name not in permitted(settings, call.output_format):
        raise HTTPException(404, 'Инструмент недоступен.')
    connection = next((item for item in settings.connections if item.name == name and item.enabled), None)
    if connection is None:
        raise HTTPException(404, 'Инструмент недоступен.')
    try:
        return {'result': await admin.invoke(connection, {'query': call.query})}
    except Exception as exc:
        raise HTTPException(502, 'Подключение не ответило.') from exc
