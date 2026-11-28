"""
Тайлы карты: локальный .mbtiles (регион, схема TMS) + кэш подгруженных из интернета.

Порядок поиска тайла: локальная карта → кэш → (если разрешено) OpenStreetMap,
результат кладётся в кэш, так что однажды просмотренный район потом доступен офлайн.
"""

from __future__ import annotations

import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path

MBTILES_PATH: Path = Path("data/msc.mbtiles")
CACHE_PATH: Path = Path("data/tile_cache.mbtiles")
# tile.openstreetmap.org блокирует сторонние приложения (отдаёт картинку «Access blocked» со статусом 200),
# поэтому берём немецкое зеркало OSM, а при отказе — ESRI World Street Map
TILE_PROVIDERS: tuple[str, ...] = (
    "https://a.tile.openstreetmap.de/{z}/{x}/{y}.png",
    "https://server.arcgisonline.com/ArcGis/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
)
_USER_AGENT: str = "Mozilla/5.0 (compatible; TP-SPPR/1.0; diploma project, offline tile cache)"
_FETCH_TIMEOUT: float = 8.0


class MBTilesReader:
    def __init__(self, mbtiles_path: Path = MBTILES_PATH, cache_path: Path = CACHE_PATH) -> None:
        self.mbtiles_path: Path = mbtiles_path
        self.cache_path: Path = cache_path
        self._lock = threading.Lock()
        self._cache_ready: bool = False

    # --- чтение ---

    @staticmethod
    def _read(path: Path, z: int, x: int, tms_row: int) -> bytes | None:
        if not path.exists():
            return None
        connection: sqlite3.Connection = sqlite3.connect(path)
        try:
            row: tuple[bytes] | None = connection.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level = ? AND tile_column = ? AND tile_row = ?",
                (z, x, tms_row),
            ).fetchone()
        finally:
            connection.close()
        return row[0] if row is not None else None

    def get_tile(self, z: int, x: int, y: int, allow_online: bool = False) -> bytes | None:
        """Тайл по координатам XYZ (как в Leaflet). Y переводится в TMS."""
        tms_row: int = (2**z - 1) - y
        data: bytes | None = self._read(self.mbtiles_path, z, x, tms_row)
        if data is None:
            data = self._read(self.cache_path, z, x, tms_row)
        if data is None and allow_online:
            data = self._fetch_online(z, x, y)
            if data is not None:
                self._store(z, x, tms_row, data)
        return data

    # --- кэш ---

    def _ensure_cache(self) -> None:
        if self._cache_ready:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        connection: sqlite3.Connection = sqlite3.connect(self.cache_path)
        try:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS metadata (name TEXT, value TEXT);
                CREATE TABLE IF NOT EXISTS tiles (
                    zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB
                );
                CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles (zoom_level, tile_column, tile_row);
                """
            )
            connection.commit()
        finally:
            connection.close()
        self._cache_ready = True

    def _store(self, z: int, x: int, tms_row: int, data: bytes) -> None:
        with self._lock:
            self._ensure_cache()
            connection: sqlite3.Connection = sqlite3.connect(self.cache_path)
            try:
                connection.execute(
                    "INSERT OR REPLACE INTO tiles (zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)",
                    (z, x, tms_row, data),
                )
                connection.commit()
            finally:
                connection.close()

    def cache_stats(self) -> dict[str, int]:
        if not self.cache_path.exists():
            return {"tiles": 0, "bytes": 0}
        connection: sqlite3.Connection = sqlite3.connect(self.cache_path)
        try:
            count: int = int(connection.execute("SELECT COUNT(*) FROM tiles").fetchone()[0])
        finally:
            connection.close()
        return {"tiles": count, "bytes": self.cache_path.stat().st_size}

    # --- интернет ---

    @staticmethod
    def _fetch_online(z: int, x: int, y: int) -> bytes | None:
        for template in TILE_PROVIDERS:
            request = urllib.request.Request(template.format(z=z, x=x, y=y), headers={"User-Agent": _USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT) as response:
                    if response.status != 200 or not response.headers.get("Content-Type", "").startswith("image/"):
                        continue
                    data: bytes = response.read()
            except (urllib.error.URLError, TimeoutError, OSError):
                continue
            if data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff":
                return data
        return None


mbtiles_reader: MBTilesReader = MBTilesReader()
