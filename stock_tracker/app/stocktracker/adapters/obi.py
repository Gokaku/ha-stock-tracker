"""OBI-Adapter.

Quellen (Stand Dezember 2026, gegen echtes OBI-HTML geprüft):

* Suchergebnisseite ``/search/<begriff>/`` – jede Produktkachel trägt
  ``data-find-artikelnummer`` und eine Markierung
  ``data-ui-name="find-online-bestellbar"`` bzw. ``find-online-nicht_bestellbar``.
  Hauptquelle für die Online-Bestellbarkeit, laut robots.txt erlaubt.
* Produktseite ``/p/<artikel>/<slug>`` – JSON-LD (Preis, schema.org-Verfügbarkeit)
  und Nuxt-Payload (``buyboxStates.homeDeliveryAvailable``,
  ``reserveAndCollectAvailable``). Zusatzquelle. Antwortet die Seite mit 503/404,
  ist das ein eigener Zustand (``SEITE_OFFLINE``), kein Fehler.
* Marktbestand ``/api/pdp/v1/availability/sp/<artikel>?postalCode=…`` – liefert
  ``pickupStores`` mit ``availableQuantity`` für Märkte um eine PLZ. Diese
  Abfrage ist laut robots.txt für Bots gesperrt und deshalb nur aktiv, wenn
  ``market_stock_enabled`` eingeschaltet ist.
"""
from __future__ import annotations

import json
import math
import logging
import re
from typing import Any
from urllib.parse import quote

from bs4 import BeautifulSoup

from ..models import (
    FetchError,
    OnlineObservation,
    OnlineState,
    StoreObservation,
    StoreStock,
)

_LOG = logging.getLogger(__name__)

BASE_URL = "https://www.obi.de"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "de-DE,de;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

_TILE_ONLINE = {
    "find-online-bestellbar": OnlineState.BESTELLBAR,
    "find-online-nicht_bestellbar": OnlineState.NICHT_BESTELLBAR,
}
_PRICE_RE = re.compile(r"Preis:\s*([\d.]+,\d{2})\s*€")
_ARTICLE_RE = re.compile(r"/p/(\d{5,14})(?:/|$)")


def safe_obi_url(url: str | None) -> str | None:
    """Nur https://www.obi.de/... zulassen (schützt vor javascript:-Links und SSRF)."""
    if not url:
        return None
    from urllib.parse import urlparse

    u = urlparse(url.strip())
    if u.scheme == "https" and u.hostname == "www.obi.de" and not u.username and not u.port:
        return url.strip()
    return None


def search_url(query: str) -> str:
    return f"{BASE_URL}/search/{quote(query.strip(), safe='')}/"


def product_url(article: str, slug: str | None = None) -> str:
    return f"{BASE_URL}/p/{article}/{slug}" if slug else f"{BASE_URL}/p/{article}/"


def store_api_url(article: str) -> str:
    return f"{BASE_URL}/api/pdp/v1/availability/sp/{article}"


def stock_api_url(article: str) -> str:
    return f"{BASE_URL}/api/pdp/v1/stock/{article}"


STORE_LIST_URL = f"{BASE_URL}/api/disc/store/locator/country/de"
MAX_STORES_PER_STOCK_QUERY = 10  # mehr lehnt OBI mit HTTP 400 ab
_STORE_NO_RE = re.compile(r"^\d{1,6}$")


def article_from_input(text: str) -> str | None:
    """Artikelnummer aus Nummer oder OBI-Link lesen."""
    text = text.strip()
    if text.isdigit() and 5 <= len(text) <= 14:
        return text
    m = _ARTICLE_RE.search(text)
    return m.group(1) if m else None


def parse_price(text: str) -> float | None:
    m = _PRICE_RE.search(text)
    if not m:
        return None
    value = float(m.group(1).replace(".", "").replace(",", "."))
    return value if math.isfinite(value) and 0 < value < 1_000_000 else None


# --------------------------------------------------------------------------- Suche


