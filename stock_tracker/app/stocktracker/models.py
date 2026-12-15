"""Gemeinsame Datentypen für alle Händler-Adapter."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class OnlineState(str, Enum):
    """Online-Bestellbarkeit eines Artikels."""

    BESTELLBAR = "bestellbar"
    NICHT_BESTELLBAR = "nicht_bestellbar"
    SEITE_OFFLINE = "seite_offline"  # Produktseite antwortet mit 404/503
    UNBEKANNT = "unbekannt"  # Tracker findet kein Signal -> "Tracker blind"

    @property
    def label(self) -> str:
        return {
            "bestellbar": "Online bestellbar",
            "nicht_bestellbar": "Online nicht verfügbar",
            "seite_offline": "Produktseite offline",
            "unbekannt": "Status unbekannt",
        }[self.value]


@dataclass
class StoreStock:
    """Bestand eines Artikels in einem Markt."""

    store_id: str
    name: str
    quantity: int
    distance_km: float | None = None
    reservable: bool | None = None
    price: float | None = None
    # Märkte aus einer zusätzlichen PLZ: Entfernung gilt ab dieser PLZ, nicht ab zu Hause
    ref_postal_code: str | None = None
    ref_km: float | None = None
    postal_code: str | None = None  # PLZ des Markts (für die Entfernungsberechnung)

    @property
    def available(self) -> bool:
        return self.quantity > 0 and self.reservable is not False


@dataclass
class OnlineObservation:
    """Ergebnis einer Online-Prüfung."""

    article: str
    state: OnlineState
    price: float | None = None
    name: str | None = None
    url: str | None = None
    source: str = ""  # z. B. "search-tile", "pdp-nuxt", "pdp-status"
    evidence: str = ""  # kurzer Beleg (Markierung, HTTP-Status)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d


@dataclass
class StoreObservation:
    """Ergebnis einer Marktbestands-Prüfung."""

    article: str
    stores: list[StoreStock] = field(default_factory=list)
    ok: bool = True
    evidence: str = ""
    complete: bool = True  # False: einzelne Abfragen fehlgeschlagen – fehlende Märkte heißen nicht „0 Stück“
    offline: bool = False  # OBI antwortet mit HTTP 404/503: Artikel deaktiviert (leere Liste heißt das nicht)

    def within(self, radius_km: float, include_unknown: bool = False) -> list[StoreStock]:
        """Märkte im Umkreis. Ohne bekannte Entfernung nur zur Anzeige (include_unknown), nie für Alarm
        oder Reservierung – sonst könnte ein weit entfernter Markt reserviert werden."""
        return [
            s for s in self.stores
            if (s.distance_km is not None and s.distance_km <= radius_km)
            or (include_unknown and s.distance_km is None)
        ]

    def available_within(self, radius_km: float) -> list[StoreStock]:
        stores = [s for s in self.within(radius_km) if s.available]
        return sorted(stores, key=lambda s: s.distance_km or 0)


class FetchError(Exception):
    """Abruf fehlgeschlagen (Netzwerk, Sperre, unerwartete Antwort)."""

    def __init__(self, message: str, status: int | None = None, blocked: bool = False):
        super().__init__(message)
        self.status = status
        self.blocked = blocked  # Shop hat den Abruf vermutlich gesperrt
