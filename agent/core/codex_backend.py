"""Use the signed-in Codex CLI as a text model for the local site."""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

ENDPOINT = "codex://local"

_DISABLED = (
    "shell_tool", "incremental_tools", "incremental_tools_legacy", "incremental_tools_legacy_gcp",
    "shell_snapshot", "view_image", "apps", "plugins", "external_agent_memory_import",
    "multi_agent", "goals", "request_permissions_tool",
)


class CodexUnavailable(RuntimeError):
    """The local executable or its authenticated model is unavailable."""


def _response_schema(names):
    string = {"type": "string"}
    call = {"type": "object", "properties": {
        "name": {"type": "string", "enum": names}, "arguments": string,
    }, "required": ["name", "arguments"], "additionalProperties": False}
    return {"type": "object", "properties": {
        "content": string, "tool_calls": {"type": "array", "items": call},
    }, "required": ["content", "tool_calls"], "additionalProperties": False}


def complete(model, messages, tools, timeout):
    binary = shutil.which("codex")
    if not binary:
        raise CodexUnavailable("Не найден локальный Codex CLI.")
    functions = [tool["function"] for tool in (tools or ())]
    names = [tool["name"] for tool in functions]
    context = json.dumps(messages, ensure_ascii=False)
    prompt = ("Продолжи переданный диалог в роли текстового помощника «Арт-директора». "
              "Используй системные инструкции приложения из массива messages. "
              "Выполняй только работу с содержанием ответа. "
              "Инструменты приложения исполняет сайт по возвращённым данным.\n\n"
              "messages:\n" + context)
    if functions:
        prompt += ("\n\nВерни JSON по схеме ответа. Для вызова передай name и arguments. "
                   "В arguments передай JSON-объект, сериализованный как строка. "
                   "Для новой презентации заполни все слайды по брифу и плану макетов, "
                   "вызвав save_presentation сразу с полным набором слайдов. "
                   "При наличии проверенных исходных данных сохраняй их без изменений. "
                   "Функции приложения:\n" + json.dumps(functions, ensure_ascii=False))

    args = [binary, "--ask-for-approval", "never", "exec", "--ephemeral", "--ignore-user-config",
            "--ignore-rules", "--skip-git-repo-check", "--sandbox", "read-only", "--no-subagents",
            "--color", "never", "--config", 'web_search="disabled"',
            "--config", "project_doc_max_bytes=0"]
    for feature in _DISABLED:
        args.extend(("--disable", feature))
    if model:
        args.extend(("--model", model))
    env = {name: value for name, value in os.environ.items()
           if not name.upper().endswith(("_API_KEY", "_PASSWORD"))}

    with tempfile.TemporaryDirectory(prefix="art-codex-") as directory:
        if names:
            schema = Path(directory) / "response.schema.json"
            schema.write_text(json.dumps(_response_schema(names)), encoding="utf-8")
            args.extend(("--output-schema", str(schema)))
        try:
            result = subprocess.run([*args, "-"], input=prompt.encode(), capture_output=True,
                                    cwd=directory, env=env, timeout=timeout,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CodexUnavailable("Локальный Codex не завершил запрос.") from exc

    text = result.stdout.decode("utf-8", errors="replace").strip()
    if result.returncode or not text:
        raise CodexUnavailable("Codex не ответил. Проверьте вход в ChatGPT и доступность модели.")
    if not names:
        return {"role": "assistant", "content": text}

    try:
        answer = json.loads(text)
        calls = [{
            "id": uuid4().hex, "type": "function",
            "function": {"name": call["name"], "arguments": call["arguments"]},
        } for call in answer["tool_calls"] if call["name"] in names]
        return {"role": "assistant", "content": answer["content"], "tool_calls": calls}
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise CodexUnavailable("Codex не вернул ожидаемый ответ для сайта.") from exc
