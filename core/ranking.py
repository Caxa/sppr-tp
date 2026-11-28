"""
Очередь восстановления конкретных объектов и план работ для бригад.

Методика ранжирует типы объектов (критерии K1'..K4'). Конкретный объект
относится к критерию по своей роли в сети и по тому, высокая ли у него
грузонапряжённость / трудоёмкость среди поражённых объектов направления
(«высокая» = не ниже медианы). Порог — допущение, согласуется с автором методики.

План: объекты в порядке очереди раздаются бригадам. Бригада берёт следующий
объект, когда освободится; учитывается переезд от предыдущего объекта
и боеспособность (после потерь производительность падает пропорционально).
Объекты, которые не успевают к директивному сроку, выносятся в «отложенные».
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any

from core.priority_method import FINAL_CRITERIA, Criterion

ROLE_TITLES: dict[str, str] = {"barrier": "барьерный", "node": "узловой", "pass": "проходной"}
QUEUE_STATUSES: frozenset[str] = frozenset({"damaged", "in_repair"})
_EARTH_RADIUS_KM: float = 6371.0


@dataclass
class Brigade:
    id: int
    name: str
    lat: float
    lng: float
    productivity: float  # чел·ч в сутки при 100 %
    strength: float = 100.0  # боеспособность, %
    speed_kmh: float = 30.0
    free_at: float = field(default=0.0, init=False)
    tasks: list[dict[str, Any]] = field(default_factory=list, init=False)

    @property
    def effective_productivity(self) -> float:
        return self.productivity * self.strength / 100.0

    @property
    def active(self) -> bool:
        return self.strength > 0 and self.productivity > 0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, a)))


def _is_high(value: float, median: float) -> bool:
    return value >= median


def classify(
    obj: dict[str, Any],
    criterion_places: dict[str, int],
    cargo_median: float,
    labor_median: float,
) -> tuple[int, str]:
    """Класс объекта (меньше — раньше) и пояснение. Места 1..4 — из методики."""
    role: str = obj["role"]
    high_cargo: bool = _is_high(obj["cargo"], cargo_median)
    high_labor: bool = _is_high(obj["labor"], labor_median)

    matched: list[Criterion] = [
        criterion
        for criterion in FINAL_CRITERIA
        if criterion.role == role
        and ((criterion.feature == "cargo" and high_cargo) or (criterion.feature == "labor" and high_labor))
    ]
    if matched:
        best: Criterion = min(matched, key=lambda criterion: criterion_places[criterion.key])
        place: int = criterion_places[best.key]
        return place, f"{best.title} ({best.key}', место {place} по методике)"

    lowest: int = max(criterion_places.values())
    if role in ("barrier", "node"):
        return lowest + 1, f"{ROLE_TITLES[role].capitalize()} объект без высоких показателей"
    return lowest + 2, "Проходной объект — восстанавливается после барьерных и узловых"


def rank_objects(objects: list[dict[str, Any]], criterion_places: dict[str, int]) -> dict[str, Any]:
    """Очередь поражённых объектов без привязки к бригадам."""
    damaged: list[dict[str, Any]] = [o for o in objects if o["status"] in QUEUE_STATUSES]
    if not damaged:
        return {"queue": [], "cargo_median": 0.0, "labor_median": 0.0}

    cargo_median: float = statistics.median(o["cargo"] for o in damaged)
    labor_median: float = statistics.median(o["labor"] for o in damaged)

    ranked: list[dict[str, Any]] = []
    for obj in damaged:
        klass, reason = classify(obj, criterion_places, cargo_median, labor_median)
        ranked.append({**obj, "klass": klass, "reason": reason})
    # внутри класса: больше грузопоток — раньше; дольше работы — раньше начинать
    ranked.sort(key=lambda o: (o["klass"], -o["cargo"], -o["labor"], o["name"]))
    for position, obj in enumerate(ranked, start=1):
        obj["position"] = position
    return {"queue": ranked, "cargo_median": cargo_median, "labor_median": labor_median}


def build_plan(
    objects: list[dict[str, Any]],
    criterion_places: dict[str, int],
    brigades: list[Brigade],
    deadline_days: float,
) -> dict[str, Any]:
    """Очередь + распределение по бригадам с переездами, потерями и директивным сроком."""
    if deadline_days <= 0:
        raise ValueError("Директивный срок должен быть больше нуля")

    ranking: dict[str, Any] = rank_objects(objects, criterion_places)
    queue: list[dict[str, Any]] = ranking["queue"]
    active: list[Brigade] = [b for b in brigades if b.active]

    result: dict[str, Any] = {
        "queue": queue,
        "deadline_days": deadline_days,
        "cargo_median": ranking["cargo_median"],
        "labor_median": ranking["labor_median"],
        "brigades": [],
        "deferred": [],
        "opening_days": 0.0,
        "feasible": True,
        "total_strength": sum(b.strength for b in brigades) / len(brigades) if brigades else 0.0,
    }
    if not queue:
        return result
    if not active:
        for obj in queue:
            obj.update(brigade_id=None, brigade=None, in_time=False, deferred=True)
        result.update(deferred=queue, feasible=False, opening_days=math.inf)
        result["brigades"] = [_brigade_report(b) for b in brigades]
        return result

    for brigade in active:
        brigade.free_at = 0.0
        brigade.tasks = []

    positions: dict[int, tuple[float, float]] = {b.id: (b.lat, b.lng) for b in active}
    for obj in queue:
        # бригада, которая закончит этот объект раньше всех
        best: Brigade | None = None
        best_plan: dict[str, float] | None = None
        for brigade in active:
            from_lat, from_lng = positions[brigade.id]
            distance: float = haversine_km(from_lat, from_lng, obj["lat"], obj["lng"])
            travel: float = distance / brigade.speed_kmh / 24.0
            work: float = obj["labor"] / brigade.effective_productivity
            start: float = brigade.free_at + travel
            finish: float = start + work
            if best_plan is None or finish < best_plan["finish"]:
                best = brigade
                best_plan = {"distance": distance, "travel": travel, "work": work, "start": start, "finish": finish}
        assert best is not None and best_plan is not None
        best.free_at = best_plan["finish"]
        positions[best.id] = (obj["lat"], obj["lng"])
        in_time: bool = best_plan["finish"] <= deadline_days
        obj.update(
            brigade_id=best.id,
            brigade=best.name,
            distance_km=best_plan["distance"],
            travel_days=best_plan["travel"],
            work_days=best_plan["work"],
            start_days=best_plan["start"],
            finish_days=best_plan["finish"],
            in_time=in_time,
            deferred=not in_time,
        )
        best.tasks.append(obj)

    planned: list[dict[str, Any]] = [o for o in queue if o["in_time"]]
    result["deferred"] = [o for o in queue if not o["in_time"]]
    result["opening_days"] = max(o["finish_days"] for o in queue)
    result["planned_opening_days"] = max((o["finish_days"] for o in planned), default=0.0)
    result["feasible"] = not result["deferred"]
    result["brigades"] = [_brigade_report(b) for b in brigades]
    return result


def _brigade_report(brigade: Brigade) -> dict[str, Any]:
    return {
        "id": brigade.id,
        "name": brigade.name,
        "lat": brigade.lat,
        "lng": brigade.lng,
        "strength": brigade.strength,
        "productivity": brigade.productivity,
        "effective_productivity": brigade.effective_productivity,
        "speed_kmh": brigade.speed_kmh,
        "active": brigade.active,
        "tasks": [
            {
                "id": t["id"],
                "name": t["name"],
                "position": t["position"],
                "lat": t["lat"],
                "lng": t["lng"],
                "distance_km": t["distance_km"],
                "start_days": t["start_days"],
                "finish_days": t["finish_days"],
                "in_time": t["in_time"],
                "reason": t["reason"],
            }
            for t in brigade.tasks
        ],
    }


def brigades_from_rows(rows: list[dict[str, Any]]) -> list[Brigade]:
    return [
        Brigade(
            id=int(r["id"]),
            name=str(r["name"]),
            lat=float(r["lat"]),
            lng=float(r["lng"]),
            productivity=float(r["productivity"]),
            strength=float(r.get("strength", 100)),
            speed_kmh=float(r.get("speed_kmh", 30)),
        )
        for r in rows
    ]
