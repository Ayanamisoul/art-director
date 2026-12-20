"""Structured planning and writing for local instruction models."""
import json
import re
import urllib.request


class PlanError(ValueError):
    """Safe, actionable feedback for the creation form."""


def obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def strings(size):
    return {"type": "array", "items": line(42), "minItems": size, "maxItems": size}


def line(limit):
    # Hard token grammar limits stop the model mid-word. Validate completed fields instead.
    return {"type": "string", "minLength": 1, "maxLength": limit}


def generation_schema(value):
    if isinstance(value, dict):
        return {k: generation_schema(v) for k, v in value.items() if k != "maxLength"}
    return value


def schema_for(role, title=""):
    if role.startswith("cards"):
        n = int(role[-1])
        return obj(cards={"type": "array", "items": obj(title=line(32), text=line(115)),
                          "minItems": n, "maxItems": n})
    if role == "table":
        return obj(table=obj(headers=strings(3), rows={"type": "array", "items": strings(3),
                                                     "minItems": 3, "maxItems": 4}))
    text = line(110 if role == "split" else 130)
    if re.search(r"\b(?:задача|задание|упражнение|самопроверка|практикум)\b", title, re.I):
        return obj(question=text, steps=text, answer=text)
    return obj(explanation=text, example=text, conclusion=text)


def flagged_pages(feedback, count):
    numbers = set()
    for group in re.findall(r"\bслайд(?:ах|ов|ы|е|а|у)?\s*№?\s*(\d{1,2}\b(?:\s*(?:,|и)\s*\d{1,2}\b)*)",
                            feedback, re.I):
        numbers.update(int(n) for n in re.findall(r"\d+", group))
    return [n-1 for n in sorted(numbers) if 1 < n <= count]


def invalid_fields(data, schema):
    if schema["type"] == "object":
        return not isinstance(data, dict) or any(
            invalid_fields(data.get(k), spec) for k, spec in schema["properties"].items())
    if schema["type"] == "array":
        return (not isinstance(data, list) or not schema["minItems"] <= len(data) <= schema["maxItems"]
                or any(invalid_fields(v, schema["items"]) for v in data))
    return (not isinstance(data, str) or not data.strip() or len(data) > schema["maxLength"]
            or any(c in data for c in ("\n", "\r", "|", "~~~", "…", "...")))


