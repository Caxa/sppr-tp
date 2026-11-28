"""Гравитационно-растровый метод (СВМ-2 v7): окружность, три сетки, K_тер, SSI, доставка."""

import numpy as np
import pytest
from shapely.geometry import LineString, Polygon

from core.roads import RoadGraph, delivery_route
from core.suitability import HazardSite, ManualZone, SuitabilityParams, cells_to_csv_rows, evaluate_grid
from map_server.terrain import TerrainStore

M = {"m1": (55.50, 38.20), "m2": (55.52, 38.25), "m3": (55.48, 38.22)}
CIRCLE = {"lat": 55.50, "lng": 38.22, "radius_km": 6.0}
OBJECTS = [
    {"id": 1, "name": "Мост", "lat": 55.50, "lng": 38.20, "prior": 2.0, "t_pd_hours": 8},
    {"id": 2, "name": "Станция", "lat": 55.60, "lng": 38.40, "prior": 1.0, "t_pd_hours": 8},
]
P = SuitabilityParams(step_km=1.0)


def _run(**kwargs):
    base = {"hazards": [], "manual_zones": [], "osm_features": {}, "terrain": None, "params": P, "allow_online": False}
    base.update(kwargs)
    return evaluate_grid(M, CIRCLE, OBJECTS, **base)


def _cell_at(result, lat, lng):
    return min(result["cells"], key=lambda c: abs(c["lat"] - lat) + abs(c["lng"] - lng) * 0.57)


def test_cells_only_inside_circle_and_g_decays():
    result = _run()
    kx = 111.32 * np.cos(np.radians(55.5))
    for c in result["cells"]:
        d = np.hypot((c["lng"] - CIRCLE["lng"]) * kx, (c["lat"] - CIRCLE["lat"]) * 110.574)
        assert d <= CIRCLE["radius_km"] + 1e-6
    assert 90 < len(result["cells"]) < 125          # ≈ π·6² ячеек по 1 км²
    assert _cell_at(result, 55.50, 38.22)["g"] > _cell_at(result, 55.545, 38.22)["g"]
    assert result["best"] is not None and result["best"]["delivery_ok"]


def test_k_ter_formula_3():
    result = _run()
    for c in result["cells"]:
        s = max(P.s_min, min(P.s_max, c["s_ob"] + c["s_rel"] + c["s_rast"]))
        expected = P.k_min + (P.k_max - P.k_min) * (s - P.s_min) / (P.s_max - P.s_min)
        assert c["k_ter"] == pytest.approx(expected, abs=2e-3)
        assert 0 < c["k_ter"] <= 1
        assert c["ssi"] == pytest.approx(c["g"] * c["k_ter"], rel=2e-2)


def test_object_raster_roads_hazards_and_exclusion():
    road = {"road": [{"name": "A-108", "tags": {}, "geometry": LineString([(38.10, 55.52), (38.40, 55.52)])}]}
    hazard = HazardSite(name="Химзавод", lat=55.46, lng=38.22, exclusion_km=1.5)
    swamp = ManualZone(kind="exclusion", geometry=Polygon([(38.27, 55.49), (38.30, 55.49), (38.30, 55.51), (38.27, 55.51)]), name="болото")
    result = _run(osm_features=road, hazards=[hazard], manual_zones=[swamp])
    on_road = _cell_at(result, 55.52, 38.22)
    assert any(v == 40.0 for v in on_road["ob_parts"].values())
    near_road = _cell_at(result, 55.532, 38.22)
    assert any(v == 15.0 for v in near_road["ob_parts"].values())
    red = _cell_at(result, 55.46, 38.22)
    assert not red["allowed"] and red["k_ter"] == 0 and any("заражения" in e for e in red["exclusions"])
    ring = _cell_at(result, 55.49, 38.19)          # ≈ 3,8 км от ПОО — кольцо до 5 км
    assert ring["allowed"] and any(v == -20.0 for v in ring["ob_parts"].values())
    assert not _cell_at(result, 55.50, 38.285)["allowed"]
    assert result["best"]["cells"][0] not in {c["id"] for c in result["cells"] if not c["allowed"]}


def test_vegetation_stored_separately():
    forest = {"forest": [{"name": None, "tags": {}, "geometry": Polygon([(38.10, 55.44), (38.34, 55.44), (38.34, 55.49), (38.10, 55.49)])}]}
    result = _run(osm_features=forest)
    wooded = _cell_at(result, 55.465, 38.22)
    assert (wooded["veg_mask"], wooded["veg_prep"], wooded["s_rast"]) == (10.0, -15.0, -5.0)
    assert _cell_at(result, 55.53, 38.22)["s_rast"] == 0