def parse_search_tiles(html: str) -> dict[str, OnlineObservation]:
    """Alle Produktkacheln einer Suchergebnisseite auslesen."""
    soup = BeautifulSoup(html, "html.parser")
    result: dict[str, OnlineObservation] = {}
    for tile in soup.select('[data-ui-name="find-artikelkachel"]'):
        article = tile.get("data-find-artikelnummer")
        if not article:
            continue
        marker_el = tile.select_one('[data-ui-name^="find-online-"]')
        marker = marker_el.get("data-ui-name") if marker_el else None
        state = _TILE_ONLINE.get(marker or "", OnlineState.UNBEKANNT)
        name_el = tile.select_one('[data-ui-name="find-artikelkachel-detailseitenUrl"]')
        price_el = tile.select_one('[data-ui-name="find-artikelkachel-preise"]')
        href = name_el.get("href") if name_el else None
        result[article] = OnlineObservation(
            article=article,
            state=state,
            price=parse_price(price_el.get_text(" ", strip=True)) if price_el else None,
            name=name_el.get_text(" ", strip=True) if name_el else None,
            url=safe_obi_url((BASE_URL + href) if href and href.startswith("/") else href),
            source="search-tile",
            evidence=marker or "keine Online-Markierung in der Kachel",
        )
    return result


# ------------------------------------------------------------------- Produktseite


def _decode_nuxt(payload: list[Any]) -> Any:
    """Nuxt-3-Payload (devalue-Format) in normale Python-Objekte umwandeln."""
    wrappers = {"Ref", "Reactive", "ShallowRef", "ShallowReactive", "EmptyRef", "EmptyShallowRef"}
    cache: dict[int, Any] = {}

    def resolve(idx: Any, depth: int = 0) -> Any:
        if not isinstance(idx, int) or idx < 0 or idx >= len(payload) or depth > 60:
            return None
        if idx in cache:
            return cache[idx]
        val = payload[idx]
        if isinstance(val, dict):
            out: dict[str, Any] = {}
            cache[idx] = out
            for k, v in val.items():
                out[k] = resolve(v, depth + 1)
            return out
        if isinstance(val, list):
            if len(val) == 2 and isinstance(val[0], str) and val[0] in wrappers:
                res = resolve(val[1], depth + 1)
                cache[idx] = res
                return res
            if val and isinstance(val[0], str) and val[0] in {"Set", "Map", "Date", "Reactive"}:
                cache[idx] = None
                return None
            out_list: list[Any] = []
            cache[idx] = out_list
            out_list.extend(resolve(v, depth + 1) for v in val)
            return out_list
        cache[idx] = val
        return val

    return resolve(0)


def _find_key(obj: Any, key: str, depth: int = 0) -> Any:
    if depth > 40:
        return None
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key, depth + 1)
            if r is not None:
                return r
    return None


def _buybox_states(html: str) -> dict[str, Any] | None:
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        raw = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, list):
        return None
    found = _find_key(_decode_nuxt(raw), "buyboxStates")
    if isinstance(found, dict):
        return found
    # Fallback: das Objekt mit den Buybox-Flags direkt auflösen
    for i, v in enumerate(raw):
        if isinstance(v, dict) and "homeDeliveryAvailable" in v:
            return _resolve_single(raw, i)
    return None


def _resolve_single(raw: list[Any], idx: int) -> dict[str, Any] | None:
    wrappers = {"Ref", "Reactive", "ShallowRef", "ShallowReactive"}

    def res(i: Any, d: int = 0) -> Any:
        if not isinstance(i, int) or i < 0 or i >= len(raw) or d > 30:
            return None
        v = raw[i]
        if isinstance(v, dict):
            return {k: res(x, d + 1) for k, x in v.items()}
        if isinstance(v, list):
            if len(v) == 2 and isinstance(v[0], str) and v[0] in wrappers:
                return res(v[1], d + 1)
            return [res(x, d + 1) for x in v]
        return v

    out = res(idx)
    return out if isinstance(out, dict) else None


def _jsonld_offer(html: str) -> dict[str, Any]:
    info: dict[str, Any] = {}
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S):
        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        stack = [data]
        while stack:
            cur = stack.pop()
            if isinstance(cur, list):
                stack.extend(cur)
            elif isinstance(cur, dict):
                if cur.get("@type") == "Product":
                    info.setdefault("name", cur.get("name"))
                    info.setdefault("sku", cur.get("sku"))
                if cur.get("@type") == "Offer":
                    info.setdefault("price", cur.get("price"))
                    info.setdefault("availability", cur.get("availability"))
                    info.setdefault("url", cur.get("url"))
                stack.extend(cur.values())
    return info


