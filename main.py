"""СППР ТП: очередь восстановления ж/д объектов, план для бригад, склады СВМК, помощник."""

import json
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from shapely.geometry import shape

from core import auth
from core.assistant import DEFAULT_MODEL, AssistantContext, ollama_available, run_assistant
from core.depot import depot_calculation, depot_coverage
from core.priority_method import DEFAULT_SCORES, FINAL_CRITERIA, evaluate_expertise
from core.ranking import brigades_from_rows, build_plan
from core.strike import apply_strike
from core.suitability import (
    CSV_HEADER, HazardSite, ManualZone, SuitabilityParams, build_grid, cells_to_csv_rows,
    evaluate_background, evaluate_grid, split_objects,
)
from map_server.osm_features import osm_store
from map_server.terrain import VARIANTS, lonlat_to_tile, terrain_store, variant_tiles
from core.schemas import (
    AssistantRequest,
    BackgroundRequest,
    BrigadeCreate,
    BrigadePatch,
    BrigadeResponse,
    ExpertiseUpdate,
    ObjectCreate,
    ObjectImportError,
    ObjectPatch,
    ObjectResponse,
    ObjectsImportReport,
    SettingsUpdate,
    StatusUpdate,
    StrikeRequest,
    SuitabilityRequest,
    UserLogin,
    ZoneCreate,
    ZoneResponse,
    UserRegister,
    UserResponse,
)
from database import db
from map_server.mbtiles_reader import mbtiles_reader

DEFAULT_DEADLINE_DAYS: float = 10.0


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    db.init_db()
    yield


app: FastAPI = FastAPI(title="СППР ТП", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates: Jinja2Templates = Jinja2Templates(directory="templates")
_STATIC_VERSION: str = str(int(time.time()))


@app.middleware("http")
async def add_no_cache_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    response: Response = await call_next(request)
    if not request.url.path.startswith(("/static/", "/tiles/")):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return response


def _user_from_session(session: str | None) -> dict[str, Any] | None:
    payload: dict[str, Any] | None = auth.verify_session_token(session) if session else None
    return db.get_user_by_id(payload["user_id"]) if payload else None


def get_current_user(session: str | None = Cookie(default=None)) -> dict[str, Any]:
    if session is None:
        raise HTTPException(status_code=401, detail="Требуется авторизация — войдите в систему")
    user: dict[str, Any] | None = _user_from_session(session)
    if user is None:
        raise HTTPException(status_code=401, detail="Сессия недействительна или истекла — войдите снова")
    return user


def _set_session_cookie(response: Response, user_id: int, username: str) -> None:
    response.set_cookie(
        key=auth.SESSION_COOKIE_NAME,
        value=auth.create_session_token(user_id=user_id, username=username),
        max_age=auth.SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
    )


# --- страницы и вход ---


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request=request, name="login.html", context={"static_version": _STATIC_VERSION})


@app.post("/api/auth/register", response_model=UserResponse, status_code=201)
async def register(payload: UserRegister, response: Response) -> UserResponse:
    if db.get_user_by_username(payload.username) is not None:
        raise HTTPException(status_code=400, detail="Пользователь с таким логином уже существует")
    display_name: str = payload.display_name or payload.username
    user_id: int = db.add_user(
        username=payload.username, password_hash=auth.hash_password(payload.password), display_name=display_name
    )
    _set_session_cookie(response, user_id, payload.username)
    return UserResponse(id=user_id, username=payload.username, display_name=display_name)


@app.post("/api/auth/login", response_model=UserResponse)
async def login(payload: UserLogin, response: Response) -> UserResponse:
    user: dict[str, Any] | None = db.get_user_by_username(payload.username)
    if user is None or not auth.verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Неверный логин или пароль")
    _set_session_cookie(response, user["id"], user["username"])
    return UserResponse(id=user["id"], username=user["username"], display_name=user["display_name"])


@app.post("/api/auth/logout")
async def logout(response: Response) -> dict[str, str]:
    response.delete_cookie(auth.SESSION_COOKIE_NAME)
    return {"message": "Выход выполнен"}


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> Response:
    user: dict[str, Any] | None = _user_from_session(request.cookies.get(auth.SESSION_COOKIE_NAME))
    if user is None:
        return RedirectResponse(url="/login")
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"username": user["username"], "display_name": user["display_name"], "static_version": _STATIC_VERSION},
    )


