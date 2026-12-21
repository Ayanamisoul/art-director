"""Structured planning and writing for local instruction models."""
import json
import re
import urllib.request


class PlanError(ValueError):
    """Safe, actionable feedback for the creation form."""


def outline_conflicts(outline, keys, excluded, limit=58):
    seen = set(excluded)
    duplicates = []
    for key in keys:
        title = str(outline.get(key, "")).strip().rstrip(".").casefold()
        if not title or title in seen or len(title) > limit:
            duplicates.append(key)
        else:
            seen.add(title)
    return duplicates


def clean_title(value):
    return re.sub(r"\s*\(продолжение\)\s*$", "", value.strip().rstrip("."), flags=re.I)


def obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def strings(size, limit=42):
    return {"type": "array", "items": line(limit), "minItems": size, "maxItems": size}


def line(limit):
    # Hard token grammar limits stop the model mid-word. Validate completed fields instead.
    return {"type": "string", "minLength": 1, "maxLength": limit}


def generation_schema(value):
    if isinstance(value, dict):
        return {k: generation_schema(v) for k, v in value.items() if k != "maxLength"}
    return value


def schema_for(role, title=""):
    if role == "decision":
        return obj(proposal=line(118), owner=line(87),
                   direction={"type": "string", "enum": ["lower", "higher", "stable"]},
                   stop={"type": "string", "enum": ["no_progress", "inconsistent", "operational_risk"]})
    if role == "series_takeaway":
        return obj(lead=line(116))
    if role in ("series_chart", "series_table"):
        return obj(metric=line(38))
    if role == "trial_flow":
        return obj(lead=line(90), prepare=line(95), measure=line(95), compare=line(95))
    if role == "flow":
        return obj(lead=line(90), steps={"type": "array", "items": obj(title=line(24), text=line(95)),
                                       "minItems": 3, "maxItems": 3})
    if role == "concepts":
        return obj(lead=line(115), items={"type": "array", "items": obj(term=line(28), meaning=line(94)),
                                         "minItems": 3, "maxItems": 3})
    if role.startswith("cards"):
        n = int(role[-1])
        return obj(cards={"type": "array", "items": obj(title=line(32), text=line(115)),
                          "minItems": n, "maxItems": n})
    if role == "matrix":
        return obj(option_a=line(32), option_b=line(32), comparisons={
            "type": "array", "items": obj(criterion=line(28), a=line(62), b=line(62)),
            "minItems": 3, "maxItems": 4})
    if role == "risks":
        return obj(risks={"type": "array", "items": obj(risk=line(42), signal=line(54), response=line(65)),
                          "minItems": 3, "maxItems": 4})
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
    if "enum" in schema:
        return data not in schema["enum"]
    if schema["type"] == "integer":
        return type(data) is not int or not schema["minimum"] <= data <= schema["maximum"]
    if schema["type"] == "object":
        return not isinstance(data, dict) or any(
            invalid_fields(data.get(k), spec) for k, spec in schema["properties"].items())
    if schema["type"] == "array":
        return (not isinstance(data, list) or not schema["minItems"] <= len(data) <= schema["maxItems"]
                or any(invalid_fields(v, schema["items"]) for v in data))
    return (not isinstance(data, str) or not data.strip() or len(data) > schema["maxLength"]
            or any(c in data for c in ("\n", "\r", "|", "~~~", "…", "...")))


def report_error(entry):
    """Keep reported observations and proposals separate in a closed-data brief."""
    content = json.dumps(entry, ensure_ascii=False)
    if re.search(r"\d|%|\b(?:процент\w*|по итогам (?:тр[её]х|двух) месяцев)\b", content, re.I):
        return "Убери числа и проценты. Количественные результаты находятся на отдельных слайдах."
    if re.search(r"\b(?:снизил(?:а|и|о)|сократил(?:ась|ось|и|а)?|уменьшил(?:ась|ось|и|а)?|"
                 r"повысил(?:и|а|о)?|увеличил(?:и|а|о)?|прив[её]л(?:и|а|о)?|предпринят\w*|"
                 r"доказал(?:и|а|о)?|подтвержда\w*\s+эффективность|свидетельству\w*\s+об\s+эффективности)\b",
                 content, re.I):
        return "Опиши предлагаемое действие или гипотезу. Не пиши, что мера уже дала результат."
    return ""


