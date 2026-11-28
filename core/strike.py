"""
Удар противника по зоне: объекты в круге поражаются, бригады теряют боеспособность.

Допущение: поражение равномерно по всему кругу (как в методике — степень разрушений
на всех объектах одинакова), потери бригад задаются в процентах от состава.
"""

from __future__ import annotations

from typing import Any

from core.ranking import haversine_km


def apply_strike(
    objects: list[dict[str, Any]],
    brigades: list[dict[str, Any]],
    lat: float,
    lng: float,
    radius_km: float,
    brigade_loss_percent: float,
    damage_objects: bool = True,
) -> dict[str, Any]:
    """Возвращает, что изменить: списки объектов и бригад в зоне с новыми значениями."""
    if radius_km <= 0:
        raise ValueError("Радиус зоны поражения должен быть больше нуля")
    if not 0 <= brigade_loss_percent <= 100:
        raise ValueError("Потери бригад задаются в процентах от 0 до 100")

    hit_objects: list[dict[str, Any]] = []
    for obj in objects:
        distance: float = haversine_km(lat, lng, obj["lat"], obj["lng"])
        if distance <= radius_km and damage_objects and obj["status"] in ("intact", "restored", "in_repair"):
            hit_objects.append({"id": obj["id"], "name": obj["name"], "distance_km": distance, "status": "damaged"})

    hit_brigades: list[dict[str, Any]] = []
    for brigade in brigades:
        distance = haversine_km(lat, lng, brigade["lat"], brigade["lng"])
        if distance <= radius_km and brigade_loss_percent > 0:
            new_strength: float = max(0.0, float(brigade["strength"]) - brigade_loss_percent)
            hit_brigades.append({
                "id": brigade["id"], "name": brigade["name"], "distance_km": distance,
                "strength_before": float(brigade["strength"]), "strength": new_strength,
            })

    return {"lat": lat, "lng": lng, "radius_km": radius_km, "objects": hit_objects, "brigades": hit_brigades}
