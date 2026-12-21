"""Локальные операции веб-интерфейса, исполняемые внутри браузера."""
import asyncio
import hashlib
import json
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile, BadZipFile
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

try:
    sys.stdout.reconfigure(errors="replace")  # cp1251-консоль vs эмодзи в логах
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import BACKENDS
from core import sessions as core_sessions
from core import decks, fonts
from core import landing_examples
from core import templates as core_templates
from core.artifacts import DATA_DIR, saved_results
from core.landings import PROFILES
from core.assets import ASSETS_DIR
from core.previews import PREVIEW_DIR
from judge import check_deck_request, reconcile_slide_count, semantic_check, sections
from mcp_client import MCPToolbox
from core import admin
from routers import assets as assets_router
from routers import files as files_router
from routers import landing_examples as landing_examples_router
from routers import sessions as sessions_router
from routers import templates as templates_router
from main import agent_reply

ARTIFACTS_SERVER = Path(__file__).parent / "mcp_servers" / "artifacts.py"
WEB_DIR = Path(__file__).parent / "web"

toolbox = None if sys.platform == "emscripten" else MCPToolbox(ARTIFACTS_SERVER)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # URL-файлов и чатов могут содержать пользовательские названия.
    logging.getLogger("uvicorn.access").disabled = True
    await toolbox.connect()
    print("MCP подключён:", ", ".join(t.name for t in toolbox.tools))
    try:
        yield
    finally:
        core_sessions.sessions.clear()
        await toolbox.close()


app = FastAPI(title="Арт-директор", lifespan=lifespan)
app.mount("/files", StaticFiles(directory=DATA_DIR), name="files")
app.mount("/assets", StaticFiles(directory=ASSETS_DIR), name="assets")
app.mount("/previews", StaticFiles(directory=PREVIEW_DIR), name="previews")
if sys.platform != "emscripten":
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")

app.include_router(sessions_router.router)
app.include_router(templates_router.router)
app.include_router(assets_router.router)
app.include_router(files_router.router)


