"""Welche Postleitzahlen muss man abfragen, um alle OBI-Märkte im Umkreis zu sehen?

OBI liefert pro PLZ nur die 12 nächsten Märkte. Nach einer Abfrage kennt man also alle Märkte
innerhalb des Abstands des am weitesten entfernten gelieferten Markts („bekannter Kreis“).
Einmal pro Woche legt das Add-on ein Raster über den Umkreis und fragt so lange die PLZ an noch
unbekannten Rasterpunkten ab, bis die ganze Fläche von bekannten Kreisen bedeckt ist. Danach reicht
eine kleine Auswahl an PLZ (Mengenüberdeckung), die zusammen alle Märkte im Umkreis liefert.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .geo import km_between, plz_coords, plz_distance
from .models import FetchError

_LOG = logging.getLogger(__name__)

# Artikel, die fast jeder Markt führt (Universal-Blumenerde); nur für die Erkundung
DISCOVERY_ARTICLES = ["2166700"]
MAX_DISCOVERY_QUERIES = 60
GRID_KM = 10.0
REBUILD_AFTER = timedelta(days=7)
RETRY_FAILED_AFTER = timedelta(hours=12)  # Erkundung ohne Ergebnis nicht bei jedem Durchlauf wiederholen
_PLZ_RE = re.compile(r"^\d{5}$")


class Coverage:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, Any] = {}
        self.building = False
        try:
            self.data = _validated(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self.data = {}

    # ------------------------------------------------------------ Zustand
    def needs_build(self, home: str, radius: float, now: datetime | None = None) -> bool:
        d = self.data
        if not d or d.get("home") != home or d.get("radius") != float(radius):
            return True
        try:
            built = datetime.fromisoformat(d["built_at"])
            age = (now or datetime.now(timezone.utc)) - built
        except (KeyError, TypeError, ValueError):
            return True
        return age > (RETRY_FAILED_AFTER if d.get("failed") else REBUILD_AFTER)

    def query_codes(self) -> list[str]:
        return list(self.data.get("cover") or [])

    def store_km(self, store_id: str) -> float | None:
        s = (self.data.get("stores") or {}).get(store_id)
        return s.get("km") if s else None

    def summary(self) -> dict[str, Any]:
        d = self.data
        stores = d.get("stores") or {}
        return {
            "building": self.building,
            "built_at": d.get("built_at"),
            "stores_in_radius": sum(1 for s in stores.values() if s.get("inside")),
            "queries": len(d.get("cover") or []),
            "complete": d.get("complete", True),
            "failed": bool(d.get("failed")),
        }

    # ------------------------------------------------------------ Erkundung
    async def build(self, client: Any, home: str, radius: float, articles: list[str],
                    pause: tuple[float, float] = (4.0, 8.0)) -> None:
        """Märkte im Umkreis erkunden. Eine Sperre (FetchError.blocked) wird weitergereicht."""
        self.building = True
        try:
            coords = plz_coords()
            if home not in coords:
                _LOG.warning("Erkundung: PLZ %s unbekannt – nur Heim-PLZ", home)
                self._save_failed(home, radius)
                return
            article = await self._pick_article(client, home, articles)
            if article is None:
                _LOG.warning("Erkundung: kein Artikel liefert Märkte – nur Heim-PLZ")
                self._save_failed(home, radius)
                return
            center = coords[home]
            points = _grid(center, radius, GRID_KM)
            stores: dict[str, dict] = {}
            queried: dict[str, list[str]] = {}
            open_points = list(points)
            errors = 0
            plz = home
            while plz is not None and len(queried) < MAX_DISCOVERY_QUERIES:
                if queried:
                    await asyncio.sleep(random.uniform(*pause))
                try:
                    obs, _ = await client.store_stock(article, plz)
                    found = obs.stores if obs.ok else []
                except FetchError as err:
                    if err.blocked:
                        raise
                    _LOG.warning("Erkundung PLZ %s: %s", plz, err)
                    errors += 1
                    found = []
                queried[plz] = [st.store_id for st in found]
                far = max((st.distance_km or 0 for st in found), default=0.0)
                disk = (coords[plz], far)
                for st in found:
                    km = st.distance_km if plz == home else plz_distance(home, st.postal_code)
                    if km is None:  # PLZ des Markts unbekannt: obere Schranke
                        km = (plz_distance(home, plz) or 0) + (st.distance_km or 0)
                    stores.setdefault(st.store_id, {"name": st.name, "plz": st.postal_code,
                                                    "km": round(km, 1), "inside": km <= radius})
                # Rasterpunkte im neuen bekannten Kreis sind erledigt (ältere Kreise sind schon abgezogen)
                open_points = [pt for pt in open_points if km_between(pt, disk[0]) > disk[1]]
                plz = None
                while open_points and plz is None:
                    pt = min(open_points, key=lambda q: km_between(q, center))  # von innen nach außen
                    nearest = _nearest_plz(pt, coords)
                    if nearest in queried:
                        open_points.remove(pt)  # z. B. im Ausland: nicht weiter abdeckbar
                    else:
                        plz = nearest
            cover = self._cover(home, stores, queried)
            self.data = {
                "home": home, "radius": float(radius), "article": article,
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "stores": stores, "queries": queried, "cover": cover,
                "discovery_queries": len(queried), "complete": not open_points and not errors,
            }
            self._save()
            _LOG.info("Erkundung fertig: %s Märkte im Umkreis, %s Abfragen nötig (%s zum Erkunden)",
                      sum(1 for s in stores.values() if s["inside"]), len(cover), len(queried))
        finally:
            self.building = False

    async def _pick_article(self, client: Any, home: str, articles: list[str]) -> str | None:
        for article in dict.fromkeys(DISCOVERY_ARTICLES + articles):
            try:
                obs, _ = await client.store_stock(article, home)
            except FetchError as err:
                if err.blocked:
                    raise
                continue
            if obs.ok and obs.stores:
                return article
        return None

    @staticmethod
    def _cover(home: str, stores: dict[str, dict], queried: dict[str, list[str]]) -> list[str]:
        """Gierige Mengenüberdeckung: wenige PLZ, die zusammen alle Märkte im Umkreis liefern."""
        need = {sid for sid, s in stores.items() if s["inside"]}
        cover = [home]
        need -= set(queried.get(home, []))
        while need:
            best = max(queried, key=lambda plz: len(need & set(queried[plz])))
            gain = need & set(queried[best])
            if not gain:
                break
            cover.append(best)
            need -= gain
        return cover

    def _save_failed(self, home: str, radius: float) -> None:
        self.data = {"home": home, "radius": float(radius), "failed": True, "complete": False,
                     "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "stores": {}, "queries": {}, "cover": [home], "discovery_queries": 0}
        self._save()

    def _save(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as err:
            _LOG.warning("Umkreis-Daten nicht gespeichert: %s", err)


def _grid(center: tuple[float, float], radius: float, step: float) -> list[tuple[float, float]]:
    """Rasterpunkte (Abstand ``step`` km) innerhalb des Umkreises."""
    import math

    lat0, lon0 = center
    step = max(step, radius / 40)  # höchstens ~80×80 Punkte, auch bei großem Umkreis
    dlat = step / 111.0
    dlon = step / (111.0 * max(0.2, math.cos(math.radians(lat0))))
    n = int(radius // step) + 1
    pts = []
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            pt = (lat0 + i * dlat, lon0 + j * dlon)
            if km_between(pt, center) <= radius:
                pts.append(pt)
    return pts


def _nearest_plz(pt: tuple[float, float], coords: dict[str, tuple[float, float]]) -> str:
    # grobe Vorauswahl über ein Rechteck, dann exakt
    near = [(p, c) for p, c in coords.items() if abs(c[0] - pt[0]) < 0.3 and abs(c[1] - pt[1]) < 0.5]
    pool = near or list(coords.items())
    return min(pool, key=lambda pc: km_between(pt, pc[1]))[0]


def _validated(data: Any) -> dict[str, Any]:
    """coverage.json nur übernehmen, wenn die Struktur stimmt (sonst neu erkunden)."""
    if not isinstance(data, dict):
        return {}
    cover = data.get("cover")
    stores = data.get("stores")
    if (not isinstance(data.get("home"), str) or not isinstance(data.get("radius"), (int, float))
            or not isinstance(cover, list) or not all(isinstance(c, str) and _PLZ_RE.match(c) for c in cover)
            or not isinstance(stores, dict) or not all(isinstance(s, dict) for s in stores.values())):
        return {}
    data["radius"] = float(data["radius"])
    return data
