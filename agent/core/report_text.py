"""Write the qualitative slides of a report with a fixed set of observations."""
import json
import logging
import re
from collections import Counter
from copy import deepcopy

logger = logging.getLogger(__name__)


REPORT_SYSTEM = (
    "Ты автор слайдов для русскоязычной аудитории. Отвечай JSON по заданной схеме. "
    "В полях нужен готовый текст, который прочитает аудитория. Предлагаемые меры подавай "
    "как гипотезы или план действий. Не приписывай им уже измеренные эффекты. "
    "Исходные значения покажет приложение. Не добавляй вымышленные числовые показатели."
)


ROLE_GUIDES = {
    "cards2": "В каждой карточке разбери один вариант. Назови его механизм и условие работы.",
    "cards3": "В карточках опиши разные варианты. Покажи, что проверяет каждый.",
    "flow": "Проведи посетителя через три этапа. Для каждого укажи исполнителя и конкретное действие. "
            "Вступление описывает границы маршрута.",
    "trial_flow": "Опиши работу команды эксперимента. В prepare предложи конкретное действие, "
                  "которое делает пробный и обычный режим сопоставимыми. В compare опиши, "
                  "какие результаты сравнить перед решением. Соблюдай границы замера из запроса.",
    "matrix": "Назови два варианта из запроса. Сравни персонал, организацию места и действия посетителя. "
              "Каждая ячейка a или b содержит короткую фразу до шести слов о соответствующем варианте. "
              "Укажи сотрудника и его действие, нужное место либо действие посетителя в этой строке. "
              "Проверь, что отличия двух вариантов понятны по формулировкам ячеек.",
    "risks": "Дай три разных риска, которые возникают именно при изменении процесса из брифа. "
             "В risk назови проблему. В signal напиши, что конкретно заметит сотрудник до ухудшения. "
             "В response назови действие сотрудника, которое устраняет причину. "
             "Сигнал не повторяет риск. Все три поля короткие, с разным смыслом.",
    "concepts": "Выбери три условия, которые влияют на проверку гипотезы. "
                "В каждом пояснении назови конкретное действие или наблюдение.",
    "decision": "Сформулируй решение для руководства как конкретное действие. "
                "В owner укажи только название должности ответственного. В остальных полях выбери "
                "вариант для пилота, направление изменения показателя и условие остановки.",
    "summary": "Выдели наблюдение, ограничение данных и следующее решение.",
    "measurement": "Выбери ключевое условие сопоставимости для пробного и обычного режима. "
                   "schedule — время проведения замеров, load — нагрузка, procedure — методика наблюдения.",
    "pilot_scope": "В explanation выбери одну меру для пилота. В example опиши работу команды в пилоте. "
                   "В conclusion укажи, что останется неизменным при сравнении.",
    "safeguards": "Возьми одну конкретную проблему, возможную во время пилота. В signal напиши, "
                  "как сотрудник заметит именно эту проблему. В response укажи действие сотрудника, "
                  "которое сразу помогает устранить причину и сохранить доступ к основной услуге.",
}
DEFAULT_GUIDE = ("Объясни один новый аспект. Опиши конкретное действие, ситуацию или наблюдаемый сигнал "
                 "и объясни, что из него следует. Избегай повторения заголовка.")


FIELD_GUIDES = {
    "title": "Короткое название действия или варианта",
    "text": "Конкретное действие, исполнитель или эффект, который предстоит проверить",
    "lead": "Одно вводное предложение о ситуации",
    "explanation": "Принцип работы или правило для команды",
    "example": "Практическая ситуация, в которой применяется это правило",
    "conclusion": "Как команда применяет это наблюдение при проверке",
    "risk": "Конкретная проблема, которая может возникнуть",
    "signal": "Наблюдаемый признак этой проблемы",
    "response": "Действие сотрудника в ответ на этот признак",
    "prepare": "Как подготовить одинаковые условия для двух режимов",
    "measure": "Моменты запуска и остановки замера",
    "compare": "Как сравнить замеры и принять решение",
    "meaning": "Определение или проверяемое условие",
    "a": "Условие для первого варианта по указанному критерию",
    "b": "Условие для второго варианта по указанному критерию",
    "proposal": "Предлагаемый первый шаг и объект проверки",
    "owner": "Должность ответственного за пробный запуск",
}


