"""
Формулы методики: допустимая удалённость, Q_рв, приоритет.

Группирование объектов по территории здесь не делается — только проверка
критерия удалённости и расчёт весов для ОРР.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

_EARTH_RADIUS_KM: float = 6371.0


@dataclass(frozen=True)
class MethodologyConstants:
    # k_з — запас на задержки при доставке (справочно 1.075)
    k_z: float = 1.075


DEFAULT_CONSTANTS: MethodologyConstants = MethodologyConstants()


def calculate_allowed_distance(t_pd_hours: float, speed_kmh: float) -> float:
    """(2.2) L_д = T_пд * V, км."""
    return t_pd_hours * speed_kmh


def calculate_planned_delivery_time(
    l_d_km: float,
    speed_kmh: float,
    constants: MethodologyConstants = DEFAULT_CONSTANTS,
) -> float:
    """(2.3) T_пд = k_з * L / V, ч."""
    if speed_kmh == 0:
        raise ValueError("Скорость доставки не может быть равна нулю")
    return constants.k_z * l_d_km / speed_kmh


def check_delivery_time_constraint(t_fd_hours: float, t_pd_hours: float) -> bool:
    """(2.4) T_фд <= T_пд."""
    return t_fd_hours <= t_pd_hours


def calculate_coverage_probability(actual_distances_km: list[float], allowed_distance_km: float) -> float:
    """(2.5) доля объектов с L_ф <= L_д."""
    if not actual_distances_km:
        raise ValueError("Список фактических расстояний объектов пуст")
    covered_count: int = sum(1 for l_f in actual_distances_km if l_f <= allowed_distance_km)
    return covered_count / len(actual_distances_km)


def haversine_distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Расстояние по дуге большого круга, км (не по дороге)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def check_object_coverage(
    obj: dict[str, Any],
    candidate_lat: float,
    candidate_lng: float,
    speed_kmh: float,
    constants: MethodologyConstants = DEFAULT_CONSTANTS,
) -> dict[str, Any]:
    """Проверка (2.4) для одного объекта относительно точки склада."""
    t_pd_hours: float = float(obj["t_pd_hours"])
    l_d_km: float = calculate_allowed_distance(t_pd_hours=t_pd_hours, speed_kmh=speed_kmh)
    l_f_km: float = haversine_distance_km(float(obj["lat"]), float(obj["lng"]), candidate_lat, candidate_lng)
    t_fd_hours: float = calculate_planned_delivery_time(
        l_d_km=l_f_km, speed_kmh=speed_kmh, constants=constants
    )
    ok: bool = check_delivery_time_constraint(t_fd_hours=t_fd_hours, t_pd_hours=t_pd_hours)
    return {
        "l_f_km": l_f_km,
        "l_d_km": l_d_km,
        "t_fd_hours": t_fd_hours,
        "t_pd_hours": t_pd_hours,
        "ok": ok,
    }


def check_group_coverage(
    objects: list[dict[str, Any]],
    candidate_lat: float,
    candidate_lng: float,
    speed_kmh: float,
    constants: MethodologyConstants = DEFAULT_CONSTANTS,
) -> dict[str, Any]:
    """Проверка удалённости для набора объектов."""
    if not objects:
        raise ValueError("Список объектов пуст — проверка допустимой удаленности невозможна")

    per_object_results: list[dict[str, Any]] = []
    ok_count = 0
    for obj in objects:
        coverage: dict[str, Any] = check_object_coverage(
            obj, candidate_lat, candidate_lng, speed_kmh, constants
        )
        if coverage["ok"]:
            ok_count += 1
        per_object_results.append({"id": obj.get("id"), "name": obj.get("name"), **coverage})

    return {
        "objects": per_object_results,
        "coverage_probability": ok_count / len(objects),
    }


def calculate_single_strike_probability(p_delivery: float, p_damage: float) -> float:
    """(2.8) P_п^I = P_дос * P_п."""
    return p_delivery * p_damage


def calculate_destruction_probability(p_single_strike: float, strikes_count: int) -> float:
    """(2.9) P_р = 1 - (1 - P_п^I)^a."""
    if strikes_count < 0:
        raise ValueError("Количество ударов не может быть отрицательным")
    return 1 - (1 - p_single_strike) ** strikes_count


def calculate_probabilistic_volume(q_max: float, p_destruction: float) -> float:
    """(2.10) Q_рв = Q_max * P_р."""
    return q_max * p_destruction


def calculate_kp(cargo_flow_values: list[float]) -> float:
    """(2.14) k_p = Г_max / Г_min. Нулевые Q_рв в Г_min не учитываются."""
    if not cargo_flow_values:
        raise ValueError("Список величин грузопотока пуст")

    positive_values: list[float] = [value for value in cargo_flow_values if value > 0]
    if not positive_values:
        raise ValueError(
            "Все объекты группы имеют нулевой грузопоток (Q_рв = 0) — k_p не определен"
        )

    return max(cargo_flow_values) / min(positive_values)


def calculate_priority(k_p: float, k_vo_i: float) -> float:
    """(2.13) prior = k_p / k_во."""
    if k_vo_i == 0:
        raise ValueError("Коэффициент важности объекта не может быть равен нулю")
    return k_p / k_vo_i


def enrich_objects_with_derived_weights(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Добавляет q_rv и prior. k_p считается по всему списку как по одной группе."""
    if not objects:
        return []

    enriched: list[dict[str, Any]] = []
    q_rv_values: list[float] = []

    for obj in objects:
        p_single_strike: float = calculate_single_strike_probability(
            p_delivery=float(obj["p_delivery"]),
            p_damage=float(obj["p_damage"]),
        )
        p_destruction: float = calculate_destruction_probability(
            p_single_strike=p_single_strike,
            strikes_count=int(obj["strikes_count"]),
        )
        q_rv: float = calculate_probabilistic_volume(
            q_max=float(obj["q_max"]),
            p_destruction=p_destruction,
        )
        q_rv_values.append(q_rv)
        enriched.append({**obj, "q_rv": q_rv})

    k_p: float = calculate_kp(q_rv_values)
    for obj in enriched:
        obj["prior"] = calculate_priority(k_p=k_p, k_vo_i=float(obj["k_vo"]))

    return enriched