@app.get("/plan/print", response_class=HTMLResponse)
async def plan_print(request: Request) -> Response:
    user: dict[str, Any] | None = _user_from_session(request.cookies.get(auth.SESSION_COOKIE_NAME))
    if user is None:
        return RedirectResponse(url="/login")
    plan: dict[str, Any] = _plan_for(user["id"])
    return templates.TemplateResponse(
        request=request,
        name="plan_print.html",
        context={"plan": plan, "display_name": user["display_name"], "static_version": _STATIC_VERSION,
                 "generated_at": time.strftime("%d.%m.%Y %H:%M")},
    )


# --- объекты направления ---


@app.get("/api/objects", response_model=list[ObjectResponse])
async def list_objects(current_user: dict = Depends(get_current_user)) -> list[ObjectResponse]:
    return [ObjectResponse(**obj) for obj in db.get_all_objects(owner_id=current_user["id"])]


@app.post("/api/objects", response_model=ObjectResponse)
async def create_object(obj: ObjectCreate, current_user: dict = Depends(get_current_user)) -> ObjectResponse:
    new_id: int = db.add_object(obj.model_dump(), owner_id=current_user["id"])
    return ObjectResponse(id=new_id, **obj.model_dump())


@app.patch("/api/objects/{obj_id}")
async def patch_object(obj_id: int, payload: ObjectPatch, current_user: dict = Depends(get_current_user)) -> dict[str, str]:
    fields: dict[str, Any] = payload.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=400, detail="Нет полей для изменения")
    if not db.update_object(obj_id, fields, owner_id=current_user["id"]):
        raise HTTPException(status_code=404, detail=f"Объект с id={obj_id} не найден")
    return {"message": "Объект обновлён"}


@app.patch("/api/objects/{obj_id}/status")
async def set_status(obj_id: int, payload: StatusUpdate, current_user: dict = Depends(get_current_user)) -> dict[str, str]:
    if not db.update_status(obj_id, payload.status, owner_id=current_user["id"]):
        raise HTTPException(status_code=404, detail=f"Объект с id={obj_id} не найден")
    return {"message": "Статус обновлён"}


@app.delete("/api/objects/{obj_id}")
async def remove_object(obj_id: int, current_user: dict = Depends(get_current_user)) -> dict[str, str]:
    if not db.delete_object(obj_id, owner_id=current_user["id"]):
        raise HTTPException(status_code=404, detail=f"Объект с id={obj_id} не найден")
    return {"message": f"Объект с id={obj_id} удалён"}


@app.delete("/api/objects")
async def clear_objects(current_user: dict = Depends(get_current_user)) -> dict[str, str]:
    db.clear_all_objects(owner_id=current_user["id"])
    return {"message": "Объекты удалены"}


@app.post("/api/objects/import", response_model=ObjectsImportReport)
async def import_objects_file(file: UploadFile, current_user: dict = Depends(get_current_user)) -> ObjectsImportReport:
    try:
        raw_data: Any = json.loads(await file.read())
    except json.JSONDecodeError as error:
        raise HTTPException(status_code=400, detail=f"Некорректный JSON ({file.filename}): {error}") from error
    if not isinstance(raw_data, list):
        raise HTTPException(status_code=400, detail="Ожидается JSON-массив объектов")

    valid_objects: list[dict[str, Any]] = []
    errors: list[ObjectImportError] = []
    for index, item in enumerate(raw_data):
        if not isinstance(item, dict):
            errors.append(ObjectImportError(index=index, error="элемент должен быть JSON-объектом"))
            continue
        try:
            valid_objects.append(ObjectCreate(**item).model_dump())
        except ValidationError as error:
            errors.append(ObjectImportError(index=index, error=error.errors(include_url=False)))

    imported_ids: list[int] = db.add_objects_bulk(valid_objects, owner_id=current_user["id"]) if valid_objects else []
    return ObjectsImportReport(imported_count=len(imported_ids), error_count=len(errors), errors=errors)


# --- бригады ---


