"""SQLite: пользователи, объекты направления, бригады, экспертные оценки, настройки."""

import json
import sqlite3
from pathlib import Path
from typing import Any

DB_PATH: Path = Path("data/priority.db")

_OBJECT_FIELDS: tuple[str, ...] = (
    "name", "lat", "lng", "obj_type", "role", "cargo", "labor", "status",
    "q_max", "t_pd_hours", "p_delivery", "p_damage", "strikes_count", "k_vo",
    "hazard", "hazard_type", "hazard_radius_km",
)
_ZONE_FIELDS: tuple[str, ...] = ("name", "kind", "value", "geojson")
_BRIGADE_FIELDS: tuple[str, ...] = ("name", "lat", "lng", "productivity", "strength", "speed_kmh")

# колонки, добавленные после первой версии: имя -> SQL-тип с умолчанием
_OBJECT_MIGRATIONS: dict[str, str] = {
    "q_max": "REAL NOT NULL DEFAULT 0",
    "t_pd_hours": "REAL NOT NULL DEFAULT 8",
    "p_delivery": "REAL NOT NULL DEFAULT 0.7",
    "p_damage": "REAL NOT NULL DEFAULT 0.5",
    "strikes_count": "INTEGER NOT NULL DEFAULT 1",
    "k_vo": "REAL",
    "hazard": "INTEGER NOT NULL DEFAULT 0",
    "hazard_type": "TEXT",
    "hazard_radius_km": "REAL NOT NULL DEFAULT 0",
}


