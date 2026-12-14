"""Проверка соответствия сохранённого материала исходному брифу."""
import json
import re

from llm import chat

JUDGE_SYSTEM = """Ты — строгий проверяющий качества. Тебе дают запрос пользователя и результат,
который подготовил другой ИИ. Проверь содержание по следующим критериям.
1) тема результата совпадает с запрошенной;
2) все явно запрошенные элементы присутствуют (количество слайдов, цвета, разделы);
3) нет выдуманных фактов, противоречащих запросу;
4) в учебных примерах нет явных ошибок. Мысленно выполни команды и вычисления,
проверь условия выполнения операций и соответствие результата пояснениям.
Сообщай конкретную ошибку и способ её исправить. Не додумывай отсутствующие факты.
Не придирайся к формулировкам и стилю. Ответь СТРОГО одним JSON-объектом без пояснений:
{"ok": true} или {"ok": false, "issues": ["короткое замечание 1", ...]}"""


def _extract_json(raw: str) -> dict | None:
    if not isinstance(raw, str):
        return None
    match = re.search(r"\{[\s\S]*\}", raw)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


def judge_messages(user_request: str, artifact_summary: str) -> list[dict]:
    from core.admin import load
    return [
        {"role": "system", "content": load().judge},
        {"role": "user", "content":
            f"Запрос пользователя:\n{user_request}\n\nРезультат (структура/содержимое):\n{artifact_summary}"},
    ]


def semantic_check(backend: dict, user_request: str, artifact_summary: str) -> dict:
    messages = judge_messages(user_request, artifact_summary)
    try:
        raw = chat(backend["base_url"], backend["api_key"], backend["model"], messages)
    except Exception:
        return unavailable()
    return interpret_verdict(raw)


def unavailable():
    return {"ok": None, "issues": [], "status": "unavailable"}


def interpret_verdict(raw):
    verdict = _extract_json(raw)
    if not isinstance(verdict, dict) or type(verdict.get("ok")) is not bool:
        return unavailable()
    issues = verdict.get("issues", [])
    if not isinstance(issues, list) or not all(isinstance(item, str) for item in issues):
        return unavailable()
    if not verdict["ok"] and not issues:
        return unavailable()
    ok = verdict["ok"] and not issues
    return {"ok": ok, "issues": issues[:5], "status": "passed" if ok else "issues"}


def sections(summary, limit=8000):
    """Сохраняем полные слайды на границах частей, если это возможно."""
    if len(summary) <= limit:
        return [summary]
    parts = []
    remaining = summary
    while len(remaining) > limit:
        end = remaining.rfind("\n", limit // 2, limit)
        if end == -1:
            end = remaining.rfind(" ", limit // 2, limit)
        if end == -1:
            end = limit
        parts.append(remaining[:end])
        remaining = remaining[end:]
    parts.append(remaining)
    return [f"Фрагмент {index} из {len(parts)}. Сверь факты и цифры с брифом. "
            "Оцени только видимый фрагмент, пропуски других разделов не считай ошибками.\n" + part
            for index, part in enumerate(parts, 1)]
