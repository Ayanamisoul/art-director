"""Панель администратора для браузера на машине хоста."""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

import config  # загружает .env этой установки
from routers.admin import routes

ROOT = Path(__file__).resolve().parent
LOOPBACK = {'127.0.0.1', '::1'}
app = FastAPI(title='Управление Арт-директором', docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])


@app.middleware('http')
async def direct_loopback(request: Request, call_next):
    forwarded = any(name == 'forwarded' or name.startswith('x-forwarded-') for name in request.headers)
    if request.client is None or request.client.host not in LOOPBACK or forwarded:
        return Response(status_code=404)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    return response


app.include_router(routes())
app.mount('/static', StaticFiles(directory=ROOT / 'web' / 'static'), name='static')


if __name__ == '__main__':
    import uvicorn

    uvicorn.run(app, host='127.0.0.1', port=8010, proxy_headers=False)
