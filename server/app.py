"""P4 FastAPI entry point.

Run from the project root:
    python -m uvicorn server.app:app --host 0.0.0.0 --port 8080
"""
import asyncio
import copy
import json
import logging
import os
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
from fastapi import (
    Body,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, validator

from .alarms import AlarmService
from .audit import AuditService
from .auth import AuthService, Identity
from .config_store import ConfigStore, ConfigValidationError, atomic_write
from .db import Database, HISTORY_STEPS, PROJECT_ROOT, TELEMETRY_POINTS
from .ingest import BrokerUnavailableError, Hub, IngestService
from .push import PushService
from .reports import ReportService
from .rules_store import RuleValidationError, RulesStore


log = logging.getLogger(__name__)
SERVER_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = {
    "site": "gh01",
    "broker": {
        "host": "127.0.0.1",
        "port": 1883,
        "username": "",
        "password": "",
    },
    "db_path": "server/data/p2.db",
    "wecom_webhook": "",
    "push": {
        "enabled": False,
        "subject": "mailto:admin@example.com",
        "vapid_public_key": "",
        "vapid_private_key": "",
        "subscriptions_path": "server/data/push_subscriptions.json",
        "timeout_s": 5,
    },
    "expected_devices": ["vents", "fans", "pad", "shade", "lights", "fert"],
    "thresholds": {
        "temp_high": 34,
        "hum_high": 96,
        "co2_high": 1050,
        "env_timeout_s": 30,
        "edge_timeout_s": 30,
        "device_timeout_s": 900,
    },
    "alarm_dedup_s": 600,
    "webhook_timeout_s": 5,
    "command_timeout_s": 5,
    "auth": {"enabled": False, "tokens": {}},
    "video": {
        "api_url": "http://127.0.0.1:9997",
        "public_host": "",
        "scheme": "http",
        "whep_port": 8889,
        "hls_port": 8888,
        "timeout_s": 1.5,
        "streams": [
            {"id": "cam1", "name": "1号机位 · 东侧"},
            {"id": "cam2", "name": "2号机位 · 西侧"},
            {"id": "cam3", "name": "3号机位 · 入口"},
            {"id": "cam4", "name": "4号机位 · 田间"},
        ],
    },
}


def _merge(defaults, values):
    result = copy.deepcopy(defaults)
    if not isinstance(values, dict):
        raise ValueError("configuration root must be an object")
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config():
    config_path = Path(os.environ.get("P2_CONFIG", str(SERVER_DIR / "config.yaml")))
    if not config_path.is_absolute():
        config_path = PROJECT_ROOT / config_path
    with config_path.open("r", encoding="utf-8") as handle:
        loaded = yaml.safe_load(handle) or {}
    config = _merge(DEFAULT_CONFIG, loaded)
    if "WECOM_WEBHOOK" in os.environ:
        config["wecom_webhook"] = os.environ.get("WECOM_WEBHOOK", "")
    for env_key, config_key in (
        ("MQTT_HOST", "host"), ("MQTT_PORT", "port"),
        ("MQTT_USERNAME", "username"), ("MQTT_PASSWORD", "password"),
    ):
        if env_key in os.environ:
            config["broker"][config_key] = os.environ[env_key]
    if os.environ.get("SITE"):
        config["site"] = os.environ["SITE"]
    if os.environ.get("P2_DB_PATH"):
        config["db_path"] = os.environ["P2_DB_PATH"]
    video = config.setdefault("video", {})
    for env_key, config_key in (
        ("MTX_API_URL", "api_url"),
        ("MTX_PUBLIC_HOST", "public_host"),
        ("MTX_PUBLIC_SCHEME", "scheme"),
    ):
        if os.environ.get(env_key):
            video[config_key] = os.environ[env_key]
    for env_key, config_key in (("MTX_WHEP_PORT", "whep_port"), ("MTX_HLS_PORT", "hls_port")):
        if os.environ.get(env_key):
            video[config_key] = int(os.environ[env_key])
    if "ADMIN_TOKEN" in os.environ or "GUEST_TOKEN" in os.environ:
        config.setdefault("auth", {})["enabled"] = True
        tokens = config["auth"].setdefault("tokens", {})
        if os.environ.get("ADMIN_TOKEN"):
            tokens[os.environ["ADMIN_TOKEN"]] = "admin"
        if os.environ.get("GUEST_TOKEN"):
            tokens[os.environ["GUEST_TOKEN"]] = "guest"
    config["site"] = str(config.get("site") or "gh01")
    config["broker"]["port"] = int(config["broker"].get("port", 1883))
    return config


CONFIG = load_config()


def _absolute_path(value):
    path = Path(value)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


@asynccontextmanager
async def lifespan(application):
    db_path = _absolute_path(CONFIG["db_path"])
    rules_path = Path(
        os.environ.get("P2_RULES_PATH", str(db_path.parent / "rules.json"))
    )
    if not rules_path.is_absolute():
        rules_path = PROJECT_ROOT / rules_path
    config_path = Path(os.environ.get("P2_CONFIG", str(SERVER_DIR / "config.yaml")))
    if not config_path.is_absolute():
        config_path = PROJECT_ROOT / config_path

    database = Database(db_path, alarm_dedup_s=CONFIG.get("alarm_dedup_s", 600))
    hub = Hub(maxsize=8)
    alarms = AlarmService(CONFIG, database, hub)
    push = PushService(CONFIG, PROJECT_ROOT)
    alarms.set_push(push)
    ingest = None
    reports = ReportService(database)
    try:
        alarms.start()
        ingest = IngestService(CONFIG, database, hub, alarms)
        alarms.set_ingest(ingest)
        rules = RulesStore(
            rules_path,
            PROJECT_ROOT / "edge" / "rules" / "default_rules.json",
            database,
            ingest.publish_rules_reload,
        )
        ingest.start()
        application.state.config = CONFIG
        application.state.config_path = config_path.resolve()
        application.state.config_store = ConfigStore(config_path, CONFIG)
        application.state.auth = AuthService(CONFIG)
        application.state.audit = AuditService(database)
        application.state.db = database
        application.state.hub = hub
        application.state.alarms = alarms
        application.state.ingest = ingest
        application.state.rules = rules
        application.state.reports = reports
        application.state.push = push
        yield
    finally:
        if ingest is not None:
            ingest.stop()
        await alarms.stop()
        push.close()
        database.close()


app = FastAPI(title="Strawberry Greenhouse P5", version="P5", lifespan=lifespan)


def request_token(request):
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("X-Auth-Token") or request.query_params.get("token", "")


@app.middleware("http")
async def auth_middleware(request, call_next):
    if request.url.path.startswith("/api/") and request.url.path != "/api/auth/login":
        auth = request.app.state.auth
        identity = auth.identify(request_token(request))
        request.state.identity = identity
        if not auth.enabled:
            identity = Identity("anonymous")
        elif identity.role == "anonymous":
            return JSONResponse(status_code=401, content={"detail": "authentication required"}, headers={"WWW-Authenticate": "Bearer"})
        elif not auth.authorize(identity, request.method):
            return JSONResponse(status_code=403, content={"detail": "admin role required"})
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "OPTIONS"],
    allow_headers=["*"],
)


