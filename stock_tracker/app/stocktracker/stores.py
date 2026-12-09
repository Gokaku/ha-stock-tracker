"""Verzeichnis aller OBI-Märkte (mit Koordinaten) und Auswahl der Märkte im Umkreis.

OBI veröffentlicht die Marktliste unter /api/disc/store/locator/country/de. Sie ändert sich selten
und wird deshalb nur einmal pro Woche geladen und in ``stores.json`` im Datenordner gespeichert.
Mit den Koordinaten lässt sich für jede Heim-PLZ genau sagen, welche Märkte im Umkreis liegen.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .geo import km_between, plz_coords

_LOG = logging.getLogger(__name__)

REFRESH_AFTER = timedelta(days=7)
RETRY_FAILED_AFTER = timedelta(hours=6)
_STORE_NO_RE = re.compile(r"^\d{1,6}$")


class StoreDirectory:
    def __init__(self, path: Path):
        self.path = path
        self.stores: list[dict[str, Any]] = []
        self.loaded_at: datetime | None = None
        self.failed_at: datetime | None = None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.stores = _validated(data.get("stores")) if isinstance(data, dict) else []
            self.loaded_at = datetime.fromisoformat(data["loaded_at"]) if self.stores else None
        except (OSError, ValueError, KeyError, TypeError):
            self.stores, self.loaded_at = [], None

    def needs_refresh(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        if self.failed_at and now - self.failed_at < RETRY_FAILED_AFTER:
            return False
        return self.loaded_at is None or now - self.loaded_at > REFRESH_AFTER

    async def refresh(self, client: Any) -> None:
        """Marktliste neu laden. Fehler (auch Sperren) werden an den Aufrufer weitergereicht."""
        try:
            stores = _validated(await client.store_list())
        except Exception:
            self.failed_at = datetime.now(timezone.utc)
            raise
        if not stores:
            self.failed_at = datetime.now(timezone.utc)
            return
        self.stores, self.failed_at = stores, None
        self.loaded_at = datetime.now(timezone.utc)
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"loaded_at": self.loaded_at.isoformat(timespec="seconds"),
                                       "stores": stores}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as err:
            _LOG.warning("Marktliste nicht gespeichert: %s", err)

    def in_radius(self, home_plz: str, radius_km: float) -> list[dict[str, Any]]:
        """Märkte im Umkreis der Heim-PLZ, nächste zuerst, jeweils mit ``km`` (Luftlinie)."""
        home = plz_coords().get(home_plz)
        if home is None:
            return []
        out = []
        for s in self.stores:
            km = km_between(home, (s["lat"], s["lon"]))
            if km <= radius_km:
                out.append({**s, "km": round(km, 1)})
        return sorted(out, key=lambda s: s["km"])

    def summary(self, home_plz: str, radius_km: float) -> dict[str, Any]:
        return {
            "loaded_at": self.loaded_at.isoformat(timespec="seconds") if self.loaded_at else None,
            "stores_total": len(self.stores),
            "stores_in_radius": len(self.in_radius(home_plz, radius_km)) if home_plz else 0,
            "home_known": bool(home_plz) and home_plz in plz_coords(),
        }


def _validated(stores: Any) -> list[dict[str, Any]]:
    out = []
    for s in stores if isinstance(stores, list) else []:
        if (isinstance(s, dict) and isinstance(s.get("id"), str) and _STORE_NO_RE.match(s["id"])
                and isinstance(s.get("name"), str) and isinstance(s.get("lat"), (int, float))
                and isinstance(s.get("lon"), (int, float)) and not isinstance(s.get("lat"), bool)):
            out.append({"id": s["id"], "name": s["name"][:100], "plz": str(s.get("plz") or "")[:5],
                        "lat": float(s["lat"]), "lon": float(s["lon"]),
                        "reservable": s.get("reservable") if isinstance(s.get("reservable"), bool) else None})
    return out
