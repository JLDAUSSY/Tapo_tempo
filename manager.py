"""
Gestionnaire d'état, de persistance (Supabase + repli local) et d'automatisation
Tapo Cloud + EDF Tempo (cycle 06h-06h) + Notifications ntfy.sh (fuseau Europe/Paris).
"""

import json
import os
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Optional
import logging
import httpx

from tapo_client import TapoCloudClient, TapoCloudError
from smartthings_client import SmartThingsClient, SmartThingsError
from services import TempoService, NtfyService, SupabaseService

logger = logging.getLogger("tapo_manager")

PARIS_TZ = ZoneInfo("Europe/Paris")

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
STATE_FILE = os.path.join(DATA_DIR, "state.json")
LOGS_FILE = os.path.join(DATA_DIR, "logs.json")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")


def now_paris() -> datetime:
    return datetime.now(PARIS_TZ)


def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def _parse_hhmm(value: str) -> Optional[int]:
    try:
        parts = value.strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except Exception:
        pass
    return None


def is_time_in_schedules(now_dt: datetime, schedules: List[Dict[str, Any]]) -> bool:
    """Vérifie si l'heure courante (Europe/Paris) est dans au moins une plage active."""
    now_m = now_dt.hour * 60 + now_dt.minute
    for slot in schedules or []:
        if not slot.get("enabled", True):
            continue
        s_m = _parse_hhmm(str(slot.get("start", "")))
        e_m = _parse_hhmm(str(slot.get("end", "")))
        if s_m is None or e_m is None:
            continue
        if s_m == e_m:
            return True
        if s_m < e_m:
            if s_m <= now_m < e_m:
                return True
        else:
            # Plage traversant minuit (ex: 22:00 -> 06:00)
            if now_m >= s_m or now_m < e_m:
                return True
    return False


DEFAULT_CONFIG: Dict[str, Any] = {
    "provider": os.environ.get("PLUG_PROVIDER", "smartthings"),
    "webhook_on_url": os.environ.get("WEBHOOK_ON_URL", ""),
    "webhook_off_url": os.environ.get("WEBHOOK_OFF_URL", ""),
    "smartthings_token": os.environ.get("SMARTTHINGS_TOKEN", ""),
    "smartthings_refresh_token": "",
    "smartthings_token_expires_at": None,
    "smartthings_client_id": os.environ.get("SMARTTHINGS_CLIENT_ID", ""),
    "smartthings_client_secret": os.environ.get("SMARTTHINGS_CLIENT_SECRET", ""),
    "oauth_state": None,
    "email": os.environ.get("TAPO_EMAIL", ""),
    "password": os.environ.get("TAPO_PASSWORD", ""),
    "selected_device": None,  # {"device_id": ..., "alias": ..., "model": ..., "device_type": ..., "app_server_url": ...}
    "enabled": True,          # Interrupteur débrayable principal
    "allowed_colors": {
        "1": True,            # Jour Bleu autorisé
        "2": True,            # Jour Blanc autorisé
        "3": False,           # Jour Rouge bloqué par défaut
    },
    "schedules": [
        {"start": "22:00", "end": "06:00", "enabled": True}
    ],
    "ntfy_topic": os.environ.get("NTFY_TOPIC", ""),
    "pwa_url": os.environ.get("PWA_URL", ""),
    "notify_on_switch": False,
    "notify_on_red": True,
    "tempo_cache": {
        "period_date": None,
        "code": None,
        "label": "Inconnu",
        "fetched_at": None,
        "tomorrow_code": None,
        "tomorrow_label": "Non publié",
        "red_notified_for_date": None,
    },
    "last_commanded_state": None,
    "last_known_plug_state": None,
    "last_sync": None,
    "tempo_consecutive_failures": 0,
}


