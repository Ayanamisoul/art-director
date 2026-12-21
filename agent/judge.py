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
            f"Запрос пользователя:\n{user_request}\n\nРезультат (структура/содержимое):\n{artifact_summary}\n"
            "Замечания по отдельным слайдам начинай со слов «Слайд N», где N — номер слайда. "
            "Оценивай только то, что видно в переданном содержимом."},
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


def check_cited_issues(verdict, excerpt):
    """Keep factual objections tied to the exact excerpt sent for review."""
    if verdict["ok"] is not False:
        return verdict
    normalized = " ".join(excerpt.casefold().split())
    backed = [issue for issue in verdict["issues"]
              if re.match(r"\s*Слайд\s+\d+\b", issue, re.I) and any(
                  " ".join(quote.casefold().split()) in normalized
                  for quote in re.findall(r"«([^»]{12,})»", issue))]
    return {**verdict, "issues": backed} if backed else unavailable()


def requested_layout(brief):
    text = brief.casefold()
    table = bool(re.search(r"\b(?:таблицу|таблицей|в таблице|в виде таблицы|таблица)\b", text)
                 and not re.search(r"\b(?:без таблиц|не (?:нужна|добавляй|делай) таблиц)", text))
    count = re.search(r"(?<![\d–—-])\b(\d{1,2})\s+слайд(?:ов|ах|а)?\b", text)
    if count and not re.search(r"(?:до|от|около|примерно|минимум|максимум|больше|менее)\s+$", text[:count.start()]):
        return int(count[1]), table
    return None, table


def period_series(brief):
    """Recognize a single explicit ordered series of integer quantities."""
    matches = re.findall(r"\bпо\s+(неделям|дням|месяцам|кварталам)\s*[:—-]?\s*"
                         r"(\d+(?:[,;]\s+\d+){2,})(?![\d;]|[.,]\d|,\s*\d)", brief.casefold())
    if len(matches) != 1:
        return None
    period, values = matches[0]
    label = {"неделям": "Неделя", "дням": "День", "месяцам": "Месяц", "кварталам": "Квартал"}
    return label[period], re.split(r"[,;]\s+", values)


def reconcile_slide_count(issues, brief, slides):
    """Use the saved deck as the authority for an explicit slide count."""
    count, _ = requested_layout(brief)
    if count != len(slides):
        return issues
    count_only = re.compile(
        r"^(?:(?:количество|число) слайдов (?:не совпадает|не соответствует|отличается)"
        r"(?: (?:с |от )?(?:запрос\w*|требовани\w*|задани\w*|\d+(?: слайд\w*)?))?(?:\s*\([^)]*\))?"
        r"|\d+ слайд\w* вместо (?:запрошенных )?\d+)[.!]?$", re.I)
    return [issue for issue in issues if not count_only.fullmatch(issue.strip())]


def check_deck_request(brief, slides):
    """Check explicit constraints even when the semantic judge overlooks them."""
    issues = []
    text = brief.casefold()
    count, table = requested_layout(brief)
    if table and not any(s.get("table") for s in slides):
        issues.append("Добавьте запрошенную таблицу с заголовками и строками.")
    if count and count != len(slides):
        issues.append(f"Запрошено слайдов — {count}, получилось — {len(slides)}. Проверьте объём.")
    if "x86" in text or "ассемблер" in text:
        # A numeric second operand after a register is invalid for unary INC/DEC.
        bad_unary = re.compile(r"\b(INC|DEC)\s+(?:[RE]?[ABCD]X|[RE]?(?:SI|DI|SP|BP)|R(?:[89]|1[0-5]))"
                               r"(?:\s*,\s*|\s+)[+-]?\d+\b", re.I)
        for i, slide in enumerate(slides, 1):
            visible = json.dumps(slide, ensure_ascii=False)
            if (bad := bad_unary.search(visible)) and not re.search(r"ошиб|неверн|нельзя", visible, re.I):
                issues.append(f"Слайд {i}. Проверьте «{bad[0]}». У {bad[1]} один операнд. "
                              "Укажите начальное значение отдельно и пересчитайте результат.")
    if re.search(r"байт|машинн\w* код|hex|шестнадцатерич", text):
        output = " ".join(json.dumps(slides, ensure_ascii=False).upper().split())
        for literal in re.findall(r"(?<!\w)(?:[0-9A-Fa-f]{2} ){2,}[0-9A-Fa-f]{2}(?!\w)", brief):
            if literal.upper() not in output:
                issues.append(f"В слайдах отсутствует последовательность байтов {literal}.")
    series = period_series(brief) if table else None
    if series:
        from core.blueprint import wants_chart
        _, values = series
        if wants_chart(brief) and not any(
                slide.get("chart") and [row[1] for row in slide.get("table", {}).get("rows", [])] == values
                for slide in slides):
            issues.append("Добавьте диаграмму с исходными значениями по порядку.")
        data = [s["table"]["rows"] for s in slides if s.get("table")]
        if not any([row[col] for row in rows][:len(values)] == values
                   for rows in data if rows for col in range(len(rows[0]))):
            issues.append("Сверьте значения в таблице по порядку — " + ", ".join(values) + ".")
    for slide in slides:
        cells = [str(c) for row in slide.get("table", {}).get("rows", []) for c in row]
        if any(re.match(r"^\s*(?:[<>]=?|[≥≤])\s*\d", c) and c.strip() not in brief for c in cells):
            issues.append("В таблице появились знаки сравнения. Перенесите точные значения из задания.")
            break
    if series:
        # A figure can survive while the model silently changes its unit.
        result = json.dumps(slides, ensure_ascii=False).casefold()
        for value in set(series[1]):
            unit = re.search(rf"(?<!\d){re.escape(value)}\s+(?:рабоч\w+\s+)?(дн\w*|час\w*|минут\w*|руб\w*|%)", result)
            if unit and unit[0] not in text:
                issues.append(f"Проверьте единицы измерения. В исходнике нет значения «{unit[0]}».")
        numbers = set(re.findall(r"(?<![\d.,])\d+(?:[.,]\d+)?", text))
        visible = set(re.findall(r"(?<![\d.,])\d+(?:[.,]\d+)?", result))
        missing = sorted(numbers - visible - {str(count)})
        if missing:
            issues.append("Сверьте с заданием пропущенные числа — " + ", ".join(missing) + ".")
    months = r"\b(?:январ|феврал|март|апрел|ма[йяе]|июн|июл|август|сентябр|октябр|ноябр|декабр)"
    if re.search(months, text) and not re.search(r"\b(?:19|20)\d\d\b", text):
        years = sorted(set(re.findall(r"\b(?:19|20)\d\d\b", json.dumps(slides, ensure_ascii=False))))
        if years:
            issues.append("В задании нет года. Проверьте добавленные значения " + ", ".join(years) + ".")
    return issues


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