@app.middleware("http")
async def visitor_response_headers(request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "private, no-store"
    if request.url.path.startswith("/files/") and "text/html" in response.headers.get("content-type", ""):
        response.headers["Content-Security-Policy"] = "sandbox allow-downloads"
    return response
app.include_router(landing_examples_router.router)


_active_chats: set[str] = set()


async def check_semantics(backend, message, artifact):
    return await asyncio.to_thread(semantic_check, backend, message, artifact)


class ChatRequest(BaseModel):
    font_id: str | None = None
    message: str
    session_id: str | None = None
    backend: str | None = None
    template: str | None = None     # шаблон, выбранный пользователем в UI
    output_format: str | None = None  # presentation | landing | None = решает модель
    landing_profile: str | None = None
    template_images: str | None = None  # remove = чекбокс «без фото из шаблона»


@app.get("/")
async def index(session: str | None = None):
    return FileResponse(WEB_DIR / ("index.html" if session else "create.html"))


@app.get("/workspace")
async def workspace():
    return FileResponse(WEB_DIR / "index.html")


@app.post("/api/fonts")
async def upload_font(file: UploadFile):
    try:
        key, family = fonts.accept_font(await file.read(fonts.MAX_BYTES + 1))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": key, "family": family}


def company_text(filename, data):
    if len(data) > 4 * 1024 * 1024:
        raise ValueError("Размер документа с данными компании ограничен 4 МБ.")
    suffix = Path(filename).suffix.lower()
    if suffix == ".docx":
        try:
            with ZipFile(BytesIO(data)) as archive:
                if archive.getinfo("word/document.xml").file_size > 8 * 1024 * 1024:
                    raise ValueError("Слишком большой документ Word.")
                root = ElementTree.fromstring(archive.read("word/document.xml"))
            text = "\n".join("".join(node.text or "" for node in p.findall(".//{*}t"))
                             for p in root.findall(".//{*}p"))
        except (BadZipFile, KeyError, ElementTree.ParseError, RuntimeError) as exc:
            raise ValueError("Не удалось прочитать документ Word.") from exc
    elif suffix in {".txt", ".csv", ".md"}:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1251", errors="replace")
    else:
        raise ValueError("Поддерживаются DOCX, TXT, CSV и Markdown.")
    if not text.strip() or len(text) > 60000:
        raise ValueError("Документ должен содержать от 1 до 60 000 символов текста.")
    return text.strip()


@app.post("/api/company-text")
async def extract_company(file: UploadFile):
    try:
        return {"text": company_text(file.filename or "", await file.read())}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/edit-original")
async def edit_original(template: UploadFile, mode: str = Form(...),
                        actions: str = Form(""),
                        old: str = Form(""), new: str = Form(""),
                        page_no: int | None = Form(None), image_no: int | None = Form(None),
                        replacement: UploadFile | None = File(None)):
    from core.original import edit_batch, edit_pdf, edit_pptx
    source = Path(template.filename or "")
    suffix = source.suffix.lower()
    if suffix not in (".pdf", ".pptx"):
        raise HTTPException(400, "Выберите PDF или PPTX.")
    raw = await template.read()
    upload = await replacement.read() if replacement else None
    try:
        edit = edit_pdf if suffix == ".pdf" else edit_pptx
        if mode == "batch":
            output, count, changed, preview = edit_batch(raw, suffix, actions, upload)
        else:
            output, count, changed = edit(raw, mode, page_no, old.strip(), new.strip(), upload, image_no)
            preview = min(count, changed[0])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, "Не удалось изменить файл. Проверьте формат исходника и замены.") from exc

    state = core_sessions.ensure()
    name = "presentation_" + state["id"]
    title = source.stem.removesuffix(" — правки") + " — правки"
    if suffix == ".pptx":
        edited, _ = core_templates.accept_upload_bytes(f"{name}.pptx", output, prefer=False)
        slides = [{"source_slide": i, "template_fields": {}} for i in range(1, count+1)]
        decks.sidecar_path(name).write_text(json.dumps({
            "title": title, "slides": slides, "subtitle": "", "theme": {"template": edited}
        }, ensure_ascii=False), encoding="utf-8")
        state.update(presentation=name, chosen_template=edited, chosen_format="presentation",
                     adaptation={"adapt": True}, adapt_template=edited)
        core_sessions.save(state)
    (DATA_DIR / (name + suffix)).write_bytes(output)
    return dict(name=name, title=title, session_id=state["id"], slides=count, changed=changed, preview=preview,
                pdf=suffix == ".pdf", file=f"/files/{name}{suffix}")


@app.get("/api/original-pdf/{name}/{number}")
async def original_pdf(name: str, number: int):
    import fitz
    path = DATA_DIR / (decks._safe_name(name) + ".pdf")
    if not path.is_file():
        raise HTTPException(404, "Документ недоступен.")
    with fitz.open(path) as doc:
        if not 1 <= number <= len(doc):
            raise HTTPException(404, "Нет такой страницы.")
        page = doc[number-1]
        scale = 1500 / max(page.rect.width, page.rect.height)
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale))
        return Response(pix.tobytes("png"), media_type="image/png")


