"""Connect the existing workspace and its tools to Pyodide in a browser."""
import asyncio
import inspect
import json
from contextvars import ContextVar

import anyio.to_thread
from pydantic import create_model, validate_call
from js import callHost
from pyodide.ffi import to_js

import main
import workspace
from core import admin, landing_design, landing_examples, sessions
from core.temporary import WORKSPACE
from judge import interpret_verdict, judge_messages
from mcp_servers import artifacts as tools
from routers import landing_examples as examples_router
from tool_names import BROWSER_TOOLS

format_context = ContextVar('output_format', default='')
settings = None


async def inline(function, *args, **kwargs):
    # The WebAssembly worker already runs off the browser UI thread.
    return function(*args)


anyio.to_thread.run_sync = inline


async def host(path, payload=None):
    raw = await callHost(path, json.dumps(payload) if payload is not None else None)
    status, data = json.loads(raw)
    if status != 200:
        raise ValueError(data.get('detail') or 'Сервис недоступен.')
    return data


async def complete_turn(backend, messages, tools):
    return await host('/api/client/model', {
        'messages': messages, 'tools': tools, 'output_format': format_context.get()})


async def check_semantics(backend, message, artifact):
    try:
        result = await complete_turn(backend, judge_messages(message, artifact), [])
    except Exception as exc:
        return {'ok': True, 'issues': [], 'raw': f'судья недоступен: {exc}'}
    return interpret_verdict(result.get('content'))


async def invoke(connection, args):
    data = await host(f'/api/client/tool/{connection.name}', {
        'query': str(args['query']), 'output_format': format_context.get()})
    return data['result']


async def accept_example(name, data):
    path, cleaned, replaced = landing_examples.prepare_upload(name, data)
    design = landing_design.design_steps(cleaned)
    try:
        system, payload = next(design)
        while True:
            reply = await complete_turn(None, [{'role': 'system', 'content': system},
                                               {'role': 'user', 'content': payload}], [])
            system, payload = design.send(reply.get('content'))
    except StopIteration as result:
        return landing_examples.save_profile(path, cleaned, replaced, css=result.value)
    except Exception as exc:
        return landing_examples.save_profile(path, cleaned, replaced, error=exc)


async def chat_turn(request, state, **kwargs):
    output_format = request.output_format if request.output_format is not None else state.get('chosen_format', '')
    token = format_context.set(output_format if output_format in ('presentation', 'landing') else '')
    try:
        return await original_chat_turn(request, state, **kwargs)
    finally:
        format_context.reset(token)


class BrowserToolbox:
    def __init__(self):
        self.calls = {}
        self.schemas = []
        for name in BROWSER_TOOLS:
            function = getattr(tools, name)
            parameters = {param.name: (param.annotation, ... if param.default is param.empty else param.default)
                          for param in inspect.signature(function).parameters.values()}
            schema = create_model(name, **parameters).model_json_schema()
            self.schemas.append({'type': 'function', 'function': {
                'name': name, 'description': inspect.getdoc(function), 'parameters': schema}})
            self.calls[name] = validate_call(function)

    def openai_tools(self):
        return self.schemas

    async def call(self, name, args):
        return self.calls[name](**args)


main.complete_turn = complete_turn
workspace.check_semantics = check_semantics
workspace.toolbox = BrowserToolbox()
original_chat_turn = workspace._chat_turn
workspace._chat_turn = chat_turn
examples_router.accept_example = accept_example
admin.invoke = invoke
original_load_settings = admin.load
admin.load = lambda: settings or original_load_settings()


async def load_settings():
    global settings
    data = await host('/api/client/settings')
    for connection in data['connections']:
        connection['url'] = 'https://localhost'
    settings = admin.Settings.model_validate(data)


async def request(method, path, query, header_json, content):
    if method == 'POST' and path in ('/api/chat', '/api/create-presentation', '/api/landing/examples'):
        try:
            await load_settings()
        except Exception as exc:
            # The HTML importer can still extract colors and fonts locally.
            if path != '/api/landing/examples':
                error = json.dumps({'detail': f'Не удалось загрузить настройки модели. {exc}'})
                return to_js([502, [['content-type', 'application/json']], error.encode()])
    body = bytes(content.to_py())
    headers = [(key.encode(), value.encode()) for key, value in json.loads(header_json)]
    scope = {'type': 'http', 'http_version': '1.1', 'method': method, 'path': path,
             'root_path': '', 'query_string': query.encode(), 'headers': headers,
             'server': ('browser', 80), 'client': ('browser', 0), 'scheme': 'http'}
    received = False
    output = bytearray()
    status, response_headers = 500, []

    async def receive():
        nonlocal received
        if received:
            await asyncio.Event().wait()
        received = True
        return {'type': 'http.request', 'body': body, 'more_body': False}

    async def send(message):
        nonlocal status, response_headers
        if message['type'] == 'http.response.start':
            status = message['status']
            response_headers = [[name.decode(), value.decode()] for name, value in message['headers']]
        elif message['type'] == 'http.response.body':
            output.extend(message.get('body', b''))

    await workspace.app(scope, receive, send)
    return to_js([status, response_headers, bytes(output)])


SESSION_FILE = WORKSPACE / '.sessions.json'


def restore_sessions():
    try:
        sessions.sessions.update(json.loads(SESSION_FILE.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        pass
    sessions.expire()


def store_sessions():
    sessions.expire()
    SESSION_FILE.write_text(json.dumps(sessions.sessions, ensure_ascii=False), encoding='utf-8')
