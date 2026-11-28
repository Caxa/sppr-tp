"""Центры тяжести M1/M2/M3 и построение ОРР (треугольник или круг)."""

from __future__ import annotations

import math
from typing import Any

from shapely.affinity import scale
from shapely.geometry import LineString, Point, Polygon as ShapelyPolygon
from shapely.geometry.base import BaseGeometry

_DEGENERATE_RADIUS_DEG: float = 0.01
_CIRCLE_RESOLUTION: int = 64
_EARTH_RADIUS_KM: float = 6371.0
_ON_CIRCLE_EPS_DEG: float = 1e-9


def calculate_center(objects: list[dict[str, Any]], weight_key: str) -> tuple[float, float]:
    """Центр тяжести: lat/lng = Σ(w·coord)/Σw."""
    if not objects:
        raise ValueError("Список объектов пуст — расчет центра тяжести невозможен")

    total_weight: float = sum(float(obj[weight_key]) for obj in objects)
    if total_weight == 0:
        raise ValueError(f"Сумма весов по параметру '{weight_key}' равна нулю")

    weighted_lat: float = sum(float(obj[weight_key]) * float(obj["lat"]) for obj in objects) / total_weight
    weighted_lng: float = sum(float(obj[weight_key]) * float(obj["lng"]) for obj in objects) / total_weight

    return weighted_lat, weighted_lng


def calculate_m1(objects: list[dict[str, Any]]) -> tuple[float, float]:
    """M1 по Q_max."""
    return calculate_center(objects, "q_max")


def calculate_m2(objects: list[dict[str, Any]]) -> tuple[float, float]:
    """M2 по Q_рв."""
    return calculate_center(objects, "q_rv")


def calculate_m3(objects: list[dict[str, Any]]) -> tuple[float, float]:
    """M3 по приоритету."""
    return calculate_center(objects, "prior")


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Расстояние между точками, км."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, a)))


def _xy(point: tuple[float, float]) -> tuple[float, float]:
    """(lng, lat) для плоских расчётов."""
    return point[1], point[0]


def _dist2(ax: float, ay: float, bx: float, by: float) -> float:
    """Квадрат расстояния на плоскости lng/lat."""
    return (ax - bx) ** 2 + (ay - by) ** 2


def _diameter_circle(
    p: tuple[float, float],
    q: tuple[float, float],
) -> tuple[float, float, float]:
    """Окружность с диаметром PQ → (center_lat, center_lng, radius_deg)."""
    center_lat = (p[0] + q[0]) / 2.0
    center_lng = (p[1] + q[1]) / 2.0
    radius_deg = 0.5 * math.hypot(p[1] - q[1], p[0] - q[0])
    return center_lat, center_lng, max(radius_deg, _DEGENERATE_RADIUS_DEG)


def _circumcircle_raw(
    m1: tuple[float, float],
    m2: tuple[float, float],
    m3: tuple[float, float],
) -> tuple[float, float, float] | None:
    """Описанная окружность или None, если точки почти коллинеарны."""
    ax, ay = _xy(m1)
    bx, by = _xy(m2)
    cx, cy = _xy(m3)
    determinant: float = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    scale: float = max(
        _dist2(ax, ay, bx, by),
        _dist2(bx, by, cx, cy),
        _dist2(cx, cy, ax, ay),
        1e-24,
    )
    if abs(determinant) < 1e-12 * math.sqrt(scale):
        return None

    a2 = ax * ax + ay * ay
    b2 = bx * bx + by * by
    c2 = cx * cx + cy * cy
    center_lng = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / determinant
    center_lat = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / determinant
    radius_deg = math.hypot(ax - center_lng, ay - center_lat)
    if not math.isfinite(radius_deg) or radius_deg <= 0:
        return None
    return center_lat, center_lng, max(radius_deg, _DEGENERATE_RADIUS_DEG)


def min_enclosing_circle_from_points(
    m1: tuple[float, float],
    m2: tuple[float, float],
    m3: tuple[float, float],
) -> tuple[float, float, float]:
    """Минимальная окружность через M1, M2, M3."""
    pairs = ((m1, m2, m3), (m2, m3, m1), (m3, m1, m2))
    best: tuple[float, float, float] | None = None
    for p, q, other in pairs:
        center_lat, center_lng, radius_deg = _diameter_circle(p, q)
        ox, oy = _xy(other)
        if math.sqrt(_dist2(ox, oy, center_lng, center_lat)) <= radius_deg + _ON_CIRCLE_EPS_DEG:
            if best is None or radius_deg < best[2]:
                best = (center_lat, center_lng, radius_deg)

    if best is not None:
        return best

    circum = _circumcircle_raw(m1, m2, m3)
    if circum is not None:
        return circum

    center_lat = (m1[0] + m2[0] + m3[0]) / 3.0
    center_lng = (m1[1] + m2[1] + m3[1]) / 3.0
    radius_deg = max(
        math.hypot(m1[1] - center_lng, m1[0] - center_lat),
        math.hypot(m2[1] - center_lng, m2[0] - center_lat),
        math.hypot(m3[1] - center_lng, m3[0] - center_lat),
        _DEGENERATE_RADIUS_DEG,
    )
    return center_lat, center_lng, radius_deg