@app.get("/api/brigades", response_model=list[BrigadeResponse])
async def list_brigades(current_user: dict = Depends(get_current_user)) -> list[BrigadeResponse]:
    return [BrigadeResponse(**b) for b in db.get_all_brigades(owner_id=current_user["id"])]


@app.post("/api/brigades", response_model=BrigadeResponse)
async def create_brigade(payload: BrigadeCreate, current_user: dict = Depends(get_current_user)) -> BrigadeResponse:
    new_id: int = db.add_brigade(payload.model_dump(), owner_id=current_user["id"])
    return BrigadeResponse(id=new_id, **payload.model_dump())


@app.patch("/api/brigades/{brigade_id}")
async def patch_brigade(brigade_id: int, payload: BrigadePatch, current_user: dict = Depends(get_current_user)) -> dict[str, str]:
    fields: dict[str, Any] = payload.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=400, detail="Нет полей для изменения")
    if not db.update_brigade(brigade_id, fields, owner_id=current_user["id"]):
        raise HTTPException(status_code=404, detail=f"Бригада с id={brigade_id} не найдена")
    return {"message": "Бригада обновлена"}


@app.delete("/api/brigades/{brigade_id}")
async def remove_brigade(brigade_id: int, current_user: dict = Depends(get_current_user)) -> dict[str, str]:
    if not db.delete_brigade(brigade_id, owner_id=current_user["id"]):
        raise HTTPException(status_code=404, detail=f"Бригада с id={brigade_id} не найдена")
    return {"message": "Бригада удалена"}


# --- удар противника ---


def _do_strike(owner_id: int, lat: float, lng: float, radius_km: float, loss: float, damage_objects: bool) -> dict[str, Any]:
    result: dict[str, Any] = apply_strike(
        db.get_all_objects(owner_id=owner_id), db.get_all_brigades(owner_id=owner_id),
        lat, lng, radius_km, loss, damage_objects,
    )
    for obj in result["objects"]:
        db.update_status(obj["id"], "damaged", owner_id=owner_id)
    for brigade in result["brigades"]:
        db.update_brigade(brigade["id"], {"strength": brigade["strength"]}, owner_id=owner_id)
    return result


