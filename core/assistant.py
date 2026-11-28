"""
Помощник оператора: команды голосом/текстом → изменения в данных → план.

Два слоя:
  1. Разбор по правилам (работает всегда, без ИИ): «мост через Пахру повреждён»,
     «бригада 2 потеряла 50 %», «срок 7 суток», «рассчитай план».
  2. Ollama (локальная модель) — отвечает на вопросы и вызывает те же инструменты,
     если правила что-то не поняли. Без Ollama помощник всё равно работает.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

OLLAMA_URL: str = "http://localhost:11434"
DEFAULT_MODEL: str = "qwen2.5:7b"
_TIMEOUT: float = 120.0
_MAX_TOOL_ROUNDS: int = 6

STATUS_TITLES: dict[str, str] = {
    "intact": "цел",
    "damaged": "поражён",
    "in_repair": "в ремонте",
    "restored": "восстановлен",
}

_STATUS_PATTERNS: list[tuple[str, str]] = [
    (r"восстановлен|починен|починил|отремонтирован|введ[её]н в строй|готов", "restored"),
    (r"в ремонте|ремонтиру|начали ремонт|приступили", "in_repair"),
    (r"не повреж|цел[а-я]*\b|исправ|невредим", "intact"),
    (r"поврежд|разруш|пораж|уничтож|подбит|подорв|взорв|удар|прилет|обруш|разбит|выведен", "damaged"),
]
_BRIGADE_WORDS: str = r"бригад|формирован|отряд|батальон|рот[аыу]|подразделен|взвод|команд"


@dataclass
class AssistantContext:
    """Доступ помощника к данным текущего пользователя (чтобы ядро не знало о БД)."""

    get_objects: Callable[[], list[dict[str, Any]]]
    get_brigades: Callable[[], list[dict[str, Any]]]
    set_object_status: Callable[[int, str], bool]
    set_brigade_strength: Callable[[int, float], bool]
    set_brigade_position: Callable[[int, float, float], bool]
    add_object: Callable[[dict[str, Any]], int]
    add_brigade: Callable[[dict[str, Any]], int]
    get_deadline: Callable[[], float]
    set_deadline: Callable[[float], None]
    compute_plan: Callable[[], dict[str, Any]]
    strike: Callable[[float, float, float, float], dict[str, Any]] | None = None
    model: str = DEFAULT_MODEL
    actions: list[str] = field(default_factory=list)
    changed: bool = False


# --- нечёткий поиск по названиям ---

_STOP: frozenset[str] = frozenset({"через", "реку", "река", "станция", "объект", "мост", "перегон", "узел"})


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[а-яёa-z0-9]+", text.lower().replace("ё", "е")) if len(t) >= 3]


def _stem(token: str) -> str:
    return token[:5] if len(token) > 5 else token


def match_score(query: str, name: str) -> float:
    """Доля значимых слов названия, найденных в запросе (по основам слов)."""
    name_tokens: list[str] = [t for t in _tokens(name) if t not in _STOP] or _tokens(name)
    if not name_tokens:
        return 0.0
    query_stems: set[str] = {_stem(t) for t in _tokens(query)}
    hits: int = sum(1 for t in name_tokens if _stem(t) in query_stems)
    return hits / len(name_tokens)


_ORDINALS: dict[str, int] = {
    "перв": 1, "втор": 2, "трет": 3, "четверт": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8, "девят": 9, "десят": 10,
}


def _numbers_in(text: str) -> set[int]:
    """Числа в тексте: цифрами («бригада 2», «2-я») и словами («вторая»)."""
    low: str = text.lower().replace("ё", "е")
    found: set[int] = {int(n) for n in re.findall(r"\b(\d{1,3})\b", low)}
    for word in re.findall(r"[а-я]+", low):
        for stem, number in _ORDINALS.items():
            if word.startswith(stem) and word.endswith(("ая", "ой", "ую", "ый", "ое", "ья", "ьей", "ью")):
                found.add(number)
    return found


def find_entity(query: str, candidates: list[dict[str, Any]], threshold: float = 0.5) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_score: float = 0.0
    query_numbers: set[int] = _numbers_in(query)
    for candidate in candidates:
        score: float = match_score(query, candidate["name"])
        # номер в запросе совпал с номером в названии («2-я бригада») или с id («объект 5»)
        name_numbers: set[int] = _numbers_in(candidate["name"])
        if query_numbers & name_numbers:
            score = max(score, 0.6) + 0.3
        elif candidate["id"] in query_numbers and re.search(_BRIGADE_WORDS + r"|объект|№", query, re.I) and not name_numbers:
            score = max(score, 0.6)
        elif name_numbers and query_numbers and not (query_numbers & name_numbers):
            score -= 0.3  # в запросе другой номер
        if score > best_score or (score == best_score and best is not None and len(candidate["name"]) > len(best["name"])):
            best, best_score = candidate, score
    return best if best is not None and best_score >= threshold else None


# --- разбор команд по правилам ---


def _split(text: str) -> list[str]:
    """Фразы: по знакам препинания, «а также», «и» перед названием бригады/объекта."""
    pattern: str = (
        r"[.;,\n]|\s+а\s+также\s+|\s+также\s+|\s+а\s+(?=[а-яё0-9])"
        r"|\s+и\s+(?=(?:[а-яё0-9-]+\s+)?(?:" + _BRIGADE_WORDS + r"|мост|стан|узел|узлов|перег|путеп|тонн))"
    )
    parts: list[str] = re.split(pattern, text, flags=re.I)
    return [p.strip() for p in parts if p and p.strip()]


def apply_rules(text: str, ctx: AssistantContext) -> list[str]:
    """Выполняет команды, которые удалось распознать по правилам. Возвращает журнал действий."""
    objects: list[dict[str, Any]] = ctx.get_objects()
    brigades: list[dict[str, Any]] = ctx.get_brigades()
    done: list[str] = []

    for fragment in _split(text):
        low: str = fragment.lower().replace("ё", "е")

        deadline = re.search(r"(?:срок|за|через)\D{0,20}?(\d+(?:[.,]\d+)?)\s*(?:сут|дн|день|дня)", low)
        if deadline and re.search(r"срок|директив|успеть|уложить", low):
            days: float = float(deadline.group(1).replace(",", "."))
            ctx.set_deadline(days)
            done.append(f"Директивный срок: {days:g} сут")
            ctx.changed = True
            continue

        if re.search(_BRIGADE_WORDS, low):
            brigade: dict[str, Any] | None = find_entity(fragment, brigades, threshold=0.34)
            if brigade is not None:
                percent = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:%|проц)", low)
                new_strength: float | None = None
                if re.search(r"уничтож|разгром|выбыл|потерян[аы]? полностью", low):
                    new_strength = 0.0
                elif percent:
                    value: float = float(percent.group(1).replace(",", "."))
                    new_strength = max(0.0, 100.0 - value) if re.search(r"потер|минус|убыл|лишил", low) else min(100.0, value)
                elif re.search(r"полн[а-я]* состав|восстановлен|укомплект", low):
                    new_strength = 100.0
                if new_strength is not None:
                    ctx.set_brigade_strength(brigade["id"], new_strength)
                    done.append(f"{brigade['name']}: боеспособность {new_strength:g} %")
                    ctx.changed = True
                    continue
            if re.search(r"(\d+(?:[.,]\d+)?)\s*(?:%|проц)|уничтож", low):
                continue  # фраза про потери бригады, объект тут не ищем

        obj: dict[str, Any] | None = find_entity(fragment, objects)
        if obj is not None:
            for pattern, status in _STATUS_PATTERNS:
                if re.search(pattern, low):
                    ctx.set_object_status(obj["id"], status)
                    done.append(f"{obj['name']}: {STATUS_TITLES[status]}")
                    ctx.changed = True
                    break

    return done


# --- описание плана словами ---


def plan_summary(plan: dict[str, Any]) -> str:
    queue: list[dict[str, Any]] = plan.get("queue", [])
    if not queue:
        return "Поражённых объектов нет, план пуст."
    lines: list[str] = []
    deadline: float = plan["deadline_days"]
    if plan["feasible"]:
        lines.append(f"Успеваем: все {len(queue)} объектов восстанавливаются за {plan['opening_days']:.1f} сут при сроке {deadline:g} сут.")
    else:
        lines.append(
            f"Не успеваем: {len(plan['deferred'])} из {len(queue)} объектов выходят за срок {deadline:g} сут "
            f"(полное восстановление — {plan['opening_days']:.1f} сут). В план входят самые важные."
        )
    for b in plan.get("brigades", []):
        if not b["active"]:
            lines.append(f"{b['name']}: небоеспособна ({b['strength']:g} %), задач нет.")
            continue
        tasks = ", ".join(
            f"{t['position']}. {t['name']} ({t['start_days']:.1f}–{t['finish_days']:.1f} сут{'' if t['in_time'] else ', за сроком'})"
            for t in b["tasks"]
        ) or "задач нет"
        lines.append(f"{b['name']} ({b['strength']:g} %): {tasks}.")
    if plan["deferred"]:
        lines.append("Отложены (не успевают): " + ", ".join(o["name"] for o in plan["deferred"]) + ".")
    return "\n".join(lines)


# --- Ollama ---


def ollama_available(model: str = DEFAULT_MODEL) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2) as response:
            models: list[str] = [m["name"] for m in json.loads(response.read()).get("models", [])]
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {"available": False, "models": [], "model": model, "has_model": False}
    return {"available": True, "models": models, "model": model, "has_model": model in models}


def _tools_schema() -> list[dict[str, Any]]:
    def tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {"type": "object", "properties": properties, "required": required},
            },
        }

    return [
        tool("set_object_status", "Изменить состояние объекта по его id",
             {"object_id": {"type": "integer"}, "status": {"type": "string", "enum": list(STATUS_TITLES)}},
             ["object_id", "status"]),
        tool("set_brigade_strength", "Задать боеспособность бригады в процентах (0 — уничтожена, 100 — полный состав)",
             {"brigade_id": {"type": "integer"}, "strength": {"type": "number"}}, ["brigade_id", "strength"]),
        tool("set_brigade_position", "Переместить бригаду в точку с координатами",
             {"brigade_id": {"type": "integer"}, "lat": {"type": "number"}, "lng": {"type": "number"}},
             ["brigade_id", "lat", "lng"]),
        tool("set_deadline", "Задать директивный срок открытия движения в сутках", {"days": {"type": "number"}}, ["days"]),
        tool("add_brigade", "Добавить восстановительную бригаду",
             {"name": {"type": "string"}, "lat": {"type": "number"}, "lng": {"type": "number"},
              "productivity": {"type": "number", "description": "чел·ч в сутки, по умолчанию 400"}},
             ["name", "lat", "lng"]),
        tool("add_object", "Добавить объект железной дороги",
             {"name": {"type": "string"}, "lat": {"type": "number"}, "lng": {"type": "number"},
              "obj_type": {"type": "string", "enum": ["bridge", "station", "stretch", "tunnel", "other"]},
              "role": {"type": "string", "enum": ["barrier", "node", "pass"]},
              "cargo": {"type": "number"}, "labor": {"type": "number"},
              "status": {"type": "string", "enum": list(STATUS_TITLES)}},
             ["name", "lat", "lng", "role", "cargo", "labor"]),
        tool("strike", "Удар противника по зоне: объекты в круге поражаются, бригады в круге теряют заданный процент состава",
             {"lat": {"type": "number"}, "lng": {"type": "number"}, "radius_km": {"type": "number"},
              "brigade_loss_percent": {"type": "number", "description": "по умолчанию 50"}},
             ["lat", "lng", "radius_km"]),
        tool("get_plan", "Пересчитать очередь восстановления и план для бригад", {}, []),
    ]


def _call_tool(name: str, args: dict[str, Any], ctx: AssistantContext) -> str:
    try:
        if name == "set_object_status":
            obj = next((o for o in ctx.get_objects() if o["id"] == int(args["object_id"])), None)
            if obj is None:
                return "Объект с таким id не найден"
            ctx.set_object_status(obj["id"], str(args["status"]))
            ctx.actions.append(f"{obj['name']}: {STATUS_TITLES.get(args['status'], args['status'])}")
        elif name == "set_brigade_strength":
            b = next((x for x in ctx.get_brigades() if x["id"] == int(args["brigade_id"])), None)
            if b is None:
                return "Бригада с таким id не найдена"
            strength = max(0.0, min(100.0, float(args["strength"])))
            ctx.set_brigade_strength(b["id"], strength)
            ctx.actions.append(f"{b['name']}: боеспособность {strength:g} %")
        elif name == "set_brigade_position":
            b = next((x for x in ctx.get_brigades() if x["id"] == int(args["brigade_id"])), None)
            if b is None:
                return "Бригада с таким id не найдена"
            ctx.set_brigade_position(b["id"], float(args["lat"]), float(args["lng"]))
            ctx.actions.append(f"{b['name']}: перемещена")
        elif name == "set_deadline":
            ctx.set_deadline(float(args["days"]))
            ctx.actions.append(f"Директивный срок: {float(args['days']):g} сут")
        elif name == "add_brigade":
            new_id = ctx.add_brigade({
                "name": str(args["name"]), "lat": float(args["lat"]), "lng": float(args["lng"]),
                "productivity": float(args.get("productivity") or 400), "strength": 100.0, "speed_kmh": 30.0,
            })
            ctx.actions.append(f"Добавлена бригада «{args['name']}» (id {new_id})")
        elif name == "add_object":
            new_id = ctx.add_object({
                "name": str(args["name"]), "lat": float(args["lat"]), "lng": float(args["lng"]),
                "obj_type": str(args.get("obj_type") or "other"), "role": str(args["role"]),
                "cargo": float(args["cargo"]), "labor": float(args["labor"]),
                "status": str(args.get("status") or "intact"),
                "q_max": 0, "t_pd_hours": 8, "p_delivery": 0.7, "p_damage": 0.5, "strikes_count": 1, "k_vo": None,
            })
            ctx.actions.append(f"Добавлен объект «{args['name']}» (id {new_id})")
        elif name == "strike":
            if ctx.strike is None:
                return "Удар недоступен"
            hit = ctx.strike(float(args["lat"]), float(args["lng"]), float(args["radius_km"]),
                             float(args.get("brigade_loss_percent") or 50))
            ctx.actions.append(
                f"Удар R={float(args['radius_km']):g} км: поражено объектов {len(hit['objects'])}, бригад задето {len(hit['brigades'])}"
            )
        elif name == "get_plan":
            return plan_summary(ctx.compute_plan())
        else:
            return f"Неизвестный инструмент {name}"
    except (KeyError, ValueError, TypeError) as error:
        return f"Ошибка аргументов: {error}"
    ctx.changed = True
    return "Выполнено"


_ROLE_RU: dict[str, str] = {"barrier": "барьерный", "node": "узловой", "pass": "проходной"}


def situation_report(ctx: AssistantContext) -> str:
    """Полная обстановка для ИИ: объекты, бригады, текущий план."""
    objects = "\n".join(
        f"  id={o['id']}: {o['name']} — {_ROLE_RU.get(o['role'], o['role'])}, груз {o['cargo']:g} млн т·км/км, "
        f"трудоёмкость {o['labor']:g} чел·ч, состояние: {STATUS_TITLES[o['status']]}, координаты {o['lat']:.3f}, {o['lng']:.3f}"
        for o in ctx.get_objects()
    ) or "  (объектов нет)"
    brigades = "\n".join(
        f"  id={b['id']}: {b['name']} — боеспособность {b['strength']:g} %, "
        f"{b['productivity'] * b['strength'] / 100:g} из {b['productivity']:g} чел·ч/сут, координаты {b['lat']:.3f}, {b['lng']:.3f}"
        for b in ctx.get_brigades()
    ) or "  (бригад нет)"
    try:
        data: dict[str, Any] = ctx.compute_plan()
        queue_lines: str = "\n".join(
            f"  {o['position']}. {o['name']} — бригада: {o.get('brigade') or 'не назначена'}, "
            + (f"работы {o['start_days']:.1f}–{o['finish_days']:.1f} сут, " if o.get("finish_days") is not None else "")
            + ("В СРОК" if o.get("in_time") else "НЕ УСПЕВАЕТ к сроку")
            + f"; причина места: {o['reason']}"
            for o in data.get("queue", [])
        ) or "  (поражённых объектов нет)"
        plan: str = plan_summary(data) + "\nОЧЕРЕДЬ ПО ОБЪЕКТАМ:\n" + queue_lines
    except ValueError as error:
        plan = f"план не построен: {error}"
    return (
        f"Директивный срок открытия движения: {ctx.get_deadline():g} сут.\n"
        f"ОБЪЕКТЫ НАПРАВЛЕНИЯ:\n{objects}\n"
        f"ВОССТАНОВИТЕЛЬНЫЕ БРИГАДЫ (личный состав):\n{brigades}\n"
        f"ТЕКУЩИЙ ПЛАН (номер = место в очереди):\n{plan}"
    )


def _system_prompt(ctx: AssistantContext) -> str:
    return (
        "Ты помощник оператора системы планирования восстановления железнодорожных объектов "
        "после ударов противника. Отвечай кратко, по-русски, по-военному чётко, опираясь ТОЛЬКО на обстановку ниже.\n"
        "Методика приоритета (экспертная, W Кендалла = 0,69): 1 — барьерный объект с большой грузонапряжённостью, "
        "2 — барьерный с большой трудоёмкостью, 3 — узловой с большой грузонапряжённостью, "
        "4 — узловой с большой трудоёмкостью, затем прочие, проходные — в конце. «Большая» = не ниже медианы "
        "среди поражённых объектов. Боеспособность бригады в % снижает её производительность пропорционально; "
        "объекты, не успевающие к директивному сроку, откладываются.\n"
        "Когда оператор сообщает о повреждениях, потерях бригад, ударах или сроках — вызывай инструменты "
        "(объект/бригаду ищи по названию в списке и передавай её id). После изменений вызови get_plan "
        "и перескажи: кто что восстанавливает и успеваем ли. На вопросы отвечай по текущему плану, "
        "объясняй причины через методику. Не выдумывай объектов и цифр, которых нет ниже. "
        "Данные меняй ТОЛЬКО когда оператор прямо сообщил факт или дал команду; новые бригады и объекты "
        "по своей инициативе не добавляй — предлагай. Назначения бригад бери строго из текущего плана.\n\n"
        + situation_report(ctx)
    )


def _ollama_chat(messages: list[dict[str, Any]], model: str, tools: list[dict[str, Any]] | None) -> dict[str, Any]:
    payload: dict[str, Any] = {"model": model, "messages": messages, "stream": False, "options": {"temperature": 0.2}}
    if tools:
        payload["tools"] = tools
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
        return json.loads(response.read())


_QUESTION_START: re.Pattern[str] = re.compile(
    r"^\s*(что|чего|какие|какой|какая|каких|сколько|почему|зачем|как|когда|где|кто|чем|можно ли|успеваем ли|"
    r"объясни|доложи|расскажи|покажи|подскажи|опиши|перечисли|оцени|сравни)\b",
    re.I,
)


def is_question(text: str) -> bool:
    """Вопрос оператора — только ответ, без изменения данных."""
    return text.strip().endswith("?") or bool(_QUESTION_START.match(text))


_READ_ONLY_TOOLS: frozenset[str] = frozenset({"get_plan"})


def run_llm(message: str, history: list[dict[str, str]], ctx: AssistantContext, pre_actions: list[str]) -> str:
    """Диалог с Ollama с вызовом инструментов. Возвращает текст ответа."""
    question: bool = is_question(message)
    messages: list[dict[str, Any]] = [{"role": "system", "content": _system_prompt(ctx)}]
    messages += [{"role": m["role"], "content": m["content"]} for m in history[-8:] if m.get("role") in ("user", "assistant")]
    user_content: str = message
    if pre_actions:
        user_content += "\n\n[Система уже выполнила по этому сообщению: " + "; ".join(pre_actions) + ". Не повторяй эти действия.]"
    messages.append({"role": "user", "content": user_content})

    tools: list[dict[str, Any]] = _tools_schema()
    if question:
        # на вопрос — только чтение: ИИ не должен сам добавлять бригады или менять состояние
        tools = [t for t in tools if t["function"]["name"] in _READ_ONLY_TOOLS]
        messages[-1]["content"] += (
            "\n\n[Это вопрос. Ничего не меняй, только ответь по обстановке. "
            "Если нужны действия — предложи их оператору словами.]"
        )
    for _ in range(_MAX_TOOL_ROUNDS):
        response: dict[str, Any] = _ollama_chat(messages, ctx.model, tools)
        reply: dict[str, Any] = response.get("message", {})
        messages.append(reply)
        calls: list[dict[str, Any]] = reply.get("tool_calls") or []
        if not calls:
            return str(reply.get("content") or "").strip()
        for call in calls:
            function: dict[str, Any] = call.get("function", {})
            if question and function.get("name") not in _READ_ONLY_TOOLS:
                messages.append({"role": "tool", "content": "Отклонено: это вопрос, данные менять нельзя. Предложи действие словами."})
                continue
            args: Any = function.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            result: str = _call_tool(str(function.get("name")), args, ctx)
            messages.append({"role": "tool", "content": result})
        # системный промпт устарел после изменений — обновим
        messages[0] = {"role": "system", "content": _system_prompt(ctx)}
    return "Выполнил действия, но не успел сформулировать ответ. Посмотрите план на карте."


def run_assistant(message: str, history: list[dict[str, str]], ctx: AssistantContext, use_llm: bool = True) -> dict[str, Any]:
    """Правила → (по возможности) Ollama → ответ + план. На вопрос данные не меняются."""
    rule_actions: list[str] = [] if is_question(message) else apply_rules(message, ctx)
    ctx.actions.extend(rule_actions)

    llm_used: bool = False
    reply: str = ""
    status: dict[str, Any] = ollama_available(ctx.model) if use_llm else {"available": False, "has_model": False}
    if status["available"] and status["has_model"]:
        try:
            reply = run_llm(message, history, ctx, rule_actions)
            llm_used = True
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            reply = f"(Ollama не ответила: {error})"

    plan: dict[str, Any] = ctx.compute_plan()
    if not llm_used:
        header: str = ("Выполнено: " + "; ".join(ctx.actions) + ".\n") if ctx.actions else "Команд не распознал. "
        reply = header + plan_summary(plan)
    elif ctx.actions and not any(a in reply for a in ctx.actions[:1]):
        reply = "Выполнено: " + "; ".join(ctx.actions) + ".\n\n" + reply

    return {"reply": reply, "actions": ctx.actions, "changed": ctx.changed, "llm_used": llm_used, "plan": plan}
