"""
Services externes : API EDF Tempo (cycle 06h-06h), Notifications ntfy.sh et persistance Supabase.
"""

import os
import logging
from datetime import datetime, timedelta, date
from typing import Any, Dict, List, Optional, Tuple
import httpx

logger = logging.getLogger("tapo_services")

TEMPO_API_BASE = "https://www.api-couleur-tempo.fr/api/jourTempo"
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")


class TempoService:
    """Interroge l'API publique EDF Tempo en respectant le cycle 06h00 -> 06h00."""

    @staticmethod
    def get_tempo_period_date(now_paris_dt: datetime) -> date:
        """
        Une journée tarifaire EDF Tempo court de 06h00 à 06h00 le lendemain.
        Entre 00h00 et 05h59, la période Tempo active est celle de la veille.
        """
        if now_paris_dt.hour < 6:
            return (now_paris_dt - timedelta(days=1)).date()
        return now_paris_dt.date()

    @staticmethod
    async def get_color_for_date(target_date: Optional[date] = None) -> Tuple[Optional[int], str]:
        """
        Retourne (code_jour, libelle) pour une date donnée (ou today si None).
        code_jour: 1 = Bleu, 2 = Blanc, 3 = Rouge, None = erreur/indisponible.
        """
        suffix = target_date.isoformat() if target_date else "today"
        url = f"{TEMPO_API_BASE}/{suffix}"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, headers={"Accept": "application/json"})
                if resp.status_code != 200:
                    logger.warning(f"API Tempo ({suffix}) HTTP {resp.status_code}: {resp.text}")
                    return None, "Erreur HTTP"
                data = resp.json()
                code = data.get("codeJour")
                if code in (1, 2, 3):
                    labels = {1: "Bleu", 2: "Blanc", 3: "Rouge"}
                    return code, labels[code]
                logger.warning(f"Code Tempo inconnu reçu ({suffix}): {data}")
                return None, "Inconnu"
        except Exception as e:
            logger.error(f"Erreur réseau API Tempo ({suffix}): {e}")
            return None, "Injoignable"

    @staticmethod
    async def get_tomorrow_color() -> Tuple[Optional[int], str]:
        """Retourne la couleur de demain si déjà publiée."""
        url = f"{TEMPO_API_BASE}/tomorrow"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, headers={"Accept": "application/json"})
                if resp.status_code != 200:
                    return None, "Indisponible"
                data = resp.json()
                code = data.get("codeJour")
                if code in (1, 2, 3):
                    labels = {1: "Bleu", 2: "Blanc", 3: "Rouge"}
                    return code, labels[code]
                return None, "Non publié"
        except Exception:
            return None, "Injoignable"


class NtfyService:
    """Envoie des notifications push légères via ntfy.sh."""

    @staticmethod
    async def send(
        topic: str,
        title: str,
        message: str,
        priority: str = "default",
        tags: str = "electric_plug",
        click_url: Optional[str] = None,
    ) -> bool:
        if not topic:
            return False

        url = f"{NTFY_SERVER}/{topic.strip()}"
        headers = {
            "Title": title.encode("utf-8"),
            "Priority": priority,
            "Tags": tags,
        }
        if click_url:
            headers["Click"] = click_url
            headers["Actions"] = f"view, Ouvrir la PWA, {click_url}"

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, content=message.encode("utf-8"), headers=headers)
                if resp.status_code in (200, 201):
                    logger.info(f"Notification ntfy envoyée sur '{topic}': {title}")
                    return True
                logger.error(f"Échec envoi ntfy ({resp.status_code}): {resp.text}")
                return False
        except Exception as e:
            logger.error(f"Exception envoi ntfy: {e}")
            return False


class SupabaseService:
    """Client léger pour Supabase (PostgREST) sans dépendance lourde."""

    def __init__(self):
        raw_url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
        if raw_url.endswith("/rest/v1"):
            raw_url = raw_url[:-8]
        self.url = raw_url
        self.key = os.environ.get("SUPABASE_KEY", "").strip()

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.key)

    def _headers(self, prefer: Optional[str] = None) -> Dict[str, str]:
        h = {
            "apikey": self.key,
            "Content-Type": "application/json",
        }
        if not self.key.startswith("sb_"):
            h["Authorization"] = f"Bearer {self.key}"
        if prefer:
            h["Prefer"] = prefer
        return h

    async def load_state(self) -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None
        endpoint = f"{self.url}/rest/v1/app_state?id=eq.1&select=data"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(endpoint, headers=self._headers())
                if resp.status_code == 200:
                    rows = resp.json()
                    if rows:
                        return rows[0].get("data")
                else:
                    logger.warning(f"Supabase load_state HTTP {resp.status_code}: {resp.text}")
        except Exception as e:
            logger.error(f"Erreur Supabase load_state: {e}")
        return None

    async def save_state(self, state_data: Dict[str, Any]) -> bool:
        if not self.enabled:
            return False
        endpoint = f"{self.url}/rest/v1/app_state"
        payload = {"id": 1, "data": state_data}
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    endpoint,
                    json=payload,
                    headers=self._headers(prefer="resolution=merge-duplicates"),
                )
                if resp.status_code in (200, 201, 204):
                    return True
                logger.warning(f"Supabase save_state HTTP {resp.status_code}: {resp.text}")
        except Exception as e:
            logger.error(f"Erreur Supabase save_state: {e}")
        return False

    async def insert_event_row(self, row: Dict[str, Any]) -> bool:
        if not self.enabled:
            return False
        endpoint = f"{self.url}/rest/v1/tapo_logs"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(endpoint, json=row, headers=self._headers())
                if resp.status_code in (200, 201):
                    return True
                logger.warning(f"Supabase insert_event_row HTTP {resp.status_code}: {resp.text}")
        except Exception as e:
            logger.error(f"Erreur Supabase insert_event_row: {e}")
        return False

    async def fetch_event_history(self, limit: int = 100) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        endpoint = f"{self.url}/rest/v1/tapo_logs?select=*&order=recorded_at.desc&limit={limit}"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(endpoint, headers=self._headers())
                if resp.status_code == 200:
                    return resp.json()
                logger.warning(f"Supabase fetch_event_history HTTP {resp.status_code}: {resp.text}")
        except Exception as e:
            logger.error(f"Erreur Supabase fetch_event_history: {e}")
        return []
