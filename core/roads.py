"""
Граф автодорог с твёрдым покрытием для проверки условия доставки (СВМ-2, формула (6) / (2.4)).

Вершины — узлы линий дорог (OSM: общие точки путей совпадают по координатам, поэтому
склейка — по округлению до 5 знаков, ≈ 1 м). Рёбра — сегменты, длина по гаверсинусу.
Кратчайшие пути считаются алгоритмом Дейкстры от каждого объекта ТП один раз; после этого
расстояние от любой ячейки-кандидата до объекта находится за одно обращение.

Подъезд от ячейки (объекта) до ближайшего узла сети считается по прямой.
"""

from __future__ import annotations

import heapq
import math
from typing import Any

import numpy as np
from shapely.geometry.base import BaseGeometry

_EARTH_RADIUS_KM: float = 6371.0
_ROUND: int = 5


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, a)))


def _lines(geometry: BaseGeometry) -> list[list[tuple[float, float]]]:
    if geometry.geom_type == "LineString":
        return [list(geometry.coords)]
    if geometry.geom_type == "MultiLineString":
        return [list(part.coords) for part in geometry.geoms]
    return []


class RoadGraph:
    def __init__(self, geometries: list[BaseGeometry]) -> None:
        index: dict[tuple[float, float], int] = {}
        coords: list[tuple[float, float]] = []  # (lat, lng)
        self.adjacency: list[list[tuple[int, float]]] = []

        def node(lng: float, lat: float) -> int:
            key = (round(lng, _ROUND), round(lat, _ROUND))
            found = index.get(key)
            if found is None:
                found = len(coords)
                index[key] = found
                coords.append((lat, lng))
                self.adjacency.append([])
            return found

        for geometry in geometries:
            for line in _lines(geometry):
                previous: int | None = None
                for point in line:
                    current: int = node(float(point[0]), float(point[1]))
                    if previous is not None and previous != current:
                        (lat1, lng1), (lat2, lng2) = coords[previous], coords[current]
                        length: float = haversine_km(lat1, lng1, lat2, lng2)
                        self.adjacency[previous].append((current, length))
                        self.adjacency[current].append((previous, length))
                    previous = current

        self.coords: np.ndarray = np.array(coords, dtype=np.float64).reshape(-1, 2)
        self._runs: dict[int, tuple[list[float], list[int]]] = {}

    @property
    def size(self) -> int:
        return len(self.adjacency)

    def nearest(self, lat: float, lng: float) -> tuple[int, float] | None:
        """Ближайший узел сети и расстояние до него по прямой, км."""
        if self.size == 0:
            return None
        kx: float = math.cos(math.radians(lat))
        d2: np.ndarray = (self.coords[:, 0] - lat) ** 2 + ((self.coords[:, 1] - lng) * kx) ** 2
        node: int = int(np.argmin(d2))
        return node, haversine_km(lat, lng, float(self.coords[node, 0]), float(self.coords[node, 1]))

    def shortest_from(self, source: int) -> tuple[list[float], list[int]]:
        """Дейкстра от узла: расстояния (км) и предшественники. Результат кэшируется."""
        cached = self._runs.get(source)
        if cached is not None:
            return cached
        distance: list[float] = [math.inf] * self.size
        previous: list[int] = [-1] * self.size
        distance[source] = 0.0
        heap: list[tuple[float, int]] = [(0.0, source)]
        adjacency = self.adjacency
        while heap:
            dist, node = heapq.heappop(heap)
            if dist > distance[node]:
                continue
            for neighbour, length in adjacency[node]:
                candidate: float = dist + length
                if candidate < distance[neighbour]:
                    distance[neighbour] = candidate
                    previous[neighbour] = node
                    heapq.heappush(heap, (candidate, neighbour))
        self._runs[source] = (distance, previous)
        return distance, previous

    def path(self, source: int, target: int) -> list[list[float]]:
        """Ломаная [[lat, lng], …] от target к source по дереву кратчайших путей source."""
        _, previous = self.shortest_from(source)
        points: list[list[float]] = []
        node: int = target
        guard: int = 0
        while node != -1 and guard <= self.size:
            points.append([float(self.coords[node, 0]), float(self.coords[node, 1])])
            if node == source:
                break
            node = previous[node]
            guard += 1
        return points


def delivery_route(
    graph: RoadGraph | None,
    from_lat: float,
    from_lng: float,
    to_lat: float,
    to_lng: float,
    detour_factor: float = 1.3,
    max_access_km: float = 15.0,
    with_path: bool = False,
) -> dict[str, Any]:
    """
    Длина маршрута склад → объект. По сети, если оба конца ближе max_access_km к дороге
    и связаны; иначе — прямая × detour_factor (помечается by_road=False).
    Дейкстра запускается от объекта (to), чтобы результат переиспользовался для всех ячеек.
    """
    straight: float = haversine_km(from_lat, from_lng, to_lat, to_lng)
    fallback: dict[str, Any] = {"distance_km": straight * detour_factor, "by_road": False, "path": []}
    if graph is None or graph.size == 0:
        return fallback
    start = graph.nearest(from_lat, from_lng)
    end = graph.nearest(to_lat, to_lng)
    if start is None or end is None or start[1] > max_access_km or end[1] > max_access_km:
        return fallback
    distance, _ = graph.shortest_from(end[0])
    network: float = distance[start[0]]
    if math.isinf(network):
        return fallback
    total: float = start[1] + network + end[1]
    path: list[list[float]] = []
    if with_path:
        path = [[from_lat, from_lng]] + graph.path(end[0], start[0]) + [[to_lat, to_lng]]
    return {"distance_km": total, "by_road": True, "path": path, "access_km": start[1] + end[1]}