def statistics_error(entry):
    """Prevent conflating median and arithmetic mean on a glossary slide."""
    for item in entry.get("items", []) if isinstance(entry, dict) else []:
        if ("медиан" in item.get("term", "").casefold()
                and re.search(r"\bсредн(?:ее|ий|яя|его|им)\b", item.get("meaning", ""), re.I)):
            return ("У медианы половина наблюдений лежит по каждую сторону порога. "
                    "Объясни середину упорядоченного ряда. Не называй медиану средним.")
    return ""


def decision_error(entry, role):
    if role == "decision" and isinstance(entry, dict):
        if len(entry.get("proposal", "").split()) < 4:
            return "В proposal назови конкретное действие и объект проверки. Напиши полное предложение."
    return ""


def series_values(role, entry, series, brief):
    period, values = series
    series_literal = r"[,;]\s+".join(map(re.escape, values))
    unit = re.search(series_literal + r"\s*(минут\w*|секунд\w*|час\w*|руб\w*|%)", brief, re.I)
    short_unit = ""
    if unit:
        word = unit[1].casefold()
        short_unit = {"мин": " мин", "сек": " с", "час": " ч", "руб": " ₽", "%": "%"}.get(word[:3], "")
    if role == "series_takeaway":
        delta = int(values[-1])-int(values[0])
        sign = "−" if delta < 0 else "+" if delta else ""
        return {"bullets": ["Сравнение первого и последнего периодов."], "stats": [
            {"value": values[0] + short_unit, "caption": "Первый период"},
            {"value": values[-1] + short_unit, "caption": "Последний период"},
            {"value": f"{sign}{abs(delta)}{short_unit}", "caption": "Изменение за период"}]}
    source_metric = re.search(r"(?:\A|[.!?\n]\s*)([А-ЯЁA-Z][^.!?\n:;]{4,45}?)"
                              r"\s+по\s+(?:неделям|дням|месяцам|кварталам)\s*[:—-]", brief)
    metric = source_metric[1].strip() if source_metric else entry["metric"]
    if short_unit and not re.search(r"мин|сек|час|руб|%|\bч\b|\bс\b", metric, re.I):
        metric += ", " + short_unit.strip()
    result = {"table": {"headers": [period, metric],
                        "rows": [[str(j), n] for j, n in enumerate(values, 1)]}}
    if role == "series_chart":
        result["chart"] = "column"
    return result


