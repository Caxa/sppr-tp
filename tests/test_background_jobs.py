"""Фоновая загрузка местности: сервер не ждёт сеть, состояние видно через /api/osm/status."""

import time

import main


def _wait_idle(timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while main._osm_job["running"] and time.time() < deadline:
        time.sleep(0.05)


def test_osm_region_loads_in_background(monkeypatch):
    fetched: list[tuple] = []

    def slow_fetch(*bbox):
        time.sleep(0.6)
        fetched.append(bbox)
        return {"elements": 0}

    monkeypatch.setattr(main.osm_store, "covered", lambda *bbox: False)
    monkeypatch.setattr(main.osm_store, "fetch_region", slow_fetch)
    user = {"id": 1, "username": "t", "display_name": "t"}
    try:
        started = time.time()
        assert main._osm_enqueue((55.0, 37.0, 55.1, 37.1)) is True
        assert main._osm_enqueue((55.0, 37.0, 55.1, 37.1)) is True      # повтор не дублирует район
        assert time.time() - started < 0.3                               # постановка в очередь не ждёт сеть
        status = main.osm_status(user)                    # сервер отвечает во время загрузки
        assert status["running"] is True and status["total"] == 1
        _wait_idle()
        status = main.osm_status(user)
        assert status["running"] is False and status["done"] == 1 and status["errors"] == []
        assert len(fetched) == 1
    finally:
        _wait_idle()


def test_osm_failure_is_reported_not_raised(monkeypatch):
    def broken_fetch(*bbox):
        raise RuntimeError("Overpass недоступен: нет сети")

    monkeypatch.setattr(main.osm_store, "covered", lambda *bbox: False)
    monkeypatch.setattr(main.osm_store, "fetch_region", broken_fetch)
    main._osm_enqueue((10.0, 10.0, 10.1, 10.1))
    _wait_idle()
    assert main._osm_job["running"] is False
    assert "нет сети" in main._osm_job["errors"][-1]