def test_group_2x2_and_csv():
    result = _run(params=SuitabilityParams(step_km=1.0, group_side=2))
    assert len(result["best"]["cells"]) == 4
    rows = cells_to_csv_rows(result)
    assert len(rows) == len(result["cells"])
    assert sum(1 for r in rows if r[16] == "выбрана") == 4


def test_delivery_by_road_network_and_deadline():
    # дорога идёт «углом»: по сети дальше, чем по прямой
    lines = [LineString([(38.00, 55.50), (38.00, 55.70)]), LineString([(38.00, 55.70), (38.40, 55.70)])]
    graph = RoadGraph(lines)
    route = delivery_route(graph, 55.50, 38.00, 55.70, 38.40, with_path=True)
    assert route["by_road"] and route["distance_km"] == pytest.approx(22.2 + 25.1, abs=1.0)
    assert len(route["path"]) >= 3
    off = delivery_route(RoadGraph([]), 55.50, 38.00, 55.70, 38.40)
    assert not off["by_road"] and off["distance_km"] == pytest.approx(33.6 * 1.3, abs=1.5)
    # жёсткий срок: 0,5 ч при погрузке 1 ч — никто не успевает
    tight = [{**o, "t_pd_hours": 0.5} for o in OBJECTS]
    result = evaluate_grid(M, CIRCLE, tight, [], [], {}, None, P, False)
    assert result["best"] is None and all(not c["delivery_ok"] for c in result["candidates"])


def test_min_radius_and_slope():
    tiny = evaluate_grid(M, {"lat": 55.5, "lng": 38.22, "radius_km": 0.4}, OBJECTS, [], [], {}, None, SuitabilityParams(), False)
    assert tiny["circle"]["radius_km"] == 3.0 and tiny["circle"]["radius_source_km"] == 0.4
    store = TerrainStore(variant="world")
    assert float(store.slope_degrees(np.full((8, 8), 100.0), 30.0).max()) == 0.0
    ramp = np.tile(np.arange(8, dtype=float) * 30.0, (8, 1))
    assert abs(float(store.slope_degrees(ramp, 30.0)[4, 4]) - 45.0) < 0.5


def test_terrain_variants_copy_region(tmp_path, monkeypatch):
    import sqlite3
    from map_server import terrain

    world, russia = tmp_path / "world.mbtiles", tmp_path / "russia.mbtiles"
    monkeypatch.setitem(terrain.VARIANTS["world"], "path", world)
    monkeypatch.setitem(terrain.VARIANTS["russia"], "path", russia)
    monkeypatch.setattr(terrain, "VARIANT_FILE", tmp_path / "variant.txt")
    store = terrain.TerrainStore(variant="world")
    moscow = terrain.lonlat_to_tile(37.6, 55.75, 8)
    sydney = terrain.lonlat_to_tile(151.2, -33.9, 8)
    chukotka = terrain.lonlat_to_tile(-173.0, 65.0, 8)
    for x, y in (moscow, sydney, chukotka):
        store._write(8, x, y, b"\x89PNG\r\n\x1a\n")
    ru = terrain.TerrainStore(variant="russia")
    assert ru.copy_region_from(world, "russia") == 2  # Москва и Чукотка, без Сиднея
    assert ru.has_tile(8, *moscow) and ru.has_tile(8, *chukotka) and not ru.has_tile(8, *sydney)
    store.set_variant("russia")
    assert store.path == russia and terrain.read_saved_variant() == "russia"
    assert len(terrain.variant_tiles("russia", 8)) < len(terrain.variant_tiles("world", 8)) / 5


def test_split_objects_groups_by_distance():
    from core.suitability import split_objects

    objects = [
        {"id": 1, "lat": 55.00, "lng": 37.00}, {"id": 2, "lat": 55.01, "lng": 37.01},
        {"id": 3, "lat": 56.00, "lng": 39.00}, {"id": 4, "lat": 56.01, "lng": 39.01},
    ]
    assert split_objects(objects, 1) == [objects]
    groups = sorted(sorted(o["id"] for o in g) for g in split_objects(objects, 2))
    assert groups == [[1, 2], [3, 4]]
    assert len(split_objects(objects, 10)) == 4   # складов не больше, чем объектов


def test_background_covers_whole_rectangle():
    from core.suitability import HazardSite, evaluate_background

    result = evaluate_background(
        (55.0, 37.0, 55.2, 37.4), [], [HazardSite("ПОО", 55.1, 37.2, exclusion_km=5.0)], [], {}, None, max_cells=200,
    )
    assert len(result["cells"]) == result["rows"] * result["cols"]
    assert any(not c["allowed"] for c in result["cells"])      # красный радиус ПОО
    assert any(c["allowed"] and c["k_ter"] > 0 for c in result["cells"])
