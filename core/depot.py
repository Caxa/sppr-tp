"""
Связка очереди восстановления с методикой размещения складов СВМК (гл. 2.2).

Источник методики: Горюхов В. А. Метод определения местоположения базы хранения строительных
материалов в логистической системе обеспечения технического прикрытия объектов железных дорог //
Грузовик. 2018. № 5. С. 26–28.

Расчёт самих точек M1/M2/M3 и области рациональных решений — в depot_geometry.py
и depot_formulas.py (взяты из программы «ТП-Логистика» без изменений).
Здесь только подготовка объектов:
  • Q_max = 0 → оценивается пропорционально трудоёмкости (1 т на 10 чел·ч) — допущение;
  • k_во пустой → берётся из класса объекта по методике приоритета (1 — самый важный),
    так что prior = k_p / k_во больше у важных объектов и M3 сдвигается к ним.
"""

from __future__ import annotations

from typing import Any

from core.depot_formulas import check_group_coverage, enrich_objects_with_derived_weights
from core.depot_geometry import run_optimization
from core.ranking import classify, rank_objects

LABOR_PER_TON: float = 10.0


def prepare_for_depot(objects: list[dict[str, Any]], criterion_places: dict[str, int]) -> list[dict[str, Any]]:
    """Объекты с заполненными q_max и k_vo для формул 2.8–2.14."""
    if not objects:
        return []
    # важность считаем по всем объектам направления (планирование складов — мирное время)
    as_damaged: list[dict[str, Any]] = [{**o, "status": "damaged"} for o in objects]
    ranking: dict[str, Any] = rank_objects(as_damaged, criterion_places)
    klass_by_id: dict[int, int] = {o["id"]: o["klass"] for o in ranking["queue"]}

    prepared: list[dict[str, Any]] = []
    for obj in objects:
        q_max: float = float(obj.get("q_max") or 0) or float(obj["labor"]) / LABOR_PER_TON
        k_vo: float = float(obj.get("k_vo") or 0) or float(klass_by_id.get(obj["id"], 1))
        prepared.append({**obj, "q_max": q_max, "k_vo": k_vo, "klass": klass_by_id.get(obj["id"])})
    return prepared


def depot_calculation(
    objects: list[dict[str, Any]], criterion_places: dict[str, int], orr_shape: str = "polygon"
) -> dict[str, Any]:
    prepared: list[dict[str, Any]] = prepare_for_depot(objects, criterion_places)
    if not prepared:
        raise ValueError("Нет объектов для расчёта — добавьте хотя бы один объект")
    enriched: list[dict[str, Any]] = enrich_objects_with_derived_weights(prepared)
    result: dict[str, Any] = run_optimization(enriched, orr_shape=orr_shape)
    result["objects"] = [
        {
            "id": o["id"],
            "name": o["name"],
            "q_max": o["q_max"],
            "q_rv": o["q_rv"],
            "k_vo": o["k_vo"],
            "prior": o["prior"],
            "klass": o.get("klass"),
        }
        for o in enriched
    ]
    return result


def depot_coverage(
    objects: list[dict[str, Any]], criterion_places: dict[str, int], lat: float, lng: float, speed_kmh: float
) -> dict[str, Any]:
    prepared: list[dict[str, Any]] = prepare_for_depot(objects, criterion_places)
    return check_group_coverage(prepared, candidate_lat=lat, candidate_lng=lng, speed_kmh=speed_kmh)


__all__ = ["prepare_for_depot", "depot_calculation", "depot_coverage", "classify"]
