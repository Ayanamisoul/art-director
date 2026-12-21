"""Verified teaching examples. Only model data, never native code, is evaluated."""
import re


OPS = ("MOV", "ADD", "SUB", "INC", "DEC")
REGISTERS = ("RAX", "RBX", "RCX", "RDX", "RSI", "RDI")


def requested(brief):
    """Use the small integer evaluator only where it covers the requested lesson."""
    if not re.search(r"ассемблер|assembly|x86", brief, re.I):
        return None
    words = re.findall(r"\b[A-Z][A-Z0-9]+\b", brief.upper(), re.ASCII)
    if any(w in words for w in ("ARM", "ATT", "CMP", "JE", "JNE", "JMP", "CALL", "PUSH", "POP",
                                "JZ", "MUL", "IMUL", "DIV", "IDIV", "LEA", "XOR", "AND", "OR")):
        return None
    if re.search(r"AT&T|переход|стек|флаг|цикл|системн\w* вызов|байт|машинн\w* код", brief, re.I):
        return None
    ops = tuple(dict.fromkeys(w for w in words if w in OPS))
    regs = tuple(dict.fromkeys(w for w in words if w in REGISTERS))
    if len(ops) < 3 or len(regs) not in (0, 2) or re.search(r"\bE[ABCD]X\b", brief, re.I):
        return None
    return ops, regs or REGISTERS[:2]


def evaluate(initial, steps):
    state = dict(initial)
    if not all(k in REGISTERS and type(v) is int and 0 <= v < 2**64 for k, v in state.items()):
        raise ValueError("Некорректное начальное состояние.")
    rows = []
    for step in steps:
        op, dest = step["op"], step["dest"]
        src = step.get("src")
        if op not in OPS or dest not in state or (op in ("INC", "DEC")) != (src is None):
            raise ValueError("Проверьте инструкцию и число операндов.")
        if src in state:
            arg = state[src]
        elif src is None:
            arg = 1
        elif type(src) is int and 0 <= src < 2**31:
            arg = src
        else:
            raise ValueError("Неизвестный источник данных.")
        before = state[dest]
        after = arg if op == "MOV" else before + (arg if op in ("INC", "ADD") else -arg)
        if not 0 <= after < 2**64:
            raise ValueError("Для вводного примера выберите числа без переполнения.")
        state[dest] = after
        instruction = f"{op} {dest}" + (f", {src}" if src is not None else "")
        sign = "+" if op in ("INC", "ADD") else "−"
        arithmetic = str(arg) if op == "MOV" else f"{before} {sign} {arg}"
        rows.append((instruction, state.copy(), arithmetic))
    return rows


def activities(brief, count):
    spec = requested(brief)
    if not spec or count < len(spec[0])+6 or count > 20:
        return {}
    ops, _ = spec
    # Reserve room for the model's introduction, examples for every requested
    # operation and a final synthesis. Activities scale with the available pages.
    start = min(5, max(3, count-len(ops)-5))
    tasks = {start+i: ("demo", (op,)) for i, op in enumerate(ops)}
    if "MOV" in ops:
        tasks[start-1] = ("syntax", ("MOV",))
    for i in range(start+len(ops), count-1):
        if i == count-2:
            mode = "quiz"
        elif i == count-3:
            mode = "plot"
        else:
            mode = ("trace", "compare", "sequence")[(i-start-len(ops)) % 3]
        tasks[i] = (mode, ops)
    return tasks


def enum(values):
    return {"type": "string", "enum": list(values)}


def exercise_schema(mode, ops, regs):
    from core.long_deck import obj, line
    # Choose operands separately so a unary operation can never get a source.
    fields = dict(title=line(48), explanation=line(130))
    for reg in regs:
        fields[reg] = {"type": "integer", "minimum": 1, "maximum": 30}
    size = {"demo": 1, "syntax": 1, "compare": 2, "plot": 4, "sequence": 3, "trace": 4, "quiz": 3}[mode]
    for n in range(size):
        fields[f"step{n+1}"] = obj(op=enum(ops), dest=enum(regs[:1] if mode == "plot" else regs),
                                  operand=enum([*regs, *map(str, range(1, 10))]))
    return obj(**fields)


