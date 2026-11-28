"""
База местности: вода, болота, лес, дороги с твёрдым покрытием, охранные и опасные объекты.

Источник — OpenStreetMap через Overpass API. Ответ на прямоугольник кэшируется в
data/osm_features.db (SQLite, JSON-геометрии), так что район, загруженный однажды,
дальше используется без сети. Геометрии приводятся к shapely в координатах lng/lat.

Классы факторов по методике СВМ-2:
  water     — водные преграды (исключение);
  wetland   — болота, заболоченные территории (исключение);
  protected — водоохранные/охранные зоны, трубопроводы (исключение);
  forest    — лес (двойственный фактор: +10 маскировка, −15 инженерная сложность);
  road      — автодороги с твёрдым покрытием (бонус +40 / +15 до 2 км);
  hazard    — потенциально опасные объекты из OSM (химические, плотины, АЭС) — штраф.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from shapely.geometry import LineString, MultiPolygon, Polygon, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

OSM_DB_PATH: Path = Path("data/osm_features.db")
OVERPASS_URLS: tuple[str, ...] = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
_USER_AGENT: str = "TP-SPPR/1.0 (diploma project; terrain suitability)"
_TIMEOUT: float = 120.0

FEATURE_KINDS: tuple[str, ...] = ("water", "wetland", "protected", "forest", "road", "hazard")

_QUERY: str = """
[out:json][timeout:90];
(
  way["natural"="water"]({bbox});
  relation["natural"="water"]({bbox});
  way["waterway"="riverbank"]({bbox});
  way["landuse"="reservoir"]({bbox});
  way["natural"="wetland"]({bbox});
  relation["natural"="wetland"]({bbox});
  way["landuse"~"^(forest|wood)$"]({bbox});
  way["natural"="wood"]({bbox});
  relation["landuse"="forest"]({bbox});
  relation["natural"="wood"]({bbox});
  way["highway"~"^(motorway|trunk|primary|secondary|tertiary)$"]({bbox});
  way["man_made"="pipeline"]({bbox});
  way["boundary"="protected_area"]({bbox});
  relation["boundary"="protected_area"]({bbox});
  way["landuse"="industrial"]["industrial"~"chemical|oil|gas|refinery"]({bbox});
  node["man_made"="works"]["industrial"~"chemical|oil|gas|refinery"]({bbox});
  way["waterway"="dam"]({bbox});
  way["man_made"="dam"]({bbox});
  way["power"="plant"]["plant:source"="nuclear"]({bbox});
  relation["power"="plant"]["plant:source"="nuclear"]({bbox});
);
out tags geom;
"""


def classify(tags: dict[str, str]) -> str | None:
    if tags.get("natural") == "water" or tags.get("waterway") == "riverbank" or tags.get("landuse") == "reservoir":
        return "water"
    if tags.get("natural") == "wetland":
        return "wetland"
    if tags.get("landuse") in ("forest", "wood") or tags.get("natural") == "wood":
        return "forest"
    if tags.get("highway"):
        return "road"
    if tags.get("man_made") == "pipeline" or tags.get("boundary") == "protected_area":
        return "protected"
    if (
        tags.get("industrial")
        or tags.get("waterway") == "dam"
        or tags.get("man_made") == "dam"
        or tags.get("plant:source") == "nuclear"
    ):
        return "hazard"
    return None


def _element_geometry(element: dict[str, Any]) -> BaseGeometry | None:
    etype: str = element.get("type", "")
    if etype == "node":
        return shape({"type": "Point", "coordinates": [element["lon"], element["lat"]]})
    if etype == "way":
        coords: list[tuple[float, float]] = [(p["lon"], p["lat"]) for p in element.get("geometry", [])]
        if len(coords) < 2:
            return None
        if coords[0] == coords[-1] and len(coords) >= 4 and not element.get("tags", {}).get("highway"):
            polygon = Polygon(coords)
            return polygon if polygon.is_valid else polygon.buffer(0)
        return LineString(coords)
    if etype == "relation":
        rings: list[Polygon] = []
        for member in element.get("members", []):
            coords = [(p["lon"], p["lat"]) for p in member.get("geometry", [])]
            if member.get("role") == "outer" and len(coords) >= 4:
                if coords[0] != coords[-1]:
                    coords.append(coords[0])
                polygon = Polygon(coords)
                rings.append(polygon if polygon.is_valid else polygon.buffer(0))
        if not rings:
            return None
        return unary_union(rings)
    return None


class OSMFeatureStore:
    def __init__(self, path: Path = OSM_DB_PATH) -> None:
        self.path: Path = path
        self._lock = threading.Lock()
        self._ready: bool = False

    def _ensure(self) -> None:
        if self._ready:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
        try:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS regions (
                    key TEXT PRIMARY KEY, south REAL, west REAL, north REAL, east REAL,
                    fetched_at TEXT NOT NULL DEFAULT (datetime('now')), elements INTEGER
                );
                CREATE TABLE IF NOT EXISTS features (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, region TEXT NOT NULL REFERENCES regions(key),
                    kind TEXT NOT NULL, name TEXT, tags TEXT, geojson TEXT NOT NULL,
                    minlat REAL, minlng REAL, maxlat REAL, maxlng REAL
                );
                CREATE INDEX IF NOT EXISTS features_bbox ON features (kind, minlat, maxlat, minlng, maxlng);
                """
            )
            connection.commit()
        finally:
            connection.close()
        self._ready = True

    @staticmethod
    def _region_key(south: float, west: float, north: float, east: float) -> str:
        raw: str = f"{south:.3f},{west:.3f},{north:.3f},{east:.3f}"
        return hashlib.sha1(raw.encode()).hexdigest()[:16]

    def covered(self, south: float, west: float, north: float, east: float) -> bool:
        """Есть ли в кэше регион, целиком накрывающий прямоугольник."""
        if not self.path.exists():
            return False
        connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
        try:
            row = connection.execute(
                "SELECT 1 FROM regions WHERE south <= ? AND west <= ? AND north >= ? AND east >= ? LIMIT 1",
                (south + 1e-9, west + 1e-9, north - 1e-9, east - 1e-9),
            ).fetchone()
        finally:
            connection.close()
        return row is not None

    def fetch_region(self, south: float, west: float, north: float, east: float) -> dict[str, Any]:
        """Загружает район из Overpass и кладёт в кэш. Возвращает сводку."""
        self._ensure()
        bbox: str = f"{south},{west},{north},{east}"
        query: str = _QUERY.format(bbox=bbox)
        payload: dict[str, Any] | None = None
        last_error: str = ""
        for url in OVERPASS_URLS * 2:  # два круга по зеркалам: ответы большие, соединение иногда рвётся
            request = urllib.request.Request(
                url,
                data=urllib.parse.urlencode({"data": query}).encode(),
                headers={"User-Agent": _USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
                    payload = json.loads(response.read())
                break
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as error:
                last_error = str(error)
        if payload is None:
            raise RuntimeError(f"Overpass недоступен: {last_error}")

        key: str = self._region_key(south, west, north, east)
        counts: dict[str, int] = {kind: 0 for kind in FEATURE_KINDS}
        rows: list[tuple[Any, ...]] = []
        for element in payload.get("elements", []):
            tags: dict[str, str] = element.get("tags", {})
            kind: str | None = classify(tags)
            if kind is None:
                continue
            geometry: BaseGeometry | None = _element_geometry(element)
            if geometry is None or geometry.is_empty:
                continue
            minlng, minlat, maxlng, maxlat = geometry.bounds
            rows.append((
                key, kind, tags.get("name"), json.dumps(tags, ensure_ascii=False),
                json.dumps(geometry.__geo_interface__), minlat, minlng, maxlat, maxlng,
            ))
            counts[kind] += 1

        with self._lock:
            connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
            try:
                connection.execute("DELETE FROM features WHERE region = ?", (key,))
                connection.execute(
                    "INSERT OR REPLACE INTO regions (key, south, west, north, east, elements) VALUES (?, ?, ?, ?, ?, ?)",
                    (key, south, west, north, east, len(rows)),
                )
                connection.executemany(
                    "INSERT INTO features (region, kind, name, tags, geojson, minlat, minlng, maxlat, maxlng) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                connection.commit()
            finally:
                connection.close()
        return {"region": key, "elements": len(rows), "counts": counts}

    def features_in(self, south: float, west: float, north: float, east: float) -> dict[str, list[dict[str, Any]]]:
        """Объекты из кэша, пересекающие прямоугольник, по классам."""
        result: dict[str, list[dict[str, Any]]] = {kind: [] for kind in FEATURE_KINDS}
        if not self.path.exists():
            return result
        connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                "SELECT kind, name, tags, geojson FROM features "
                "WHERE maxlat >= ? AND minlat <= ? AND maxlng >= ? AND minlng <= ?",
                (south, north, west, east),
            ).fetchall()
        finally:
            connection.close()
        seen: set[str] = set()
        for row in rows:
            geojson: str = row["geojson"]
            digest: str = hashlib.sha1(geojson.encode()).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            result[row["kind"]].append({
                "name": row["name"],
                "tags": json.loads(row["tags"] or "{}"),
                "geometry": shape(json.loads(geojson)),
            })
        return result

    def stats(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"regions": 0, "features": 0, "bytes": 0}
        connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
        try:
            regions: int = int(connection.execute("SELECT COUNT(*) FROM regions").fetchone()[0])
            features: int = int(connection.execute("SELECT COUNT(*) FROM features").fetchone()[0])
        finally:
            connection.close()
        return {"regions": regions, "features": features, "bytes": self.path.stat().st_size}


osm_store: OSMFeatureStore = OSMFeatureStore()

__all__ = ["OSMFeatureStore", "osm_store", "FEATURE_KINDS", "classify", "MultiPolygon"]