@app.post("/api/create-presentation")
async def create_presentation(brief: str = Form(...), template: UploadFile | None = File(None),
                              adapt: bool = Form(False), logo: UploadFile | None = File(None),
                              old_brand: str = Form(""), new_brand: str = Form(""),
                              image_names: list[str] | None = Form(None), font_id: str = Form(""),
                              compose: bool = Form(False)):
    brief = brief.strip()
    if not brief:
        raise HTTPException(400, "Опишите тему презентации.")
    chosen = "__none__"
    if template and template.filename:
        source = Path(template.filename).name
        content = await template.read()
        # Разные файлы с одинаковым названием должны оставаться доступны своим презентациям.
        stored = f"{hashlib.sha256(content).hexdigest()[:16]}_{source}"
        try:
            chosen, _ = core_templates.accept_upload_bytes(stored, content, prefer=False)
        except ValueError as exc:
            raise HTTPException(400, f"Проверьте шаблон «{source}». Нужен читаемый PPTX или PDF без пароля.") from exc
    attached = list(dict.fromkeys(image_names or []))
    for filename in attached:
        if Path(filename).name != filename or not (ASSETS_DIR / filename).is_file():
            raise HTTPException(400, "Прикреплённое изображение отсутствует. Загрузите его ещё раз.")
    if font_id:
        try:
            fonts.font_path(font_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if compose:
        from slide_content import from_outline
        if adapt:
            raise HTTPException(400, "Выберите сборку по тексту или адаптацию исходного файла.")
        try:
            slides = from_outline(brief, attached)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        state = core_sessions.ensure()
        name = f"presentation_{state['id']}"
        theme = {"font_id": font_id} if font_id else {}
        issues = decks.save_edited(name, slides[0]["title"], "", slides, theme, chosen)
        if issues:
            raise HTTPException(422, " ".join(issues))
        state.update(presentation=name, chosen_template=chosen, chosen_format="presentation")
        core_sessions.save(state)
        deck = decks.read_presentation(name)
        return dict(name=name, file=f"/files/{name}.pptx", session_id=state["id"],
                    slides=len(deck["slides"]), title=deck["title"])
    user_brief = brief
    adaptation = {}
    if adapt:
        if not chosen.lower().endswith(".pptx"):
            raise HTTPException(400, "Для адаптации выберите готовую презентацию PPTX.")
        outline = core_templates.read_template(chosen, count=20)
        slides = outline["slides"]
        for start in range(21, outline["total"] + 1, 20):
            slides.extend(core_templates.read_template(chosen, start, 20)["slides"])
        fields = json.dumps(slides, ensure_ascii=False)
        if len(fields) > 120000:
            raise HTTPException(400, "Разделите большую презентацию на несколько частей.")
        old_brand, new_brand = old_brand.strip(), new_brand.strip()
        if bool(old_brand) != bool(new_brand):
            raise HTTPException(400, "Для замены названия укажите обе компании.")
        adaptation = {"adapt": True, "old_brand": old_brand, "new_brand": new_brand}
        if logo and logo.filename:
            from core.assets import save_slide_upload
            try:
                adaptation["logo"] = save_slide_upload(logo.filename, await logo.read())
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        brief += (f"\nАдаптируй все {len(slides)} исходных слайдов по порядку. Сохрани структуру и стиль. "
                  "Для каждого верни source_slide и template_fields с заменами по ID. "
                  "Для остальных полей достаточно пустого объекта. Исходные данные слайдов:\n" + fields)
        if old_brand:
            brief += f"\nЗамени название «{old_brand}» на «{new_brand}»."
    state = core_sessions.ensure(None)
    state["display_brief"] = user_brief
    state["adaptation"] = adaptation
    state["adapt_template"] = chosen if adapt else ""
    if font_id:
        state["font_id"] = font_id
    if attached:
        state["attached_images"] = attached
    name = f"presentation_{state['id']}"
    request = ChatRequest(message=brief, template=chosen, output_format="presentation")
    result = await _chat_turn(request, state, create_name=name)
    deck = decks.read_presentation(name) if (result.get("saved") or {}).get("presentation") == name else None
    if deck is None or not decks.pptx_path(name).is_file():
        if result.get("error"):
            if result["error"].startswith(("Модель не предложила", "Модель не смогла уместить")):
                raise HTTPException(422, result["error"])
            if result["error"].startswith("Модель исчерпала лимит"):
                raise HTTPException(429, "Модель исчерпала лимит запросов или баланс. Проверьте тариф или выберите другую модель.")
            raise HTTPException(502, "Сервис генерации не ответил. Повторите попытку через минуту.")
        rejected = next((m["content"] for m in reversed(state["messages"])
                         if m["role"] == "tool" and m["content"].startswith("Презентация НЕ сохранена")), "")
        if rejected and "\n- " in rejected:
            raise HTTPException(422, rejected.split("\n- ", 1)[1][:400])
        raise HTTPException(422, "Собрать презентацию не удалось. Попробуйте уточнить тему или сократить исходный текст.")
    return {"name": name, "title": deck["title"], "slides": len(deck["slides"]),
            "session_id": state["id"], "file": f"/files/{name}.pptx", "validation": result["validation"]}


@app.get("/api/landing/profiles")
async def landing_profiles():
    return {"profiles": PROFILES, "examples": landing_examples.list_names()}


@app.get("/editor/{name}")
async def editor_page(name: str):
    return FileResponse(WEB_DIR / "editor.html")


def _system_prompt(state: dict, *, form_images: bool = False) -> str:
    """Скилл + текущая обстановка: файлы пользователя и фокус сессии.
    Пересобирается каждый ход — модель всегда видит актуальные списки."""
    from core.assets import text_list as assets_text

    lines = [admin.instructions(admin.load(), state.get("chosen_format") or state.get("skill"))]
    fmt = state.get("chosen_format")
    if fmt != "landing":
        lines.append(core_templates.text_list())
        chosen = state.get("chosen_template")
        if chosen == "__none__":
            lines.append("Собирай презентацию без шаблона.")
        elif chosen:
            lines.append(f"Выбран шаблон «{chosen}». Его оформление применяется при сборке.")
        if state.get("presentation"):
            lines.append(f"Фокус чата — презентация «{state['presentation']}». Прочитай её перед правкой.")
    if fmt != "presentation":
        if sys.platform == "emscripten":
            lines.append("Для PDF лендинга предложи кнопку «Печать / PDF».")
        if state.get("chosen_landing_profile"):
            chosen_example = landing_examples.resolve(state["chosen_landing_profile"])
            if chosen_example:
                lines.append(f"Образец лендинга: {chosen_example}. Оформление примера "
                             "применяется при сборке, передавай его имя в profile.")
            else:
                lines.append(f"Стиль лендинга выбран в интерфейсе: {state['chosen_landing_profile']}.")
        elif landing_examples.list_names():
            lines.append("Доступные примеры лендинга: " + ", ".join(landing_examples.list_names()) + ".")
        if state.get("landing"):
            lines.append(f"Последний лендинг — «{state['landing']}». Для правки вызови get_landing.")
    if form_images and state.get("attached_images"):
        lines.append("Пользователь приложил изображения к этой презентации. Размести каждое на подходящем "
                     "содержательном слайде. В поле image передавай точное имя из списка.\n"
                     + "\n".join(state["attached_images"]))
    elif not form_images and any(ASSETS_DIR.iterdir()):
        lines.append(assets_text())
    if fmt in ("presentation", "landing"):
        lines.append("Пользователь выбрал формат " + ("презентации." if fmt == "presentation" else "лендинга."))
    return "\n".join(lines)


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    if req.session_id and not core_sessions.get(req.session_id):
        raise HTTPException(404, "Чат недоступен. Начните новый чат.")
    state = core_sessions.ensure(req.session_id)
    session_id = state["id"]
    if session_id in _active_chats:
        raise HTTPException(409, "Подождите завершения предыдущего сообщения в этом чате.")
    _active_chats.add(session_id)
    try:
        return await _chat_turn(req, state)
    finally:
        _active_chats.discard(session_id)


async def _chat_turn(req: ChatRequest, state: dict, *, create_name: str = ""):
    from core.trace import activities
    from core.blueprint import parse_plan
    from judge import check_cited_issues, period_series
    from core.report_text import closed_report
    fmt = state.get("chosen_format") if req.output_format is None else req.output_format
    chosen = state.get("chosen_template", "") if req.template is None else req.template
    profile = state.get("chosen_landing_profile", "") if req.landing_profile is None else req.landing_profile
    if fmt != "landing" and chosen and chosen != "__none__" and chosen not in core_templates.list_names():
        raise HTTPException(400, f"Шаблон «{chosen}» недоступен. Выберите другой шаблон.")
    if fmt != "presentation" and profile and not landing_examples.is_available_profile(profile):
        raise HTTPException(400, "Неизвестный стиль лендинга")
    if req.font_id:
        try:
            fonts.font_path(req.font_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        state["font_id"] = req.font_id
    if req.backend in BACKENDS:
        state["backend"] = req.backend
    if req.template is not None:
        state["chosen_template"] = req.template  # пустая строка = «авто»
    if req.output_format is not None:
        state["chosen_format"] = req.output_format  # пустая строка = решает модель
    if req.template_images is not None:
        state["chosen_template_images"] = req.template_images
    if req.landing_profile is not None:
        state["chosen_landing_profile"] = req.landing_profile

    # системный промпт пересобираем каждый ход: актуальные файлы + фокус сессии
    system = _system_prompt(state, form_images=bool(create_name))
    if create_name and state.get("adaptation"):
        system += f"\nСохрани адаптацию сейчас под именем {create_name}. Используй все исходные слайды и их ID."
    elif create_name:
        system += (f"\nСоздай готовую презентацию сейчас и сохрани её под именем {create_name}. "
                   "Собери новое содержание. Используй оформление образца без source_slide и template_fields. "
                   "Не добавляй рамки, заглушки и пустые блоки. Каждый смысловой слайд должен объяснять "
                   "одну мысль через конкретные действия, факты или разбор примера. Каждой карточке нужны "
                   "заголовок и пояснение, каждому показателю — единицы и подпись. "
                   "По короткой теме самостоятельно составь план, подбери понятные примеры и вывод. "
                   "Если аудитория и объём не указаны, ориентируйся на широкую аудиторию и 6–10 слайдов. "
                   "Не запрашивай согласование плана. Сохрани числовые данные брифа и не выдумывай статистику.")
    if create_name and not state.get("adaptation"):
        from core.blueprint import make_plan, instruction
        path = core_templates.template_path(chosen) if chosen and chosen != "__none__" else None
        plan = make_plan(path, req.message)
        if plan:
            system += instruction(plan)
    if state["messages"] and state["messages"][0].get("role") == "system":
        state["messages"][0]["content"] = system
    else:
        state["messages"].insert(0, {"role": "system", "content": system})
    state.setdefault("user_turns", []).append(len(state["messages"]))
    state["messages"].append({"role": "user", "content": req.message})

    tool_log: list[str] = []
    backend = BACKENDS[state["backend"]]
    # В «Авто» постоянный профиль задаёт сборщик. Явная ссылка или название
    # образца в брифе меняет его и без переключения выпадающего списка.
    if not profile:
        brief = req.message.casefold()
        for key, host in (("glavbuh", "about.1gl.ru/ai"), ("school", "school.law.ru/neyro"),
                          ("law", "neyro-law.ru")):
            if host in brief or PROFILES[key].casefold() in brief:
                profile = key
                break
    if not profile and fmt != "presentation":
        profile = landing_examples.newest()   # «Авто»: свежий пример, как у шаблонов
    if not chosen:
        chosen = next((name for name in core_templates.list_names()
                       if name.casefold() in req.message.casefold()), "")
    selections = {"save_presentation": {"template": chosen or "__auto__"},
                  "save_landing": {"profile": profile or ""}}
    if state.get("adaptation") and chosen == state.get("adapt_template"):
        selections["save_presentation"].update(state["adaptation"])
    if create_name:
        selections["save_presentation"]["name"] = create_name
        if not state.get("adaptation"):
            selections["save_presentation"].update(fresh=True, adapt=False)
        selections["get_presentation"] = {"name": create_name}
    if state.get("font_id"):
        selections["save_presentation"]["font_id"] = state["font_id"]
        selections["save_landing"]["font_id"] = state["font_id"]
    if chosen and chosen != "__none__":
        selections["read_template"] = {"name": chosen}
    if req.template_images is not None or state.get("chosen_template_images"):
        selections["save_presentation"]["template_images"] = state.get("chosen_template_images") or "auto"
    start = len(state["messages"]) - 1
    async def reply():
        attachments = state.get("attached_images") if create_name and not state.get("adaptation") else None
        return await agent_reply(backend, state["messages"], toolbox, log=tool_log,
                                 output_format=state.get("chosen_format", ""), selections=selections,
                                 attachments=attachments)

    try:
        answer = await reply()
        if create_name and not saved_results(state["messages"][start:])["presentation"]:
            state["messages"].append({"role": "user", "content":
                "Файл ещё не сохранён. Исправь замечания сборщика и вызови save_presentation с готовыми слайдами."})
            answer = await reply()
    except Exception as exc:
        # Ответ модели после успешного сохранения может оборваться. В этом
        # случае оставляем файл доступным и всё равно запускаем проверку.
        if (state["messages"][-1].get("role") != "tool"
                or not any(saved_results(state["messages"][start:]).values())):
            del state["messages"][start:]
            state["user_turns"].pop()
            core_sessions.save(state)
            return {"session_id": state["id"], "error": str(exc), "tools": tool_log}
        answer = "Файл готов. Модель не прислала итоговое сообщение."
        state["messages"].append({"role": "assistant", "content": answer})

    # --- семантическая валидация: судья сверяет результат с запросом ---
    validation = {"ok": None, "issues": [], "status": "skipped"}
    async def check_saved(artifact):
        user_brief = state.get("display_brief") or req.message
        issues = []
        complete = True
        planned_examples = activities(user_brief, len(parse_plan(system))) if create_name else {}
        visible = artifact
        judge_request = req.message
        if planned_examples and (draft := decks.read_presentation(create_name)):
            # Only exclude exhibits that actually came through the checked path.
            if len(draft["slides"]) == len(parse_plan(system)) and all(
                    draft["slides"][i].get("verified_example") for i in planned_examples):
                theory = [line for line in artifact.splitlines() if not any(
                    line.startswith(f"Слайд {i+1}. ") for i in planned_examples)]
                visible = "\n".join(theory)
                judge_request = ("Проверь определения и пояснения в приложенном фрагменте учебной "
                                 "презентации для начинающих. Отметь конкретные фактические ошибки. "
                                 "Начни каждое замечание со слов «Слайд N» и приведи цитату. "
                                 "Полнота материала оценивается отдельно.")
        report_review = bool(create_name and not state.get("adaptation")
                             and any(role == "series_chart" for role, _ in parse_plan(system))
                             and closed_report(user_brief, period_series(user_brief)))
        if report_review:
            judge_request = ("Сверь утверждения с исходным брифом ниже. Проверь, что предложения "
                             "обозначены как будущие меры, а выводы из замеров соответствуют данным. "
                             "Отмечай только конкретные неверные утверждения. Начни замечание со слов "
                             "«Слайд N» и приведи точную цитату. Форматы и полноту проверяет программа.\n"
                             + user_brief)
        for part in sections(visible):
            check = await check_semantics(backend, judge_request, part)
            if visible != artifact or report_review:
                check = check_cited_issues(check, part)
            complete = complete and check["ok"] is not None
            issues.extend(check["issues"])
        verdict = {"issues": list(dict.fromkeys(issues)), "ok": True if complete else None}
        if create_name and state.get("adaptation"):
            verdict["issues"].extend(decks.adaptation_issues(create_name, chosen))
        elif create_name and (deck := decks.read_presentation(create_name)):
            verdict["issues"] = reconcile_slide_count(verdict["issues"], user_brief, deck["slides"])
            verdict["issues"].extend(check_deck_request(user_brief, deck["slides"]))
        old_name = state.get("adaptation", {}).get("old_brand")
        new_name = state.get("adaptation", {}).get("new_brand", "")
        visible = artifact.partition("\n")[2].casefold().replace(new_name.casefold(), "")
        if old_name and chosen == state.get("adapt_template") and old_name.casefold() in visible:
            verdict["issues"].append("В презентации осталось старое название «" + old_name + "».")

        if create_name and state.get("attached_images"):
            used = decks.picture_names(create_name)
            for filename in state["attached_images"]:
                if filename not in used:
                    verdict["issues"].append("Добавьте на слайд изображение " + filename)
        if verdict["issues"]:
            verdict["ok"] = False
        verdict["status"] = "unavailable" if not complete else ("passed" if verdict["ok"] else "issues")
        return verdict

    artifact = _last_artifact_summary(saved_results(state["messages"][start:]))
    if artifact:
        validation = await check_saved(artifact)
        if validation["ok"] is False:
            feedback = ("Проверка качества нашла несоответствия запросу:\n- "
                        + "\n- ".join(validation["issues"])
                        + "\nИсправь: пересоздай результат инструментами с учётом замечаний.")
            state["messages"].append({"role": "user", "content": feedback})
            try:
                answer = await reply()
            except Exception as exc:
                answer = f"(ошибка при исправлении: {exc})"
            artifact2 = _last_artifact_summary(saved_results(state["messages"][start:]))
            if artifact2:
                validation = await check_saved(artifact2)

    # --- что сохранили: для мгновенного предпросмотра в чате ---
    saved = saved_results(state["messages"][start:])
    if saved["presentation"]:
        state["presentation"] = saved["presentation"]
    if saved["html"]:
        state["landing"] = saved["html"]
    if saved["presentation"] and state.get("adaptation", {}).get("logo") and chosen == state.get("adapt_template"):
        if state["adaptation"]["logo"] not in decks.picture_names(saved["presentation"]):
            validation["issues"].append("Не найдено место для логотипа. Назовите рисунок Logo в исходном PPTX.")
            validation["ok"] = False
            if validation["status"] == "passed":
                validation["status"] = "issues"
    if saved["presentation"] or saved["html"]:
        state["validation"] = validation
    core_sessions.save(state)

    return {"session_id": state["id"], "answer": answer, "tools": tool_log,
            "backend": state["backend"], "validation": validation, "saved": saved,
            "presentation": state.get("presentation")}


def _last_artifact_summary(saved: dict) -> str | None:
    """Судья читает сохранённый результат текущего хода."""
    from pptx import Presentation
    from pptx_builder import template_text_shapes
    from core.decks import pptx_path, read_presentation
    from core.artifacts import read_landing
    from validation import _visible_text

    if saved["presentation"]:
        name = saved["presentation"]
        deck = Presentation(pptx_path(name))
        theme = (read_presentation(name) or {}).get("theme", {})
        lines = [f"Файл {name}.pptx сохранён, {len(deck.slides)} слайдов. "
                 f"Шаблон: {theme.get('template', 'базовый')}."]
        for i, slide in enumerate(deck.slides, 1):
            text = [s.text for s in template_text_shapes(slide.shapes)]
            for shape in slide.shapes:
                if shape.has_table:
                    text.extend(" | ".join(cell.text for cell in row.cells) for row in shape.table.rows)
                if shape.has_chart and shape.chart.plots:
                    plot = shape.chart.plots[0]
                    labels = [str(cat.label) for cat in plot.categories]
                    for series in plot.series:
                        text.append(str(series.name) + ". " + ", ".join(
                            f"{label} = {value:g}" for label, value in zip(labels, series.values)
                            if value is not None))
            lines.append(f"Слайд {i}. " + " ".join(text))
        return "\n".join(lines)
    if saved["html"]:
        name = saved["html"]
        brief = read_landing(name) or {}
        html = (DATA_DIR / f"{name}.html").read_text(encoding="utf-8")
        return (f"Файл {name}.html сохранён, стиль {brief.get('profile', '')}. "
                + " ".join(_visible_text(html).split()))
    return None
