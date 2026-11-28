"""Pydantic-схемы API."""

from typing import Any, Literal

from pydantic import BaseModel, Field

ObjectType = Literal["bridge", "station", "stretch", "tunnel", "other"]
Role = Literal["barrier", "node", "pass"]
Status = Literal["intact", "damaged", "in_repair", "restored"]
HazardType = Literal["chemical", "radiation", "dam", "ammo", "fuel", "other"]
ZoneKind = Literal["exclusion", "penalty", "bonus", "forest"]


class ObjectCreate(BaseModel):
    name: str = Field(..., min_length=1, description="Название объекта")
    lat: float = Field(..., ge=-90, le=90, description="Широта")
    lng: float = Field(..., ge=-180, le=180, description="Долгота")
    obj_type: ObjectType = Field("other", description="Тип объекта")
    role: Role = Field(..., description="Роль в сети: барьерный / узловой / проходной")
    cargo: float = Field(..., ge=0, description="Грузонапряжённость, млн т·км/км в год")
    labor: float = Field(..., gt=0, description="Трудоёмкость восстановления, чел·ч")
    status: Status = Field("intact", description="Состояние объекта")
    # параметры для методики размещения складов СВМК (гл. 2.2)
    q_max: float = Field(0, ge=0, description="Максимальный объём восстановления, т (0 — оценить по трудоёмкости)")
    t_pd_hours: float = Field(8, gt=0, description="Допустимая продолжительность доставки СВМК, ч")
    p_delivery: float = Field(0.7, ge=0, le=1, description="Вероятность доставки боеприпаса к объекту")
    p_damage: float = Field(0.5, ge=0, le=1, description="Вероятность нанесения ущерба")
    strikes_count: int = Field(1, ge=0, description="Число ударов противника")
    k_vo: float | None = Field(None, gt=0, description="Коэффициент важности; пусто — из очереди восстановления")
    # потенциально опасный объект (СВМ-2): штраф окрестности и красный радиус сплошного заражения
    hazard: bool = Field(False, description="Потенциально опасный объект")
    hazard_type: HazardType | None = Field(None, description="Вид опасности")
    hazard_radius_km: float = Field(0, ge=0, le=100, description="Красный радиус, км: ни людей, ни складов")


class ObjectResponse(ObjectCreate):
    id: int


class ObjectPatch(BaseModel):
    name: str | None = Field(None, min_length=1)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    obj_type: ObjectType | None = None
    role: Role | None = None
    cargo: float | None = Field(None, ge=0)
    labor: float | None = Field(None, gt=0)
    status: Status | None = None
    q_max: float | None = Field(None, ge=0)
    t_pd_hours: float | None = Field(None, gt=0)
    p_delivery: float | None = Field(None, ge=0, le=1)
    p_damage: float | None = Field(None, ge=0, le=1)
    strikes_count: int | None = Field(None, ge=0)
    k_vo: float | None = Field(None, gt=0)
    hazard: bool | None = None
    hazard_type: HazardType | None = None
    hazard_radius_km: float | None = Field(None, ge=0, le=100)


class ZoneCreate(BaseModel):
    name: str = Field("", max_length=200)
    kind: ZoneKind = Field(..., description="exclusion — нельзя; penalty — штраф; bonus — бонус; forest — лес")
    value: float = Field(0, ge=0, le=100, description="Баллы для penalty/bonus (0 — по умолчанию методики)")
    geojson: dict[str, Any] = Field(..., description="GeoJSON Polygon в координатах lng/lat")


class ZoneResponse(ZoneCreate):
    id: int


class SuitabilityRequest(BaseModel):
    step_km: float | None = Field(None, gt=0, le=10, description="Шаг сетки, км; пусто — авто (1–2 км по методике)")
    speed_kmh: float = Field(40, gt=0)
    load_hours: float = Field(1.0, ge=0, le=24, description="Время погрузки и разгрузки, ч")
    weights: list[float] = Field([1, 1, 1], min_length=3, max_length=3)
    group_side: int = Field(1, ge=1, le=3, description="Площадка: 1 — одна ячейка, 2 — 2×2 смежные")
    min_radius_km: float = Field(3.0, ge=0.5, le=100, description="Минимальный радиус Ω, км")
    use_terrain: bool = True
    use_osm: bool = True
    fetch_missing: bool = Field(True, description="Догружать рельеф и местность из сети, если нет в базе")
    depots: int = Field(0, ge=0, le=5, description="Число складов; 0 — подобрать наименьшее, при котором доставка в срок")


class BackgroundRequest(BaseModel):
    south: float = Field(..., ge=-90, le=90)
    west: float = Field(..., ge=-180, le=180)
    north: float = Field(..., ge=-90, le=90)
    east: float = Field(..., ge=-180, le=180)
    speed_kmh: float = Field(40, gt=0)
    max_cells: int = Field(2000, ge=100, le=4000)


class StatusUpdate(BaseModel):
    status: Status


class BrigadeCreate(BaseModel):
    name: str = Field(..., min_length=1, description="Название формирования")
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    productivity: float = Field(400, gt=0, description="Производительность при 100 %, чел·ч в сутки")
    strength: float = Field(100, ge=0, le=100, description="Боеспособность, % (после потерь)")
    speed_kmh: float = Field(30, gt=0, description="Скорость выдвижения, км/ч")


class BrigadeResponse(BrigadeCreate):
    id: int


class BrigadePatch(BaseModel):
    name: str | None = Field(None, min_length=1)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    productivity: float | None = Field(None, gt=0)
    strength: float | None = Field(None, ge=0, le=100)
    speed_kmh: float | None = Field(None, gt=0)


class ObjectImportError(BaseModel):
    index: int
    error: Any


class ObjectsImportReport(BaseModel):
    imported_count: int
    error_count: int
    errors: list[ObjectImportError] = Field(default_factory=list)


class ExpertiseUpdate(BaseModel):
    scores: list[list[float]] = Field(..., description="Баллы: строка — эксперт, столбец — критерий K1'..K4'")


class AssistantRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    history: list[dict[str, str]] = Field(default_factory=list, description="Предыдущие реплики {role, content}")
    use_llm: bool = Field(True, description="Использовать Ollama; иначе только разбор команд по правилам")


class StrikeRequest(BaseModel):
    lat: float = Field(..., ge=-90, le=90, description="Центр зоны поражения")
    lng: float = Field(..., ge=-180, le=180)
    radius_km: float = Field(..., gt=0, le=500, description="Радиус зоны, км")
    brigade_loss_percent: float = Field(50, ge=0, le=100, description="Потери бригад в зоне, % состава")
    damage_objects: bool = Field(True, description="Поражать объекты в зоне")


class SettingsUpdate(BaseModel):
    online_tiles: bool | None = None
    deadline_days: float | None = Field(None, gt=0)
    ollama_model: str | None = None


class UserRegister(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=4, max_length=200)
    display_name: str = Field("", max_length=100)


class UserLogin(BaseModel):
    username: str
    password: str


class UserResponse(BaseModel):
    id: int
    username: str
    display_name: str
