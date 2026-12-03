"""Раздача клиентского приложения и прокси текстовой модели."""
import asyncio
import io
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import BACKENDS, DEFAULT_BACKEND
from core import admin
from llm import complete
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


@lru_cache(maxsize=1)
def client_archive():
    result = io.BytesIO()
    sources = [ROOT / f'{name}.py' for name in (
        'browser', 'workspace', 'config', 'main', 'llm', 'mcp_client', 'judge', 'prompts',
        'pdf_template', 'pptx_builder', 'slide_content', 'slide_layout', 'slide_table',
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
    settings = admin.load().model_dump(exclude={'revision'})
    for connection in settings['connections']:
        connection.pop('url')
    return settings


class ModelCall(BaseModel):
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
async def model(call: ModelCall):
    settings = admin.load()
    allowed = permitted(settings, call.output_format)
    tools = [tool for tool in call.tools if tool.get('function', {}).get('name') in allowed]
    backend = BACKENDS[DEFAULT_BACKEND]
    try:
        return await asyncio.to_thread(complete, backend['base_url'], backend['api_key'],
                                       backend['model'], call.messages, tools)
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
