"""Контрольный пример: расчёт должен совпасть с таблицами методики."""

import pytest

from core.priority_method import DEFAULT_SCORES, evaluate_expertise, kendall_w, rank_sums
from core.ranking import Brigade, build_plan

# табл. 3.1: строка — эксперт, столбец — критерий K1..K8
STAGE1 = [
    [4, 6, 3, 2, 5, 8, 7, 1], [2, 8, 6, 4, 1, 7, 5, 3], [2, 6, 7, 8, 1, 5, 4, 3], [2, 7, 6, 5, 1, 8, 4, 3],
    [3, 8, 7, 2, 4, 5, 6, 1], [5, 7, 4, 3, 6, 2, 8, 1], [1, 6, 5, 4, 2, 8, 7, 3], [6, 8, 1, 2, 5, 7, 4, 3],
    [2, 1, 6, 5, 4, 8, 7, 3], [6, 3, 7, 4, 5, 8, 2, 1],
]
# табл. 3.3: строка — эксперт, столбец — вариант 1..9
STAGE2 = [
    [1, 4, 2, 8, 5, 3, 7, 6, 9], [1, 2, 4, 3, 5, 8, 6, 7, 9], [2, 1, 3, 5, 8, 6, 4, 9, 7],
    [1, 5, 3, 6, 2, 4, 8, 7, 9], [3, 1, 4, 2, 5, 8, 6, 7, 9], [1, 2, 7, 6, 3, 5, 4, 8, 9],
    [1, 3, 2, 6, 9, 5, 4, 8, 7], [2, 3, 4, 5, 1, 6, 7, 8, 9], [2, 3, 4, 1, 8, 7, 6, 9, 5],
]


def test_stage1_matches_table_3_2():
    result = evaluate_expertise(STAGE1)
    assert result["c"] == [1, 6, 4, 3, 2, 7, 5, 0]
    assert [round(w, 3) for w in result["weights"]] == [0.036, 0.214, 0.143, 0.107, 0.071, 0.25, 0.179, 0.0]
    assert result["kendall_w"] == pytest.approx(0.39, abs=0.005)
    assert not result["consistent"]


def test_stage2_matches_table_3_3():
    result = evaluate_expertise(STAGE2)
    assert result["sums"] == [14, 24, 33, 42, 46, 52, 52, 69, 73]
    assert result["c"] == [0, 1, 2, 3, 4, 5, 5, 7, 8]
    assert result["priority"] == [8, 7, 6, 5, 4, 3, 3, 2, 1]
    assert result["kendall_w"] == pytest.approx(0.62, abs=0.005)


def test_stage3_delphi_matches_table_3_4():
    result = evaluate_expertise(DEFAULT_SCORES)
    assert rank_sums(DEFAULT_SCORES) == [29, 16, 25, 10]
    assert [round(w, 2) for w in result["weights"]] == [0.5, 0.17, 0.33, 0.0]
    assert result["priority"] == [1, 3, 2, 4]
    assert kendall_w(DEFAULT_SCORES) == pytest.approx(0.69, abs=0.005)
    assert result["consistent"]


def _obj(oid, name, role, cargo, labor, status="damaged", lat=55.5, lng=38.0):
    return {"id": oid, "name": name, "role": role, "cargo": cargo, "labor": labor, "status": status, "lat": lat, "lng": lng}


PLACES = {"K1": 1, "K2": 3, "K3": 2, "K4": 4}


def _brigades(n=2, productivity=500, strength=100):
    return [Brigade(id=i + 1, name=f"Бригада {i + 1}", lat=55.5, lng=38.0, productivity=productivity, strength=strength) for i in range(n)]


def test_queue_order_follows_methodology():
    objects = [
        _obj(1, "Перегон", "pass", 90, 300),
        _obj(2, "Узел на ветке", "node", 10, 5000),
        _obj(3, "Мост через реку", "barrier", 40, 8000),
        _obj(4, "Узловая станция", "node", 45, 2500),
        _obj(5, "Целый мост", "barrier", 99, 9999, status="intact"),
    ]
    result = build_plan(objects, PLACES, _brigades(), deadline_days=30)
    assert [o["name"] for o in result["queue"]] == ["Мост через реку", "Узловая станция", "Узел на ветке", "Перегон"]
    assert all(o["id"] != 5 for o in result["queue"])
    assert result["feasible"]


def test_brigades_and_deadline():
    objects = [_obj(1, "Мост", "barrier", 50, 4000), _obj(2, "Узел", "node", 50, 1000), _obj(3, "Перегон", "pass", 10, 1000)]
    result = build_plan(objects, PLACES, _brigades(), deadline_days=6)
    by_name = {o["name"]: o for o in result["queue"]}
    assert by_name["Мост"]["finish_days"] == pytest.approx(8)
    assert by_name["Перегон"]["start_days"] == pytest.approx(2)  # вторая бригада освободилась первой
    assert result["opening_days"] == pytest.approx(8)
    assert not result["feasible"]
    assert [o["name"] for o in result["deferred"]] == ["Мост"]


def test_losses_reduce_capacity_and_defer_least_important():
    objects = [_obj(1, "Мост", "barrier", 50, 1000), _obj(2, "Узел", "node", 50, 1000), _obj(3, "Перегон", "pass", 10, 500)]
    full = build_plan(objects, PLACES, _brigades(n=2), deadline_days=5)
    assert full["feasible"]
    hit = build_plan(objects, PLACES, _brigades(n=2, strength=50), deadline_days=5)
    assert not hit["feasible"]
    assert hit["queue"][0]["in_time"]  # самый важный остаётся в плане
    assert hit["deferred"][-1]["name"] == "Перегон"  # наименее важный отложен
    dead = build_plan(objects, PLACES, _brigades(n=1, strength=0), deadline_days=5)
    assert not dead["feasible"] and len(dead["deferred"]) == 3


def test_travel_time_counted():
    far = [_obj(1, "Мост", "barrier", 50, 500, lat=56.5, lng=38.0)]  # ~111 км севернее
    result = build_plan(far, PLACES, _brigades(n=1, productivity=500), deadline_days=10)
    task = result["queue"][0]
    assert task["distance_km"] == pytest.approx(111, abs=2)
    assert task["start_days"] == pytest.approx(111 / 30 / 24, abs=0.01)