def example(data, mode, ops, regs):
    first, second = regs
    initial = {reg: data[reg] for reg in regs}
    steps = []
    for key in sorted(k for k in data if k.startswith("step")):
        raw = data[key]
        op, reg, operand = raw["op"], raw["dest"], raw["operand"]
        if op not in ops or reg not in regs:
            raise ValueError("Используйте только выбранные операции и регистры.")
        step = dict(op=op, dest=reg)
        if op not in ("INC", "DEC"):
            step["src"] = int(operand) if operand.isdecimal() else operand
            if op == "MOV" and step["src"] == reg:
                step["src"] = second if reg == first else first
        steps.append(step)
    if mode == "compare":
        rows = [evaluate(initial, [step])[0] for step in steps]
    else:
        rows = evaluate(initial, steps)
    if mode not in ("demo", "syntax") and len(set(r[0] for r in rows)) < 2:
        raise ValueError("Используйте разные инструкции.")
    def values(state):
        return ", ".join(f"{r} = {state[r]}" for r in regs)

    start = values(initial)
    lead = data["explanation"].strip()
    result = {"title": data["title"].strip().rstrip("."), "verified_example": True}
    if not result["title"]:
        raise ValueError("Нужен содержательный заголовок.")
    if mode == "syntax":
        op, dest = steps[0]["op"], steps[0]["dest"]
        src = steps[0]["src"]
        if not isinstance(src, str):
            raise ValueError("Для разбора синтаксиса возьмите два разных регистра.")
        command = rows[0][0]
        result["title"] = f"Порядок операндов в {op}"
        result.update(bullets=[f"{command}. Слева получатель, справа источник."], stats=[
            {"value": op, "caption": "Мнемоника команды копирования."},
            {"value": dest, "caption": "Первый операнд. В этот регистр записывается значение."},
            {"value": src, "caption": "Второй операнд. Значение этого регистра копируется."}])
    elif mode == "demo":
        command, state, expression = rows[0]
        dest = steps[0]["dest"]
        result.update(bullets=[lead], stats=[
            {"value": command, "caption": start + " до выполнения команды."},
            {"value": f"{dest} = {state[dest]}", "caption": (
                f"{expression} = {state[dest]}. " if steps[0]["op"] != "MOV" else "") +
                values(state) + " после выполнения команды."}])
    elif mode in ("compare", "sequence"):
        result.update(bullets=[start + (". Каждый случай начинается заново." if mode == "compare"
                                        else ". Выполняйте команды по порядку.")],
                      cards=[{"title": command, "text": values(state) + "."} for command, state, _ in rows])
    elif mode == "trace":
        result["table"] = {"headers": ["Команда", first, second],
                           "rows": [["До начала", *map(str, initial.values())]] +
                                   [[cmd, *map(str, state.values())] for cmd, state, _ in rows]}
    elif mode == "plot":
        result["title"] = f"Как меняется {first}"
        result["chart"] = "column"
        result["table"] = {"headers": ["Команда", first],
                           "rows": [["Начало", str(initial[first])]] +
                                   [[cmd, str(state[first])] for cmd, state, _ in rows]}
        result["chart_note"] = f"{second} = {initial[second]}. На диаграмме видно, как меняется {first}."
    else:
        result.update(bullets=[f"{start}. Какие значения получатся после трёх команд?"],
                      stats=[{"value": cmd, "caption": ("Ответ. " if i == len(rows)-1 else "") + values(state)}
                             for i, (cmd, state, _) in enumerate(rows)])
    return result


def theory_guidance(index):
    """Ground the model's wording in the target register and instruction model."""
    focus = {
        1: "Ровно три понятия: язык ассемблера, программа-ассемблер, процессор. "
           "Поясни, что программа-ассемблер переводит команды в машинный код. Избегай слова «компилятор».",
        2: "Две карточки: запись Intel и машинный код. Запись Intel читает человек, "
           "закодированные инструкции исполняет процессор. Не оценивай скорость.",
        3: "Объясни физический смысл регистров, зачем они нужны и почему RAX и RBX называются 64-битными. "
           "RAX и RBX — равноправные регистры общего назначения в этих примерах. Не закрепляй за ними "
           "разные типы или роли, не смешивай регистры с оперативной памятью.",
    }
    return focus.get(index, "Дай конкретный способ ручной проверки последовательности. "
                            "Три коротких действия в повелительном наклонении. Сначала записать начальные значения, "
                            "затем найти получателя, после вычисления обновить соответствующий регистр.")


def theory_error(page, index):
    import json
    content = json.dumps(page, ensure_ascii=False).casefold()
    if re.search(r"компилятор|быстрее|быстродейств|производительност|регистры указателей|регистры состояния|"
                 r"памятники|человекопонятн|\brip\b|\be[abcd]x\b|https?://", content):
        return "Объясни термин точнее, не сравнивай скорость и придерживайся выбранных регистров."
    if index == 1 and not re.search(r"переводит|преобразует|кодирует|преобразован|переводящ", content):
        return "Поясни, кто переводит исходную запись в машинный код."
    return ""