class TapoTempoManager:
    def __init__(self):
        ensure_data_dir()
        self.config: Dict[str, Any] = json.loads(json.dumps(DEFAULT_CONFIG))
        self.client = TapoCloudClient()
        self.st_client = SmartThingsClient()
        self.supabase = SupabaseService()
        self.devices_cache: List[Dict[str, Any]] = []
        self._lock = asyncio.Lock()
        self._token_lock = asyncio.Lock()
        self._load_local_state()

    def _apply_env_fallbacks(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        if not cfg.get("webhook_on_url") and os.environ.get("WEBHOOK_ON_URL"):
            cfg["webhook_on_url"] = os.environ["WEBHOOK_ON_URL"]
        if not cfg.get("webhook_off_url") and os.environ.get("WEBHOOK_OFF_URL"):
            cfg["webhook_off_url"] = os.environ["WEBHOOK_OFF_URL"]
        if not cfg.get("smartthings_token") and os.environ.get("SMARTTHINGS_TOKEN"):
            cfg["smartthings_token"] = os.environ["SMARTTHINGS_TOKEN"]
        if not cfg.get("smartthings_client_id") and os.environ.get("SMARTTHINGS_CLIENT_ID"):
            cfg["smartthings_client_id"] = os.environ["SMARTTHINGS_CLIENT_ID"]
        if not cfg.get("smartthings_client_secret") and os.environ.get("SMARTTHINGS_CLIENT_SECRET"):
            cfg["smartthings_client_secret"] = os.environ["SMARTTHINGS_CLIENT_SECRET"]
        if not cfg.get("email") and os.environ.get("TAPO_EMAIL"):
            cfg["email"] = os.environ["TAPO_EMAIL"]
        if not cfg.get("password") and os.environ.get("TAPO_PASSWORD"):
            cfg["password"] = os.environ["TAPO_PASSWORD"]
        if not cfg.get("ntfy_topic") and os.environ.get("NTFY_TOPIC"):
            cfg["ntfy_topic"] = os.environ["NTFY_TOPIC"]
        if not cfg.get("pwa_url") and os.environ.get("PWA_URL"):
            cfg["pwa_url"] = os.environ["PWA_URL"]
        return cfg

    def _load_local_state(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    self.config = {**json.loads(json.dumps(DEFAULT_CONFIG)), **saved}
            except Exception as e:
                logger.error(f"Erreur chargement state local: {e}")
        self.config = self._apply_env_fallbacks(self.config)

    async def init_async(self):
        """Charge l'état depuis Supabase au démarrage."""
        if self.supabase.enabled:
            remote_state = await self.supabase.load_state()
            if remote_state:
                merged = {**json.loads(json.dumps(DEFAULT_CONFIG)), **remote_state}
                self.config = self._apply_env_fallbacks(merged)
                self._save_local_state()
                logger.info("État chargé depuis Supabase.")
            else:
                await self.supabase.save_state(self.config)
                logger.info("État initial sauvegardé dans Supabase.")

    def _save_local_state(self):
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(self.config, f, indent=2, ensure_ascii=False)

    async def save_config(self, new_config: Optional[Dict[str, Any]] = None):
        if new_config:
            self.config.update(new_config)
        self._save_local_state()
        if self.supabase.enabled:
            await self.supabase.save_state(self.config)

    def log(self, level: str, message: str):
        entry = {
            "timestamp": now_paris().strftime("%Y-%m-%d %H:%M:%S"),
            "level": level,
            "message": message,
        }
        logs = self.get_logs()
        logs.insert(0, entry)
        logs = logs[:200]
        with open(LOGS_FILE, "w", encoding="utf-8") as f:
            json.dump(logs, f, indent=2, ensure_ascii=False)
        logger.info(f"[{level}] {message}")

    def get_logs(self) -> List[Dict[str, Any]]:
        if os.path.exists(LOGS_FILE):
            try:
                with open(LOGS_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    async def _record_supabase_event(self, tempo_label: str, action: str, plug_on: Optional[bool], details: str):
        device = self.config.get("selected_device") or {}
        alias = "Webhook Alexa / Voice Monkey" if self.config.get("provider") == "webhook" else device.get("alias", "")
        row = {
            "recorded_at": now_paris().isoformat(),
            "device_alias": alias,
            "tempo_color": tempo_label,
            "action_taken": action,
            "plug_on": plug_on,
            "details": details,
        }
        # Sauvegarde locale en repli
        try:
            hist = []
            if os.path.exists(HISTORY_FILE):
                with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                    hist = json.load(f)
            hist.insert(0, row)
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(hist[:500], f, indent=2, ensure_ascii=False)
        except Exception:
            pass
        if self.supabase.enabled:
            await self.supabase.insert_event_row(row)

    async def get_history(self, limit: int = 300) -> List[Dict[str, Any]]:
        if self.supabase.enabled:
            rows = await self.supabase.fetch_event_history(limit=limit)
            if rows:
                return rows
        if os.path.exists(HISTORY_FILE):
            try:
                with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)[:limit]
            except Exception:
                return []
        return []

    async def refresh_tempo(self, force: bool = False) -> Dict[str, Any]:
        """Rafraîchit la couleur Tempo de la période en cours (06h -> 06h)."""
        now = now_paris()
        period_date = TempoService.get_tempo_period_date(now)
        period_str = period_date.isoformat()
        cache = self.config.get("tempo_cache") or {}

        need_fetch = (
            force
            or cache.get("period_date") != period_str
            or cache.get("code") not in (1, 2, 3)
        )
        if not need_fetch:
            return cache

        code, label = await TempoService.get_color_for_date(period_date)
        tomorrow_code, tomorrow_label = await TempoService.get_tomorrow_color()

        if code in (1, 2, 3):
            self.config["tempo_consecutive_failures"] = 0
            cache = {
                **cache,
                "period_date": period_str,
                "code": code,
                "label": label,
                "fetched_at": now.isoformat(),
                "tomorrow_code": tomorrow_code,
                "tomorrow_label": tomorrow_label,
            }
            self.config["tempo_cache"] = cache

            # Notification optionnelle si jour Rouge détecté et non encore notifié pour cette période
            if (
                code == 3
                and self.config.get("notify_on_red", True)
                and not self.config.get("allowed_colors", {}).get("3", False)
                and cache.get("red_notified_for_date") != period_str
            ):
                cache["red_notified_for_date"] = period_str
                self.config["tempo_cache"] = cache
                await NtfyService.send(
                    topic=self.config.get("ntfy_topic", ""),
                    title="🔴 Jour ROUGE Tempo — Prise Tapo désactivée",
                    message=(
                        f"Période Tempo {period_str} (06h→06h) : Rouge.\n"
                        "La programmation de votre prise Tapo est suspendue pour cette période."
                    ),
                    priority="default",
                    tags="red_circle,electric_plug",
                    click_url=self.config.get("pwa_url") or None,
                )
            await self.save_config()
        else:
            failures = int(self.config.get("tempo_consecutive_failures", 0)) + 1
            self.config["tempo_consecutive_failures"] = failures
            self.log("WARNING", f"API Tempo indisponible ({label}) - échec #{failures}")
            if failures == 2:
                await NtfyService.send(
                    topic=self.config.get("ntfy_topic", ""),
                    title="⚠️ API EDF Tempo injoignable",
                    message="Impossible de récupérer la couleur Tempo. Par sécurité, la prise reste coupée hors débrayage.",
                    priority="high",
                    tags="warning",
                    click_url=self.config.get("pwa_url") or None,
                )
            await self.save_config()

        return self.config.get("tempo_cache", {})

    def compute_desired_state(self) -> Dict[str, Any]:
        """Calcule l'état souhaité (ON/OFF) selon l'horaire et la couleur Tempo."""
        now = now_paris()
        cache = self.config.get("tempo_cache") or {}
        tempo_code = cache.get("code")
        tempo_label = cache.get("label", "Inconnu")
        allowed_map = self.config.get("allowed_colors") or {"1": True, "2": True, "3": False}
        color_allowed = bool(allowed_map.get(str(tempo_code), False)) if tempo_code in (1, 2, 3) else False
        in_schedule = is_time_in_schedules(now, self.config.get("schedules", []))
        should_be_on = bool(in_schedule and color_allowed)

        if tempo_code not in (1, 2, 3):
            reason = f"Couleur Tempo inconnue ({tempo_label})"
        elif not color_allowed:
            reason = f"Jour {tempo_label} bloqué par vos réglages"
        elif not in_schedule:
            reason = f"Jour {tempo_label} autorisé, mais hors plage horaire"
        else:
            reason = f"Jour {tempo_label} autorisé & dans la plage horaire"

        return {
            "in_schedule": in_schedule,
            "color_allowed": color_allowed,
            "should_be_on": should_be_on,
            "tempo_code": tempo_code,
            "tempo_label": tempo_label,
            "reason": reason,
        }

    def _device_provider(self, device: Dict[str, Any]) -> str:
        return device.get("provider") or self.config.get("provider", "smartthings")

    async def save_oauth_tokens(self, token_data: Dict[str, Any]):
        """Sauvegarde access_token, refresh_token (usage unique!) et date d'expiration."""
        expires_in = int(token_data.get("expires_in", 86400))
        expires_at = (now_paris() + timedelta(seconds=expires_in)).isoformat()
        await self.save_config({
            "provider": "smartthings",
            "smartthings_token": token_data.get("access_token", ""),
            "smartthings_refresh_token": token_data.get("refresh_token", ""),
            "smartthings_token_expires_at": expires_at,
        })

    async def get_valid_smartthings_token(self, force_refresh: bool = False) -> str:
        """Retourne un token SmartThings valide, en le renouvelant via OAuth2 si besoin."""
        async with self._token_lock:
            token = self.config.get("smartthings_token", "")
            refresh_tok = self.config.get("smartthings_refresh_token", "")
            client_id = self.config.get("smartthings_client_id", "")
            client_secret = self.config.get("smartthings_client_secret", "")

            if not (refresh_tok and client_id and client_secret):
                return token

            need_refresh = force_refresh or not token
            exp_str = self.config.get("smartthings_token_expires_at")
            if not need_refresh and exp_str:
                try:
                    exp_dt = datetime.fromisoformat(exp_str)
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=PARIS_TZ)
                    if now_paris() >= (exp_dt - timedelta(minutes=15)):
                        need_refresh = True
                except Exception:
                    need_refresh = True

            if need_refresh:
                try:
                    data = await self.st_client.refresh_tokens(client_id, client_secret, refresh_tok)
                    await self.save_oauth_tokens(data)
                    self.log("INFO", "Token SmartThings renouvelé automatiquement (OAuth2).")
                    return data.get("access_token", "")
                except SmartThingsError as e:
                    self.log("ERROR", f"Renouvellement OAuth2 SmartThings échoué : {e}")
                    raise

            return token

    async def _call_webhook(self, turn_on: bool) -> bool:
        url = (self.config.get("webhook_on_url") if turn_on else self.config.get("webhook_off_url")) or ""
        url = url.strip()
        if not url:
            raise SmartThingsError(f"URL Webhook {'ON' if turn_on else 'OFF'} manquante.")
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url)
            if resp.status_code >= 400:
                raise SmartThingsError(f"Erreur Webhook HTTP {resp.status_code}: {resp.text[:200]}")
        return True

    async def _set_device_state(self, device: Optional[Dict[str, Any]], turn_on: bool) -> bool:
        provider = self.config.get("provider", "smartthings")
        if provider == "webhook":
            return await self._call_webhook(turn_on)
        if not device or not device.get("device_id"):
            raise SmartThingsError("Aucune prise sélectionnée.")
        if self._device_provider(device) == "smartthings":
            token = await self.get_valid_smartthings_token()
            return await self.st_client.set_plug_state(token, device["device_id"], turn_on)
        email = self.config.get("email", "")
        password = self.config.get("password", "")
        if not email or not password:
            raise TapoCloudError("Identifiants Tapo manquants.")
        return await self.client.set_plug_state(
            email=email,
            password=password,
            device_id=device["device_id"],
            app_server_url=device.get("app_server_url", ""),
            device_type=device.get("device_type", ""),
            turn_on=turn_on,
        )

    async def evaluate_and_apply(self, manual: bool = False) -> Dict[str, Any]:
        """Évalue les règles Tempo + plages horaires et applique l'état à la prise."""
        async with self._lock:
            if not manual and not self.config.get("enabled", True):
                return {"status": "paused", "message": "Automatisation débrayée"}

            await self.refresh_tempo(force=manual)
            decision = self.compute_desired_state()
            device = self.config.get("selected_device")
            provider = self.config.get("provider", "smartthings")

            if provider == "webhook":
                if not (self.config.get("webhook_on_url") and self.config.get("webhook_off_url")):
                    if manual:
                        self.log("WARNING", "Synchronisation ignorée : URLs Webhook ON/OFF manquantes.")
                    return {"status": "no_device", "decision": decision}
                alias = "Webhook Alexa / Voice Monkey"
            else:
                if not device or not device.get("device_id"):
                    if manual:
                        self.log("WARNING", "Synchronisation ignorée : aucune prise sélectionnée.")
                    return {"status": "no_device", "decision": decision}
                alias = device.get("alias", "Prise")

            should_be_on = decision["should_be_on"]
            last_cmd = self.config.get("last_commanded_state")

            # On n'envoie une commande Cloud que lors d'un changement d'état (ou si demandé manuellement)
            if not manual and last_cmd is should_be_on:
                return {"status": "unchanged", "decision": decision}

            try:
                await self._set_device_state(device, should_be_on)
                state_str = "ALLUMÉE" if should_be_on else "ÉTEINTE"
                self.config["last_commanded_state"] = should_be_on
                self.config["last_known_plug_state"] = should_be_on
                self.config["last_sync"] = now_paris().isoformat()
                self.log("INFO", f"Prise '{alias}' → {state_str} ({decision['reason']})")
                await self._record_supabase_event(
                    tempo_label=decision["tempo_label"],
                    action=f"AUTO_{'ON' if should_be_on else 'OFF'}",
                    plug_on=should_be_on,
                    details=decision["reason"],
                )
                if self.config.get("notify_on_switch", False):
                    await NtfyService.send(
                        topic=self.config.get("ntfy_topic", ""),
                        title=f"Prise Tapo {state_str}",
                        message=f"{alias} : {state_str}\nMotif : {decision['reason']}",
                        priority="default",
                        tags="electric_plug",
                        click_url=self.config.get("pwa_url") or None,
                    )
                await self.save_config()
                return {"status": "applied", "plug_on": should_be_on, "decision": decision}
            except (TapoCloudError, SmartThingsError) as e:
                self.log("ERROR", f"Erreur commande prise : {e}")
                return {"status": "error", "error": str(e), "decision": decision}

    async def manual_switch(self, turn_on: bool) -> Dict[str, Any]:
        """Allume ou éteint manuellement la prise depuis la PWA."""
        device = self.config.get("selected_device")
        provider = self.config.get("provider", "smartthings")
        if provider != "webhook" and (not device or not device.get("device_id")):
            raise SmartThingsError("Aucune prise sélectionnée.")
        alias = "Webhook Alexa / Voice Monkey" if provider == "webhook" else device.get("alias", "Prise")

        await self._set_device_state(device, turn_on)
        self.config["last_known_plug_state"] = turn_on
        self.config["last_commanded_state"] = turn_on
        self.config["last_sync"] = now_paris().isoformat()
        state_str = "ALLUMÉE" if turn_on else "ÉTEINTE"
        self.log("INFO", f"Commande manuelle : '{alias}' → {state_str}")
        await self._record_supabase_event(
            tempo_label=(self.config.get("tempo_cache") or {}).get("label", "Inconnu"),
            action=f"MANUAL_{'ON' if turn_on else 'OFF'}",
            plug_on=turn_on,
            details="Action manuelle depuis la PWA",
        )
        await self.save_config()
        return {"plug_on": turn_on}

    async def fetch_plug_status(self) -> Optional[bool]:
        """Interroge l'état réel de la prise."""
        device = self.config.get("selected_device")
        if not device or not device.get("device_id"):
            return None
        if self._device_provider(device) == "smartthings":
            token = await self.get_valid_smartthings_token()
            state = await self.st_client.get_plug_state(token, device["device_id"])
        else:
            email = self.config.get("email", "")
            password = self.config.get("password", "")
            if not email or not password:
                return None
            state = await self.client.get_plug_state(
                email=email,
                password=password,
                device_id=device["device_id"],
                app_server_url=device.get("app_server_url", ""),
                device_type=device.get("device_type", ""),
            )
        if state is not None:
            self.config["last_known_plug_state"] = state
            self.config["last_sync"] = now_paris().isoformat()
            await self.save_config()
        return state


manager = TapoTempoManager()
