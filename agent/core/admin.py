"""Сохранённые инструкции, навыки и подключения веб-агента."""
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

from prompts import SKILLS

FOLDER = Path(__file__).resolve().parents[2] / "data" / "admin"
Route = Literal["all", "landing", "presentation"]


class Skill(BaseModel):
    tools: list[str] | None = None
    name: str = Field(min_length=1, max_length=100)
    route: Route = "all"
    prompt: str = Field(min_length=1, max_length=50000)
    enabled: bool = True


def _http_url(value: str) -> str:
    url = urlsplit(value)
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
        raise ValueError("Укажите HTTP(S)-адрес сервиса без пароля.")
    return value


class Connection(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
    description: str = Field(min_length=1, max_length=1000)
    url: str
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def http_endpoint(cls, value):
        return _http_url(value)


class ModelBackend(BaseModel):
    """Модель пула: OpenAI-совместимый API. Ключ необязателен — локальной модели он не нужен."""
    name: str = Field(min_length=1, max_length=100)
    base_url: str
    model: str = Field(min_length=1, max_length=200)
    api_key: str = Field("", max_length=4000)
    enabled: bool = True

    @field_validator("base_url")
    @classmethod
    def http_endpoint(cls, value):
        return _http_url(value)


class Settings(BaseModel):
    revision: int = 0
    prompt: str = Field(min_length=1, max_length=80000)
    judge: str = Field(min_length=1, max_length=20000)
    skills: list[Skill] = Field(default_factory=list)
    disabled: list[str] = Field(default_factory=list)
    connections: list[Connection] = Field(default_factory=list)
    models: list[ModelBackend] = Field(default_factory=list)
    chat_model: str = ""
    judge_model: str = ""

    @model_validator(mode="after")
    def distinct_names(self):
        for rows in (self.skills, self.connections, self.models):
            if len({r.name.casefold() for r in rows}) != len(rows):
                raise ValueError("Названия должны быть уникальными.")
        return self


def load():
    path = FOLDER / "settings.json"
    if path.exists():
        return Settings.model_validate_json(path.read_bytes())
    from judge import JUDGE_SYSTEM
    base, presentation = SKILLS["chat"].split(SKILLS["landing"], 1)
    return Settings(prompt=base.strip(), judge=JUDGE_SYSTEM,
                    skills=[Skill(name="Презентации", route="presentation", prompt=presentation.strip()),
                            Skill(name="Лендинги", route="landing", prompt=SKILLS["landing"])])


def save(settings):
    FOLDER.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=FOLDER) as tmp:
        path = Path(tmp) / "settings.json"
        path.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
        path.replace(FOLDER / path.name)


def active_skills(settings, route):
    return [s for s in settings.skills if s.enabled and
            (route in (None, "", "chat") or s.route in ("all", route))]


def instructions(settings, route):
    return "\n\n".join([settings.prompt, *(s.prompt for s in active_skills(settings, route))])


def permitted_tools(settings, route, tools):
    for skill in active_skills(settings, route):
        if skill.tools is not None:
            tools = [tool for tool in tools if tool["function"]["name"] in skill.tools]
    return tools


def schema(connection):
    return {"type": "function", "function": {"name": connection.name,
            "description": connection.description, "parameters": {"type": "object",
            "properties": {"query": {"type": "string"}}, "required": ["query"]}}}


async def invoke(connection, args):
    import httpx
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(connection.url, json={"query": str(args["query"])})
        response.raise_for_status()
        return response.text[:12000]


class ModelUnavailable(ValueError):
    """Настройка явно указывает на недоступную модель."""


def backend(settings, *, judge=False):
    selected = (settings.judge_model if judge else "") or settings.chat_model
    if not settings.models and not selected:
        from config import BACKENDS, DEFAULT_BACKEND
        return BACKENDS[DEFAULT_BACKEND]
    for model in settings.models:
        if model.enabled and (not selected or model.name == selected):
            return model.model_dump(include={"base_url", "api_key", "model"})
    raise ModelUnavailable("Выбранная модель недоступна. Проверьте настройки в панели управления.")
