"""
Application FastAPI principale servant l'API REST, les tâches d'arrière-plan
(fuseau Europe/Paris) et les fichiers statiques de la PWA Tapo Tempo.
"""

import os
import secrets
from datetime import datetime
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Body, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from apscheduler.schedulers.asyncio import AsyncIOScheduler
import logging

from manager import manager, now_paris, PARIS_TZ
from tapo_client import TapoCloudError
from smartthings_client import SmartThingsError
from services import NtfyService

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("tapo_tempo_app")

scheduler = AsyncIOScheduler(timezone=PARIS_TZ)


async def scheduled_worker():
    """Tâche exécutée chaque minute (heure de Paris)."""
    # Maintenir le token OAuth2 SmartThings à jour même si l'automatisation est en pause
    if manager.config.get("smartthings_refresh_token"):
        try:
            await manager.get_valid_smartthings_token()
        except Exception:
            pass
    if not manager.config.get("enabled", True):
        return
    await manager.evaluate_and_apply(manual=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await manager.init_async()
    scheduler.add_job(scheduled_worker, "interval", minutes=1)
    scheduler.start()
    logger.info("Planificateur Tapo Tempo démarré (fuseau Europe/Paris).")
    yield
    scheduler.shutdown()
    await manager.client.close()
    await manager.st_client.close()
    logger.info("Planificateur arrêté.")


app = FastAPI(title="Tapo Tempo PWA", lifespan=lifespan)

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR, html=True), name="static")


@app.get("/")
async def root():
    return RedirectResponse(url="/static/index.html")


@app.api_route("/health", methods=["GET", "HEAD"])
async def health_check():
    """Endpoint pour UptimeRobot / cron-job.org afin de garder Render éveillé 24h/24."""
    return {
        "status": "ok",
        "paris_time": now_paris().isoformat(),
        "enabled": manager.config.get("enabled", True),
        "supabase_enabled": manager.supabase.enabled,
        "tempo": manager.config.get("tempo_cache", {}),
    }


@app.get("/api/status")
async def get_status():
    """Retourne l'état complet pour l'interface PWA (sans exposer les secrets)."""
    await manager.refresh_tempo(force=False)
    decision = manager.compute_desired_state()
    safe_cfg = {
        k: v
        for k, v in manager.config.items()
        if k not in ("password", "smartthings_token", "smartthings_refresh_token", "smartthings_client_secret", "oauth_state")
    }
    safe_cfg["has_password"] = bool(manager.config.get("password"))
    safe_cfg["has_smartthings_token"] = bool(manager.config.get("smartthings_token"))
    safe_cfg["has_smartthings_oauth"] = bool(manager.config.get("smartthings_refresh_token"))
    safe_cfg["oauth_configured"] = bool(
        manager.config.get("smartthings_client_id") and manager.config.get("smartthings_client_secret")
    )
    logs = manager.get_logs()[:40]
    if not logs:
        hist = await manager.get_history(limit=40)
        for h in hist:
            ts_raw = h.get("recorded_at", "")
            try:
                dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).astimezone(PARIS_TZ)
                ts_str = dt.strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                ts_str = ts_raw[:19].replace("T", " ")
            state_lbl = "ALLUMÉE" if h.get("plug_on") else "ÉTEINTE"
            logs.append({
                "timestamp": ts_str,
                "level": "INFO",
                "message": f"{h.get('action_taken', '')} → {state_lbl} ({h.get('tempo_color', '')} · {h.get('details', '')})",
            })

    return {
        "paris_time": now_paris().strftime("%Y-%m-%d %H:%M:%S"),
        "config": safe_cfg,
        "decision": decision,
        "devices_cache": manager.devices_cache,
        "logs": logs,
        "supabase_enabled": manager.supabase.enabled,
    }