def _get_connection() -> sqlite3.Connection:
    connection: sqlite3.Connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection: sqlite3.Connection = _get_connection()
    try:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS objects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                name TEXT NOT NULL,
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                obj_type TEXT NOT NULL,
                role TEXT NOT NULL,
                cargo REAL NOT NULL,
                labor REAL NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS brigades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                name TEXT NOT NULL,
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                productivity REAL NOT NULL,
                strength REAL NOT NULL DEFAULT 100,
                speed_kmh REAL NOT NULL DEFAULT 30
            );
            CREATE TABLE IF NOT EXISTS expertise (
                owner_id INTEGER PRIMARY KEY REFERENCES users(id),
                scores TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS zones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                value REAL NOT NULL DEFAULT 0,
                geojson TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                owner_id INTEGER NOT NULL REFERENCES users(id),
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (owner_id, key)
            );
            """
        )
        existing: set[str] = {row["name"] for row in connection.execute("PRAGMA table_info(objects)")}
        for column, definition in _OBJECT_MIGRATIONS.items():
            if column not in existing:
                connection.execute(f"ALTER TABLE objects ADD COLUMN {column} {definition}")
        connection.commit()
    finally:
        connection.close()


# --- объекты ---


def _insert_object(connection: sqlite3.Connection, obj_data: dict[str, Any], owner_id: int) -> int:
    cursor: sqlite3.Cursor = connection.execute(
        f"INSERT INTO objects (owner_id, {', '.join(_OBJECT_FIELDS)}) VALUES (?{', ?' * len(_OBJECT_FIELDS)})",
        (owner_id, *(obj_data.get(field) for field in _OBJECT_FIELDS)),
    )
    return int(cursor.lastrowid)


def add_object(obj_data: dict[str, Any], owner_id: int) -> int:
    connection: sqlite3.Connection = _get_connection()
    try:
        new_id: int = _insert_object(connection, obj_data, owner_id)
        connection.commit()
        return new_id
    finally:
        connection.close()


def add_objects_bulk(objects_data: list[dict[str, Any]], owner_id: int) -> list[int]:
    connection: sqlite3.Connection = _get_connection()
    try:
        new_ids: list[int] = [_insert_object(connection, obj_data, owner_id) for obj_data in objects_data]
        connection.commit()
        return new_ids
    finally:
        connection.close()


def get_all_objects(owner_id: int) -> list[dict[str, Any]]:
    connection: sqlite3.Connection = _get_connection()
    try:
        rows: list[sqlite3.Row] = connection.execute(
            f"SELECT id, {', '.join(_OBJECT_FIELDS)} FROM objects WHERE owner_id = ? ORDER BY id", (owner_id,)
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def update_object(obj_id: int, fields: dict[str, Any], owner_id: int) -> bool:
    """Меняет переданные поля объекта (только известные колонки)."""
    allowed: dict[str, Any] = {k: v for k, v in fields.items() if k in _OBJECT_FIELDS}
    if not allowed:
        return False
    connection: sqlite3.Connection = _get_connection()
    try:
        assignments: str = ", ".join(f"{column} = ?" for column in allowed)
        cursor: sqlite3.Cursor = connection.execute(
            f"UPDATE objects SET {assignments} WHERE id = ? AND owner_id = ?",
            (*allowed.values(), obj_id, owner_id),
        )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


def update_status(obj_id: int, status: str, owner_id: int) -> bool:
    return update_object(obj_id, {"status": status}, owner_id)


def delete_object(obj_id: int, owner_id: int) -> bool:
    connection: sqlite3.Connection = _get_connection()
    try:
        cursor: sqlite3.Cursor = connection.execute(
            "DELETE FROM objects WHERE id = ? AND owner_id = ?", (obj_id, owner_id)
        )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


def clear_all_objects(owner_id: int) -> None:
    connection: sqlite3.Connection = _get_connection()
    try:
        connection.execute("DELETE FROM objects WHERE owner_id = ?", (owner_id,))
        connection.commit()
    finally:
        connection.close()


# --- бригады (восстановительные формирования) ---


def add_brigade(data: dict[str, Any], owner_id: int) -> int:
    connection: sqlite3.Connection = _get_connection()
    try:
        cursor: sqlite3.Cursor = connection.execute(
            f"INSERT INTO brigades (owner_id, {', '.join(_BRIGADE_FIELDS)}) VALUES (?{', ?' * len(_BRIGADE_FIELDS)})",
            (owner_id, *(data[field] for field in _BRIGADE_FIELDS)),
        )
        connection.commit()
        return int(cursor.lastrowid)
    finally:
        connection.close()


def get_all_brigades(owner_id: int) -> list[dict[str, Any]]:
    connection: sqlite3.Connection = _get_connection()
    try:
        rows: list[sqlite3.Row] = connection.execute(
            f"SELECT id, {', '.join(_BRIGADE_FIELDS)} FROM brigades WHERE owner_id = ? ORDER BY id", (owner_id,)
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def update_brigade(brigade_id: int, fields: dict[str, Any], owner_id: int) -> bool:
    allowed: dict[str, Any] = {k: v for k, v in fields.items() if k in _BRIGADE_FIELDS}
    if not allowed:
        return False
    connection: sqlite3.Connection = _get_connection()
    try:
        assignments: str = ", ".join(f"{column} = ?" for column in allowed)
        cursor: sqlite3.Cursor = connection.execute(
            f"UPDATE brigades SET {assignments} WHERE id = ? AND owner_id = ?",
            (*allowed.values(), brigade_id, owner_id),
        )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


def delete_brigade(brigade_id: int, owner_id: int) -> bool:
    connection: sqlite3.Connection = _get_connection()
    try:
        cursor: sqlite3.Cursor = connection.execute(
            "DELETE FROM brigades WHERE id = ? AND owner_id = ?", (brigade_id, owner_id)
        )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


# --- ручные зоны местности (болото, вода, зона ДРГ, охранная зона…) ---


def add_zone(data: dict[str, Any], owner_id: int) -> int:
    connection: sqlite3.Connection = _get_connection()
    try:
        cursor: sqlite3.Cursor = connection.execute(
            f"INSERT INTO zones (owner_id, {', '.join(_ZONE_FIELDS)}) VALUES (?{', ?' * len(_ZONE_FIELDS)})",
            (owner_id, *(data[field] for field in _ZONE_FIELDS)),
        )
        connection.commit()
        return int(cursor.lastrowid)
    finally:
        connection.close()


def get_all_zones(owner_id: int) -> list[dict[str, Any]]:
    connection: sqlite3.Connection = _get_connection()
    try:
        rows: list[sqlite3.Row] = connection.execute(
            f"SELECT id, {', '.join(_ZONE_FIELDS)} FROM zones WHERE owner_id = ? ORDER BY id", (owner_id,)
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def delete_zone(zone_id: int, owner_id: int) -> bool:
    connection: sqlite3.Connection = _get_connection()
    try:
        cursor: sqlite3.Cursor = connection.execute("DELETE FROM zones WHERE id = ? AND owner_id = ?", (zone_id, owner_id))
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


# --- экспертиза и настройки ---


def get_scores(owner_id: int) -> list[list[float]] | None:
    connection: sqlite3.Connection = _get_connection()
    try:
        row: sqlite3.Row | None = connection.execute(
            "SELECT scores FROM expertise WHERE owner_id = ?", (owner_id,)
        ).fetchone()
        return json.loads(row["scores"]) if row is not None else None
    finally:
        connection.close()


def save_scores(owner_id: int, scores: list[list[float]]) -> None:
    connection: sqlite3.Connection = _get_connection()
    try:
        connection.execute(
            "INSERT INTO expertise (owner_id, scores) VALUES (?, ?) "
            "ON CONFLICT(owner_id) DO UPDATE SET scores = excluded.scores",
            (owner_id, json.dumps(scores)),
        )
        connection.commit()
    finally:
        connection.close()


def get_setting(owner_id: int, key: str, default: Any = None) -> Any:
    connection: sqlite3.Connection = _get_connection()
    try:
        row: sqlite3.Row | None = connection.execute(
            "SELECT value FROM settings WHERE owner_id = ? AND key = ?", (owner_id, key)
        ).fetchone()
        return json.loads(row["value"]) if row is not None else default
    finally:
        connection.close()


def set_setting(owner_id: int, key: str, value: Any) -> None:
    connection: sqlite3.Connection = _get_connection()
    try:
        connection.execute(
            "INSERT INTO settings (owner_id, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value",
            (owner_id, key, json.dumps(value)),
        )
        connection.commit()
    finally:
        connection.close()


# --- пользователи ---


def count_users() -> int:
    connection: sqlite3.Connection = _get_connection()
    try:
        row: sqlite3.Row = connection.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        return int(row["cnt"])
    finally:
        connection.close()


def add_user(username: str, password_hash: str, display_name: str) -> int:
    connection: sqlite3.Connection = _get_connection()
    try:
        cursor: sqlite3.Cursor = connection.execute(
            "INSERT INTO users (username, password_hash, display_name) VALUES (?, ?, ?)",
            (username, password_hash, display_name),
        )
        connection.commit()
        return int(cursor.lastrowid)
    finally:
        connection.close()


def get_user_by_username(username: str) -> dict[str, Any] | None:
    connection: sqlite3.Connection = _get_connection()
    try:
        row: sqlite3.Row | None = connection.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        connection.close()


def get_user_by_id(user_id: int) -> dict[str, Any] | None:
    connection: sqlite3.Connection = _get_connection()
    try:
        row: sqlite3.Row | None = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row is not None else None
    finally:
        connection.close()