def circumcircle_from_points(
    m1: tuple[float, float],
    m2: tuple[float, float],
    m3: tuple[float, float],
) -> tuple[float, float, float]:
    """Алиас для min_enclosing_circle_from_points."""
    return min_enclosing_circle_from_points(m1, m2, m3)


def geodesic_disk_polygon(
    center_lat: float,
    center_lng: float,
    radius_km: float,
    quad_segs: int = _CIRCLE_RESOLUTION,
) -> tuple[BaseGeometry, float, float]:
    """Круг заданного радиуса (км) в координатах lng/lat."""
    safe_radius = max(radius_km, 0.05)
    lat_deg = safe_radius / 111.32
    cos_lat = math.cos(math.radians(center_lat))
    cos_lat = max(0.2, abs(cos_lat))
    lng_deg = safe_radius / (111.32 * cos_lat)
    unit: BaseGeometry = Point(center_lng, center_lat).buffer(1.0, quad_segs=quad_segs)
    disk: BaseGeometry = scale(unit, xfact=lng_deg, yfact=lat_deg, origin=(center_lng, center_lat))
    return disk, lat_deg, lng_deg


def calculate_rational_area(
    m1: tuple[float, float],
    m2: tuple[float, float],
    m3: tuple[float, float],
    orr_shape: str = "polygon",
) -> dict[str, Any]:
    """ОРР: polygon — треугольник M1–M2–M3; circle — охватывающая окружность."""
    shape = (orr_shape or "polygon").strip().lower()
    if shape not in {"circle", "polygon"}:
        raise ValueError("orr_shape должен быть 'circle' или 'polygon'")

    if shape == "circle":
        center_lat, center_lng, _radius_deg_planar = min_enclosing_circle_from_points(m1, m2, m3)
        radius_km = max(
            _haversine_km(center_lat, center_lng, m1[0], m1[1]),
            _haversine_km(center_lat, center_lng, m2[0], m2[1]),
            _haversine_km(center_lat, center_lng, m3[0], m3[1]),
            0.05,
        )
        disk, lat_deg, lng_deg = geodesic_disk_polygon(center_lat, center_lng, radius_km)
        polygon = [(lat, lng) for lng, lat in disk.exterior.coords]
        return {
            "orr_shape": "circle",
            "circle": {
                "lat": center_lat,
                "lng": center_lng,
                "radius_km": radius_km,
                "radius_deg": lat_deg,
                "radius_deg_lng": lng_deg,
            },
            "polygon": polygon,
        }

    coords = [(m1[1], m1[0]), (m2[1], m2[0]), (m3[1], m3[0])]
    triangle = ShapelyPolygon(coords)
    if (not triangle.is_valid) or triangle.is_empty or triangle.area < 1e-16:
        line = LineString(coords + [coords[0]])
        buffered: BaseGeometry = line.buffer(0.005, quad_segs=8)
        exterior = buffered.exterior.coords
        polygon = [(lat, lng) for lng, lat in exterior]
    else:
        polygon = [(m1[0], m1[1]), (m2[0], m2[1]), (m3[0], m3[1]), (m1[0], m1[1])]

    return {
        "orr_shape": "polygon",
        "circle": None,
        "polygon": polygon,
    }


def run_optimization(
    objects: list[dict[str, Any]],
    orr_shape: str = "polygon",
) -> dict[str, Any]:
    """Считает M1, M2, M3 и ОРР. Объекты уже с q_max, q_rv, prior."""
    m1_lat, m1_lng = calculate_m1(objects)
    m2_lat, m2_lng = calculate_m2(objects)
    m3_lat, m3_lng = calculate_m3(objects)

    area = calculate_rational_area(
        (m1_lat, m1_lng),
        (m2_lat, m2_lng),
        (m3_lat, m3_lng),
        orr_shape=orr_shape,
    )

    return {
        "m1": {"lat": m1_lat, "lng": m1_lng},
        "m2": {"lat": m2_lat, "lng": m2_lng},
        "m3": {"lat": m3_lat, "lng": m3_lng},
        "orr_shape": area["orr_shape"],
        "circle": area["circle"],
        "polygon": [{"lat": lat, "lng": lng} for lat, lng in area["polygon"]],
    }