def closed_report(brief, series):
    return bool(series and re.search(r"\b(?:других|иных)\s+(?:результатов|данных)\s+нет", brief, re.I))


def measurement_interval(brief):
    match = re.search(r"\b(?:замер\w*|измерени\w*)\s+[^.!?;\n]{0,40}?"
                      r"(от\s+[^.!?;\n]{2,45}?\s+до\s+[^.!?,;\n]{2,45})(?=[.!?,;\n]|$)",
                      brief, re.I)
    return match[1].strip() if match else ""


def named_options(brief):
    """Use labels verbatim when the user explicitly introduces a pair."""
    match = re.search(
        r"(?:сравни\w*|сопоставь\w*)\s+(?:ровно\s+)?(?:два\s+)?варианта\s*[:—]\s*"
        r"([^.!?;:\n]{2,32}?)\s+и\s+([^.!?;,\n]{2,32})(?=[.!?;,\n]|$)",
        brief, re.I,
    )
    return tuple(text.strip() for text in match.groups()) if match else ()


def constrain_options(spec, role, options):
    if not options:
        return
    if role == "matrix":
        for key, option in zip(("option_a", "option_b"), options):
            spec["properties"][key]["enum"] = [option]
    elif role == "cards2":
        # The two cards are written in the order of the brief. Bind their labels
        # after writing because Ollama does not reliably support tuple schemas.
        spec["properties"]["cards"]["items"]["properties"]["title"]["enum"] = list(options)


def unsupported_claim(text, brief):
    for pattern in (r"биометр\w*", r"распознавани\w*\s+лиц"):
        if re.search(pattern, text, re.I) and not re.search(pattern, brief, re.I):
            return "В исходном задании такой способ идентификации не указан."
    return ""


def report_titles(roles):
    """Keep analytical headings aligned with the exhibit and within the template's width."""
    captions = {
        "series_table": "Исходные значения", "series_chart": "Динамика показателя",
        "series_takeaway": "Изменение за период", "flow": "Маршрут обслуживания",
        "trial_flow": "Порядок проверки гипотезы", "measurement": "Как измерять эффект",
        "matrix": "Сравнение вариантов", "concepts": "Условия для сравнения",
        "cards2": "Варианты для проверки", "cards3": "Три сценария", "pilot_scope": "Границы пилота",
        "safeguards": "Побочные эффекты", "risks": "Риски и ответные меры", "decision": "Решение о запуске",
        "summary": "Что следует из данных", "table": "Сводка для сравнения",
        "wide": "Практический сценарий", "split": "Детали сценария",
    }
    counts = Counter()
    result = []
    for role in roles:
        counts[role] += 1
        title = captions.get(role, "Дополнительные условия")
        result.append(f"{title} · {counts[role]}" if counts[role] > 1 else title)
    return result


def align_metric(text, brief):
    """Use the requested statistic when describing how to measure the pilot."""
    if not re.search(r"\bмедиан\w*\s+(?:врем\w*|ожидан\w*|значен\w*)", brief, re.I):
        return text
    endings = {"ее": "ое", "его": "ого", "ему": "ому", "ем": "ом", "им": "ым",
               "ий": "ый", "яя": "ая", "ей": "ой", "юю": "ую", "ие": "ые",
               "их": "ых", "ими": "ыми"}
    def replace(match):
        word = "медианн" + endings[match[1].casefold()]
        return word.capitalize() if match[0][0].isupper() else word

    return re.sub(r"\bсредн(ее|его|ему|ем|им|ий|яя|ей|юю|ие|их|ими)(?=\s+"
                  r"(?:врем\w*|ожидан\w*|значен\w*))", replace, text, flags=re.I)


