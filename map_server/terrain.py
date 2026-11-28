"""
База рельефа планеты: цифровая модель рельефа (ЦМР) в виде тайлов Terrarium.

Источник — открытый набор AWS Terrain Tiles (SRTM, GMTED, ETOPO1 и др., объединённые
Mapzen): https://registry.opendata.aws/terrain-tiles/. Один тайл 256×256 пикселей кодирует
высоту в цвете: h = R·256 + G + B/256 − 32768 (метры).

Тайлы складываются в data/terrain.mbtiles (SQLite, схема MBTiles — та же, что у карты).
Загрузка идёт по требованию (нужный район) либо заранее целиком на планету
(`scripts/download_terrain.py`), после чего рельеф доступен без сети.

Что считаем из ЦМР: высоту в точке и крутизну склона (°) по методу Хорна
(3×3 окно) с учётом размера пикселя на данной широте.
"""

from __future__ import annotations

import io
import math
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

TERRAIN_PATH: Path = Path("data/terrain.mbtiles")
VARIANT_FILE: Path = Path("data/terrain_variant.txt")

# Два варианта базы рельефа: полный (планета) и компактный (Россия и соседние районы).
# boxes — прямоугольники (юг, запад, север, восток); у России второй — Чукотка за 180-м меридианом.
VARIANTS: dict[str, dict[str, Any]] = {
    "world": {
        "title": "Вся планета",
        "path": TERRAIN_PATH,
        "boxes": [(-85.0, -180.0, 85.0, 180.0)],
    },
    "russia": {
        "title": "Россия и соседние районы",
        "path": Path("data/terrain_russia.mbtiles"),
        "boxes": [(35.0, 19.0, 82.0, 180.0), (60.0, -180.0, 72.0, -168.0)],
    },
}
DEFAULT_VARIANT: str = "world"
TERRAIN_URL: str = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
_USER_AGENT: str = "Mozilla/5.0 (compatible; TP-SPPR/1.0; terrain cache)"
_FETCH_TIMEOUT: float = 15.0
_EARTH_CIRCUMFERENCE_M: float = 40_075_016.686
TILE_SIZE: int = 256
DEFAULT_ZOOM: int = 11  # ≈ 38 м/пиксель на экваторе, ≈ 22 м на широте Москвы


