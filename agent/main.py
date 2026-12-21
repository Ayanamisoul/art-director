"""Консольный чат и обработка вызовов инструментов через MCP."""
import asyncio
import json
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(errors="replace")  # Windows-консоль cp1251 не любит эмодзи в логах
except Exception:
    pass

from config import BACKENDS, DEFAULT_BACKEND
from llm import complete
from mcp_client import MCPToolbox
from prompts import SKILLS

ARTIFACTS_SERVER = Path(__file__).parent / "mcp_servers" / "artifacts.py"
MAX_TOOL_ROUNDS = 5  # защита от бесконечного цикла вызовов


async def complete_turn(backend, messages, tools):
    return await asyncio.to_thread(complete, backend["base_url"], backend["api_key"],
                                   backend["model"], messages, tools=tools)


async def agent_reply(backend: dict, messages: list[dict], toolbox: MCPToolbox,
                      log: list[str] | None = None, *, output_format: str = "",
                      selections: dict | None = None, attachments: list[str] | None = None) -> str:
    """Один полный ход агента: модель + при необходимости инструменты.
    В log (если передан) пишутся строки вида «вызван save_html(...)» —
    их веб-клиент показывает пользователю."""
    # Встроенный чат создаёт лендинги через проверенный локальный макет.
    # save_html остаётся доступен внешним MCP-клиентам для их готового HTML.
    from core import admin
    settings = admin.load()
    excluded = {"save_html", *settings.disabled}
    if output_format == "presentation":
        excluded.update({"save_landing", "get_landing", "html_to_pdf"})
    elif output_format == "landing":
        excluded.update({"save_presentation", "get_presentation", "read_template", "list_templates"})
    tools = [tool for tool in toolbox.openai_tools() if tool["function"]["name"] not in excluded]
    connections = {c.name: c for c in settings.connections if c.enabled and c.name not in excluded}
    tools.extend(admin.schema(c) for c in connections.values())
    tools = admin.permitted_tools(settings, output_format, tools)
    available = {t["function"]["name"] for t in tools}
    # The creation form already supplies the template, assets and destination.
    # Limit new decks to the content schema unless an external tool is enabled.
    fresh = (selections or {}).get("save_presentation", {}).get("fresh")
    if fresh and "save_presentation" in available and not available.intersection(connections):
        save = next(t["function"] for t in tools if t["function"]["name"] == "save_presentation")
        schema = save["parameters"]
        allowed = {"title", "slides", "subtitle"}
        schema = {**schema, "properties": {k: v for k, v in schema["properties"].items() if k in allowed},
                  "required": ["title", "slides"]}
        tools = [{"type": "function", "function": {**save, "parameters": schema,
                  "description": "Сохранить новую презентацию. Передай title и заполненный массив slides. "
                                 "Файл, оформление и шаблон заданы в форме."}}]
        available = {"save_presentation"}
    for _ in range(MAX_TOOL_ROUNDS):
        message = await complete_turn(backend, messages, tools)
        messages.append(message)  # важно: с tool_calls, чтобы модель видела свои вызовы

        if not message.get("tool_calls"):
            return message.get("content") or "(пустой ответ)"

        for call in message["tool_calls"]:
            name = call["function"]["name"]
            try:
                raw = call["function"].get("arguments", "{}")
                args = json.loads(raw) if isinstance(raw, str) else raw
            except json.JSONDecodeError:
                args = None
            if not isinstance(args, dict):
                call["function"]["arguments"] = "{}"
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": "Повтори вызов. Аргументы должны быть объектом JSON."})
                continue
            if fresh and name == "save_presentation":
                args = {k: v for k, v in args.items() if k in {"title", "slides", "subtitle"}}
                from core.blueprint import bind, parse_plan
                brief = next((m["content"] for m in messages if m["role"] == "user"), "")
                bind(args.get("slides"), parse_plan(messages[0]["content"]), brief)
                if attachments:
                    from core.assets import place_slide_uploads
                    place_slide_uploads(args.get("slides"), attachments, brief)
            if selections and name in selections:
                args.update(selections[name])
            call["function"]["arguments"] = json.dumps(args, ensure_ascii=False)
            if log is not None:
                log.append(name)
            try:
                if name not in available:
                    result = "Выбери инструмент из доступных для текущего формата."
                elif name in connections:
                    result = await admin.invoke(connections[name], args)
                else:
                    result = await toolbox.call(name, args)
            except Exception as exc:
                result = f"ошибка инструмента: {exc}"
            messages.append({
                "role": "tool",
                "tool_call_id": call["id"],
                "content": result,
            })

        if fresh and any(m.get("role") == "tool" and
                         m["content"].startswith("Презентация сохранена и прошла проверку:")
                         for m in messages[-len(message["tool_calls"]):]):
            messages.append({"role": "assistant", "content": "Презентация готова."})
            return "Презентация готова."

    return "слишком много вызовов инструментов подряд — остановился, попробуй переформулировать"


async def main() -> None:
    backend_name = DEFAULT_BACKEND
    skill_name = "chat"
    messages: list[dict] = []

    toolbox = MCPToolbox(ARTIFACTS_SERVER)
    await toolbox.connect()
    tool_names = ", ".join(t.name for t in toolbox.tools)

    print(f"Арт-директор v0.2 | бэкенд: {backend_name} | скилл: {skill_name}")
    print(f"MCP-сервер artifacts подключён, инструменты: {tool_names}")
    print("Команды: /backend, /skill, /new, /exit\n")

    try:
        while True:
            try:
                user_input = (await asyncio.to_thread(input, "вы > ")).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not user_input:
                continue

            if user_input.startswith("/"):
                parts = user_input.split()
                command = parts[0]
                if command == "/exit":
                    break
                elif command == "/new":
                    messages = []
                    print("(диалог очищен)\n")
                elif command == "/backend" and len(parts) == 2 and parts[1] in BACKENDS:
                    backend_name = parts[1]
                    print(f"(бэкенд: {backend_name})\n")
                elif command == "/skill" and len(parts) == 2 and parts[1] in SKILLS:
                    skill_name = parts[1]
                    print(f"(скилл: {skill_name})\n")
                else:
                    print(f"Команды: /backend {'|'.join(BACKENDS)}, /skill {'|'.join(SKILLS)}, /new, /exit\n")
                continue

            backend = BACKENDS[backend_name]
            if not messages:
                messages.append({"role": "system", "content": SKILLS[skill_name]})
            messages.append({"role": "user", "content": user_input})

            print("агент думает...")
            try:
                answer = await agent_reply(backend, messages, toolbox)
            except Exception as exc:
                print(f"[ошибка бэкенда: {exc}]\n")
                messages.pop()
                continue
            print("агент >", answer[:800] + ("..." if len(answer) > 800 else ""), "\n")
    finally:
        await toolbox.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
