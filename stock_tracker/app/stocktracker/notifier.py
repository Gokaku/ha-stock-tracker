"""Benachrichtigungen und Entitäten über die Home-Assistant-API (via Supervisor)."""
from __future__ import annotations

import logging
import os
import re
from typing import Any

import aiohttp

_LOG = logging.getLogger(__name__)

API_BASE = "http://supervisor/core/api"


def android_push_payload(
    title: str, message: str, url: str | None, critical: bool, tag: str
) -> dict[str, Any]:
    """Daten für notify.mobile_app_* (Android-Companion-App)."""
    data: dict[str, Any] = {"tag": tag, "ttl": 0, "priority": "high"}
    if critical:
        # Wecker-Kanal: klingelt auch bei Lautlos / Nicht stören
        data["channel"] = "alarm_stream_max"
    else:
        data["channel"] = "Stock Tracker"
    if url:
        data["clickAction"] = url
        data["actions"] = [{"action": "URI", "title": "Öffnen", "uri": url}]
    return {"title": title, "message": message, "data": data}


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()<>#+!|~])")


def md_escape(text: str) -> str:
    """Markdown-Sonderzeichen entschärfen (kein Link, kein Bild, kein HTML)."""
    return _MD_SPECIAL.sub(r"\\\1", str(text))


class Notifier:
    def __init__(self, session: Any, notify_service: str):
        self._session = session
        service = notify_service.strip().removeprefix("notify.")
        if service and not re.fullmatch(r"[a-z0-9_]+", service):
            _LOG.warning("Ungültiger Notify-Dienst %r – nur a-z, 0-9 und _ erlaubt", service)
            service = ""
        self._service = service
        self._token = os.environ.get("SUPERVISOR_TOKEN", "")

    @property
    def connected(self) -> bool:
        return bool(self._token)

    async def _post(self, path: str, payload: dict[str, Any]) -> bool:
        if not self._token:
            _LOG.info("(ohne Home Assistant) POST %s %s", path, payload)
            return False
        try:
            async with self._session.post(
                f"{API_BASE}{path}",
                json=payload,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status >= 400:
                    _LOG.warning("HA-API %s -> HTTP %s: %s", path, resp.status, await resp.text())
                    return False
                return True
        except Exception as err:  # noqa: BLE001 – Benachrichtigung darf nie den Tracker stoppen
            _LOG.warning("HA-API %s fehlgeschlagen: %s", path, err)
            return False

    async def push(
        self, title: str, message: str, url: str | None = None,
        critical: bool = True, tag: str = "stock-tracker",
    ) -> bool:
        if self._service:
            ok = await self._post(
                f"/services/notify/{self._service}",
                android_push_payload(title, message, url, critical, tag),
            )
            if ok:
                return True
        # Fallback: Benachrichtigung in Home Assistant selbst
        # Home Assistant zeigt den Text als Markdown: Produktnamen von OBI dürfen keine Links bauen
        text = md_escape(message) + (f"\n\n{url}" if url else "")
        return await self._post(
            "/services/persistent_notification/create",
            {"title": md_escape(title), "message": text, "notification_id": tag},
        )

    async def set_state(self, entity_id: str, state: str, attributes: dict[str, Any]) -> bool:
        return await self._post(f"/states/{entity_id}", {"state": state, "attributes": attributes})