def lonlat_to_tile(lng: float, lat: float, zoom: int) -> tuple[int, int]:
    n: int = 2**zoom
    x: int = int((lng + 180.0) / 360.0 * n)
    lat_rad: float = math.radians(lat)
    y: int = int((1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def lonlat_to_pixel(lng: float, lat: float, zoom: int) -> tuple[float, float]:
    """Глобальные пиксельные координаты (Web Mercator) при данном зуме."""
    n: float = float(2**zoom * TILE_SIZE)
    x: float = (lng + 180.0) / 360.0 * n
    lat_rad: float = math.radians(lat)
    y: float = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def meters_per_pixel(lat: float, zoom: int) -> float:
    return _EARTH_CIRCUMFERENCE_M * math.cos(math.radians(lat)) / (2**zoom * TILE_SIZE)


def decode_terrarium(png_bytes: bytes) -> np.ndarray:
    """Массив высот 256×256, метры."""
    image: Image.Image = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    rgb: np.ndarray = np.asarray(image, dtype=np.float64)
    return rgb[..., 0] * 256.0 + rgb[..., 1] + rgb[..., 2] / 256.0 - 32768.0


def variant_tiles(variant: str, zoom: int) -> list[tuple[int, int]]:
    """Все тайлы (x, y) данного зума, покрывающие район варианта."""
    tiles: set[tuple[int, int]] = set()
    for south, west, north, east in VARIANTS[variant]["boxes"]:
        x0, y0 = lonlat_to_tile(west, north, zoom)
        x1, y1 = lonlat_to_tile(min(east, 179.999), south, zoom)
        tiles.update((x, y) for y in range(min(y0, y1), max(y0, y1) + 1) for x in range(min(x0, x1), max(x0, x1) + 1))
    return sorted(tiles, key=lambda t: (t[1], t[0]))


def read_saved_variant() -> str:
    try:
        name: str = VARIANT_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return DEFAULT_VARIANT
    return name if name in VARIANTS else DEFAULT_VARIANT


class TerrainStore:
    def __init__(self, path: Path | None = None, variant: str | None = None) -> None:
        self.variant: str = variant or (DEFAULT_VARIANT if path is not None else read_saved_variant())
        self.path: Path = path if path is not None else VARIANTS[self.variant]["path"]
        self._lock = threading.Lock()
        self._ready: bool = False
        self._memory: dict[tuple[int, int, int], np.ndarray] = {}

    def set_variant(self, variant: str, remember: bool = True) -> None:
        """Переключает базу рельефа; выбор запоминается в data/terrain_variant.txt."""
        if variant not in VARIANTS:
            raise ValueError(f"Неизвестный вариант базы рельефа: {variant}")
        with self._lock:
            self.variant = variant
            self.path = VARIANTS[variant]["path"]
            self._ready = False
            self._memory.clear()
        if remember:
            VARIANT_FILE.parent.mkdir(parents=True, exist_ok=True)
            VARIANT_FILE.write_text(variant, encoding="utf-8")

    def copy_region_from(self, source: Path, variant: str) -> int:
        """Переносит из другой базы тайлы, попадающие в район варианта. Возвращает число перенесённых."""
        if not source.exists() or source.resolve() == self.path.resolve():
            return 0
        self._ensure()
        src: sqlite3.Connection = sqlite3.connect(source, timeout=30)
        dst: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
        copied: int = 0
        try:
            zooms: list[int] = [int(r[0]) for r in src.execute("SELECT DISTINCT zoom_level FROM tiles")]
            for zoom in zooms:
                wanted: set[tuple[int, int]] = {(x, (2**zoom - 1) - y) for x, y in variant_tiles(variant, zoom)}
                for column, row, data in src.execute(
                    "SELECT tile_column, tile_row, tile_data FROM tiles WHERE zoom_level = ?", (zoom,)
                ):
                    if (column, row) in wanted:
                        cursor = dst.execute(
                            "INSERT OR IGNORE INTO tiles (zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)",
                            (zoom, column, row, data),
                        )
                        copied += cursor.rowcount
            dst.commit()
        finally:
            src.close()
            dst.close()
        return copied

    # --- хранилище ---

    def _ensure(self) -> None:
        if self._ready:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
        try:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS metadata (name TEXT, value TEXT);
                CREATE TABLE IF NOT EXISTS tiles (
                    zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB
                );
                CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles (zoom_level, tile_column, tile_row);
                INSERT OR IGNORE INTO metadata (name, value)
                    SELECT 'name', 'terrain-terrarium' WHERE NOT EXISTS (SELECT 1 FROM metadata WHERE name='name');
                """
            )
            connection.commit()
        finally:
            connection.close()
        self._ready = True

    def _read(self, z: int, x: int, y: int) -> bytes | None:
        if not self.path.exists():
            return None
        connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
        try:
            row = connection.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level = ? AND tile_column = ? AND tile_row = ?",
                (z, x, (2**z - 1) - y),
            ).fetchone()
        finally:
            connection.close()
        return row[0] if row is not None else None

    def _write(self, z: int, x: int, y: int, data: bytes) -> None:
        with self._lock:
            self._ensure()
            connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
            try:
                connection.execute(
                    "INSERT OR REPLACE INTO tiles (zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)",
                    (z, x, (2**z - 1) - y, data),
                )
                connection.commit()
            finally:
                connection.close()

    def has_tile(self, z: int, x: int, y: int) -> bool:
        return self._read(z, x, y) is not None

    def stats(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"tiles": 0, "bytes": 0, "zooms": {}}
        connection: sqlite3.Connection = sqlite3.connect(self.path, timeout=30)
        try:
            rows = connection.execute("SELECT zoom_level, COUNT(*) FROM tiles GROUP BY zoom_level").fetchall()
        finally:
            connection.close()
        return {
            "tiles": sum(int(r[1]) for r in rows),
            "bytes": self.path.stat().st_size,
            "zooms": {int(r[0]): int(r[1]) for r in rows},
        }

    # --- получение тайла ---

    @staticmethod
    def fetch_online(z: int, x: int, y: int) -> bytes | None:
        request = urllib.request.Request(TERRAIN_URL.format(z=z, x=x, y=y), headers={"User-Agent": _USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT) as response:
                data: bytes = response.read()
        except (urllib.error.URLError, TimeoutError, OSError):
            return None
        return data if data[:8] == b"\x89PNG\r\n\x1a\n" else None

    def get_tile_bytes(self, z: int, x: int, y: int, allow_online: bool = True) -> bytes | None:
        data: bytes | None = self._read(z, x, y)
        if data is None and allow_online:
            data = self.fetch_online(z, x, y)
            if data is not None:
                self._write(z, x, y, data)
        return data

    def get_tile(self, z: int, x: int, y: int, allow_online: bool = True) -> np.ndarray | None:
        key = (z, x, y)
        if key in self._memory:
            return self._memory[key]
        data: bytes | None = self.get_tile_bytes(z, x, y, allow_online)
        if data is None:
            return None
        heights: np.ndarray = decode_terrarium(data)
        if len(self._memory) > 512:
            self._memory.clear()
        self._memory[key] = heights
        return heights

    # --- высоты и уклоны ---

    def elevation_block(
        self, south: float, west: float, north: float, east: float, zoom: int, allow_online: bool = True
    ) -> dict[str, Any]:
        """Склеенный массив высот на прямоугольник (+1 тайл запаса для расчёта уклона по краям)."""
        x0, y0 = lonlat_to_tile(west, north, zoom)
        x1, y1 = lonlat_to_tile(east, south, zoom)
        x0, x1 = min(x0, x1), max(x0, x1)
        y0, y1 = min(y0, y1), max(y0, y1)
        cols: int = x1 - x0 + 1
        rows: int = y1 - y0 + 1
        block: np.ndarray = np.full((rows * TILE_SIZE, cols * TILE_SIZE), np.nan)
        missing: int = 0
        for ty in range(y0, y1 + 1):
            for tx in range(x0, x1 + 1):
                tile: np.ndarray | None = self.get_tile(zoom, tx, ty, allow_online)
                if tile is None:
                    missing += 1
                    continue
                r: int = (ty - y0) * TILE_SIZE
                c: int = (tx - x0) * TILE_SIZE
                block[r : r + TILE_SIZE, c : c + TILE_SIZE] = tile
        return {
            "heights": block,
            "origin_px": (x0 * TILE_SIZE, y0 * TILE_SIZE),
            "zoom": zoom,
            "tiles": cols * rows,
            "missing": missing,
        }

    @staticmethod
    def slope_degrees(heights: np.ndarray, pixel_m: float) -> np.ndarray:
        """Крутизна склона по Хорну, градусы. По краям — ближайшие значения."""
        padded: np.ndarray = np.pad(heights, 1, mode="edge")
        z1, z2, z3 = padded[:-2, :-2], padded[:-2, 1:-1], padded[:-2, 2:]
        z4, z6 = padded[1:-1, :-2], padded[1:-1, 2:]
        z7, z8, z9 = padded[2:, :-2], padded[2:, 1:-1], padded[2:, 2:]
        dzdx: np.ndarray = ((z3 + 2 * z6 + z9) - (z1 + 2 * z4 + z7)) / (8.0 * pixel_m)
        dzdy: np.ndarray = ((z7 + 2 * z8 + z9) - (z1 + 2 * z2 + z3)) / (8.0 * pixel_m)
        return np.degrees(np.arctan(np.sqrt(dzdx**2 + dzdy**2)))

    def sample(self, lat: float, lng: float, zoom: int = DEFAULT_ZOOM, allow_online: bool = True) -> dict[str, float] | None:
        """Высота и уклон в точке."""
        tx, ty = lonlat_to_tile(lng, lat, zoom)
        tile: np.ndarray | None = self.get_tile(zoom, tx, ty, allow_online)
        if tile is None:
            return None
        px, py = lonlat_to_pixel(lng, lat, zoom)
        col: int = min(int(px) - tx * TILE_SIZE, TILE_SIZE - 1)
        row: int = min(int(py) - ty * TILE_SIZE, TILE_SIZE - 1)
        slope: np.ndarray = self.slope_degrees(tile, meters_per_pixel(lat, zoom))
        return {"elevation_m": float(tile[row, col]), "slope_deg": float(slope[row, col])}


terrain_store: TerrainStore = TerrainStore()