def generate(model, messages, plan, timeout):
    from core import admin
    # Keep administrator instructions, omit random session IDs and unrelated file names.
    system = admin.instructions(admin.load(), "presentation")
    brief = next(m["content"] for m in messages if m["role"] == "user")
    if len(brief) > 5500:
        return None

    working_brief = brief

    def ask(schema, task, seed=42):
        context = [{"role": "system", "content": system},
                   {"role": "user", "content": working_brief + "\n\n" + task}]
        body = {"model": model, "messages": context, "format": generation_schema(schema), "stream": False,
                "options": {"seed": seed, "temperature": 0.12, "num_ctx": 8192, "num_predict": 2400}}
        req = urllib.request.Request("http://127.0.0.1:11434/api/chat", json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(json.load(response)["message"]["content"])

    def key(i):
        return f"slide_{i+1}"

    from core import trace
    from judge import period_series
    roles = [slot[0] for slot in plan]
    labs = trace.activities(brief, len(plan))
    series = period_series(brief) if "series_chart" in roles else None
    closed_data = bool(series and re.search(r"\b(?:других|иных)\s+(?:результатов|данных)\s+нет", brief, re.I))
    if closed_data:
        values = r"[,;]\s+".join(map(re.escape, series[1]))
        working_brief = re.sub(values, "см. исходные значения в таблице", brief, count=1)
        system += ("\nРаботаешь с закрытым набором наблюдений. Ни одна новая мера ещё не подтверждена. "
                   "Числа, таблицы и диаграммы наблюдений заполнит приложение. В пояснениях и заголовках "
                   "прочих слайдов не указывай проценты, сроки и значения. Различай предложения и наблюдения.")
    slots = [key(i) for i in range(1, len(plan)) if i not in labs]
    previous = [call for turn in messages if turn.get("role") == "assistant"
                for call in turn.get("tool_calls", []) if call["function"]["name"] == "save_presentation"]
    pages = []
    feedback = ""
    if previous:
        raw = previous[-1]["function"]["arguments"]
        old = json.loads(raw) if isinstance(raw, str) else raw
        pages = old.get("slides", [])
        feedback = messages[-1]["content"] or ""
        if messages[-1]["role"] == "user" and feedback.startswith("Файл ещё не сохранён"):
            feedback = next((m["content"] for m in reversed(messages) if m["role"] == "tool"), feedback)
    if len(pages) == len(plan) and all(isinstance(p, dict) and p.get("title") for p in pages):
        todo = flagged_pages(feedback, len(plan))
        if not todo and feedback.startswith("Презентация НЕ сохранена"):
            todo = [i for i in range(1, len(plan)) if f"«{pages[i]['title']}»" in feedback]
        if not todo:
            return {"cover": pages[0], "slides": pages[1:]}
    else:
        formats = {"cards2": "сравни два понятия", "cards3": "разбери три случая",
                   "concepts": "выдели три понятия, шага или показателя",
                   "flow": "покажи один процесс в трёх последовательных этапах",
                   "trial_flow": "покажи эксперимент от подготовки через замеры к решению о продолжении",
                   "series_chart": "покажи изменение основного показателя",
                   "series_table": "приведи исходные значения по периодам",
                   "series_takeaway": "объясни, какие выводы допустимы по этой динамике",
                   "matrix": "сопоставь два решения по одинаковым критериям",
                   "risks": "укажи риски, сигналы для команды и ответные действия",
                   "decision": "обозначь конкретное решение для аудитории и условие продолжения",
                   "table": "составь справочную таблицу", "summary": "подведи содержательный итог"}
        hints = ", ".join(f"{i+1} — {formats[role]}" for i, role in enumerate(roles) if role in formats and i not in labs)
        if labs:
            hints += ("\nСейчас придумай только обложку, вводные слайды и заключение. В начале объясни смысл "
                      "языка, отличие от машинного кода, назначение регистров, разбор записи Intel. "
                      "Примеры команд, решение и практика будут в середине, их подготовит отдельный этап. "
                      "Заключение — метод самопроверки при чтении кода.")
            hints += "\nСмысл каждого слайда: " + json.dumps(
                {key(i): trace.theory_guidance(i) for i in range(1, len(plan)) if i not in labs},
                ensure_ascii=False)
        task = (
                      "Этап 1. Придумай заголовки презентации на русском. JSON. "
                      "На обложке краткое название и польза для читателя. Далее разложи тему от простого к "
                      "сложному. Каждый заголовок конкретный, до 36 символов, без номеров. Выбери разные "
                      "аспекты темы. Для сравнения укажи объекты, для таблицы тему, для задания выдели "
                      "отдельный слайд с решением или дай ответ на том же слайде. Итог должен быть полезен. "
                      "Не пиши типы слайдов и слова «итог» или «введение». "
                      "В учебной презентации придерживайся рамок задания. Используй небольшие независимые "
                      "примеры вместо больших программ, задачу и ответ всегда объедини на одной странице. " + hints)
        if series:
            task += ("\nРазличай результаты измерений и идеи на будущее. Веди читателя от данных к решению. "
                     "Дай отдельный смысл каждому слайду. График и таблица показывают один числовой ряд, "
                     "выбери короткие разные заголовки. Первая схема показывает рабочий процесс. "
                     "Вторая схема показывает порядок запуска, измерения и принятия решения. "
                     "В финале сформулируй решение и условие продолжения эксперимента.")
        outline = ask(obj(cover=obj(title=line(62), subtitle=line(100)), **{k: line(50) for k in slots}), task)
        limit = 42 if closed_data else 58
        for attempt in range(3):
            outline.update({key: clean_title(outline[key]) for key in slots if key in outline})
            conflicts = outline_conflicts(outline, slots, roles, limit)
            if not conflicts:
                break
            used = [outline[key] for key in slots if key not in conflicts]
            targets = {key(i): formats.get(roles[i], "новый аспект, не раскрытый в других слайдах")
                       for i in range(1, len(plan)) if key(i) in conflicts}
            update = ask(obj(**{k: line(50) for k in conflicts}),
                         "Заполни только оставшиеся заголовки презентации. Конкретный смысл каждого поля: "
                         + json.dumps(targets, ensure_ascii=False) + ". Эти заголовки уже заняты: "
                         + json.dumps(used, ensure_ascii=False)
                         + ". Выбери другие темы и заголовки на русском до 34 знаков.", seed=61+attempt)
            outline.update(update)
        outline.update({key: clean_title(outline[key]) for key in slots if key in outline})
        if outline_conflicts(outline, slots, roles, limit):
            raise PlanError("Модель не предложила разные заголовки. Уточните тему.")
        if closed_data and re.search(r"учебн\w+\s+сценари", brief, re.I):
            outline["cover"]["subtitle"] = "Учебный сценарий"
        pages = [outline["cover"]] + [{"title": outline.get(key(i), "").strip().rstrip(".")}
                                     for i in range(1, len(plan))]
        todo = list(range(1, len(plan)))
    if labs:
        _, registers = trace.requested(brief)
        pending = [i for i in todo if i in labs]
        for start in range(0, len(pending), 3):
            batch = pending[start:start+3]
            specs = {key(i): trace.exercise_schema(*labs[i], registers) for i in batch}
            modes = {"demo": "объясни действие одной команды", "compare": "сравни две разные команды на одних данных",
                     "syntax": "разбор порядка операндов в команде MOV между разными регистрами",
                     "trace": "разбери вычисление по шагам в таблице", "sequence": "три действия подряд",
                     "plot": "диаграмма изменения первого регистра", "quiz": "задача на самопроверку с тремя шагами"}
            descriptions = {key(i): modes[labs[i][0]] + ". Выбор команд " + ", ".join(labs[i][1]) for i in batch}
            task = ("Придумай независимые учебные примеры в синтаксисе Intel. Напиши содержательный заголовок "
                    "до 38 знаков о смысле операции. В explanation объясни правило полным предложением по-русски "
                    "без чисел. В остальных полях задай начальные значения, операцию, получателя dest и источник "
                    "operand. Для унарной команды поле operand будет проигнорировано. Выбери различные значения "
                    "регистров от 10 до 30 и небольшие приращения. Избегай отрицательных результатов. "
                    "Каждый шаг должен менять значение. В серии используй разные команды. "
                    "Для MOV копируй между разными регистрами. Для диаграммы меняй значение заметно. "
                    "Не используй в заголовке цифры, ответы, номера страниц. "
                    + json.dumps(descriptions, ensure_ascii=False))
            if feedback:
                task += "\nПроверь замечания к этим слайдам: " + feedback[:700]
            result = ask(obj(**specs), task)
            for i in batch:
                k = key(i)
                for attempt in range(3):
                    try:
                        if invalid_fields(result.get(k), specs[k]):
                            raise ValueError("Сократи заголовок до 30 знаков, пояснение до 90. Числа от 1 до 30.")
                        pages[i] = trace.example(result[k], *labs[i], registers)
                        break
                    except ValueError as exc:
                        if attempt == 2:
                            raise PlanError("Модель не смогла уместить корректный пример в слайд.") from exc
                        result.update(ask(obj(**{k: specs[k]}), task + f"\nЗаново только {k}. {exc} "
                                          + ("Используй константы от 1 до 3." if attempt else "")))
        todo = [i for i in todo if i not in labs]
        for i in todo:
            if roles[i] in ("summary", "wide", "split"):
                roles[i] = "concepts"
    if series:
        numeric_roles = ("series_chart", "series_table", "series_takeaway")
        for i in todo:
            if roles[i] in numeric_roles:
                pages[i] = {"title": pages[i]["title"],
                            **series_values(roles[i], {"metric": "Значение"}, series, brief)}
        todo = [i for i in todo if roles[i] not in numeric_roles]
    titles = {key(i): re.sub(r"\s+(?:vs\.?|versus)\s+", " и ", page["title"], flags=re.I)
              for i, page in enumerate(pages)}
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
        if series:
            task += ("\nЕдинственные наблюдения — значения основного показателя в брифе. "
                     "Оформляй предложения, риски, меры и альтернативы как план или гипотезы. "
                     "Не утверждай, что эти меры уже применяли или что они объясняют динамику. "
                     "В metric сохрани точное название показателя и единицу измерения из брифа. "
                     "На слайде с итогом измерений объясни предел вывода: показана динамика, причина ещё неизвестна. "
                     "В таблицу не добавляй выдуманные показатели. Для сравнения опиши условия применения, "
                     "издержки для команды и ограничение каждого решения словами.")
        if any(roles[i] == "flow" for i in batch):
            task += ("\nДля схемы в lead поясни, где начинается процесс. В steps три действия по порядку. "
                     "В каждой карточке конкретный исполнитель, действие или его результат. "
                     "Заголовок этапа до 24 знаков. Текст до 95 знаков.")
        if any(roles[i] == "trial_flow" for i in batch):
            task += ("\nДля схемы проверки в prepare опиши сопоставимые условия, в measure опиши сбор замеров, "
                     "в compare опиши принятие решения по замерам. "
                     "Не повторяй путь заказа или обслуживание посетителя.")
        if any(roles[i] == "matrix" for i in batch):
            task += ("\nВ option_a и option_b внеси названия двух именно запрошенных вариантов. "
                     "В comparisons каждая строка сопоставляет одну характеристику обоих вариантов. "
                     "Укажи применимость, ресурсы и ограничение. Не присваивай баллы без данных.")
        if any(roles[i] == "risks" for i in batch):
            task += ("\nВ таблице рисков три колонки: риск, как его заметить и конкретная мера команды. "
                     "Дай разные риски. Не приписывай им вероятности или ущерб.")
        if any(roles[i] == "decision" for i in batch):
            task += ("\nВ proposal выбери один первый шаг и объясни, что утвердить. В owner назначь "
                     "ответственных по ролям. В direction выбери направление полезного изменения показателя. "
                     "В stop выбери причину пересмотра решения. Критерий из исходного ряда заполнит приложение. "
                     "Не предлагай чисел и процентов.")
        if any("items" in spec["properties"] for spec in specs.values()):
            task += ("\nВ lead укажи общий контекст. В items выдели разные понятия, действия или результаты. "
                     "В term короткий заголовок. В meaning конкретное пояснение или пример. "
                     "Для количественных показателей используй только числа и единицы из задания.")
        if labs:
            task += ("\nДля каждого слайда дай один конкретный тезис lead и короткие термины term с "
                     "пояснениями meaning. Различай язык ассемблера, программу-переводчик и машинный код. "
                     "Регистры общего назначения могут хранить числа и адреса. У команд Intel получатель слева. "
                     "Используй только указанные регистры. На последнем слайде дай алгоритм самопроверки. "
                     "Без листингов, формул и повторов. Весь текст на естественном русском языке. "
                     "Если есть карточки, первая и вторая должны отвечать заголовку и описывать "
                     "разные стороны сравнения. Соблюдай факты для конкретного слайда: "
                     + json.dumps({key(i): trace.theory_guidance(i) for i in batch}, ensure_ascii=False))
        if any("answer" in spec["properties"] for spec in specs.values()):
            task += ("\nВ задаче укажи исходные данные в question, ход решения в steps и точный "
                     "ответ в answer. Проверь, что ответ следует из решения.")
        result = ask(obj(**specs), task)
        for attempt in range(3 if closed_data else 2):
            mismatches = {key(i): trace.theory_error(result[key(i)], i) for i in batch
                          if labs and key(i) in result}
            if closed_data:
                mismatches.update({key(i): (report_error(result[key(i)]) or statistics_error(result[key(i)])
                                           or decision_error(result[key(i)], roles[i]))
                                   for i in batch if key(i) in result})
            retry = {k: spec for k, spec in specs.items() if invalid_fields(result.get(k), spec) or mismatches.get(k)}
            if not retry:
                break
            fix = ("\nПерепиши только эти слайды: " + ", ".join(retry)
                   + ". Сократи каждую фразу. Строго одна строка на поле. "
                   "Без листингов, переносов и разметки. Объясни пример словами.")
            if attempt:
                fix += " Используй не более семи слов в каждом поле, в таблице не более трёх."
            fix += " " + " ".join(error for error in mismatches.values() if error)
            if closed_data:
                focus = {k: {"тема": titles[k], "формат": roles[int(k.rsplit("_", 1)[1])-1]} for k in retry}
                retry_task = ("Заполни только эти поля для указанных слайдов: " + json.dumps(focus, ensure_ascii=False)
                              + ". Объясни прямыми полными фразами. Для плана используй действия в будущем времени. "
                                "Укажи ответственного и проверяемые условия. Числа и измерения приложение покажет "
                                "отдельно. Не предсказывай эффект. В тексте ячейки или пункта до восьми слов. "
                              + " ".join(error for error in mismatches.values() if error))
            else:
                retry_task = task + fix
            result.update(ask(obj(**retry), retry_task, seed=71+attempt))
        if (invalid_fields(result, obj(**specs))
                or (labs and any(trace.theory_error(result[key(i)], i) for i in batch))
                or (closed_data and any(report_error(result[key(i)]) or statistics_error(result[key(i)])
                                        or decision_error(result[key(i)], roles[i]) for i in batch))):
            raise PlanError("Модель не смогла уместить корректное пояснение в макете. Уточните тему.")
        for i in batch:
            entry = result[key(i)]
            if "comparisons" in entry:
                entry = {"table": {"headers": ["Критерий", entry["option_a"], entry["option_b"]],
                                   "rows": [[row["criterion"], row["a"], row["b"]] for row in entry["comparisons"]]}}
            elif "risks" in entry:
                entry = {"table": {"headers": ["Риск", "Сигнал", "Что делать"],
                                   "rows": [[row["risk"], row["signal"], row["response"]] for row in entry["risks"]]}}
            elif roles[i] == "decision":
                baseline = series[1][0] if series else None
                criteria = {"lower": "Показатель ниже исходного", "higher": "Показатель выше исходного",
                            "stable": "Показатель остаётся на исходном уровне"}
                stops = {"no_progress": "Повторный замер не показывает улучшения.",
                         "inconsistent": "Результат различается в сопоставимых условиях.",
                         "operational_risk": "Новая схема мешает основному процессу."}
                comparison = f" ({baseline})." if baseline else "."
                entry = {"bullets": [entry["proposal"]], "stats": [
                    {"value": "Ответственные", "caption": entry["owner"]},
                    {"value": "Критерий успеха", "caption": criteria[entry["direction"]] + comparison},
                    {"value": "Когда пересмотреть", "caption": stops[entry["stop"]]}]}
            elif roles[i] == "trial_flow":
                entry = {"bullets": [entry["lead"]], "flow": True, "cards": [
                    {"title": label, "text": entry[k]} for label, k in
                    [("Подготовить", "prepare"), ("Измерить", "measure"), ("Оценить", "compare")]]}
            elif "steps" in entry and roles[i] == "flow":
                lead = entry["lead"].strip().rstrip(".")
                entry = {"bullets": [lead] if lead.casefold() != titles[key(i)].casefold() else [],
                         "cards": entry["steps"], "flow": True}
            elif "items" in entry:
                canonical = lambda s: re.sub(r"\W+", "", s.casefold())
                lead = entry["lead"]
                entry = {"bullets": [] if canonical(lead) == canonical(titles[key(i)]) else [lead], "stats": [
                    {"value": s["term"], "caption": s["meaning"]} for s in entry["items"]]}
            elif "explanation" in entry:
                written = [entry[k] for k in ("explanation", "example", "conclusion")]
                title_words = re.sub(r"\W+", "", titles[key(i)].casefold())
                entry = {"bullets": [value for value in dict.fromkeys(written)
                                     if re.sub(r"\W+", "", value.casefold()) != title_words]}
            elif "question" in entry:
                entry = {"bullets": [entry[k] for k in ("question", "steps", "answer")]}
            pages[i] = {"title": titles[key(i)], **entry}
    return {"cover": pages[0], "slides": pages[1:]}