def generate(model, messages, plan, timeout):
    from core import admin
    # Keep administrator instructions, omit random session IDs and unrelated file names.
    system = admin.instructions(admin.load(), "presentation")
    brief = next(m["content"] for m in messages if m["role"] == "user")
    if len(brief) > 5500:
        return None

    def ask(schema, task):
        context = [{"role": "system", "content": system},
                   {"role": "user", "content": brief + "\n\n" + task}]
        body = {"model": model, "messages": context, "format": generation_schema(schema), "stream": False,
                "options": {"seed": 42, "temperature": 0.12, "num_ctx": 8192, "num_predict": 2400}}
        req = urllib.request.Request("http://127.0.0.1:11434/api/chat", json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(json.load(response)["message"]["content"])

    def key(i):
        return f"slide_{i+1}"

    roles = [slot[0] for slot in plan]
    slots = [key(i) for i in range(1, len(plan))]
    previous = [call for turn in messages if turn.get("role") == "assistant"
                for call in turn.get("tool_calls", []) if call["function"]["name"] == "save_presentation"]
    pages = []
    feedback = ""
    if previous:
        raw = previous[-1]["function"]["arguments"]
        old = json.loads(raw) if isinstance(raw, str) else raw
        pages = old.get("slides", [])
        feedback = messages[-1]["content"] or ""
    if len(pages) == len(plan) and all(isinstance(p, dict) and p.get("title") for p in pages):
        todo = flagged_pages(feedback, len(plan))
        if not todo:
            return {"cover": pages[0], "slides": pages[1:]}
    else:
        formats = {"cards2": "сравни два понятия", "cards3": "разбери три случая",
                   "table": "составь справочную таблицу", "summary": "подведи содержательный итог"}
        hints = ", ".join(f"{i+1} — {formats[role]}" for i, role in enumerate(roles) if role in formats)
        task = (
                      "Этап 1. Придумай заголовки презентации на русском. JSON. "
                      "На обложке краткое название и польза для читателя. Далее разложи тему от простого к "
                      "сложному. Каждый заголовок конкретный, до 36 символов, без номеров. Выбери разные "
                      "аспекты темы. Для сравнения укажи объекты, для таблицы тему, для задания выдели "
                      "отдельный слайд с решением или дай ответ на том же слайде. Итог должен быть полезен. "
                      "Не пиши типы слайдов и слова «итог» или «введение». "
                      "В учебной презентации придерживайся рамок задания. Используй небольшие независимые "
                      "примеры вместо больших программ, задачу и ответ всегда объедини на одной странице. " + hints)
        for _ in range(2):
            outline = ask(obj(cover=obj(title=line(62), subtitle=line(100)), **{k: line(50) for k in slots}), task)
            titles = [outline[k].strip() for k in slots]
            unique = {t.casefold() for t in titles}
            if len(unique) == len(titles) and not unique.intersection(roles) and all(titles):
                break
            task += "\nЗамени повторы и технические названия макетов содержательными заголовками."
        else:
            raise PlanError("Модель не предложила разные заголовки. Уточните тему.")
        pages = [outline["cover"]] + [{"title": t} for t in titles]
        todo = list(range(1, len(plan)))
    titles = {key(i): page["title"] for i, page in enumerate(pages)}
    for start in range(0, len(todo), 3):
        batch = todo[start:start+3]
        task = ("Этап 2. Напиши только содержание указанных слайдов на русском, JSON. "
                "Не повторяй заголовки. Каждый слайд самостоятельно объясняет новую мысль. "
                "Пиши связные полные предложения по 65–110 знаков. В explanation объясни принцип простыми "
                "словами. В example дай конкретный пример. В conclusion поясни, что получилось и почему. "
                "В карточках короткий заголовок и пояснение до 95 знаков с примером. "
                "В таблице короткие ячейки до 26 знаков, в каждой строке свой пример и его смысл. "
                "Не пиши общих пожеланий, markdown и слов «Пример:», «Результат:». Вычисления проверь. "
                "Каждое поле содержит одну строку без переносов и символов |. В примерах программ "
                "используй одну инструкцию, задай исходное значение и объясни результат. "
                "Не выдумывай преимущества и сравнения производительности. "
                "План: " + json.dumps(titles, ensure_ascii=False))
        if batch[0] > 1:
            task += "\nУже изложено: " + json.dumps(pages[batch[0]-1], ensure_ascii=False)
        if feedback:
            task += "\nЗамечания к предыдущему тексту: " + feedback[:1200]
            task += "\nИсправь ошибки в этих данных: " + json.dumps(
                {key(i): pages[i] for i in batch}, ensure_ascii=False)[:1800]
        task += "\nЗаполни только " + json.dumps({key(i): titles[key(i)] for i in batch}, ensure_ascii=False)
        specs = {key(i): schema_for(roles[i], titles[key(i)]) for i in batch}
        if any("answer" in spec["properties"] for spec in specs.values()):
            task += ("\nВ задаче укажи исходные данные в question, ход решения в steps и точный "
                     "ответ в answer. Проверь, что ответ следует из решения.")
        result = ask(obj(**specs), task)
        for attempt in range(2):
            retry = {k: spec for k, spec in specs.items() if invalid_fields(result.get(k), spec)}
            if not retry:
                break
            fix = ("\nПерепиши только эти слайды: " + ", ".join(retry)
                   + ". Сократи каждую фразу. Строго одна строка на поле. "
                   "Без листингов, переносов и разметки. Объясни пример словами.")
            if attempt:
                fix += " Используй не более семи слов в каждом поле, в таблице не более трёх."
            result.update(ask(obj(**retry), task + fix))
        if invalid_fields(result, obj(**specs)):
            raise PlanError("Модель не смогла уместить текст в макете. Уточните объём материала.")
        for i in batch:
            entry = result[key(i)]
            if "explanation" in entry:
                entry = {"bullets": [entry[k] for k in ("explanation", "example", "conclusion")]}
            elif "question" in entry:
                entry = {"bullets": [entry[k] for k in ("question", "steps", "answer")]}
            pages[i] = {"title": titles[key(i)], **entry}
    return {"cover": pages[0], "slides": pages[1:]}
