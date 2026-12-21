"""Клиент для API генерации текста с поддержкой вызова инструментов."""
import json
import re
import time
import urllib.error
import urllib.request
from uuid import uuid4


def _local_deck(messages):
    """Constrain local models to a slide plan instead of asking for MCP syntax."""
    from judge import period_series, requested_layout
    from core.blueprint import wants_chart
    requests = [m["content"] for m in messages if m["role"] == "user"]
    count, table = requested_layout(requests[0])
    series = period_series(requests[0])
    table = table or bool(series and wants_chart(requests[0]))
    if messages[-1]["role"] == "tool":
        requests.append("Исправь замечание сборщика. " + messages[-1]["content"][:600])
    prompt = (
        "Верни JSON на русском. Функции вызовет приложение. Начни с обложки, закончи выводом. "
        "Заполни каждый слайд содержанием. Дай объяснения и конкретные примеры. Используй все "
        "цифры и сроки из задания. Не придумывай год, значения или имена. Не повторяй одно и то же. "
        "Планы формулируй как будущие действия. Текст в bullets пиши обычными предложениями."
    )
    if table:
        prompt += (" На втором слайде сразу дай таблицу по заданию. Включай только явно заданные колонки, "
                   "копируй числа без знаков сравнения. Итог и общие средние приведи отдельно в тексте. "
                   "Не дублируй таблицу списком. На следующих слайдах объясни выводы и действия.")
    def obj(**fields):
        return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}

    def array(item, low, high):
        return {"type": "array", "items": item, "minItems": low, "maxItems": high}

    string = {"type": "string", "minLength": 1}
    content = obj(title=string, bullets=array(string, 2, 4))
    if "прикреплённые изображения" in requests[0]:
        content["properties"]["image"] = string
    tabular = obj(title=string, table=obj(headers=array(string, 2, 5), rows=array(array(string, 2, 5), 1, 6)))
    series = series if table else None
    if series:
        label, values = series
        quantities = list(map(int, values))
        prompt += (f" В таблице каждая строка — {label.lower()}, значения — {', '.join(values)}. "
                   f"Минимум {min(quantities)}, максимум {max(quantities)}, разница {max(quantities)-min(quantities)}. "
                   "Сохрани единицы измерения из задания. Не выдумывай причины изменений. "
                   "Объясни разницу на конкретных числах. Не утверждай, что план выполнен, если его нет в задании.")
        tabular = obj(title=string, value_column=string)
        prompt += (" Строки таблицы из задания подставляются автоматически. В value_column укажи только "
                   "название показателя. Не переводи дни в часы и не придумывай планы или сравнения.")
    if count and 2 <= count <= 12:
        fields = {"cover": obj(title=string, subtitle=string)}
        for index in range(2, count+1):
            fields[f"slide_{index}"] = tabular if table and index == 2 else content
        schema = obj(**fields)
    else:
        schema = obj(cover=obj(title=string, subtitle=string),
                     slides=array({"anyOf": [content, tabular]}, 1, min(40, max(10, count or 8))))
    context = [{"role": "system", "content": messages[0]["content"] + "\n" + prompt},
               {"role": "user", "content": "\n".join(requests)}]
    return {"messages": context, "temperature": 0.15,
            "response_format": {"type": "json_schema", "json_schema": {"name": "deck", "schema": schema}}}