class CommandRequest(BaseModel):
    device: str
    action: str

    @validator("device")
    def validate_device(cls, value):
        value = value.strip()
        if not value or len(value) > 128:
            raise ValueError("device must contain 1..128 characters")
        if any(char in value for char in "/+#\x00"):
            raise ValueError("device contains invalid MQTT characters")
        return value

    @validator("action")
    def validate_action(cls, value):
        if value not in ("on", "off", "toggle"):
            raise ValueError("action must be on, off or toggle")
        return value


@app.get("/api/health")
def health(request: Request):
    try:
        db_ok = request.app.state.db.ping()
    except Exception:
        db_ok = False
    return {
        "ok": bool(db_ok),
        "mqtt": "up" if request.app.state.ingest.connected else "down",
        "db": "ok" if db_ok else "error",
        "version": "P5",
    }


@app.get("/api/push/vapid")
def push_vapid(request: Request):
    service = request.app.state.push
    return {
        "enabled": service.enabled,
        "publicKey": service.public_key,
        "subscriptions": len(service.subscriptions),
    }


@app.post("/api/push/subscribe")
def push_subscribe(request: Request, payload: dict = Body(...)):
    try:
        return request.app.state.push.subscribe(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/api/video/streams")
def video_streams(request: Request):
    video = CONFIG.get("video", {})
    ready = set()
    api_url = str(video.get("api_url") or "http://127.0.0.1:9997").rstrip("/")
    try:
        timeout = max(0.2, float(video.get("timeout_s", 1.5)))
        req = urllib.request.Request(api_url + "/v3/paths/list", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        for item in payload.get("items", []):
            if item.get("ready"):
                ready.add(item.get("name"))
    except Exception as exc:
        log.warning("MediaMTX health check failed: %s", exc)

    host = str(video.get("public_host") or request.url.hostname or "127.0.0.1")
    if ":" in host and not host.startswith("["):
        host = "[" + host + "]"
    scheme = str(video.get("scheme") or "http")
    whep_port = int(video.get("whep_port", 8889))
    hls_port = int(video.get("hls_port", 8888))
    streams = []
    for item in video.get("streams", []):
        stream_id = str(item["id"])
        path = urllib.parse.quote(stream_id, safe="")
        streams.append({
            "id": stream_id,
            "name": str(item.get("name") or stream_id),
            "whep": "%s://%s:%d/%s/whep" % (scheme, host, whep_port, path),
            "hls": "%s://%s:%d/%s/index.m3u8" % (scheme, host, hls_port, path),
            "online": stream_id in ready,
        })
    return streams


@app.get("/api/overview")
def overview(request: Request):
    ingest = request.app.state.ingest
    env = ingest.latest_env
    if env is None:
        env = request.app.state.db.latest_telemetry()
    env = env or {}
    devices = ingest.latest_devices
    if not devices:
        devices = {
            item["device"]: item for item in request.app.state.db.latest_devices()
        }
    return {
        "env": env or None,
        "devices": devices,
        "alarms": request.app.state.db.latest_alarms(50),
        "safeMode": bool(env.get("safeMode", False)),
        "stale": env.get("stale", []),
        "envTs": env.get("ts"),
        "mqtt": "up" if ingest.connected else "down",
        "edge": {
            "online": ingest.edge_online,
            "ageS": ingest.heartbeat_age_s,
            "heartbeat": ingest.heartbeat,
        },
    }


@app.get("/api/history")
def history(
    request: Request,
    points: str = Query(..., min_length=1, max_length=200),
    hours: int = Query(24, ge=1, le=8760),
    step: str = Query("5m"),
):
    if step not in HISTORY_STEPS:
        raise HTTPException(status_code=422, detail="unsupported history step")
    selected = [item.strip() for item in points.split(",")]
    if not selected or any(not item for item in selected):
        raise HTTPException(status_code=422, detail="points must be a comma-separated list")
    unsupported = [item for item in selected if item not in TELEMETRY_POINTS]
    if unsupported:
        raise HTTPException(
            status_code=422, detail="unsupported points: %s" % ",".join(unsupported)
        )
    try:
        return request.app.state.db.history(selected, hours, step)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/cmd")
async def command(payload: CommandRequest, request: Request):
    try:
        ack = await request.app.state.ingest.send_command(
            payload.device, payload.action, request.state.identity.who
        )
    except BrokerUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if ack is None:
        raise HTTPException(status_code=504, detail="command acknowledgement timeout")
    return ack


@app.get("/api/report/daily")
def daily_report(request: Request, days: int = Query(7, ge=1, le=31)):
    try:
        return request.app.state.reports.daily(days)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/api/alarms")
def alarms(request: Request, limit: int = Query(50, ge=1, le=500)):
    return request.app.state.db.latest_alarms(limit)


@app.get("/api/rules")
def get_rules(request: Request):
    return request.app.state.rules.list()


@app.put("/api/rules")
def put_rules(request: Request, payload: list = Body(...)):
    # The explicit list annotation keeps FastAPI/Pydantic v1 and v2 compatible;
    # RulesStore performs the structural checks and returns precise 4xx errors.
    try:
        return request.app.state.rules.update(payload, request.state.identity.who)
    except RuleValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/api/config/export")
def export_config(request: Request):
    document = request.app.state.config_store.export_document(request.app.state.rules.list())
    request.app.state.audit.record(request, "config.export", {"schemaVersion": 1})
    content = json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8")
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="greenhouse-config.json"'},
    )


@app.post("/api/config/import")
def import_config(request: Request, payload: dict = Body(...)):
    try:
        imported = request.app.state.config_store.import_document(payload)
        if imported.get("rules") is not None:
            request.app.state.rules.update(imported["rules"], request.state.identity.who)
        current = request.app.state.config
        current.update({key: value for key, value in imported.items() if key != "rules"})
        request.app.state.alarms.reload_config(current)
        request.app.state.ingest.reload_config(current)
    except ConfigValidationError as exc:
        request.app.state.audit.record(request, "config.import", {"result": "rejected", "error": str(exc)})
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        request.app.state.audit.record(request, "config.import", {"result": "failed", "error": str(exc)})
        raise HTTPException(status_code=500, detail="configuration import failed: %s" % exc)
    request.app.state.audit.record(request, "config.import", {"result": "ok", "site": imported["site"]})
    return {"ok": True, "reloaded": True, "site": imported["site"]}


@app.post("/api/auth/login")
def login(request: Request, payload: dict = Body(...)):
    token = payload.get("token", "")
    identity = request.app.state.auth.identify(token)
    if identity.role == "anonymous":
        request.app.state.audit.record(request, "auth.login", {"result": "rejected"}, who="anonymous")
        raise HTTPException(status_code=401, detail="invalid token")
    request.app.state.audit.record(request, "auth.login", {"result": "ok"}, who=identity.who)
    return {"ok": True, "role": identity.role}


@app.get("/api/audit")
def audit_list(request: Request, limit: int = Query(50, ge=1, le=500), action: str = Query(None, max_length=128)):
    return request.app.state.db.audit_rows(limit, action)


@app.get("/api/alarms/unhandled")
def unhandled_alarms(request: Request, limit: int = Query(500, ge=1, le=500)):
    return request.app.state.db.unhandled_alarms(limit)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    auth = websocket.app.state.auth
    identity = auth.identify(websocket.query_params.get("token") or websocket.headers.get("authorization", "").removeprefix("Bearer "))
    if auth.enabled and identity.role == "anonymous":
        await websocket.close(code=1008)
        return
    await websocket.accept()
    queue = websocket.app.state.hub.register()
    send_task = None
    try:
        # Register first so events arriving during the snapshot are queued.
        env = websocket.app.state.ingest.latest_env
        if env is not None:
            await websocket.send_json({"type": "telemetry", "data": env})
        for device, state in websocket.app.state.ingest.latest_devices.items():
            await websocket.send_json({"type": "state", "data": {"device": device, **state}})
        for alarm in websocket.app.state.db.latest_alarms(50):
            await websocket.send_json({"type": "alarm", "data": alarm})
        await websocket.send_json({
            "type": "edge",
            "data": {
                "online": websocket.app.state.ingest.edge_online,
                "ageS": websocket.app.state.ingest.heartbeat_age_s,
                "heartbeat": websocket.app.state.ingest.heartbeat,
            },
        })

        async def send_updates():
            while True:
                message = await queue.get()
                await websocket.send_json(message)

        send_task = asyncio.create_task(send_updates())
        while True:
            event = await websocket.receive()
            if event.get("type") == "websocket.disconnect":
                break
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if send_task is not None:
            send_task.cancel()
            try:
                await send_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        websocket.app.state.hub.unregister(queue)


# Only the three public presentation files and the assets directory are
# exposed.  In particular, neither server/data nor edge/ is mounted.
@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index():
    return FileResponse(str(PROJECT_ROOT / "index.html"))


@app.get("/styles.css", include_in_schema=False)
def styles():
    return FileResponse(str(PROJECT_ROOT / "styles.css"))


@app.get("/app.js", include_in_schema=False)
def app_script():
    return FileResponse(str(PROJECT_ROOT / "app.js"))


@app.get("/manifest.webmanifest", include_in_schema=False)
def web_manifest():
    return FileResponse(
        str(PROJECT_ROOT / "manifest.webmanifest"),
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(
        str(PROJECT_ROOT / "sw.js"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


assets_dir = PROJECT_ROOT / "assets"
if assets_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")
