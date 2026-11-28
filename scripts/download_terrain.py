#!/usr/bin/env python3
"""
Загрузка базы рельефа планеты (или района) в data/terrain.mbtiles.

Примеры (из папки priority_app):
  ../.venv/bin/python scripts/download_terrain.py --zoom 7                # вся планета, ~16 тыс. тайлов (~1,3 ГБ)
  ../.venv/bin/python scripts/download_terrain.py --zoom 9 --bbox russia  # Россия, ~37 тыс. тайлов (~3 ГБ)
  ../.venv/bin/python scripts/download_terrain.py --zoom 11 --bbox 54.5,36.5,56.5,40   # район (ю,з,с,в)
  ../.venv/bin/python scripts/download_terrain.py --zoom 8 --variant russia  # компактная база «Россия и соседи» (~0,8 ГБ)

Ориентировочный объём (≈ 80 КБ на тайл). Планета: z7 ≈ 1,3 ГБ, z8 ≈ 5 ГБ, z9 ≈ 21 ГБ.
Россия и соседи: z7 ≈ 0,2 ГБ, z8 ≈ 0,8 ГБ, z9 ≈ 3 ГБ.
Уже скачанные тайлы пропускаются, загрузку можно прерывать и продолжать.
"""

from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from map_server.terrain import VARIANTS, TerrainStore, lonlat_to_tile, variant_tiles  # noqa: E402

BBOXES: dict[str, tuple[float, float, float, float]] = {
    "world": (-85.0, -180.0, 85.0, 180.0),
    "russia": (41.0, 19.0, 82.0, 180.0),
    "europe_russia": (41.0, 19.0, 70.0, 60.0),
    "moscow": (54.0, 35.0, 57.5, 41.0),
}


def parse_bbox(value: str) -> tuple[float, float, float, float]:
    if value in BBOXES:
        return BBOXES[value]
    parts = [float(p) for p in value.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("bbox: юг,запад,север,восток или имя региона")
    return parts[0], parts[1], parts[2], parts[3]


def main() -> int:
    parser = argparse.ArgumentParser(description="Загрузка тайлов рельефа в локальную базу")
    parser.add_argument("--zoom", type=int, default=8)
    parser.add_argument("--bbox", type=parse_bbox, default=BBOXES["world"], help="world | russia | europe_russia | moscow | ю,з,с,в")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--variant", choices=sorted(VARIANTS), default=None,
                        help="в какую базу качать: world (data/terrain.mbtiles) или russia (data/terrain_russia.mbtiles); "
                             "без --bbox качается весь район варианта")
    args = parser.parse_args()

    if args.variant and args.bbox == BBOXES["world"]:
        tiles: list[tuple[int, int]] = variant_tiles(args.variant, args.zoom)
    else:
        south, west, north, east = args.bbox
        x0, y0 = lonlat_to_tile(west, north, args.zoom)
        x1, y1 = lonlat_to_tile(east, south, args.zoom)
        tiles = [(x, y) for y in range(min(y0, y1), max(y0, y1) + 1) for x in range(min(x0, x1), max(x0, x1) + 1)]
    store = TerrainStore(variant=args.variant) if args.variant else TerrainStore()
    print(f"База: {store.path} ({VARIANTS[store.variant]['title']})")
    print(f"Зум {args.zoom}, тайлов в рамке: {len(tiles)}")

    todo: list[tuple[int, int]] = [t for t in tiles if not store.has_tile(args.zoom, *t)]
    print(f"Уже есть: {len(tiles) - len(todo)}, к загрузке: {len(todo)}")
    done: int = 0
    failed: int = 0
    started: float = time.time()

    def fetch(xy: tuple[int, int]) -> bool:
        return store.get_tile_bytes(args.zoom, xy[0], xy[1], allow_online=True) is not None

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(fetch, xy): xy for xy in todo}
        for future in as_completed(futures):
            if future.result():
                done += 1
            else:
                failed += 1
            if (done + failed) % 200 == 0 or done + failed == len(todo):
                elapsed = time.time() - started
                rate = (done + failed) / elapsed if elapsed > 0 else 0
                left = (len(todo) - done - failed) / rate if rate > 0 else 0
                print(f"  {done + failed}/{len(todo)}  ошибок {failed}  осталось ≈ {left / 60:.0f} мин", flush=True)

    stats = store.stats()
    print(f"Готово. В базе {stats['tiles']} тайлов, {stats['bytes'] / 1048576:.0f} МБ")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
