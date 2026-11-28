"""
Создаёт демо-учётку и наполняет её модельным направлением (9 объектов, 3 бригады).

    python scripts/seed_demo.py            # создать учётку demo, если её ещё нет
    python scripts/seed_demo.py --reset    # заново залить данные в существующую учётку demo

Данные лежат в test_data/demo_state.json (выгрузка рабочей демо-учётки).
Учётка только для локальной проверки — пароль общеизвестный, см. README.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT: Path = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)   # пути к data/ в программе заданы от корня проекта

from core import auth  # noqa: E402
from core.schemas import BrigadeCreate, ObjectCreate, ZoneCreate  # noqa: E402
from database import db  # noqa: E402

DEMO_USERNAME: str = "demo"
DEMO_PASSWORD: str = "demo1234"
DEMO_NAME: str = "Демо"


def main() -> None:
    parser = argparse.ArgumentParser(description="Демо-учётка СППР ТП")
    parser.add_argument("--reset", action="store_true", help="перезаписать данные существующей учётки demo")
    args = parser.parse_args()

    state = json.loads((ROOT / "test_data" / "demo_state.json").read_text(encoding="utf-8"))
    db.init_db()
    user = db.get_user_by_username(DEMO_USERNAME)
    if user is not None and not args.reset:
        print(f"Учётка «{DEMO_USERNAME}» уже есть — данные не тронуты (для перезаливки: --reset).")
        return
    if user is None:
        owner_id: int = db.add_user(DEMO_USERNAME, auth.hash_password(DEMO_PASSWORD), DEMO_NAME)
    else:
        owner_id = user["id"]
        db.clear_all_objects(owner_id)
        for brigade in db.get_all_brigades(owner_id):
            db.delete_brigade(brigade["id"], owner_id)
        for zone in db.get_all_zones(owner_id):
            db.delete_zone(zone["id"], owner_id)

    db.add_objects_bulk([ObjectCreate(**o).model_dump() for o in state["objects"]], owner_id)
    for brigade in state["brigades"]:
        db.add_brigade(BrigadeCreate(**brigade).model_dump(), owner_id)
    for zone in state.get("zones", []):
        data = ZoneCreate(**zone).model_dump()
        data["geojson"] = json.dumps(data["geojson"], ensure_ascii=False)
        db.add_zone(data, owner_id)
    for key, value in state.get("settings", {}).items():
        db.set_setting(owner_id, key, value)
    print(f"Готово: учётка «{DEMO_USERNAME}», объектов {len(state['objects'])}, бригад {len(state['brigades'])}.")
    print("Логин и пароль — в README, раздел «Демо-учётка».")


if __name__ == "__main__":
    main()