def parse_product_page(article: str, status: int, html: str) -> OnlineObservation:
    """Produktseite auswerten. 503/404/410 gelten als ``SEITE_OFFLINE``."""
    if status in (404, 410, 503):
        return OnlineObservation(
            article=article,
            state=OnlineState.SEITE_OFFLINE,
            source="pdp-status",
            evidence=f"HTTP {status}",
        )
    if status != 200:
        raise FetchError(f"Produktseite antwortet mit HTTP {status}", status)

    offer = _jsonld_offer(html)
    states = _buybox_states(html)
    price = offer.get("price")
    try:
        price = float(price) if price is not None else None
    except (TypeError, ValueError):
        price = None
    if price is not None and not (math.isfinite(price) and 0 < price < 1_000_000):
        price = None

    state = OnlineState.UNBEKANNT
    evidence = ""
    source = ""
    if states and isinstance(states.get("homeDeliveryAvailable"), bool):
        state = (
            OnlineState.BESTELLBAR
            if states["homeDeliveryAvailable"]
            else OnlineState.NICHT_BESTELLBAR
        )
        source = "pdp-nuxt"
        evidence = (
            f"homeDeliveryAvailable={states['homeDeliveryAvailable']}, "
            f"reserveAndCollectAvailable={states.get('reserveAndCollectAvailable')}"
        )
    elif offer.get("availability"):
        avail = str(offer["availability"]).rsplit("/", 1)[-1]
        state = (
            OnlineState.BESTELLBAR
            if avail in {"InStock", "OnlineOnly", "LimitedAvailability"}
            else OnlineState.NICHT_BESTELLBAR
        )
        source = "pdp-jsonld"
        evidence = f"schema.org {avail}"

    return OnlineObservation(
        article=article,
        state=state,
        price=price,
        name=offer.get("name"),
        url=safe_obi_url(offer.get("url")),
        source=source or "pdp",
        evidence=evidence or "weder Nuxt-Flags noch JSON-LD gefunden",
    )


def reserve_and_collect_available(html: str) -> bool | None:
    states = _buybox_states(html)
    if not states:
        return None
    val = states.get("reserveAndCollectAvailable")
    return val if isinstance(val, bool) else None


# ------------------------------------------------------------------ Marktbestand

_DIST_RE = re.compile(r"([\d.,]+)\s*(km|m)\b", re.I)