def _words(text):
    return re.findall(r"[а-яёa-z]+", text.casefold())


def _plain(text):
    text = re.sub(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+", "", text)
    text = re.sub(r"[*\x60]+", "", text)
    return " ".join(text.split())


def _similar(left, right):
    left_words = set(_words(left))
    right_words = set(_words(right))
    return bool(left_words and right_words and len(left_words & right_words) /
                max(len(left_words), len(right_words)) >= .78)


def _minimum(path):
    field = path[-1] if path else ""
    if field in {"explanation", "example", "conclusion", "text", "prepare",
                 "measure", "compare", "proposal", "signal", "response"}:
        return 3
    if field in {"a", "b", "risk", "meaning"}:
        return 2
    return 1


def _invalid_text(text, limit, field, title, fact_error):
    if not text or len(text) > limit:
        return f"Уложись в {limit} знаков без обрезанных фраз."
    if re.search(
        r"\b(?:добавь конкретное|избегай словосочетаний|раскрой мысль|"
        r"количественные результаты находятся|уложись в \d|заполни все поля|"
        r"пиши (?:только|коротко)|выбери допустимый вариант|предложи запустить|"
        r"назови (?:выбранный вариант|исполнителя|ответственного)|"
        r"создание пробного и обычного режима)\b"
        r"|^\s*(?:prepare|measure|compare|explanation|example|conclusion|response|field_\d+)\s*:",
        text, re.I,
    ):
        return "Редакторская инструкция вместо текста слайда."
    words = _words(text)
    if len(words) < _minimum(field):
        return "Добавь конкретное действие или условие. Избегай словосочетаний без пояснения."
    if _minimum(field) > 1 and words == _words(title):
        return "Раскрой мысль заголовка новым утверждением."
    if any(mark in text for mark in ("|", "…", "...", "{", "}")):
        return "Убери разметку и незаполненные фразы."
    if field and field[-1] in {"prepare", "explanation"} and re.fullmatch(
            r"(?:подготовка к пилоту|команда работает согласно плану|проведение пилотного проекта)[.!]?",
            text, re.I):
        return "На слайде нет конкретного действия."
    return fact_error(text)


def _prepare(value, schema, title, fact_error, path=(), *, edit=lambda text: text):
    """Keep good fields and report exact, independently repairable paths."""
    if "enum" in schema:
        return value, [] if value in schema["enum"] else [(path, schema, "Выбери допустимый вариант.")]
    if schema["type"] == "object" and isinstance(value, dict):
        value = {key: value.get(key) for key in schema["properties"]}
        errors = []
        for key, spec in schema["properties"].items():
            value[key], invalid = _prepare(value[key], spec, title, fact_error, (*path, key), edit=edit)
            errors.extend(invalid)
        return value, errors
    if schema["type"] == "array" and isinstance(value, list) and len(value) >= schema["minItems"]:
        value = value[:schema["maxItems"]]
        errors = []
        for i, element in enumerate(value):
            value[i], invalid = _prepare(element, schema["items"], title, fact_error, (*path, i), edit=edit)
            errors.extend(invalid)
        return value, errors
    if schema["type"] == "string" and isinstance(value, str):
        limit = schema["maxLength"]
        value = edit(value)
        plain = _plain(value)
        variants = [plain]
        if len(plain) > limit or fact_error(plain):
            variants.extend(_plain(sentence) for sentence in re.split(r"(?<=[.!?])\s+|\n+", value)
                            if sentence.rstrip().endswith((".", "!", "?")))
        if len(plain) > limit and not fact_error(plain):
            variants.extend(piece.strip() + "." for piece in re.split(r"[;,]\s+", plain)[:-1]
                            if len(_words(piece)) >= 5)
        for candidate in variants:
            if not _invalid_text(candidate, limit, path, title, fact_error):
                return candidate, []
        reason = _invalid_text(plain, limit, path, title, fact_error)
        return plain, [(path, schema, reason)]
    return value, [(path, schema, "Заполни все поля нужного формата.")]


def _risk_fields(value, spec, role):
    """A risk, its observable signal and the response serve different purposes."""
    if role == "risks":
        rows = [(("risks", i), row, spec["properties"]["risks"]["items"]["properties"])
                for i, row in enumerate(value["risks"])]
    elif role == "safeguards":
        rows = [((), value, spec["properties"])]
    else:
        return []
    issues = []
    for path, row, fields in rows:
        def words(name):
            return {word for word in _words(row[name]) if len(word) > 2}
        if words("signal") <= words("risk"):
            issues.append(((*path, "signal"), fields["signal"], "Сигнал повторяет название риска."))
        response = row["response"]
        has_action = re.search(
            r"\b[а-яё]{3,}(?:ть|чь|ти|ает|яет|ует|ит|ят|ют|уйте|ите|айте)(?:ся|сь)?\b",
            response, re.I,
        )
        if words("response") <= words("risk") | words("signal") or not has_action:
            issues.append(((*path, "response"), fields["response"], "Не указано конкретное ответное действие."))
    return issues


def _replace(value, path, replacement):
    if not path:
        return replacement
    value = deepcopy(value)
    parent = value
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = replacement
    return value


def _batch_prompt(entries, outline, feedback, options):
    requests = {key: {"Заголовок": title, "Содержание": ROLE_GUIDES.get(role, DEFAULT_GUIDE)}
                for key, (title, role, _) in entries.items()}
    return ("Напиши содержательные слайды учебного отчёта на русском языке. Все варианты, которых "
            "нет среди исходных наблюдений, описывай как предложения и условия проверки. "
            "Для каждого пункта укажи действие, наблюдение или проверяемый критерий. "
            "Пиши по одному короткому предложению в поле. Текст должен быть понятен без доклада. "
            "Указывай конкретику без вымышленных наблюдений, процентов, сроков и результатов. "
            "Каждый слайд должен добавлять новую информацию.\nПлан: " + json.dumps(outline, ensure_ascii=False)
            + "\nТекущая группа: " + json.dumps(requests, ensure_ascii=False)
            + ("\nДва варианта в порядке сравнения: " + " / ".join(options) if options else "")
            + ("\nУчти подтверждённое замечание: " + feedback[:800] if feedback else ""))


def write_batch(ask, entries, outline, feedback, fact_error, semantic_error, options=(), brief=""):
    """Fill slides once, then rewrite only missing or unusable components."""
    from core.long_deck import PlanError, obj

    specs = {key: spec for key, (_, _, spec) in entries.items()}
    draft = ask(obj(**specs), _batch_prompt(entries, outline, feedback, options))
    for key, (title, role, spec) in entries.items():
        def consistency(value):
            if role == "cards2" and options and {card["title"] for card in value["cards"]} != set(options):
                return "Каждой карточке соответствует отдельный вариант из брифа."
            fields = {
                "trial_flow": tuple(field for field in ("prepare", "measure", "compare") if field in value),
                "measurement": tuple(field for field in ("explanation", "example", "conclusion") if field in value),
                "pilot_scope": ("explanation", "example", "conclusion"),
            }.get(role, ())
            if any(_similar(value[field], value[other]) for i, field in enumerate(fields) for other in fields[:i]):
                return "Напиши разные пояснения для каждого поля."
            if role == "concepts" and any(_words(item["term"]) == _words(item["meaning"])
                                          for item in value["items"]):
                return "Каждому термину нужно отдельное пояснение о применении на практике."
            return semantic_error(value, role)

        def edit(text):
            return align_metric(text, brief) if role in {"measurement", "trial_flow", "decision", "concepts"} else text

        value = draft.get(key)
        for attempt in range(5):
            value, invalid = _prepare(value, spec, title, fact_error, edit=edit)
            if not invalid:
                invalid = _risk_fields(value, spec, role)
            issue = consistency(value) if not invalid else ""
            if not invalid and not issue:
                break
            if attempt == 4:
                # The illustration supplements the explanation and action. Both
                # must have passed validation before omitting an unusable example.
                if (role in {"measurement", "pilot_scope", "wide", "split", "summary"}
                        and [path for path, _, _ in invalid] == [("example",)]
                        and sum(len(_words(value[k])) for k in ("explanation", "conclusion")) >= 10):
                    value.pop("example")
                    break
                if role == "risks" and invalid and all(len(path) >= 2 for path, _, _ in invalid):
                    unusable_rows = {path[1] for path, _, _ in invalid}
                    rows = [row for i, row in enumerate(value["risks"]) if i not in unusable_rows]
                    if len(rows) >= 2:
                        value["risks"] = rows
                        break
                logger.warning("Report slide %s rejected: %s", role,
                               issue or [(path, reason) for path, _, reason in invalid])
                raise PlanError(f"Модель не смогла уместить проверенный текст для слайда «{title}».")
            replace_all = bool(issue or any(not path for path, _, _ in invalid) or len(invalid) > 6)
            if replace_all or attempt == 2:
                fields = [("slide", (), spec)]
            else:
                names = Counter(path[-1] for path, _, _ in invalid)
                fields = [(str(path[-1]) if isinstance(path[-1], str) and names[path[-1]] == 1
                           else f"field_{i}", path, field)
                          for i, (path, field, _) in enumerate(invalid, 1)]
            instructions = []
            good_context = value
            for name, path, field in fields:
                good_context = _replace(good_context, path, None)
                if path:
                    purpose = FIELD_GUIDES.get(path[-1], "Пояснение по теме слайда")
                    if path[0] == "comparisons" and path[-1] in ("a", "b"):
                        row = value["comparisons"][path[1]]
                        option = value.get("option_" + path[-1]) or "вариант из брифа"
                        purpose = f"{option}, критерий «{row.get('criterion') or 'см. строку сравнения'}»"
                    elif path[0] == "items" and path[-1] == "meaning":
                        term = value["items"][path[1]].get("term")
                        if term:
                            purpose = f"Пояснение к «{term}»: условие и как его проверить"
                    elif path[-1] in ("signal", "response") and role in {"risks", "safeguards"}:
                        row = value["risks"][path[1]] if path[0] == "risks" else value
                        risk = row.get("risk")
                        if risk:
                            purpose += f" «{risk}»"
                    elif path[0] in ("cards", "steps") and path[-1] == "text":
                        label = value[path[0]][path[1]].get("title")
                        if label:
                            purpose = f"Пояснение к «{label}»: кто и что делает на практике"
                    limit = f", до {field['maxLength']} знаков" if "maxLength" in field else ""
                    words = f", от {_minimum(path)} слов" if _minimum(path) > 1 else ""
                    instructions.append(f"{name} — {purpose}{limit}{words}.")
            revised = ask(obj(**{name: field for name, _, field in fields}),
                          f"Напиши готовый текст одного слайда «{title}». "
                          + ROLE_GUIDES.get(role, DEFAULT_GUIDE)
                          + " Короткие фразы с конкретным смыслом, без числовых результатов."
                          + (" Варианты: " + " / ".join(options) + "." if options else "")
                          + (" " + issue if issue else "")
                          + ("\nВ каждом поле только текст для аудитории.\n"
                             + "\n".join(instructions) if instructions else "")
                          + ("\nПроверенные поля для контекста: "
                             + json.dumps(good_context, ensure_ascii=False)[:900] if good_context else ""),
                          seed=109+attempt*7)
            if attempt == 2 and not replace_all:
                generated, errors = _prepare(revised.get("slide"), spec, title, fact_error, edit=edit)
                if not errors:
                    errors = _risk_fields(generated, spec, role)
                bad_paths = [path for path, _, _ in errors]
                for path, _, _ in invalid:
                    if not any(path[:len(bad)] == bad for bad in bad_paths):
                        item = generated
                        for component in path:
                            item = item[component]
                        value = _replace(value, path, item)
            else:
                for name, path, _ in fields:
                    if name in revised:
                        value = _replace(value, path, revised[name])
        draft[key] = value
    return draft