@app.post("/api/strike")
def strike(payload: StrikeRequest, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    try:
        return _do_strike(current_user["id"], payload.lat, payload.lng, payload.radius_km,
                          payload.brigade_loss_percent, payload.damage_objects)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


# --- настройки ---


def _settings_for(owner_id: int) -> dict[str, Any]:
    return {
        "online_tiles": bool(db.get_setting(owner_id, "online_tiles", False)),
        "deadline_days": float(db.get_setting(owner_id, "deadline_days", DEFAULT_DEADLINE_DAYS)),
        "ollama_model": str(db.get_setting(owner_id, "ollama_model", DEFAULT_MODEL)),
        "tile_cache": mbtiles_reader.cache_stats(),
    }


@app.get("/api/settings")
async def get_settings(current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    return _settings_for(current_user["id"])


@app.patch("/api/settings")
async def patch_settings(payload: SettingsUpdate, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    for key, value in payload.model_dump(exclude_unset=True).items():
        if value is not None:
            db.set_setting(current_user["id"], key, value)
    return _settings_for(current_user["id"])


# --- экспертиза, план, склады ---


def _expertise_for(owner_id: int) -> dict[str, Any]:
    scores: list[list[float]] = db.get_scores(owner_id) or DEFAULT_SCORES
    result: dict[str, Any] = evaluate_expertise(scores)
    result["scores"] = scores
    result["criteria_list"] = [{"key": c.key, "title": c.title} for c in FINAL_CRITERIA]
    return result


def _places_for(owner_id: int) -> tuple[dict[str, int], dict[str, Any]]:
    expertise: dict[str, Any] = _expertise_for(owner_id)
    return {c.key: p for c, p in zip(FINAL_CRITERIA, expertise["priority"])}, expertise


def _plan_for(owner_id: int, deadline_days: float | None = None) -> dict[str, Any]:
    places, expertise = _places_for(owner_id)
    deadline: float = deadline_days or float(db.get_setting(owner_id, "deadline_days", DEFAULT_DEADLINE_DAYS))
    plan: dict[str, Any] = build_plan(
        db.get_all_objects(owner_id=owner_id),
        places,
        brigades_from_rows(db.get_all_brigades(owner_id=owner_id)),
        deadline_days=deadline,
    )
    plan["kendall_w"] = expertise["kendall_w"]
    plan["consistent"] = expertise["consistent"]
    plan["hazard_warnings"] = _hazard_warnings(owner_id)
    return plan


def _hazard_sites(owner_id: int) -> list[HazardSite]:
    return [
        HazardSite(name=o["name"], lat=o["lat"], lng=o["lng"], exclusion_km=float(o.get("hazard_radius_km") or 0),
                   kind=str(o.get("hazard_type") or "other"))
        for o in db.get_all_objects(owner_id=owner_id) if o.get("hazard")
    ]


def _hazard_warnings(owner_id: int) -> list[dict[str, Any]]:
    """Бригады и объекты, попавшие в красный радиус опасных объектов."""
    from core.ranking import haversine_km

    warnings: list[dict[str, Any]] = []
    sites: list[HazardSite] = [h for h in _hazard_sites(owner_id) if h.exclusion_km > 0]
    for site in sites:
        for b in db.get_all_brigades(owner_id=owner_id):
            d: float = haversine_km(site.lat, site.lng, b["lat"], b["lng"])
            if d <= site.exclusion_km:
                warnings.append({"kind": "brigade", "id": b["id"], "name": b["name"], "hazard": site.name,
                                 "distance_km": round(d, 1), "radius_km": site.exclusion_km})
    return warnings


@app.get("/api/expertise")
async def get_expertise(current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    return _expertise_for(current_user["id"])


@app.put("/api/expertise")
async def put_expertise(payload: ExpertiseUpdate, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    if any(len(row) != len(FINAL_CRITERIA) for row in payload.scores):
        raise HTTPException(status_code=400, detail=f"У каждого эксперта должно быть {len(FINAL_CRITERIA)} оценки")
    try:
        evaluate_expertise(payload.scores)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    db.save_scores(current_user["id"], payload.scores)
    return _expertise_for(current_user["id"])


@app.delete("/api/expertise")
async def reset_expertise(current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    db.save_scores(current_user["id"], DEFAULT_SCORES)
    return _expertise_for(current_user["id"])


@app.get("/api/plan")
def get_plan(deadline_days: float | None = None, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    if deadline_days is not None:
        db.set_setting(current_user["id"], "deadline_days", deadline_days)
    try:
        return _plan_for(current_user["id"])
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/depot/calculate")
def depot_calculate(orr_shape: str = "polygon", current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    places, _ = _places_for(current_user["id"])
    try:
        return depot_calculation(db.get_all_objects(owner_id=current_user["id"]), places, orr_shape=orr_shape)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/depot/coverage")
async def depot_coverage_check(
    lat: float, lng: float, speed_kmh: float = 40.0, current_user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    places, _ = _places_for(current_user["id"])
    try:
        return depot_coverage(db.get_all_objects(owner_id=current_user["id"]), places, lat, lng, speed_kmh)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


# --- ручные зоны местности ---


@app.get("/api/zones", response_model=list[ZoneResponse])
async def list_zones(current_user: dict = Depends(get_current_user)) -> list[ZoneResponse]:
    return [ZoneResponse(id=z["id"], name=z["name"], kind=z["kind"], value=z["value"], geojson=json.loads(z["geojson"]))
            for z in db.get_all_zones(owner_id=current_user["id"])]


@app.post("/api/zones", response_model=ZoneResponse)
async def create_zone(payload: ZoneCreate, current_user: dict = Depends(get_current_user)) -> ZoneResponse:
    try:
        geometry = shape(payload.geojson)
    except (ValueError, TypeError, KeyError) as error:
        raise HTTPException(status_code=400, detail=f"Некорректная геометрия зоны: {error}") from error
    if geometry.is_empty or geometry.geom_type not in ("Polygon", "MultiPolygon"):
        raise HTTPException(status_code=400, detail="Зона должна быть полигоном")
    data = payload.model_dump()
    data["geojson"] = json.dumps(payload.geojson)
    new_id: int = db.add_zone(data, owner_id=current_user["id"])
    return ZoneResponse(id=new_id, **payload.model_dump())


@app.delete("/api/zones/{zone_id}")
async def remove_zone(zone_id: int, current_user: dict = Depends(get_current_user)) -> dict[str, str]:
    if not db.delete_zone(zone_id, owner_id=current_user["id"]):
        raise HTTPException(status_code=404, detail=f"Зона с id={zone_id} не найдена")
    return {"message": "Зона удалена"}


# --- пригодность территории для склада (СВМ-2 v7) ---

_last_suitability: dict[int, dict[str, Any]] = {}


# --- фоновая загрузка местности (OSM) ---
# Запрос к Overpass идёт 1–3 минуты, поэтому выполняется в отдельном потоке: сервер продолжает
# отвечать, интерфейс опрашивает /api/osm/status и пересчитывает карту, когда район загружен.

_osm_job: dict[str, Any] = {"running": False, "done": 0, "total": 0, "errors": [], "version": 0}
_osm_queue: list[tuple[float, float, float, float]] = []
_osm_lock = threading.Lock()


def _osm_worker() -> None:
    while True:
        with _osm_lock:
            if not _osm_queue:
                _osm_job["running"] = False
                return
            bbox = _osm_queue[0]
        try:
            if not osm_store.covered(*bbox):
                osm_store.fetch_region(*bbox)
        except Exception as error:  # сеть недоступна и т. п. — расчёт остаётся на имеющихся данных
            _osm_job["errors"].append(str(error))
        with _osm_lock:
            if _osm_queue and _osm_queue[0] == bbox:
                _osm_queue.pop(0)
            _osm_job["done"] += 1
            _osm_job["version"] += 1


def _osm_enqueue(bbox: tuple[float, float, float, float]) -> bool:
    """Ставит район в очередь загрузки. True — район ждёт загрузки или уже грузится."""
    bbox = tuple(round(v, 4) for v in bbox)  # type: ignore[assignment]
    with _osm_lock:
        if bbox not in _osm_queue:
            if not _osm_job["running"]:
                _osm_job.update(done=0, total=0, errors=[])
            _osm_queue.append(bbox)
            _osm_job["total"] += 1
        if not _osm_job["running"]:
            _osm_job["running"] = True
            threading.Thread(target=_osm_worker, daemon=True).start()
    return True


@app.get("/api/osm/status")
def osm_status(current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    with _osm_lock:
        return {**_osm_job, "errors": list(_osm_job["errors"][-3:]), "queued": len(_osm_queue)}


@app.post("/api/osm/stop")
def osm_stop(current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """Снимает с очереди районы, загрузка которых ещё не началась."""
    with _osm_lock:
        del _osm_queue[1:]
    return {"status": "ok"}


def _manual_zones(owner_id: int) -> list[ManualZone]:
    zones: list[ManualZone] = []
    for z in db.get_all_zones(owner_id=owner_id):
        try:
            zones.append(ManualZone(kind=z["kind"], geometry=shape(json.loads(z["geojson"])), value=float(z["value"]), name=z["name"]))
        except (ValueError, TypeError, KeyError):
            continue
    return zones


def _suitability_area(
    owner_id: int, group: list[dict[str, Any]], places: dict[str, int], payload: SuitabilityRequest,
    params: SuitabilityParams, zones: list[ManualZone],
) -> dict[str, Any]:
    """Один склад: M1–M3 и Ω по своей группе объектов, сетка, кандидаты, условие доставки."""
    # блок 1: M1–M3 и окружность Ω — как их строит исходная программа складов
    depot: dict[str, Any] = depot_calculation(group, places, orr_shape="circle")
    prior_by_id: dict[int, float] = {o["id"]: o["prior"] for o in depot["objects"]}
    objects = [{**o, "prior": prior_by_id.get(o["id"], 0.0)} for o in group]
    m_points = {k: (depot[k]["lat"], depot[k]["lng"]) for k in ("m1", "m2", "m3")}
    circle: dict[str, float] = depot["circle"]

    grid = build_grid(circle, params)
    # местность нужна шире окружности: радиусы влияния ПОО (10 км) и дороги до объектов ТП
    lats = [o["lat"] for o in objects]
    lngs = [o["lng"] for o in objects]
    south, west, north, east = grid.data_bbox(margin_km=12.0)
    south, north = min(south, min(lats) - 0.02), max(north, max(lats) + 0.02)
    west, east = min(west, min(lngs) - 0.03), max(east, max(lngs) + 0.03)

    osm_features: dict[str, list[dict[str, Any]]] = {}
    osm_pending: bool = False
    if payload.use_osm:
        # район догружается в фоне: расчёт сразу идёт по имеющимся данным и не ждёт сети
        if payload.fetch_missing and not osm_store.covered(south, west, north, east):
            osm_pending = _osm_enqueue((south, west, north, east))
        osm_features = osm_store.features_in(south, west, north, east)

    result: dict[str, Any] = evaluate_grid(
        m_points, circle, objects, _hazard_sites(owner_id), zones, osm_features,
        terrain_store if payload.use_terrain else None, params, allow_online=payload.fetch_missing,
    )
    result["m_points"] = {k: {"lat": v[0], "lng": v[1]} for k, v in m_points.items()}
    result["osm_pending"] = osm_pending
    result["osm_covered"] = osm_store.covered(south, west, north, east) if payload.use_osm else False
    result["objects"] = [{"id": o["id"], "name": o["name"]} for o in objects]
    return result


@app.post("/api/suitability")
def suitability(payload: SuitabilityRequest, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    owner_id: int = current_user["id"]
    objects: list[dict[str, Any]] = db.get_all_objects(owner_id=owner_id)
    if not objects:
        raise HTTPException(status_code=400, detail="Нет объектов — добавьте объекты направления")
    places, _ = _places_for(owner_id)
    params = SuitabilityParams(
        step_km=payload.step_km, speed_kmh=payload.speed_kmh, load_hours=payload.load_hours,
        weights=(payload.weights[0], payload.weights[1], payload.weights[2]), group_side=payload.group_side,
        min_radius_km=payload.min_radius_km,
    )
    zones = _manual_zones(owner_id)
    # Число складов: задано оператором или подбирается — наименьшее, при котором у каждой
    # группы объектов находится площадка с доставкой в срок (допущение, в статье не задано).
    auto: bool = payload.depots == 0
    variants = range(1, min(5, len(objects)) + 1) if auto else [min(payload.depots, len(objects))]
    areas: list[dict[str, Any]] = []
    try:
        for count in variants:
            areas = [_suitability_area(owner_id, group, places, payload, params, zones) for group in split_objects(objects, count)]
            if all(area["best"] for area in areas):
                break
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    for number, area in enumerate(areas, start=1):
        area["number"] = number
    result: dict[str, Any] = {
        **areas[0], "areas": areas, "depots": len(areas), "depots_auto": auto,
        "all_delivered": all(area["best"] for area in areas),
        "terrain_variant": terrain_store.variant, "hazard_warnings": _hazard_warnings(owner_id),
    }
    _last_suitability[owner_id] = result
    return result


@app.post("/api/suitability/background")
def suitability_background(payload: BackgroundRequest, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """Пригодность местности K_тер для всей видимой части карты (без догрузки из сети)."""
    owner_id: int = current_user["id"]
    objects: list[dict[str, Any]] = db.get_all_objects(owner_id=owner_id)
    places, _ = _places_for(owner_id)
    try:
        prior_by_id = {o["id"]: o["prior"] for o in depot_calculation(objects, places, orr_shape="circle")["objects"]}
    except ValueError:
        prior_by_id = {}
    objects = [{**o, "prior": prior_by_id.get(o["id"], 0.0)} for o in objects]
    south, west, north, east = payload.south, payload.west, payload.north, payload.east
    if north <= south or east <= west:
        raise HTTPException(status_code=400, detail="Неверная рамка карты")
    margin: float = 0.1   # ≈ 10 км: радиусы влияния ПОО и дорог
    osm_features = osm_store.features_in(south - margin, west - margin, north + margin, east + margin)
    result = evaluate_background(
        (south, west, north, east), objects, _hazard_sites(owner_id), _manual_zones(owner_id), osm_features,
        terrain_store, SuitabilityParams(speed_kmh=payload.speed_kmh), max_cells=payload.max_cells, allow_online=False,
    )
    result["osm_covered"] = osm_store.covered(south, west, north, east)
    return result


@app.get("/api/suitability/export.csv")
async def suitability_export(current_user: dict = Depends(get_current_user)) -> Response:
    """Атрибутивная таблица последнего расчёта: все ячейки Ω каждого склада, ранжированные по SSI."""
    import csv
    import io

    result = _last_suitability.get(current_user["id"])
    if result is None:
        raise HTTPException(status_code=404, detail="Сначала рассчитайте карту пригодности")
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    for area in result.get("areas", [result]):
        writer.writerow([f"Склад {area.get('number', 1)}", "объекты: " + ", ".join(o["name"] for o in area.get("objects", []))])
        writer.writerow(CSV_HEADER)
        writer.writerows(cells_to_csv_rows(area))
        writer.writerow([])
        writer.writerow(["кандидат", "ячейки", "SSI", "K_тер", "статус", "объект", "путь_км", "по_дорогам", "T_факт_ч", "T_пл_ч"])
        for candidate in area["candidates"]:
            for d in candidate["delivery"]:
                writer.writerow([candidate["rank"], " ".join(candidate["cells"]), candidate["ssi"], candidate["k_ter"],
                                 candidate["status"], d["object"], d["distance_km"], "да" if d["by_road"] else "нет (прямая × 1,3)",
                                 d["t_fact_hours"], d["t_plan_hours"]])
        writer.writerow([])
    return Response(
        content="﻿" + buffer.getvalue(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="svm2_suitability.csv"'},
    )


# --- база рельефа ---

_terrain_job: dict[str, Any] = {"running": False, "done": 0, "total": 0, "failed": 0, "zoom": None, "bbox": None}


def _terrain_download(zoom: int, bbox: tuple[float, float, float, float] | None) -> None:
    """bbox=None — весь район активного варианта базы."""
    if bbox is None:
        tiles = variant_tiles(terrain_store.variant, zoom)
    else:
        south, west, north, east = bbox
        x0, y0 = lonlat_to_tile(west, north, zoom)
        x1, y1 = lonlat_to_tile(east, south, zoom)
        tiles = [(x, y) for y in range(min(y0, y1), max(y0, y1) + 1) for x in range(min(x0, x1), max(x0, x1) + 1)]
    _terrain_job.update(running=True, done=0, failed=0, total=len(tiles), zoom=zoom, bbox=bbox)
    try:
        for x, y in tiles:
            if not _terrain_job["running"]:
                break
            if terrain_store.has_tile(zoom, x, y) or terrain_store.get_tile_bytes(zoom, x, y, True) is not None:
                _terrain_job["done"] += 1
            else:
                _terrain_job["failed"] += 1
    finally:
        _terrain_job["running"] = False


def _terrain_variants() -> list[dict[str, Any]]:
    """Оба варианта базы рельефа с размером на диске и покрытием района на зуме 8."""
    import sqlite3

    result: list[dict[str, Any]] = []
    for name, info in VARIANTS.items():
        path = info["path"]
        tiles: int = 0
        z8: int = 0
        if path.exists():
            connection = sqlite3.connect(path, timeout=30)
            try:
                tiles = int(connection.execute("SELECT COUNT(*) FROM tiles").fetchone()[0])
                z8 = int(connection.execute("SELECT COUNT(*) FROM tiles WHERE zoom_level = 8").fetchone()[0])
            except sqlite3.Error:
                pass
            finally:
                connection.close()
        need: int = len(variant_tiles(name, 8))
        result.append({
            "name": name, "title": info["title"], "active": name == terrain_store.variant,
            "bytes": path.stat().st_size if path.exists() else 0, "tiles": tiles,
            "z8_have": min(z8, need), "z8_need": need,
        })
    return result


@app.get("/api/terrain/status")
async def terrain_status(current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    return {
        "terrain": terrain_store.stats(), "osm": osm_store.stats(), "job": dict(_terrain_job),
        "variant": terrain_store.variant, "variants": _terrain_variants(),
    }


@app.post("/api/terrain/variant")
async def terrain_set_variant(name: str, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    if _terrain_job["running"]:
        raise HTTPException(status_code=409, detail="Сначала остановите загрузку рельефа")
    try:
        terrain_store.set_variant(name)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"variant": terrain_store.variant, "variants": _terrain_variants()}


@app.post("/api/terrain/download")
async def terrain_download(
    zoom: int = 8, south: float = -85, west: float = -180, north: float = 85, east: float = 180,
    whole_variant: bool = False,
    current_user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    if _terrain_job["running"]:
        raise HTTPException(status_code=409, detail="Загрузка рельефа уже идёт")
    if not 2 <= zoom <= 13:
        raise HTTPException(status_code=400, detail="Зум рельефа от 2 до 13")
    bbox = None if whole_variant else (south, west, north, east)
    threading.Thread(target=_terrain_download, args=(zoom, bbox), daemon=True).start()
    return {"message": "Загрузка запущена", "zoom": zoom}


@app.post("/api/terrain/download/stop")
async def terrain_download_stop(current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    _terrain_job["running"] = False
    return {"message": "Остановлено"}


@app.get("/api/terrain/sample")
async def terrain_sample(lat: float, lng: float, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    sample = terrain_store.sample(lat, lng, allow_online=bool(db.get_setting(current_user["id"], "online_tiles", False)) or True)
    if sample is None:
        raise HTTPException(status_code=404, detail="Нет данных рельефа для этой точки")
    return sample


# --- помощник ---


def _assistant_context(owner_id: int) -> AssistantContext:
    def add_object(data: dict[str, Any]) -> int:
        return db.add_object(ObjectCreate(**data).model_dump(), owner_id=owner_id)

    def add_brigade(data: dict[str, Any]) -> int:
        return db.add_brigade(BrigadeCreate(**data).model_dump(), owner_id=owner_id)

    return AssistantContext(
        get_objects=lambda: db.get_all_objects(owner_id=owner_id),
        get_brigades=lambda: db.get_all_brigades(owner_id=owner_id),
        set_object_status=lambda obj_id, status: db.update_status(obj_id, status, owner_id=owner_id),
        set_brigade_strength=lambda b_id, strength: db.update_brigade(b_id, {"strength": strength}, owner_id=owner_id),
        set_brigade_position=lambda b_id, lat, lng: db.update_brigade(b_id, {"lat": lat, "lng": lng}, owner_id=owner_id),
        add_object=add_object,
        add_brigade=add_brigade,
        get_deadline=lambda: float(db.get_setting(owner_id, "deadline_days", DEFAULT_DEADLINE_DAYS)),
        set_deadline=lambda days: db.set_setting(owner_id, "deadline_days", days),
        compute_plan=lambda: _plan_for(owner_id),
        strike=lambda lat, lng, radius, loss: _do_strike(owner_id, lat, lng, radius, loss, True),
        model=str(db.get_setting(owner_id, "ollama_model", DEFAULT_MODEL)),
    )


@app.get("/api/assistant/status")
async def assistant_status(current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    return ollama_available(str(db.get_setting(current_user["id"], "ollama_model", DEFAULT_MODEL)))


@app.post("/api/assistant")
def assistant_chat(payload: AssistantRequest, current_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    ctx: AssistantContext = _assistant_context(current_user["id"])
    try:
        return run_assistant(payload.message, payload.history, ctx, use_llm=payload.use_llm)
    except (ValidationError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


# --- карта ---


@app.get("/tiles/{z}/{x}/{y}.png")
def get_tile(z: int, x: int, y: int, session: str | None = Cookie(default=None)) -> Response:
    user: dict[str, Any] | None = _user_from_session(session)
    allow_online: bool = bool(user and db.get_setting(user["id"], "online_tiles", False))
    tile_data: bytes | None = mbtiles_reader.get_tile(z, x, y, allow_online=allow_online)
    if tile_data is None:
        raise HTTPException(status_code=404, detail=f"Тайл {z}/{x}/{y} не найден")
    media_type: str = "image/jpeg" if tile_data[:3] == b"\xff\xd8\xff" else "image/png"
    return Response(content=tile_data, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})
