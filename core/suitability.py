"""
Гибридный гравитационно-растровый метод обоснования размещения складов СВМК (СВМ-2, ред. v7).

Блоки метода:
  1. Ω — окружность по трём центрам тяжести M1, M2, M3 (формула (1)); расчёт только внутри неё.
  2. Объектная сетка S_об: дороги (+40 / +15), объекты ТП (до +20, затухание к L0, формула (13)),
     ПОО (−50 / −20 / −10), зоны риска (−30…−50); однотипные влияния — по максимуму модуля,
     сумма с насыщением (15).
  3. Рельефная сетка S_рел: уклон 0–3° → +10; маска абсолютных ограничений: уклон > 10°,
     вода, болота и поймы, охранные зоны, зона сплошного заражения, зоны исключения оператора.
  4. Растительная сетка S_раст: густой лес = маскировка +10 и подготовка −15 (хранятся раздельно).
  5. S = clip(S_об + S_рел + S_раст, S_min, S_max)                                   (2)
     K_тер = I_Ω · I_доп · [K_min + (K_max − K_min)(S − S_min)/(S_max − S_min)]      (3)
  6. G = Σ w_k / (d_k + ε)  (4);  SSI = G · K_тер  (5);
     кандидат сохраняется, если T_факт,i ≤ T_пл,i для всех объектов (6) — время по дорожной сети.

Параметры, которых в статье нет (настраиваемые допущения): S_min/S_max, K_min, доля площади
ячейки для воды/болота/охранной зоны, время погрузки-разгрузки, минимальный радиус Ω.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from shapely import STRtree
from shapely import transform as shapely_transform
from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from core.roads import RoadGraph, delivery_route
from map_server.terrain import TerrainStore, lonlat_to_pixel, meters_per_pixel

KM_PER_DEG_LAT: float = 110.574
KM_PER_DEG_LNG_EQ: float = 111.320


@dataclass
class SuitabilityParams:
    step_km: float | None = None        # шаг сетки; None — авто: R_Ω / 8 в пределах 0,25…2 км
    min_radius_km: float = 3.0          # минимальный радиус Ω, если M1–M3 почти совпали
    max_cells_side: int = 60
    weights: tuple[float, float, float] = (1.0, 1.0, 1.0)   # w_k для M1, M2, M3
    epsilon_km: float = 0.5
    # нормирование (2)–(3)
    s_min: float = -50.0
    s_max: float = 70.0
    k_min: float = 0.1
    k_max: float = 1.0
    s_ob_min: float = -50.0
    s_ob_max: float = 60.0
    # рельеф и гидрография
    slope_exclude_deg: float = 10.0
    slope_bonus_deg: float = 3.0
    slope_bonus: float = 10.0
    area_exclude_fraction: float = 0.3
    # растительность
    forest_fraction: float = 0.5
    forest_mask_bonus: float = 10.0
    forest_prep_penalty: float = 15.0
    # объектные факторы
    road_bonus: float = 40.0
    road_near_bonus: float = 15.0
    road_near_km: float = 2.0
    object_bonus: float = 20.0
    hazard_penalty: tuple[float, float, float] = (50.0, 20.0, 10.0)
    hazard_rings_km: tuple[float, float] = (5.0, 10.0)
    risk_penalty_default: float = 40.0
    pipeline_penalty: float = 10.0
    # доставка
    speed_kmh: float = 40.0
    k_z: float = 1.075
    load_hours: float = 1.0
    detour_factor: float = 1.3
    # кандидаты
    candidates_checked: int = 40
    candidates_returned: int = 10
    group_side: int = 1                 # 1 — одна ячейка; 2 — площадка 2×2 смежные ячейки


@dataclass
class ManualZone:
    kind: str                     # exclusion | penalty | bonus | forest
    geometry: BaseGeometry        # lng/lat
    value: float = 0.0
    name: str = ""


@dataclass
class HazardSite:
    name: str
    lat: float
    lng: float
    exclusion_km: float = 0.0     # красный радиус: ни людей, ни складов (0 — только штраф)
    kind: str = "hazard"


@dataclass
class Grid:
    center_lat: float
    center_lng: float
    radius_km: float
    step_km: float
    south: float = field(init=False)
    west: float = field(init=False)
    north: float = field(init=False)
    east: float = field(init=False)
    rows: int = field(init=False)
    cols: int = field(init=False)
    dlat: float = field(init=False)
    dlng: float = field(init=False)

    def __post_init__(self) -> None:
        self.dlat = self.step_km / KM_PER_DEG_LAT
        self.dlng = self.step_km / (KM_PER_DEG_LNG_EQ * math.cos(math.radians(self.center_lat)))
        half: int = int(math.ceil(self.radius_km / self.step_km))
        self.rows = self.cols = 2 * half
        self.south = self.center_lat - half * self.dlat
        self.north = self.center_lat + half * self.dlat
        self.west = self.center_lng - half * self.dlng
        self.east = self.center_lng + half * self.dlng

    def data_bbox(self, margin_km: float) -> tuple[float, float, float, float]:
        """Рамка для загрузки местности: сетка + запас на радиусы влияния."""
        mlat: float = margin_km / KM_PER_DEG_LAT
        mlng: float = margin_km / (KM_PER_DEG_LNG_EQ * math.cos(math.radians(self.center_lat)))
        return self.south - mlat, self.west - mlng, self.north + mlat, self.east + mlng


def _to_km(lat0: float):
    kx: float = KM_PER_DEG_LNG_EQ * math.cos(math.radians(lat0))
    return lambda lng, lat: (lng * kx, lat * KM_PER_DEG_LAT)


def _km(geometry: BaseGeometry, lat0: float) -> BaseGeometry:
    kx: float = KM_PER_DEG_LNG_EQ * math.cos(math.radians(lat0))
    return shapely_transform(geometry, lambda coords: coords * np.array([kx, KM_PER_DEG_LAT]))


def build_grid(circle: dict[str, float], params: SuitabilityParams) -> Grid:
    """Сетка по окружности Ω: circle = {lat, lng, radius_km} из расчёта M1–M3."""
    radius: float = max(float(circle["radius_km"]), params.min_radius_km)
    step: float = params.step_km if params.step_km else min(2.0, max(0.25, radius / 8.0))
    step = max(step, 2.0 * radius / params.max_cells_side)
    return Grid(float(circle["lat"]), float(circle["lng"]), radius, round(step, 3))


def _slope_raster(terrain: TerrainStore, grid: Grid, allow_online: bool) -> dict[str, Any] | None:
    """Крутизна склона по пикселям ЦМР; зум — по шагу сетки, при нехватке тайлов — грубее (до 8)."""
    preferred: int = 12 if grid.step_km < 0.8 else 11 if grid.step_km < 2.5 else 10 if grid.step_km < 6 else 9
    best: dict[str, Any] | None = None
    for zoom in range(preferred, 7, -1):
        block = terrain.elevation_block(grid.south, grid.west, grid.north, grid.east, zoom, allow_online)
        heights: np.ndarray = block["heights"]
        if np.isnan(heights).all():
            continue
        slope: np.ndarray = terrain.slope_degrees(np.nan_to_num(heights, nan=0.0), meters_per_pixel(grid.center_lat, zoom))
        slope[np.isnan(heights)] = np.nan
        candidate = {"slope": slope, "heights": heights, "origin": block["origin_px"], "zoom": zoom, "missing": block["missing"]}
        if block["missing"] == 0:
            return candidate
        if best is None or block["missing"] < best["missing"]:
            best = candidate
    return best


def _cell_slope(raster: dict[str, Any] | None, south: float, west: float, north: float, east: float) -> tuple[float | None, float | None]:
    if raster is None:
        return None, None
    ox, oy = raster["origin"]
    x0, y0 = lonlat_to_pixel(west, north, raster["zoom"])
    x1, y1 = lonlat_to_pixel(east, south, raster["zoom"])
    c0, c1 = int(x0 - ox), int(math.ceil(x1 - ox))
    r0, r1 = int(y0 - oy), int(math.ceil(y1 - oy))
    slope: np.ndarray = raster["slope"][max(r0, 0):max(r1, r0 + 1), max(c0, 0):max(c1, c0 + 1)]
    heights: np.ndarray = raster["heights"][max(r0, 0):max(r1, r0 + 1), max(c0, 0):max(c1, c0 + 1)]
    if slope.size == 0 or np.isnan(slope).all():
        return None, None
    return float(np.nanmean(slope)), float(np.nanmean(heights))


class _FeatureIndex:
    """Пространственный индекс геометрий одного класса в километровых координатах."""

    def __init__(self, geometries: list[BaseGeometry], lat0: float) -> None:
        self.geoms: list[BaseGeometry] = [_km(g, lat0) for g in geometries if g is not None and not g.is_empty]
        self.tree: STRtree | None = STRtree(self.geoms) if self.geoms else None

    def coverage(self, cell: Polygon) -> float:
        if self.tree is None:
            return 0.0
        total: float = 0.0
        for index in self.tree.query(cell):
            geometry = self.geoms[index]
            if geometry.geom_type in ("Polygon", "MultiPolygon"):
                total += geometry.intersection(cell).area
        return min(1.0, total / cell.area) if cell.area > 0 else 0.0

    def nearest_distance(self, geometry: BaseGeometry, limit_km: float) -> float | None:
        if self.tree is None:
            return None
        index = self.tree.query_nearest(geometry, max_distance=limit_km, return_distance=False)
        if len(index) == 0:
            return None
        return float(min(self.geoms[i].distance(geometry) for i in index))

    def intersects(self, cell: Polygon, lines_only: bool = False) -> bool:
        if self.tree is None:
            return False
        for i in self.tree.query(cell):
            geometry = self.geoms[i]
            if lines_only and geometry.geom_type not in ("LineString", "MultiLineString"):
                continue
            if geometry.intersects(cell):
                return True
        return False


class _Scorer:
    """Блоки 2–5 для одной ячейки: объектная, рельефная и растительная сетки, K_тер (формулы (2)–(3))."""

    def __init__(
        self,
        lat0: float,
        objects: list[dict[str, Any]],
        hazards: list[HazardSite],
        manual_zones: list[ManualZone],
        osm_features: dict[str, list[dict[str, Any]]],
        raster: dict[str, Any] | None,
        params: SuitabilityParams,
    ) -> None:
        self.params = params
        self.raster = raster
        self.to_km = _to_km(lat0)
        to_km = self.to_km
        self.index: dict[str, _FeatureIndex] = {
            kind: _FeatureIndex([f["geometry"] for f in osm_features.get(kind, [])], lat0)
            for kind in ("water", "wetland", "protected", "forest", "road", "hazard")
        }
        self.manual_excl = _FeatureIndex([z.geometry for z in manual_zones if z.kind == "exclusion"], lat0)
        self.manual_forest = _FeatureIndex([z.geometry for z in manual_zones if z.kind == "forest"], lat0)
        self.manual_risk: list[tuple[BaseGeometry, float, str]] = [
            (_km(z.geometry, lat0), abs(z.value) or params.risk_penalty_default, z.name or "зона риска")
            for z in manual_zones if z.kind == "penalty"
        ]
        self.manual_bonus: list[tuple[BaseGeometry, float, str]] = [
            (_km(z.geometry, lat0), abs(z.value), z.name or "бонусная зона") for z in manual_zones if z.kind == "bonus"
        ]
        self.hazard_geoms: list[tuple[BaseGeometry, str, float]] = [
            (Point(*to_km(h.lng, h.lat)), h.name, h.exclusion_km) for h in hazards
        ] + [(g, "опасный объект (OSM)", 0.0) for g in self.index["hazard"].geoms]
        self.prior_max: float = max((float(o.get("prior") or 0) for o in objects), default=0.0) or 1.0
        self.object_pts: list[tuple[Point, dict[str, Any], float]] = [
            (Point(*to_km(o["lng"], o["lat"])), o, float(o.get("t_pd_hours") or 8) * params.speed_kmh) for o in objects
        ]

    def score(self, south: float, west: float, north: float, east: float) -> tuple[dict[str, Any], Point]:
        params, index, to_km = self.params, self.index, self.to_km
        clat: float = (south + north) / 2
        clng: float = (west + east) / 2
        center: Point = Point(*to_km(clng, clat))
        cell_km: Polygon = box(*to_km(west, south), *to_km(east, north))

        # --- блок 2: объектная сетка ---
        ob_parts: dict[str, float] = {}
        if index["road"].intersects(cell_km, lines_only=True):
            ob_parts["дорога с твёрдым покрытием в ячейке"] = params.road_bonus
        else:
            road_d = index["road"].nearest_distance(cell_km, params.road_near_km)
            if road_d is not None and road_d <= params.road_near_km:
                ob_parts[f"дорога в {road_d:.1f} км"] = params.road_near_bonus
        best_obj, best_obj_name = 0.0, ""
        for op, obj, l0 in self.object_pts:
            d: float = center.distance(op)
            if l0 > 0 and d <= l0:
                value: float = params.object_bonus * float(obj.get("prior") or 0) / self.prior_max * (1 - d / l0)
                if value > best_obj:
                    best_obj, best_obj_name = value, obj["name"]
        if best_obj > 0:
            ob_parts[f"близость к объекту ТП: {best_obj_name}"] = round(best_obj, 1)
        hazard_pen, hazard_src = 0.0, ""
        for geometry, name, _ in self.hazard_geoms:
            d = cell_km.distance(geometry)
            value = (
                params.hazard_penalty[0] if d <= 0
                else params.hazard_penalty[1] if d <= params.hazard_rings_km[0]
                else params.hazard_penalty[2] if d <= params.hazard_rings_km[1]
                else 0.0
            )
            if value > hazard_pen:
                hazard_pen, hazard_src = value, name
        if hazard_pen:
            ob_parts[f"ПОО: {hazard_src}"] = -hazard_pen
        risk, risk_name = 0.0, ""
        for geometry, value, name in self.manual_risk:
            if value > risk and geometry.intersects(cell_km):
                risk, risk_name = value, name
        if risk:
            ob_parts[risk_name] = -risk
        if index["protected"].intersects(cell_km, lines_only=True):
            ob_parts["магистральный трубопровод в ячейке"] = -params.pipeline_penalty
        for geometry, value, name in self.manual_bonus:
            if geometry.intersects(cell_km):
                ob_parts[name] = max(ob_parts.get(name, 0.0), value)
        s_ob: float = min(params.s_ob_max, max(params.s_ob_min, sum(ob_parts.values())))

        # --- блок 3: рельефная сетка и маска абсолютных ограничений ---
        exclusions: list[str] = []
        slope, height = _cell_slope(self.raster, south, west, north, east)
        s_rel: float = 0.0
        if slope is not None:
            if slope > params.slope_exclude_deg:
                exclusions.append(f"уклон {slope:.1f}° > {params.slope_exclude_deg:g}°")
            elif slope <= params.slope_bonus_deg:
                s_rel = params.slope_bonus
        water_frac: float = index["water"].coverage(cell_km)
        if water_frac >= params.area_exclude_fraction:
            exclusions.append(f"вода {water_frac * 100:.0f} % ячейки")
        wet_frac: float = index["wetland"].coverage(cell_km)
        if wet_frac >= params.area_exclude_fraction:
            exclusions.append(f"болото/пойма {wet_frac * 100:.0f} % ячейки")
        protected_frac: float = index["protected"].coverage(cell_km)
        if protected_frac >= params.area_exclude_fraction:
            exclusions.append(f"охранная зона {protected_frac * 100:.0f} % ячейки")
        if self.manual_excl.intersects(cell_km):
            exclusions.append("зона исключения (задана оператором)")
        for geometry, name, red_km in self.hazard_geoms:
            if red_km > 0 and cell_km.distance(geometry) <= red_km:
                exclusions.append(f"зона сплошного заражения: {name} (R = {red_km:g} км)")

        # --- блок 4: растительная сетка ---
        forest_frac: float = max(index["forest"].coverage(cell_km), self.manual_forest.coverage(cell_km))
        dense: bool = forest_frac >= params.forest_fraction
        veg_mask: float = params.forest_mask_bonus if dense else 0.0
        veg_prep: float = -params.forest_prep_penalty if dense else 0.0
        s_rast: float = veg_mask + veg_prep

        # --- блок 5: сведение и K_тер, формулы (2)–(3) ---
        s_sum: float = min(params.s_max, max(params.s_min, s_ob + s_rel + s_rast))
        allowed: bool = not exclusions
        k_ter: float = 0.0
        if allowed:
            k_ter = params.k_min + (params.k_max - params.k_min) * (s_sum - params.s_min) / (params.s_max - params.s_min)
        return {
            "lat": clat, "lng": clng, "bounds": [[south, west], [north, east]],
            "slope_deg": None if slope is None else round(slope, 2),
            "elevation_m": None if height is None else round(height, 1),
            "water": round(water_frac, 2), "wetland": round(wet_frac, 2), "forest": round(forest_frac, 2),
            "s_ob": round(s_ob, 1), "s_rel": round(s_rel, 1), "s_rast": round(s_rast, 1),
            "veg_mask": veg_mask, "veg_prep": veg_prep,
            "s_sum": round(s_sum, 1),
            "ob_parts": ob_parts,
            "exclusions": exclusions, "allowed": allowed,
            "k_ter": round(k_ter, 3),
        }, center


def split_objects(objects: list[dict[str, Any]], count: int) -> list[list[dict[str, Any]]]:
    """
    Разбиение объектов на группы обслуживания — по одной на склад (k-средних по координатам).
    Начальные центры — «самые удалённые друг от друга» объекты, поэтому результат детерминирован.
    В статье СВМ-2 число складов не задаётся — это допущение программы.
    """
    count = max(1, min(count, len(objects)))
    if count == 1:
        return [list(objects)]
    lat0: float = sum(o["lat"] for o in objects) / len(objects)
    kx: float = KM_PER_DEG_LNG_EQ * math.cos(math.radians(lat0))
    pts: np.ndarray = np.array([[o["lng"] * kx, o["lat"] * KM_PER_DEG_LAT] for o in objects])
    centres: list[int] = [int(np.argmax(np.linalg.norm(pts - pts.mean(axis=0), axis=1)))]
    while len(centres) < count:
        dist = np.min(np.linalg.norm(pts[:, None, :] - pts[centres][None, :, :], axis=2), axis=1)
        centres.append(int(np.argmax(dist)))
    centroids: np.ndarray = pts[centres].copy()
    labels: np.ndarray = np.zeros(len(objects), dtype=int)
    for _ in range(30):
        new_labels = np.argmin(np.linalg.norm(pts[:, None, :] - centroids[None, :, :], axis=2), axis=1)
        if np.array_equal(new_labels, labels) and _ > 0:
            break
        labels = new_labels
        for k in range(count):
            if np.any(labels == k):
                centroids[k] = pts[labels == k].mean(axis=0)
    groups = [[o for o, label in zip(objects, labels) if label == k] for k in range(count)]
    return [g for g in groups if g]


def evaluate_background(
    bounds: tuple[float, float, float, float],
    objects: list[dict[str, Any]],
    hazards: list[HazardSite],
    manual_zones: list[ManualZone],
    osm_features: dict[str, list[dict[str, Any]]],
    terrain: TerrainStore | None,
    params: SuitabilityParams = SuitabilityParams(),
    max_cells: int = 2000,
    allow_online: bool = False,
) -> dict[str, Any]:
    """
    Пригодность местности (K_тер) для всей видимой части карты — прямоугольная сетка без I_Ω.
    Это обзорный слой: G, SSI и условие доставки считаются только внутри окружностей Ω.
    """
    from types import SimpleNamespace

    south, west, north, east = bounds
    lat0: float = (south + north) / 2
    kx: float = KM_PER_DEG_LNG_EQ * math.cos(math.radians(lat0))
    height_km: float = (north - south) * KM_PER_DEG_LAT
    width_km: float = (east - west) * kx
    step: float = max(0.5, math.sqrt(max(width_km * height_km, 1e-6) / max_cells))
    rows: int = max(1, int(math.ceil(height_km / step)))
    cols: int = max(1, int(math.ceil(width_km / step)))
    dlat: float = step / KM_PER_DEG_LAT
    dlng: float = step / kx
    area = SimpleNamespace(south=south, west=west, north=south + rows * dlat, east=west + cols * dlng,
                           step_km=step, center_lat=lat0)
    raster = _slope_raster(terrain, area, allow_online) if terrain is not None else None
    scorer = _Scorer(lat0, objects, hazards, manual_zones, osm_features, raster, params)
    cells: list[dict[str, Any]] = []
    for row in range(rows):
        cell_south: float = south + row * dlat
        for col in range(cols):
            cell_west: float = west + col * dlng
            cell, _ = scorer.score(cell_south, cell_west, cell_south + dlat, cell_west + dlng)
            cells.append({"id": f"фон {row + 1}-{col + 1}", **cell})
    return {
        "cells": cells, "step_km": round(step, 2), "rows": rows, "cols": cols,
        "terrain_zoom": raster["zoom"] if raster else None,
        "terrain_missing_tiles": raster["missing"] if raster else None,
    }


def evaluate_grid(
    m_points: dict[str, tuple[float, float]],
    circle: dict[str, float],
    objects: list[dict[str, Any]],
    hazards: list[HazardSite],
    manual_zones: list[ManualZone],
    osm_features: dict[str, list[dict[str, Any]]],
    terrain: TerrainStore | None,
    params: SuitabilityParams = SuitabilityParams(),
    allow_online: bool = True,
) -> dict[str, Any]:
    """Полный расчёт. objects: id, name, lat, lng, prior, t_pd_hours."""
    m_list: list[tuple[float, float]] = [m_points["m1"], m_points["m2"], m_points["m3"]]
    grid: Grid = build_grid(circle, params)
    lat0: float = grid.center_lat
    to_km = _to_km(lat0)
    centre_km: Point = Point(*to_km(grid.center_lng, grid.center_lat))

    raster = _slope_raster(terrain, grid, allow_online) if terrain is not None else None
    scorer = _Scorer(lat0, objects, hazards, manual_zones, osm_features, raster, params)
    m_km: list[Point] = [Point(*to_km(lng, lat)) for lat, lng in m_list]
    eps: float = max(params.epsilon_km, grid.step_km)

    cells: list[dict[str, Any]] = []
    for row in range(grid.rows):
        south: float = grid.south + row * grid.dlat
        north: float = south + grid.dlat
        for col in range(grid.cols):
            west: float = grid.west + col * grid.dlng
            east: float = west + grid.dlng
            if Point(*to_km((west + east) / 2, (south + north) / 2)).distance(centre_km) > grid.radius_km:   # I_Ω = 0
                continue
            cell, center = scorer.score(south, west, north, east)

            # --- блок 6: G и SSI, формулы (4)–(5) ---
            distances: list[float] = [center.distance(mp) for mp in m_km]
            g: float = sum(w / (d + eps) for w, d in zip(params.weights, distances))
            cells.append({
                "id": f"{row + 1}-{col + 1}", "row": row, "col": col, **cell,
                "d_m": [round(d, 2) for d in distances],
                "g": g, "ssi": g * cell["k_ter"],
            })

    g_vals = [c["g"] for c in cells] or [0.0]
    g_min, g_max = min(g_vals), max(g_vals)
    ssi_max: float = max((c["ssi"] for c in cells), default=0.0)
    for c in cells:
        c["g_norm"] = round((c["g"] - g_min) / (g_max - g_min), 3) if g_max > g_min else 1.0
        c["ssi_norm"] = round(c["ssi"] / ssi_max, 3) if ssi_max > 0 else 0.0
        c["g"] = round(c["g"], 4)
        c["ssi"] = round(c["ssi"], 4)
        c["cls"] = "excluded" if not c["allowed"] else "good" if c["k_ter"] >= 0.6 else "medium" if c["k_ter"] >= 0.4 else "poor"

    # --- кандидаты и условие своевременной доставки (6) ---
    graph: RoadGraph | None = None
    road_geoms: list[BaseGeometry] = [f["geometry"] for f in osm_features.get("road", [])]
    if road_geoms:
        graph = RoadGraph(road_geoms)

    by_pos: dict[tuple[int, int], dict[str, Any]] = {(c["row"], c["col"]): c for c in cells}
    side: int = max(1, params.group_side)
    groups: list[dict[str, Any]] = []
    for c in cells:
        members = [by_pos.get((c["row"] + dr, c["col"] + dc)) for dr in range(side) for dc in range(side)]
        if any(m is None or not m["allowed"] for m in members):
            continue
        groups.append({
            "cells": [m["id"] for m in members],
            "lat": sum(m["lat"] for m in members) / len(members),
            "lng": sum(m["lng"] for m in members) / len(members),
            "bounds": [[min(m["bounds"][0][0] for m in members), min(m["bounds"][0][1] for m in members)],
                       [max(m["bounds"][1][0] for m in members), max(m["bounds"][1][1] for m in members)]],
            "ssi": sum(m["ssi"] for m in members) / len(members),
            "k_ter": round(sum(m["k_ter"] for m in members) / len(members), 3),
            "s_sum": round(sum(m["s_sum"] for m in members) / len(members), 1),
        })
    groups.sort(key=lambda gr: -gr["ssi"])

    def check_delivery(group: dict[str, Any], with_path: bool = False) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for obj in objects:
            route = delivery_route(graph, group["lat"], group["lng"], obj["lat"], obj["lng"],
                                   detour_factor=params.detour_factor, with_path=with_path)
            t_fact: float = params.k_z * route["distance_km"] / params.speed_kmh + params.load_hours
            t_plan: float = float(obj.get("t_pd_hours") or 8)
            rows.append({
                "object_id": obj["id"], "object": obj["name"],
                "distance_km": round(route["distance_km"], 1), "by_road": route["by_road"],
                "t_fact_hours": round(t_fact, 2), "t_plan_hours": t_plan, "ok": t_fact <= t_plan,
                "path": route["path"],
            })
        return rows

    candidates: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    for rank, group in enumerate(groups[: params.candidates_checked], start=1):
        delivery = check_delivery(group)
        late = [d["object"] for d in delivery if not d["ok"]]
        candidate = {
            **group, "rank": rank, "ssi": round(group["ssi"], 4),
            "ssi_norm": round(group["ssi"] / ssi_max, 3) if ssi_max > 0 else 0.0,
            "delivery": [{k: v for k, v in d.items() if k != "path"} for d in delivery],
            "delivery_ok": not late,
            "status": "подходит" if not late else "доставка не в срок: " + ", ".join(late),
            "t_max_hours": max((d["t_fact_hours"] for d in delivery), default=0.0),
        }
        if best is None and not late:
            best = candidate
        if len(candidates) < params.candidates_returned or candidate is best:
            candidates.append(candidate)
    routes: list[dict[str, Any]] = []
    if best is not None:
        routes = [{"object": d["object"], "by_road": d["by_road"], "path": d["path"]} for d in check_delivery(best, with_path=True)]

    reasons: dict[str, int] = {}
    for c in cells:
        for e in c["exclusions"]:
            key: str = e.split(" ")[0] if not e.startswith("зона") else " ".join(e.split(" ")[:2]).rstrip(":")
            reasons[key] = reasons.get(key, 0) + 1
    counts = {cls: sum(1 for c in cells if c["cls"] == cls) for cls in ("good", "medium", "poor", "excluded")}
    return {
        "circle": {"lat": grid.center_lat, "lng": grid.center_lng, "radius_km": grid.radius_km,
                   "radius_source_km": float(circle["radius_km"])},
        "grid": {
            "south": grid.south, "west": grid.west, "north": grid.north, "east": grid.east,
            "step_km": grid.step_km, "rows": grid.rows, "cols": grid.cols, "cells": len(cells),
            "terrain_zoom": raster["zoom"] if raster else None,
            "terrain_missing_tiles": raster["missing"] if raster else None,
        },
        "cells": cells,
        "candidates": candidates,
        "best": best,
        "best_routes": routes,
        "groups_total": len(groups),
        "counts": counts,
        "exclusion_reasons": reasons,
        "roads": {"nodes": graph.size if graph else 0},
        "osm_counts": {k: len(v) for k, v in osm_features.items()},
        "params": {
            "weights": list(params.weights), "s_min": params.s_min, "s_max": params.s_max,
            "k_min": params.k_min, "k_max": params.k_max, "epsilon_km": eps,
            "slope_exclude_deg": params.slope_exclude_deg, "speed_kmh": params.speed_kmh,
            "k_z": params.k_z, "load_hours": params.load_hours, "group_side": side,
        },
    }


CSV_HEADER: list[str] = [
    "ячейка", "широта", "долгота", "S_об", "S_рел", "S_раст", "S", "абс_ограничение", "K_тер",
    "d_M1_км", "d_M2_км", "d_M3_км", "G", "SSI", "уклон_град", "лес_доля", "статус", "причины",
]


def cells_to_csv_rows(result: dict[str, Any]) -> list[list[Any]]:
    """Атрибутивная таблица результата (раздел 7 статьи) для экспорта."""
    best_cells: set[str] = set(result["best"]["cells"]) if result.get("best") else set()
    candidate_status: dict[str, str] = {}
    for candidate in result.get("candidates", []):
        for cell_id in candidate["cells"]:
            candidate_status.setdefault(cell_id, f"кандидат №{candidate['rank']}: {candidate['status']}")
    rows: list[list[Any]] = []
    for c in sorted(result["cells"], key=lambda cell: -cell["ssi"]):
        if c["id"] in best_cells:
            status = "выбрана"
        elif not c["allowed"]:
            status = "исключена"
        else:
            status = candidate_status.get(c["id"], "допустима")
        rows.append([
            c["id"], round(c["lat"], 6), round(c["lng"], 6), c["s_ob"], c["s_rel"], c["s_rast"], c["s_sum"],
            0 if c["allowed"] else 1, c["k_ter"], *c["d_m"], c["g"], c["ssi"],
            "" if c["slope_deg"] is None else c["slope_deg"], c["forest"], status, "; ".join(c["exclusions"]),
        ])
    return rows