@app.post("/api/bypass")
async def set_bypass(payload: dict = Body(...)):
    """Active ou débraye l'automatisation à tout moment."""
    enabled = bool(payload.get("enabled", True))
    await manager.save_config({"enabled": enabled})
    if enabled:
        manager.log("INFO", "Automatisation RÉACTIVÉE depuis la PWA.")
        await manager.evaluate_and_apply(manual=True)
    else:
        manager.log("WARNING", "Automatisation DÉBRAYÉE (en pause) depuis la PWA.")
    return {"enabled": enabled}


@app.post("/api/config")
async def update_config(payload: dict = Body(...)):
    """Met à jour les réglages (couleurs Tempo, plages horaires, prise, identifiants, ntfy)."""
    updates = {}
    for key in ("provider", "webhook_on_url", "webhook_off_url", "email", "ntfy_topic", "pwa_url", "notify_on_switch", "notify_on_red", "smartthings_client_id"):
        if key in payload:
            updates[key] = payload[key]
    if payload.get("password"):
        updates["password"] = payload["password"]
    if payload.get("smartthings_client_secret"):
        updates["smartthings_client_secret"] = payload["smartthings_client_secret"].strip()
    if payload.get("smartthings_token"):
        updates["smartthings_token"] = payload["smartthings_token"].strip()
        updates["smartthings_refresh_token"] = ""
        updates["smartthings_token_expires_at"] = None
    if "allowed_colors" in payload and isinstance(payload["allowed_colors"], dict):
        updates["allowed_colors"] = {
            "1": bool(payload["allowed_colors"].get("1", True)),
            "2": bool(payload["allowed_colors"].get("2", True)),
            "3": bool(payload["allowed_colors"].get("3", False)),
        }
    if "schedules" in payload and isinstance(payload["schedules"], list):
        updates["schedules"] = payload["schedules"]
    if "selected_device" in payload:
        updates["selected_device"] = payload["selected_device"]
        updates["last_commanded_state"] = None  # Force re-sync on new device

    await manager.save_config(updates)
    manager.log("INFO", "Configuration mise à jour depuis la PWA.")
    return {"status": "ok"}


def _oauth_redirect_uri(request: Request) -> str:
    url = str(request.url_for("smartthings_oauth_callback"))
    if request.headers.get("x-forwarded-proto") == "https" and url.startswith("http://"):
        url = "https://" + url[7:]
    return url


@app.get("/api/smartthings/oauth/start")
async def smartthings_oauth_start(request: Request):
    client_id = (manager.config.get("smartthings_client_id") or "").strip()
    client_secret = (manager.config.get("smartthings_client_secret") or "").strip()
    if not client_id or not client_secret:
        raise HTTPException(
            status_code=400,
            detail="SMARTTHINGS_CLIENT_ID et SMARTTHINGS_CLIENT_SECRET requis.",
        )
    state = secrets.token_urlsafe(24)
    await manager.save_config({"oauth_state": state})
    redirect_uri = _oauth_redirect_uri(request)
    auth_url = manager.st_client.build_oauth_authorize_url(client_id, redirect_uri, state)
    return RedirectResponse(url=auth_url)


@app.get("/api/smartthings/oauth/callback", name="smartthings_oauth_callback")
async def smartthings_oauth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error:
        manager.log("ERROR", f"OAuth SmartThings refusé : {error}")
        return RedirectResponse(url=f"/static/index.html?oauth=error&msg={error}")
    expected_state = manager.config.get("oauth_state")
    if not code or not state or state != expected_state:
        manager.log("ERROR", "OAuth SmartThings : state invalide ou code manquant.")
        return RedirectResponse(url="/static/index.html?oauth=error&msg=invalid_state")

    client_id = (manager.config.get("smartthings_client_id") or "").strip()
    client_secret = (manager.config.get("smartthings_client_secret") or "").strip()
    redirect_uri = _oauth_redirect_uri(request)
    try:
        token_data = await manager.st_client.exchange_code(client_id, client_secret, redirect_uri, code)
        await manager.save_oauth_tokens(token_data)
        await manager.save_config({"oauth_state": None})
        manager.log("INFO", "Connexion permanente SmartThings OAuth2 réussie !")
        try:
            devices = await manager.st_client.get_devices(token_data.get("access_token", ""))
            manager.devices_cache = devices
        except Exception:
            pass
        return RedirectResponse(url="/static/index.html?oauth=ok")
    except SmartThingsError as e:
        manager.log("ERROR", str(e))
        return RedirectResponse(url="/static/index.html?oauth=error&msg=token_exchange_failed")


