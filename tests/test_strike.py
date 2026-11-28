"""Удар противника по зоне."""

import pytest

from core.strike import apply_strike

OBJECTS = [
    {"id": 1, "name": "Мост рядом", "lat": 55.50, "lng": 38.00, "status": "intact"},
    {"id": 2, "name": "Станция далеко", "lat": 56.50, "lng": 38.00, "status": "intact"},
    {"id": 3, "name": "Уже поражён", "lat": 55.51, "lng": 38.01, "status": "damaged"},
]
BRIGADES = [
    {"id": 1, "name": "Б1 в зоне", "lat": 55.52, "lng": 38.02, "strength": 100},
    {"id": 2, "name": "Б2 вне зоны", "lat": 55.90, "lng": 38.00, "strength": 80},
]


def test_strike_hits_only_inside_circle():
    hit = apply_strike(OBJECTS, BRIGADES, 55.50, 38.00, radius_km=10, brigade_loss_percent=50)
    assert [o["id"] for o in hit["objects"]] == [1]  # уже поражённый не дублируется
    assert [b["id"] for b in hit["brigades"]] == [1]
    assert hit["brigades"][0]["strength"] == 50


def test_strike_losses_floor_at_zero_and_validation():
    hit = apply_strike([], [{"id": 1, "name": "Б", "lat": 55.5, "lng": 38.0, "strength": 30}], 55.5, 38.0, 5, 50)
    assert hit["brigades"][0]["strength"] == 0
    with pytest.raises(ValueError):
        apply_strike([], [], 55.5, 38.0, 0, 50)