def _finite(value: Any, lo: float, hi: float) -> float | None:
    """Zahl aus OBIs Antwort nur, wenn endlich und plausibel (kein inf/NaN – das bricht JSON)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and lo <= value <= hi else None


def _num_text(text: str) -> float:
    """„1.234,5“ -> 1234.5, „0.8“ -> 0.8, „2,5“ -> 2.5"""
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    return float(text)


def _distance_km(store: dict[str, Any]) -> float | None:
    for key in ("pickupDistance", "distanceInKm", "distanceKm"):
        val = _finite(store.get(key), 0, 5000)
        if val is not None:
            return val
    for key in ("distanceText", "distance"):
        val = store.get(key)
        num = _finite(val, 0, 5_000_000)
        if num is not None:
            # reine Zahl: über 1000 vermutlich Meter
            return num / 1000 if num > 1000 else num
        if isinstance(val, str):
            m = _DIST_RE.search(val)
            if m:
                try:
                    num = _num_text(m.group(1))
                except ValueError:
                    continue
                km = num / 1000 if m.group(2).lower() == "m" else num
                return km if math.isfinite(km) and km <= 5000 else None
    info = store.get("pickupInfo")
    if isinstance(info, dict):
        return _distance_km(info)
    return None


def _store_plz(store: dict[str, Any]) -> str | None:
    info = store.get("pickupStoreInfo")
    plz = str(info.get("postalCode") or "").strip() if isinstance(info, dict) else ""
    return plz if len(plz) == 5 and plz.isdigit() else None


def parse_store_availability(article: str, data: Any) -> StoreObservation:
    """Antwort der Marktbestands-Abfrage auswerten."""
    stores_raw = data.get("pickupStores") if isinstance(data, dict) else None
    if not isinstance(stores_raw, list):
        return StoreObservation(
            article=article, ok=False, evidence="keine pickupStores in der Antwort"
        )
    stores: list[StoreStock] = []
    for s in stores_raw:
        if not isinstance(s, dict):
            continue
        store_id = str(s.get("pickupId", "")).strip().zfill(3)
        if not _STORE_NO_RE.match(store_id):
            continue  # Marktnummer wird u. a. für Ordnernamen genutzt: nur Ziffern
        qty = s.get("availableQuantity")
        try:
            qty = int(qty) if qty is not None else 0
        except (TypeError, ValueError):
            qty = 0
        qty = max(0, min(qty, 100_000))
        reservable = s.get("reservable")
        price = _finite(s.get("price"), 0.01, 1_000_000)
        stores.append(
            StoreStock(
                store_id=store_id,
                name=str(s.get("pickupName") or s.get("pickupId") or "?"),
                quantity=qty,
                distance_km=_distance_km(s),
                reservable=reservable if isinstance(reservable, bool) else None,
                price=price,
                postal_code=_store_plz(s),
            )
        )
    return StoreObservation(
        article=article, stores=stores, ok=True, evidence=f"{len(stores)} Märkte"
    )


# ------------------------------------------------------------------- Sperren

def parse_store_list(data: Any) -> list[dict[str, Any]]:
    """Marktliste (alle OBI-Märkte in Deutschland) auf die nötigen, geprüften Felder kürzen."""
    raw = data.get("stores") if isinstance(data, dict) else None
    out: list[dict[str, Any]] = []
    for s in raw if isinstance(raw, list) else []:
        if not isinstance(s, dict):
            continue
        number = str(s.get("storeNumber") or "").strip()
        if number.isdigit():
            number = number.zfill(3)
        lat, lon = s.get("lat"), s.get("lon")
        if (not _STORE_NO_RE.match(number) or not isinstance(lat, (int, float))
                or not isinstance(lon, (int, float)) or s.get("isActive") is False):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        out.append({
            "id": number,
            "name": f"OBI Markt {str(s.get('name') or number)[:80]}",
            "plz": str(s.get("zip") or "")[:5],
            "lat": float(lat), "lon": float(lon),
            "reservable": s.get("hasReserveAndCollect") if isinstance(s.get("hasReserveAndCollect"), bool) else None,
        })
    return out


def parse_stock(data: Any) -> dict[str, int]:
    """Antwort der Bestandsabfrage nach Marktnummern: {Marktnummer: Stückzahl}."""
    out: dict[str, int] = {}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("storeId") or "").strip()
        if sid.isdigit():
            sid = sid.zfill(3)  # wie in der Marktliste („003“)
        qty = row.get("availableQuantity")
        if _STORE_NO_RE.match(sid) and isinstance(qty, (int, float)) and not isinstance(qty, bool):
            out[sid] = max(0, int(qty))
    return out


BLOCK_STATUS = {401, 403, 429}
_BLOCK_MARKERS = re.compile(
    r"(captcha|access denied|request unsuccessful|zugriff verweigert|"
    r"too many requests|unusual traffic|bot protection|challenge-platform|_incapsula_)",
    re.I,
)
# OBIs eigene Sperrseite (echt beobachtet): HTTP 404, Titel "Access blocked | OBI",
# Fehlercode "OBI-WAF-…" (z. B. OBI-WAF-HOSTING für Rechenzentren/VPNs)
_OBI_BLOCK_PAGE = re.compile(r"(<title>\s*Access blocked|Error code:\s*OBI-WAF)", re.I)


def looks_blocked(status: int, body: str, *, search: bool = False) -> bool:
    """Sieht die Antwort nach einer Sperre aus (statt nach einem normalen Fehler)?"""
    if status in BLOCK_STATUS:
        return True
    if _OBI_BLOCK_PAGE.search(body[:20000]):
        return True
    if status == 200 and body.lstrip().startswith(("[", "{")):
        return False  # echte JSON-Antwort, keine Sperrseite
    if search and status == 404 and len(body.strip()) < 200:
        return True  # erkannte Bots: leere 404 von CloudFront ("Keine Treffer" ist eine volle Seite)
    if status == 200 and _BLOCK_MARKERS.search(body[:20000]) and "data-find-artikelnummer" not in body \
            and "__NUXT_DATA__" not in body and "pickupStores" not in body:
        return True
    return False


# ------------------------------------------------------------------- Netzabrufe


def _redact(text: str) -> str:
    """Zugangsdaten aus URLs in Fehlermeldungen entfernen."""
    return re.sub(r"(\w+://)[^/@\s]+@", r"\1***@", text)


class ObiClient:
    """Asynchroner Abruf. Erwartet eine ``aiohttp.ClientSession``."""

    def __init__(self, session: Any, timeout: float = 20.0):
        self._session = session
        self._timeout = timeout

    async def _get(self, url: str, **kwargs: Any) -> tuple[int, str]:
        status, text, _ = await self._get_full(url, **kwargs)
        return status, text

    async def _get_full(self, url: str, **kwargs: Any) -> tuple[int, str, str]:
        import aiohttp

        try:
            async with self._session.get(
                url,
                headers={**HEADERS, **kwargs.pop("headers", {})},
                timeout=aiohttp.ClientTimeout(total=self._timeout),
                **kwargs,
            ) as resp:
                text = await resp.text(errors="replace")
                return resp.status, text, str(resp.url)
        except aiohttp.ClientError as err:
            raise FetchError(f"Netzwerkfehler: {_redact(str(err))}") from err
        except TimeoutError as err:
            raise FetchError("Zeitüberschreitung") from err

    async def search(self, query: str) -> tuple[dict[str, OnlineObservation], str]:
        status, html, final_url = await self._get_full(search_url(query))
        if looks_blocked(status, html, search=True):
            raise FetchError(f"Suche gesperrt? (HTTP {status})", status, blocked=True)
        if "/p/" in final_url:
            # Suche nach Artikelnummer leitet direkt auf die Produktseite um
            return {}, html
        if status == 404:
            return {}, html  # "Keine Treffer" – Produktseite übernimmt
        if status != 200:
            raise FetchError(f"Suche antwortet mit HTTP {status}", status)
        return parse_search_tiles(html), html

    async def product_page(self, article: str, url: str | None = None) -> tuple[OnlineObservation, str]:
        status, html = await self._get(safe_obi_url(url) or product_url(article))
        if looks_blocked(status, html):
            raise FetchError(f"Produktseite gesperrt? (HTTP {status})", status, blocked=True)
        return parse_product_page(article, status, html), html

    async def store_stock(self, article: str, postal_code: str) -> tuple[StoreObservation, str]:
        status, text = await self._get(
            store_api_url(article),
            params={"lang": "de-DE", "postalCode": postal_code, "quantity": "1"},
            headers={"Accept": "application/json"},
        )
        if looks_blocked(status, text):
            raise FetchError(f"Marktbestand gesperrt? (HTTP {status})", status, blocked=True)
        if status in (404, 503):
            # Beobachtet bei deaktivierten Artikeln (z. B. Produktseite ebenfalls 503)
            return StoreObservation(article=article, stores=[], ok=True, offline=True,
                                    evidence=f"HTTP {status} – Artikel offline"), text
        if status != 200:
            raise FetchError(f"Marktbestand antwortet mit HTTP {status}", status)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as err:
            raise FetchError("Marktbestand: keine gültige JSON-Antwort") from err
        return parse_store_availability(article, data), text

    async def store_list(self) -> list[dict[str, Any]]:
        """Alle OBI-Märkte in Deutschland mit Koordinaten (ändert sich selten)."""
        status, text = await self._get(STORE_LIST_URL, headers={"Accept": "application/json"})
        if looks_blocked(status, text):
            raise FetchError(f"Marktliste gesperrt? (HTTP {status})", status, blocked=True)
        if status != 200:
            raise FetchError(f"Marktliste antwortet mit HTTP {status}", status)
        try:
            stores = parse_store_list(json.loads(text))
        except json.JSONDecodeError as err:
            raise FetchError("Marktliste: keine gültige JSON-Antwort") from err
        if not stores:
            raise FetchError("Marktliste ist leer")
        return stores

    async def stock_by_stores(self, article: str, store_ids: list[str]) -> tuple[dict[str, int] | None, str]:
        """Bestand für bis zu 10 Märkte auf einmal. ``None`` = Artikel offline (HTTP 404/503)."""
        ids = [i for i in store_ids if _STORE_NO_RE.match(i)][:MAX_STORES_PER_STOCK_QUERY]
        if not ids:
            return {}, "[]"
        status, text = await self._get(
            stock_api_url(article), params={"storeIds": ",".join(ids)},
            headers={"Accept": "application/json"},
        )
        if looks_blocked(status, text):
            raise FetchError(f"Marktbestand gesperrt? (HTTP {status})", status, blocked=True)
        if status in (404, 503):
            return None, text
        if status != 200:
            raise FetchError(f"Marktbestand antwortet mit HTTP {status}", status)
        try:
            return parse_stock(json.loads(text)), text
        except json.JSONDecodeError as err:
            raise FetchError("Marktbestand: keine gültige JSON-Antwort") from err