@app.post("/api/smartthings/devices")
async def list_smartthings_devices(payload: dict = Body(default={})):
    """Teste la connexion SmartThings et retourne la liste des appareils."""
    explicit_token = (payload.get("token") or "").strip()
    token = explicit_token or await manager.get_valid_smartthings_token()
    if not token:
        raise HTTPException(status_code=400, detail="Token SmartThings requis.")
    try:
        devices = await manager.st_client.get_devices(token)
        manager.devices_cache = devices
        if explicit_token:
            await manager.save_config({
                "provider": "smartthings",
                "smartthings_token": explicit_token,
                "smartthings_refresh_token": "",
                "smartthings_token_expires_at": None,
            })
        manager.log("INFO", f"Connexion SmartThings OK : {len(devices)} appareil(s) trouvé(s).")
        return {"devices": devices}
    except SmartThingsError as e:
        manager.log("ERROR", str(e))
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/tapo/devices")
async def list_tapo_devices(payload: dict = Body(default={})):
    """Teste la connexion Cloud TP-Link et retourne la liste des appareils."""
    email = (payload.get("email") or manager.config.get("email") or "").strip()
    password = payload.get("password") or manager.config.get("password") or ""
    if not email or not password:
        raise HTTPException(status_code=400, detail="Email et mot de passe Tapo requis.")

    try:
        devices = await manager.client.get_devices(email, password)
        for d in devices:
            d["provider"] = "tplink_cloud"
        manager.devices_cache = devices
        # Sauvegarder les identifiants si le test réussit
        await manager.save_config({"provider": "tplink_cloud", "email": email, "password": password})
        manager.log("INFO", f"Connexion Tapo Cloud OK : {len(devices)} appareil(s) trouvé(s).")
        return {"devices": devices}
    except TapoCloudError as e:
        manager.log("ERROR", str(e))
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/plug/on")
async def plug_on():
    try:
        return await manager.manual_switch(True)
    except (TapoCloudError, SmartThingsError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/plug/off")
async def plug_off():
    try:
        return await manager.manual_switch(False)
    except (TapoCloudError, SmartThingsError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/plug/refresh")
async def plug_refresh():
    try:
        state = await manager.fetch_plug_status()
        return {"plug_on": state}
    except (TapoCloudError, SmartThingsError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/sync")
async def sync_now():
    """Force une vérification Tempo + horaire et applique l'état immédiatement."""
    return await manager.evaluate_and_apply(manual=True)


@app.get("/api/history")
async def get_history(limit: int = 300):
    """Retourne l'historique des états ON/OFF pour le graphique temporel."""
    rows = await manager.get_history(limit=min(max(limit, 10), 1000))
    return {
        "rows": rows,
        "current_plug_on": manager.config.get("last_known_plug_state"),
        "now": now_paris().isoformat(),
    }


@app.post("/api/ntfy/test")
async def test_ntfy():
    topic = manager.config.get("ntfy_topic", "")
    if not topic:
        raise HTTPException(status_code=400, detail="Renseignez un NTFY_TOPIC d'abord.")
    ok = await NtfyService.send(
        topic=topic,
        title="✅ Test Tapo Tempo PWA",
        message="Les notifications push ntfy fonctionnent correctement.",
        priority="default",
        tags="white_check_mark,electric_plug",
        click_url=manager.config.get("pwa_url") or None,
    )
    if not ok:
        raise HTTPException(status_code=500, detail="Échec d'envoi vers ntfy.sh.")
    return {"status": "sent"}