def _restore_metrics(brief, pages, series):
    """Keep short, explicit summary measures when the model repeats the table."""
    summaries = []
    for line in re.split(r"(?<=[.!?])\s+|\n+", brief):
        statement = re.split(r",?\s+по\s+(?:неделям|месяцам|кварталам|дням)\b", line, flags=re.I)[0].strip()
        if (len(statement) <= 140 and re.search(r"\d", statement)
                and re.match(r"^(?:за\s+\w+|средн\w*|итого|всего|выручка|прибыль|расходы|объём|стоимость)\s", statement, re.I)
                and not re.search(r"слайд|таблиц|сделай|покажи|добавь|исключи|не включай|[?]", statement, re.I)):
            summaries.append(statement.rstrip(".") + ".")
    bodies = [page for page in pages if page.get("bullets")]
    # Do not silently convert an average duration or guess the cause of a change.
    unit_pattern = r"(?<![\d.,])\d+(?:[.,]\d+)?\s*(?:рабоч\w+\s+)?(?:дн\w*|час\w*|минут\w*|руб\w*|%)"
    stated = {m.casefold() for m in re.findall(unit_pattern, brief, re.I)}
    for page in bodies:
        lines = []
        for line in page["bullets"]:
            if re.match(r"^(?:это|рост|снижение|разница|изменение)\s+(?:связан|обусловлен|вызван)", line, re.I) and line not in brief:
                continue
            units = re.findall(unit_pattern, line, re.I)
            if units and any(u.casefold() not in stated for u in units):
                original = next((s for s in summaries if any(u.split()[0] in s for u in units)), None)
                if original and original not in lines:
                    lines.append(original)
                continue
            if line not in lines:
                lines.append(line)
        page["bullets"] = lines
    if not bodies or not summaries:
        return
    if len(summaries) >= 2:
        for page in bodies:
            bullets = page["bullets"]
            if len(bullets) == len(series[1]) and all(
                    re.findall(r"\d+(?:[.,]\d+)?", line) == [value]
                    for line, value in zip(bullets, series[1])):
                page.update(title="Итоги за период", bullets=summaries)
                return
    visible = json.dumps(pages, ensure_ascii=False)
    for statement in summaries:
        values = re.findall(r"\d+(?:[.,]\d+)?", statement)
        if all(re.search(rf"(?<!\d){re.escape(v)}(?!\d)", visible) for v in values):
            continue
        words = set(statement.lower().split())
        target = max(bodies, key=lambda p: len(words.intersection(p["title"].lower().split())))
        target["bullets"].append(statement)


def _local_call(message, requests):
    from judge import period_series
    from core.blueprint import parse_plan, wants_chart
    data = json.loads(message.get("content") or "{}")
    cover = data.get("cover", {})
    pages = data.get("slides") or [data[f"slide_{i}"] for i in range(2, len(data)+1)]
    brief = next(m["content"] for m in requests if m["role"] == "user")
    series = period_series(brief)
    for page in pages:
        if series and "value_column" in page:
            label, numbers = series
            column = page.pop("value_column").split("[", 1)[0].strip(" :—-")
            if not column or len(column) > 48:
                column = "Значение"
            page["table"] = {"headers": [label, column],
                             "rows": [[str(i), value] for i, value in enumerate(numbers, 1)]}
    if series and any(p.get("table") for p in pages) and not parse_plan(requests[0]["content"]):
        _restore_metrics(brief, pages, series)
        if wants_chart(brief):
            for page in pages:
                data_table = page.get("table") or {}
                if len(data_table.get("headers", [])) == 2 and 2 <= len(data_table["rows"]) <= 6:
                    page["chart"] = "column"
                    break
        if not re.search(r"\b(?:19|20)\d{2}\b", brief):
            # A cover subtitle often gets an invented year alongside the period.
            cover["subtitle"] = re.sub(r"\s+(?:19|20)\d{2}(?:\s+года?|\s*г\.)?$", "", cover.get("subtitle", ""))
    slides = [{"kind": "title", **cover}, *pages]
    args = {"title": cover.get("title", ""), "slides": slides}
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": uuid4().hex, "type": "function", "function": {
            "name": "save_presentation", "arguments": json.dumps(args, ensure_ascii=False)}}]}


def complete(base_url: str, api_key: str, model: str, messages: list[dict],
             tools: list[dict] | None = None, timeout: int = 600) -> dict:
    """Один шаг диалога. Возвращает сырое сообщение модели:
    {"role": "assistant", "content": ...} и, если модель решила вызвать
    инструмент, ещё и "tool_calls": [{id, function: {name, arguments}}].
    """
    from core import codex_backend
    if base_url == codex_backend.ENDPOINT:
        return codex_backend.complete(model, messages, tools, timeout)
    payload: dict = {"model": model, "messages": messages}
    direct = (base_url.rstrip("/") == "http://127.0.0.1:11434/v1" and tools and len(tools) == 1
              and tools[0]["function"]["name"] == "save_presentation"
              and set(tools[0]["function"].get("parameters", {}).get("properties", {})) == {"title", "slides", "subtitle"})
    if direct:
        from core.blueprint import parse_plan
        from core.long_deck import generate
        plan = parse_plan(messages[0]["content"])
        if plan:
            deck = generate(model, messages, plan, timeout)
            if deck:
                return _local_call({"content": json.dumps(deck)}, messages)
        payload.update(_local_deck(messages))
    elif tools:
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
        message = data["choices"][0]["message"]
        if direct:
            return _local_call(message, messages)
        return message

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
