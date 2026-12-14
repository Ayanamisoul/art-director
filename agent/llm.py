"""Клиент для API генерации текста с поддержкой вызова инструментов."""
import json
import time
import urllib.error
import urllib.request


def complete(base_url: str, api_key: str, model: str, messages: list[dict],
             tools: list[dict] | None = None, timeout: int = 600) -> dict:
    """Один шаг диалога. Возвращает сырое сообщение модели:
    {"role": "assistant", "content": ...} и, если модель решила вызвать
    инструмент, ещё и "tool_calls": [{id, function: {name, arguments}}].
    """
    payload: dict = {"model": model, "messages": messages}
    if tools:
        payload["tools"] = tools
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "art-director-agent/0.1",
    }
    if api_key:  # локальные модели (Qwen на vLLM/Ollama) работают без ключа
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=body,
        headers=headers,
    )
    def send():
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        return data["choices"][0]["message"]

    # Повторяем только один запрос модели, без повторного запуска инструментов.
    try:
        return send()
    except urllib.error.HTTPError as error:
        if error.code not in (502, 503, 504):
            raise
        delay = error.headers.get("Retry-After", "1") if error.headers else "1"
        if not delay.isdecimal() or len(delay) > 2 or int(delay) > 5:
            raise
        error.close()
    except (ConnectionResetError, ConnectionAbortedError):
        delay = "1"
    time.sleep(int(delay))
    return send()


def chat(base_url: str, api_key: str, model: str, messages: list[dict], timeout: int = 600) -> str:
    """Упрощённый вариант без инструментов: вернуть только текст ответа."""
    return complete(base_url, api_key, model, messages, timeout=timeout)["content"]
