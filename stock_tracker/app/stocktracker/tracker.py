"""Zeitsteuerung, Zustandswechsel, Alarme."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .adapters.obi import MAX_STORES_PER_STOCK_QUERY, ObiClient
from .config import Settings
from .stores import StoreDirectory
from .geo import plz_distance
from .models import FetchError, OnlineObservation, OnlineState, StoreObservation, StoreStock
from .notifier import Notifier
from .storage import Storage, now_iso

_LOG = logging.getLogger(__name__)

MAX_BACKOFF_SECONDS = 1800
MAX_SNAPSHOTS = 300
ALARM_COOLDOWN = timedelta(minutes=10)   # kein zweiter lauter Alarm für dasselbe Signal
MIN_ONLINE_GAP = 20.0                     # „Jetzt prüfen“ darf OBI nicht im Sekundentakt abfragen
MIN_MARKET_GAP = 60.0
ONLINE_CONFIRM_SECONDS = 3.0              # Gegenprobe vor dem Online-Alarm
PDP_FRESH_SECONDS = 180.0                 # so lange gilt die Produktseite gegenüber der Suche
ACTIVE_AFTER = timedelta(minutes=30)      # „wieder online“ erst nach so langer Offline-Zeit melden
FULL_SWEEP_GAP = timedelta(hours=1)
NEAR_MEMORY = timedelta(minutes=20)       # kein zweiter „Jetzt auch im Umkreis“-Alarm nach kurzem Aussetzer       # ganz Deutschland auf einmal höchstens so oft pro Artikel
LOGIN_REFRESH = timedelta(hours=12)       # OBI-Anmeldung im Browser frisch halten
LOGIN_FIRST_DELAY = 600                   # erstes Auffrischen 10 Min. nach dem Start
LOGIN_MAX_FAILS = 2                       # danach kein Auffrischen mehr bis zum Neustart (Kontosperre)
MAX_STOCK_QUERIES = 12   # höchstens 12 × 10 Märkte pro Produkt und Durchlauf (nächste zuerst)
MAX_FAR_QUERIES = 40     # „Ganz Deutschland“: rund 350 Märkte = 36 Abfragen
NATIONWIDE_KM = 2000.0
FAR_FORGET_AFTER = 5     # Fundort weit weg nach so vielen leeren Abfragen in Folge nicht mehr extra prüfen
CART_URL = "https://www.obi.de/buy/cart"
MAX_HELD_ROUNDS = 3  # so oft „ausverkauft“ bei unvollständiger Abfrage zurückhalten


# ----------------------------------------------------------- reine Logik (getestet)


def next_delay(
    settings: Settings, local_now: datetime, errors: int,
    rng: Callable[[], float] = random.random, market: bool = False,
) -> float:
    """Wartezeit bis zur nächsten Prüfung: Tag/Nacht, Bremse bei Fehlern, ±15 % Zufall."""
    day = settings.is_day(local_now.time())
    if market:
        # Märkte nachts halb so oft (die Online-Prüfung bleibt schneller, siehe night_interval_seconds)
        base = settings.market_interval_seconds * (1 if day else 2)
    else:
        base = settings.day_interval_seconds if day else settings.night_interval_seconds
    if errors > 0:
        base = min(base * (2 ** min(errors, 6)), max(MAX_BACKOFF_SECONDS, base))
    jitter = 1 + (rng() * 0.3 - 0.15)
    return max(10.0, base * jitter)


def euro(value: float) -> str:
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def online_available(state: str | None) -> bool:
    return state == OnlineState.BESTELLBAR.value


def price_dropped_below(limit: float | None, before: float | None, now: float | None) -> bool:
    """Preis lag über dem Wunschpreis und liegt jetzt darunter (sonst gäbe es nie einen Alarm)."""
    return bool(limit and before and now and before > limit >= now)


def _older_than(iso: str | None, age: timedelta) -> bool:
    """Zeitstempel (ISO) liegt mindestens ``age`` zurück. Unbekannt = nein."""
    if not iso:
        return False
    try:
        ts = datetime.fromisoformat(iso)
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - ts >= age


def _chunks(stores: list) -> list[list]:
    return [stores[i:i + MAX_STORES_PER_STOCK_QUERY] for i in range(0, len(stores), MAX_STORES_PER_STOCK_QUERY)]


def best_price(stores: list | None) -> float | None:
    """Preis im nächsten Markt mit Bestand (aus dem gespeicherten Stand)."""
    for s in stores or []:
        if s.get("qty", 0) > 0 and s.get("km") is not None and s.get("price"):
            return s["price"]
    return None


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def effective_price(price: float | None, discount_pct: float | None) -> float | None:
    if price is None:
        return None
    return round(price * (1 - (discount_pct or 0) / 100), 2)


def wanted_quantity(p: dict, price: float | None) -> int:
    """Gewünschte Menge: mehr Stück, wenn der Preis (ohne Rabatt) bis zur Preisgrenze liegt."""
    limit = p.get("bulk_max_price")
    bulk = int(p.get("bulk_quantity") or 1)
    if limit and price is not None and price <= limit and bulk > 1:
        return min(bulk, 5)
    return 1


def pick_store(available: list, qty: int, max_km: float | None = None):
    """Nächster Markt mit genug Bestand für die ganze Menge, sonst der nächste überhaupt.

    ``max_km``: für die ganze Menge nur bis zu dieser Entfernung weiter fahren – sonst lieber
    weniger Stück im nächsten Markt als 2 Stück 400 km weit weg.
    """
    for i, s in enumerate(available):
        if s.quantity >= qty and (i == 0 or max_km is None
                                  or (s.distance_km is not None and s.distance_km <= max_km)):
            return s, qty
    best = available[0]
    return best, max(1, min(qty, best.quantity))


# ---------------------------------------------------------------------- Tracker


class Tracker:
    def __init__(
        self, settings: Settings, storage: Storage, client: ObiClient,
        notifier: Notifier, data_dir: Path, reserver: Any | None = None,
    ):
        self.s = settings
        self.db = storage
        self.client = client
        self.notifier = notifier
        self.reserver = reserver
        self.data_dir = data_dir
        self.snap_dir = data_dir / "snapshots"
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        self.online_errors = 0
        self.market_errors = 0
        self.next_online: datetime | None = None
        self.next_market: datetime | None = None
        self._wake = asyncio.Event()
        self._blind_since: dict[int, datetime] = {}
        self._blind_alerted: set[int] = set()
        self._published: dict[str, tuple] = {}
        self._reserve_tasks: set[asyncio.Task] = set()
        self._published_at = datetime.now(timezone.utc)
        self._wake_market = asyncio.Event()
        self._last_alarm: dict[tuple[int, str], datetime] = {}
        self._reserving: set[int] = set()
        self._held: dict[int, int] = {}
        self._offline: dict[str, datetime] = {}      # Artikel seit … offline (Marktabfrage HTTP 404/503)
        self._full_sweep_at: dict[str, datetime] = {}  # letzte Komplettsuche ganz Deutschland
        self._pdp_state: dict[int, tuple[OnlineState, float]] = {}  # letzter Stand der Produktseite
        self._near_seen: dict[int, datetime] = {}    # zuletzt Bestand im Umkreis gespeichert
        self._home_ids: dict[str, set[str]] = {}     # Märkte aus der Heim-PLZ-Abfrage (für die Gegenprobe)
        self._activated: set[str] = set()            # online gesehen: von offline auf aktiv gewechselt
        self._online_rounds = 0
        self.online_modes = ("search", "pdp")        # abwechselnd Suchseite und Produktseite
        self.online_confirm_seconds = ONLINE_CONFIRM_SECONDS
        self.login_ok_at: datetime | None = None
        self._login_alerted = False
        self._login_fails = 0
        self._far_pos: dict[str, int] = {}
        self._far_rewind: dict[str, int] = {}        # Startpunkt dieser Runde (bei Sperre zurück)           # nächstes Paket der rollierenden Deutschland-Suche
        self._far_stock: dict[str, dict[str, int]] = {}  # Fundorte weit weg -> leere Abfragen in Folge
        self._carting: set[int] = set()
        self.store_dir = StoreDirectory(data_dir / "stores.json")
        self.query_pause = (1.0, 3.0)
        self._last_online_run = 0.0
        self._last_market_run = 0.0
        self.blocked_until: datetime | None = None
        self.block_reason: str | None = None

    # ------------------------------------------------------------- Steuerung
    def check_now(self) -> None:
        self._wake.set()
        self._wake_market.set()

    async def run(self) -> None:
        await asyncio.gather(self._online_loop(), self._market_loop(), self._login_loop())

    def login_wanted(self) -> bool:
        """Anmeldung frisch halten, wenn sie im Ernstfall gebraucht wird."""
        return bool(self.reserver is not None and self.s.obi_login_set()
                    and (self.s.auto_reserve_enabled or self.s.online_cart_enabled))

    async def refresh_login(self) -> dict | None:
        """Bei OBI angemeldet bleiben (Browserprofil), damit im Ernstfall keine Anmeldung nötig ist."""
        if not self.login_wanted() or self.is_blocked() or self._reserving or self._carting:
            return None
        if self._login_fails >= LOGIN_MAX_FAILS:
            # Falsches Passwort o. Ä.: nicht weiter probieren, sonst sperrt OBI womöglich das Konto.
            # Neue Zugangsdaten speichern startet das Add-on neu und setzt das zurück.
            return None
        res = await self.reserver.login_test(keep_shots=False)
        if res.get("result") == "login_ok":
            self.login_ok_at = datetime.now(timezone.utc)
            self._login_alerted = False
            self._login_fails = 0
            return res
        msg = str(res.get("message", ""))
        self._login_fails += 1
        if re.search(r"gesperrt|zu viele|too many", msg, re.I):
            self._login_fails = LOGIN_MAX_FAILS
        self.db.add_event(None, "error", f"Anmeldung auffrischen fehlgeschlagen: {msg}", None)
        if not self._login_alerted:
            self._login_alerted = True
            await self.notifier.push(
                "OBI-Anmeldung klappt nicht",
                f"{res.get('message', 'Unbekannter Fehler')}. Im Ernstfall müsste sich das Add-on erst anmelden "
                "– bitte in den Einstellungen „Anmeldung testen“.",
                None, critical=False, tag="stock-tracker-login",
            )
        return res

    async def _login_loop(self) -> None:
        await asyncio.sleep(LOGIN_FIRST_DELAY)
        while True:
            try:
                await self.refresh_login()
            except Exception:  # noqa: BLE001 – die Schleife darf nie enden
                _LOG.exception("Anmeldung auffrischen fehlgeschlagen")
            await asyncio.sleep(LOGIN_REFRESH.total_seconds())

    @staticmethod
    async def _sleep_or_wake(event: asyncio.Event, seconds: float, last_run: float, min_gap: float) -> None:
        """Schlafen, bis die Zeit um ist oder „Jetzt prüfen“ gedrückt wird – aber nie kürzer als min_gap."""
        loop = asyncio.get_running_loop()
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        event.clear()
        gap = min_gap - (loop.time() - last_run)
        if gap > 0:
            await asyncio.sleep(gap)

    # ------------------------------------------------------------- Sperre
    def is_blocked(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        return self.blocked_until is not None and now < self.blocked_until

    async def on_blocked(self, err: FetchError) -> None:
        """Sperre erkannt: alle Abfragen pausieren, einmal melden."""
        first = self.blocked_until is None
        self.blocked_until = datetime.now(timezone.utc) + timedelta(minutes=self.s.block_pause_minutes)
        self.block_reason = str(err)
        local = self.blocked_until.astimezone().strftime("%H:%M")
        _LOG.warning("Sperre erkannt (%s) – Pause bis %s", err, local)
        self.db.add_event(None, "blocked", f"Sperre erkannt – Pause bis {local}", {"error": str(err)})
        if first:
            await self.notifier.push(
                "OBI blockiert den Tracker",
                f"{err}. Alle Abfragen pausieren bis {local}. "
                "Zum Bestellen das Handy über mobile Daten nutzen.",
                None, critical=False, tag="stock-tracker-blocked",
            )

    async def on_unblocked(self) -> None:
        if self.blocked_until is None:
            return
        self.blocked_until = None
        self.block_reason = None
        self.db.add_event(None, "blocked", "Sperre aufgehoben – Abfragen laufen wieder", None)
        await self.notifier.push("OBI-Tracker läuft wieder", "Die Abfragen funktionieren wieder.",
                                 None, critical=False, tag="stock-tracker-blocked")

    async def _wait_if_blocked(self) -> None:
        while self.is_blocked():
            remaining = (self.blocked_until - datetime.now(timezone.utc)).total_seconds()
            await asyncio.sleep(max(1.0, min(remaining, 60.0)))

    async def _online_loop(self) -> None:
        while True:
            await self._wait_if_blocked()
            self._last_online_run = asyncio.get_running_loop().time()
            try:
                await self._online_round()
            except Exception:  # noqa: BLE001 – die Schleife darf nie enden (z. B. Datenbank voll)
                _LOG.exception("Fehler bei der Fehlerbehandlung der Online-Prüfung")
            delay = next_delay(self.s, datetime.now(), self.online_errors)
            self.next_online = datetime.now(timezone.utc) + timedelta(seconds=delay)
            await self._sleep_or_wake(self._wake, delay, self._last_online_run, MIN_ONLINE_GAP)

    async def _online_round(self) -> None:
        try:
            await self.check_online()
            self.online_errors = 0
            await self.on_unblocked()
        except FetchError as err:
            if err.blocked:
                await self.on_blocked(err)
                return
            self.online_errors += 1
            _LOG.warning("Online-Prüfung fehlgeschlagen (%s): %s", self.online_errors, err)
            self.db.add_event(None, "error", "Online-Prüfung fehlgeschlagen", {"error": str(err)})
            await self._update_blind_all(error=str(err))
        except Exception as err:  # noqa: BLE001
            self.online_errors += 1
            _LOG.exception("Unerwarteter Fehler in der Online-Prüfung")
            # auch ein dauerhafter Programmfehler soll nach einer Weile „Tracker blind“ melden
            await self._update_blind_all(error=f"interner Fehler: {type(err).__name__}")

    async def _market_round(self) -> None:
        try:
            await self.check_markets()
            self.market_errors = 0
            # Marktliste erst nach der Prüfung laden, damit die erste Prüfung nicht wartet
            await self.ensure_store_list()
        except FetchError as err:
            if err.blocked:
                await self.on_blocked(err)
                return
            self.market_errors += 1
            _LOG.warning("Marktbestand fehlgeschlagen (%s): %s", self.market_errors, err)
            self.db.add_event(None, "error", "Marktbestand fehlgeschlagen", {"error": str(err)})
        except Exception:  # noqa: BLE001
            self.market_errors += 1
            _LOG.exception("Unerwarteter Fehler beim Marktbestand")

    async def _market_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            await self._wait_if_blocked()
            if self.s.market_stock_enabled and self.s.postal_code:
                self._last_market_run = asyncio.get_running_loop().time()
                try:
                    await self._market_round()
                except Exception:  # noqa: BLE001 – die Schleife darf nie enden
                    _LOG.exception("Fehler bei der Fehlerbehandlung des Marktbestands")
            delay = next_delay(self.s, datetime.now(), self.market_errors, market=True)
            self.next_market = datetime.now(timezone.utc) + timedelta(seconds=delay)
            await self._sleep_or_wake(self._wake_market, delay, self._last_market_run, MIN_MARKET_GAP)

    # -------------------------------------------------------- Online-Prüfung
    async def _observe_online(self, products: list[dict], mode: str = "search") -> dict[int, tuple[OnlineObservation, str]]:
        """Online-Status. ``mode`` „search“: eine Suche pro Suchbegriff, Produktseite als Ersatz.
        „pdp“: Produktseite, Suche als Ersatz. Die Runden wechseln ab, damit OBI jede Seite nur
        halb so oft sieht."""
        out: dict[int, tuple[OnlineObservation, str]] = {}
        searched: dict[str, tuple[dict, str]] = {}

        async def search(query: str) -> tuple[dict, str]:
            if query not in searched:
                tiles: dict[str, OnlineObservation] = {}
                html = ""
                if query:
                    try:
                        tiles, html = await self.client.search(query)
                    except FetchError as err:
                        if err.blocked:
                            raise
                        _LOG.warning("Suche „%s“: %s", query, err)  # Ersatzweg versuchen
                searched[query] = (tiles, html)
            return searched[query]

        for p in products:
            if self.is_blocked():  # die andere Schleife hat eine Sperre erkannt: nichts mehr abfragen
                break
            query = (p.get("search_query") or "").strip()
            obs: OnlineObservation | None = None
            raw = ""
            pdp_error: FetchError | None = None
            if mode == "pdp":
                try:
                    obs, raw = await self.client.product_page(p["article"], p.get("url"))
                except FetchError as err:
                    if err.blocked:
                        raise
                    pdp_error = err
            if obs is None or obs.state == OnlineState.UNBEKANNT:
                tiles, html = await search(query)
                # Nur die exakte Artikelnummer zählt – andere Angebote in derselben Suche
                # (z. B. die kleinere „Cool“-Variante eines Marktplatz-Händlers) werden ignoriert.
                tile = tiles.get(p["article"])
                if tile is not None and tile.state != OnlineState.UNBEKANNT:
                    obs, raw = tile, html
            if (obs is None or obs.state == OnlineState.UNBEKANNT) and mode == "search":
                try:
                    obs, raw = await self.client.product_page(p["article"], p.get("url"))
                except FetchError as err:
                    if err.blocked:
                        raise
                    pdp_error = err
            if obs is None:
                err = pdp_error or FetchError("weder Suche noch Produktseite auswertbar")
                if len(products) == 1:
                    raise err
                # nur dieses Produkt betroffen – die anderen trotzdem auswerten
                _LOG.warning("Online-Status %s: %s", p["article"], err)
                if self.db.product(p["id"]) is not None:
                    self.db.save_status(p["id"], last_error=str(err))
                    await self._update_blind(p["id"], p, reason=str(err))
                continue
            out[p["id"]] = (obs, raw)
        return out

    async def check_online(self) -> None:
        if datetime.now(timezone.utc) - self._published_at > timedelta(minutes=30):
            # Home Assistant vergisst per API gesetzte Zustände beim Neustart -> regelmäßig neu senden
            self._published.clear()
            self._published_at = datetime.now(timezone.utc)
        products = self.db.products(active_only=True)
        if not products:
            return
        self._online_rounds += 1
        mode = self.online_modes[self._online_rounds % len(self.online_modes)]
        results = await self._observe_online(products, mode)
        for p in products:
            if p["id"] not in results:
                continue
            obs, raw = results[p["id"]]
            prev = self.db.status(p["id"])
            if obs.state == OnlineState.BESTELLBAR and not online_available(prev.get("online_state")):
                # Gegenprobe vor dem Alarm: dieselbe Quelle nach wenigen Sekunden (die Suche kann der
                # Produktseite hinterherhinken – eine andere Quelle würde echte Treffer verwerfen)
                await asyncio.sleep(self.online_confirm_seconds)
                again = await self._observe_online([p], "pdp" if obs.source.startswith("pdp") else "search")
                if p["id"] not in again or again[p["id"]][0].state == OnlineState.UNBEKANNT:
                    # Gegenprobe unlesbar: nicht bestätigt -> kein Alarm, nächste Runde noch einmal
                    self.db.save_status(p["id"], last_check=now_iso(), last_error=None)
                    await self.publish(p["id"])
                    continue
                obs, raw = again[p["id"]]
            if self._hold_change(p["id"], prev, obs):
                # Such- und Produktseite sind sich oft uneinig (die Suche kennt z. B. kein „offline“):
                # Zustand aus beiden zusammen, sonst ginge er alle 30 Sekunden hin und her
                self.db.save_status(p["id"], last_check=now_iso(), last_error=None)
                await self.publish(p["id"])
                continue
            await self._apply_online(p, prev, obs, raw)

    def _hold_change(self, pid: int, prev: dict, obs: OnlineObservation) -> bool:
        """True: diese Beobachtung der Suchseite nicht übernehmen.

        Die Produktseite ist maßgeblich (die Suche kann hinterherhinken und kennt kein „offline“).
        Sagt die Suche etwas anderes als die Produktseite vor höchstens 3 Minuten, gilt die
        Produktseite. Unlesbare Runden ändern nichts.
        """
        if obs.state == OnlineState.UNBEKANNT:
            return False  # eigener Weg in _apply_online (Stand behalten)
        now = time.monotonic()
        if obs.source.startswith("pdp"):
            self._pdp_state[pid] = (obs.state, now)
            return False
        pdp = self._pdp_state.get(pid)
        if pdp and now - pdp[1] < PDP_FRESH_SECONDS:
            return pdp[0] != obs.state
        # nach einem Neustart: „offline“ erst beenden, wenn die Produktseite es sagt
        return (prev.get("online_state") == OnlineState.SEITE_OFFLINE.value
                and "pdp" in self.online_modes)

    async def _apply_online(self, p: dict, prev: dict, obs: OnlineObservation, raw: str) -> None:
        pid = p["id"]
        if self.db.product(pid) is None:  # während der Prüfung gelöscht
            return
        if obs.state == OnlineState.UNBEKANNT and prev.get("online_state") not in (None, OnlineState.UNBEKANNT.value):
            # Kein Signal ist kein Zustandswechsel: letzten bekannten Zustand behalten, sonst
            # gäbe es bei „bestellbar → unbekannt → bestellbar“ einen zweiten Alarm.
            self.db.save_status(pid, evidence=obs.evidence, source=obs.source,
                                last_check=now_iso(), last_error=None)
            await self._update_blind(pid, p, reason=obs.evidence)
            await self.publish(pid)
            return
        changed = prev.get("online_state") != obs.state.value
        updates: dict[str, Any] = {
            "online_state": obs.state.value,
            "source": obs.source,
            "evidence": obs.evidence,
            "last_check": now_iso(),
            "last_error": None,
        }
        if obs.price is not None:
            updates["price"] = obs.price
        if changed:
            updates["online_since"] = now_iso()
        self.db.save_status(pid, **updates)
        if obs.name and not p.get("name"):
            self.db.update_product(pid, name=obs.name)
        if obs.url and not p.get("url"):
            self.db.update_product(pid, url=obs.url)

        if changed and prev.get("online_state") == OnlineState.SEITE_OFFLINE.value \
                and obs.state != OnlineState.SEITE_OFFLINE and _older_than(prev.get("online_since"), ACTIVE_AFTER):
            # nur nach längerer Offline-Zeit: ein kurzer 503 der Produktseite ist keine Freischaltung
            await self._on_activated(self.db.product(pid) or p, obs)
        if changed:
            self.db.add_event(pid, "online", obs.state.label, {
                "state": obs.state.value, "available": obs.state == OnlineState.BESTELLBAR,
                "price": obs.price, "source": obs.source, "evidence": obs.evidence,
            })
            self._snapshot(p["article"], f"online-{obs.state.value}", raw, "html")
            if obs.state == OnlineState.BESTELLBAR:
                await self._alarm_online(self.db.product(pid) or p, obs)
        elif obs.state == OnlineState.BESTELLBAR and price_dropped_below(p.get("max_price"), prev.get("price"), obs.price):
            # Weiter bestellbar, aber jetzt unter dem Wunschpreis: jetzt alarmieren
            self.db.add_event(pid, "online", "Preis unter Wunschpreis gefallen", {"price": obs.price})
            await self._alarm_online(self.db.product(pid) or p, obs)

        if obs.state == OnlineState.UNBEKANNT:
            await self._update_blind(pid, p, reason=obs.evidence)
        else:
            await self._clear_blind(pid, p)
        await self.publish(pid)

    async def _on_activated(self, p: dict, obs: OnlineObservation) -> None:
        """Produktseite wieder online (vorher HTTP 503): Nachschub ist wahrscheinlich.

        Ganz Deutschland sofort prüfen; ist der Artikel noch nicht bestellbar, leise vorwarnen.
        """
        self._activated.add(p["article"])
        self._wake_market.set()
        self.db.add_event(p["id"], "info", "Produktseite wieder online – Nachschub wahrscheinlich", None)
        if obs.state == OnlineState.BESTELLBAR or not self._alarm_allowed(p["id"], "active"):
            return  # der laute Alarm folgt ohnehin
        name = p.get("name") or obs.name or p["article"]
        price = f" ({euro(obs.price)} €)" if obs.price else ""
        await self.notifier.push(
            f"{name}: Seite wieder online",
            f"OBI hat den Artikel wieder freigeschaltet{price}, noch nicht bestellbar. "
            "Nachschub ist wahrscheinlich bald – ganz Deutschland wird jetzt geprüft.",
            p.get("url") or obs.url, critical=False, tag=f"stock-{p['article']}-aktiv",
        )

    async def _alarm_online(self, p: dict, obs: OnlineObservation) -> None:
        name = p.get("name") or obs.name or p["article"]
        price = obs.price or self.db.status(p["id"]).get("price")
        if p.get("max_price") and price and price > p["max_price"]:
            self.db.add_event(p["id"], "info", "Bestellbar, aber über Wunschpreis", {"price": price})
            return
        if not self._alarm_allowed(p["id"], "online"):
            self.db.add_event(p["id"], "info", "Wieder bestellbar (Alarm vor Kurzem schon gesendet)", None)
            return
        eff = effective_price(price, p.get("discount_pct"))
        qty = wanted_quantity(p, price)
        msg = f"Jetzt {qty} Stück bestellen" if qty > 1 else "Jetzt online bestellbar"
        if price:
            msg += f" – {euro(price)} €"
            if p.get("discount_pct"):
                msg += f" (mit Rabatt {euro(eff)} €)"
        if self._will_prepare_cart(p):
            msg += ". Wird in deinen Warenkorb gelegt …"
        await self.notifier.push(f"{name} bei OBI verfügbar!", msg, p.get("url") or obs.url,
                                 critical=True, tag=f"stock-{p['article']}")
        self.db.add_event(p["id"], "alarm", "Push: online bestellbar", {"price": price})
        if self._will_prepare_cart(p):
            task = asyncio.create_task(self.prepare_cart(p, qty))
            self._reserve_tasks.add(task)
            task.add_done_callback(self._reserve_tasks.discard)

    def _will_prepare_cart(self, p: dict) -> bool:
        return bool(self.s.online_cart_enabled and p.get("auto_reserve") and self.reserver is not None
                    and self.s.obi_login_set() and p["id"] not in self._carting)

    async def prepare_cart(self, p: dict, quantity: int = 1) -> dict:
        """Online-Warenkorb vorbereiten (Lieferung). Bezahlen bleibt beim Menschen."""
        if self.reserver is None:
            return {"result": "error", "message": "Browser nicht verfügbar"}
        if p["id"] in self._carting:
            return {"result": "error", "message": "Läuft schon"}
        self._carting.add(p["id"])
        try:
            res = await self.reserver.prepare_cart(p, quantity=quantity)
        finally:
            self._carting.discard(p["id"])
        self.db.add_reservation(
            product_id=p["id"], article=p["article"], store_id="online", store_name="Online-Warenkorb",
            dry_run=0, result=res["result"], message=res.get("message"), shots_dir=res.get("shots_dir"),
        )
        self.db.add_event(p["id"], "cart", f"Online-Warenkorb: {res.get('message', '')}", None)
        name = p.get("name") or p["article"]
        if res["result"] == "cart_ok":
            await self.notifier.push(f"{name} liegt im Warenkorb", res.get("message", ""), CART_URL,
                                     critical=False, tag=f"stock-{p['article']}-cart")
        else:
            await self.notifier.push(f"Warenkorb nicht vorbereitet: {name}",
                                     f"{res.get('message', 'Fehler')} – bitte selbst bestellen!",
                                     p.get("url"), critical=False, tag=f"stock-{p['article']}-cart")
        return res

    # --------------------------------------------------------- Marktbestand
    async def _market_obs(self, article: str) -> tuple[StoreObservation, str]:
        """Marktbestand: Märkte im Umkreis jede Runde, ganz Deutschland rollierend.

        1. Heim-PLZ-Abfrage: 12 nächste Märkte mit Preis und Entfernung. Antwortet OBI mit
           HTTP 404/503, ist der Artikel offline -> Runde endet (eine Abfrage).
        2. Alle weiteren Märkte im Umkreis (aus der Marktliste) in Paketen zu 10 Marktnummern.
        3. „Ganz Deutschland“: pro Runde ein Teil der übrigen Märkte, sodass alle im eingestellten
           Abstand einmal dran sind; Märkte mit gemeldetem Bestand jede Runde; alles auf einmal,
           wenn der Artikel gerade von offline auf aktiv gewechselt ist.
        Ohne Marktliste: zusätzliche PLZ wie bisher.
        """
        codes = self.s.postal_codes()
        home_plz = codes[0]
        home, raw = await self.client.store_stock(article, home_plz)
        if not home.ok:
            return home, raw
        offline_since = self._offline.get(article)
        if home.offline:
            self._offline.setdefault(article, datetime.now(timezone.utc))
            return home, raw
        self._offline.pop(article, None)
        merged = {s.store_id: s for s in home.stores}
        self._home_ids[article] = set(merged)
        raws: dict[str, str] = {home_plz: raw}
        complete = True
        nearby = self.nearby_stores()
        by_id = {s["id"]: s for s in nearby}
        for s in merged.values():  # Heim-Märkte ohne Entfernungsangabe: aus der Marktliste ergänzen
            if s.distance_km is None and s.store_id in by_id:
                s.distance_km = by_id[s.store_id]["km"]
        if not nearby and not self.nationwide_on():
            complete = await self._merge_extra_codes(article, codes, merged, raws)
            return self._obs(article, merged, raws, complete)

        rest = [s for s in nearby if s["id"] not in merged]
        near_chunks = _chunks(rest)
        batches = near_chunks[:MAX_STOCK_QUERIES]
        # sehr großer Umkreis: was nicht in die Obergrenze passt, kommt in die rollierende Suche
        overflow = [s for b in near_chunks[MAX_STOCK_QUERIES:] for s in b]
        # Komplettsuche nur nach echter Freischaltung (lange offline), nicht nach einem kurzen 503 –
        # und höchstens einmal pro Stunde, damit OBI bei Störungen nicht zusätzlich belastet wird
        now = datetime.now(timezone.utc)
        long_offline = offline_since is not None and now - offline_since >= ACTIVE_AFTER
        last_sweep = self._full_sweep_at.get(article)
        just_active = ((long_offline or article in self._activated)
                       and (last_sweep is None or now - last_sweep >= FULL_SWEEP_GAP))
        self._activated.discard(article)
        if just_active:
            self._full_sweep_at[article] = now
        far = self._far_targets(article, merged, just_active=just_active, overflow=overflow)
        far_ids = {s["id"] for s in far}
        batches += _chunks(far)[:MAX_FAR_QUERIES]
        far_seen: dict[str, int] = {}
        def sweep_lost() -> None:  # Sperre mitten in der Suche: nicht abgefragter Teil kommt später dran
            if article in self._far_rewind:
                self._far_pos[article] = self._far_rewind[article]
            if just_active:
                self._activated.add(article)
                self._full_sweep_at.pop(article, None)

        for n, batch in enumerate(batches, 1):
            if self.is_blocked():  # die andere Schleife hat eine Sperre erkannt
                complete = False
                sweep_lost()
                break
            await asyncio.sleep(random.uniform(*self.query_pause))  # Abrufe nicht bündeln
            try:
                qty, raws[f"maerkte-{n}"] = await self.client.stock_by_stores(article, [s["id"] for s in batch])
            except FetchError as err:
                if err.blocked:
                    sweep_lost()
                    raise
                _LOG.warning("Marktbestand Paket %s: %s", n, err)
                complete = False
                continue
            if qty is None:
                # Heim-Abfrage sagte „aktiv“, dieses Paket „offline“: Störung, nicht „0 Stück“
                _LOG.warning("Marktbestand Paket %s: Artikel offline, Heim-Abfrage aber nicht", n)
                complete = False
                break
            for s in batch:
                if s["id"] not in qty:
                    # Markt fehlt in der Antwort: Bestand unbekannt, nicht 0. Weit weg zählt das nur bei
                    # Fundorten – sonst bliebe jede Runde „unvollständig“, wenn OBI Märkte weglässt
                    if s["id"] not in far_ids:
                        complete = False
                    elif s["id"] in self._far_stock.get(article, {}):
                        complete = False
                        far_seen[s["id"]] = 0  # zählt fürs Vergessen, sonst bliebe es ewig „unvollständig“
                    continue
                if s["id"] in far_ids:
                    far_seen[s["id"]] = qty[s["id"]]
                    if not qty[s["id"]]:
                        continue  # leere Märkte weit weg nicht speichern (über 300 Einträge)
                merged[s["id"]] = StoreStock(s["id"], s["name"], qty[s["id"]], s["km"],
                                             reservable=s["reservable"], postal_code=s["plz"] or None)
        known = self._far_stock.setdefault(article, {})
        for sid, q in far_seen.items():  # weit weg mit Bestand: ab jetzt jede Runde mitprüfen
            if q > 0:
                known[sid] = 0
            elif sid in known:
                # erst nach mehreren leeren Abfragen in Folge vergessen: ein Aussetzer (oder kurzer
                # Ausverkauf mit Nachschub) darf den Markt nicht bis zur nächsten Komplettrunde verstecken
                known[sid] += 1
                if known[sid] >= FAR_FORGET_AFTER:
                    del known[sid]
        return self._obs(article, merged, raws, complete)

    async def _recheck(self, article: str, available: list) -> list | None:
        """Gemeldete Märkte noch einmal abfragen – über dieselbe Quelle, die sie gemeldet hat.

        Rückgabe: bestätigte Märkte ([] = nicht bestätigt), None = Gegenprobe gestört.
        """
        home_ids = self._home_ids.get(article, set())
        from_home = [s for s in available if s.store_id in home_ids]
        others = [s for s in available if s.store_id not in home_ids][:MAX_STORES_PER_STOCK_QUERY]
        fresh: dict[str, int] = {}
        try:
            if from_home:
                home, _ = await self.client.store_stock(article, self.s.postal_codes()[0])
                if not home.ok:
                    return None
                fresh.update({s.store_id: s.quantity for s in home.stores})
            if others:
                await asyncio.sleep(random.uniform(*self.query_pause))
                qty, _ = await self.client.stock_by_stores(article, [s.store_id for s in others])
                if qty is None:  # Paket „offline“, Heim-Abfrage aber nicht: Störung
                    return None
                fresh.update(qty)
        except FetchError as err:
            if err.blocked:
                raise
            _LOG.warning("Gegenprobe Marktbestand: %s", err)
            return None
        checked = {s.store_id for s in from_home + others}
        confirmed = []
        for s in available:
            if s.store_id not in checked:
                continue  # nicht erneut geprüft (mehr als 10 Märkte): zählt erst nach Bestätigung mit
            if fresh.get(s.store_id, 0) > 0:
                s.quantity = fresh[s.store_id]
                confirmed.append(s)
        if confirmed:  # bestätigt: nicht erneut geprüfte Märkte mit Bestand wieder dazu
            confirmed += [s for s in available if s.store_id not in checked]
        return sorted(confirmed, key=lambda s: s.distance_km or 0)

    @staticmethod
    def _obs(article: str, merged: dict, raws: dict, complete: bool) -> tuple[StoreObservation, str]:
        return (
            StoreObservation(article, list(merged.values()), ok=True, complete=complete,
                             evidence=f"{len(merged)} Märkte aus {len(raws)} Abfragen"
                                      + ("" if complete else " (unvollständig)")),
            json.dumps(raws, ensure_ascii=False)[:500_000],
        )

    async def _merge_extra_codes(self, article: str, codes: list[str], merged: dict, raws: dict) -> bool:
        """Ersatzweg ohne Marktliste: Märkte rund um selbst eingetragene zusätzliche PLZ.

        Gibt zurück, ob alle Abfragen geklappt haben.
        """
        home_plz = codes[0]
        complete = True
        for plz in codes[1:]:
            if self.is_blocked():
                return False
            await asyncio.sleep(random.uniform(*self.query_pause))
            try:
                obs, raws[plz] = await self.client.store_stock(article, plz)
            except FetchError as err:
                if err.blocked:
                    raise
                _LOG.warning("Marktbestand für PLZ %s: %s", plz, err)
                complete = False
                continue
            for s in obs.stores:
                if s.store_id in merged:
                    continue
                km = plz_distance(home_plz, s.postal_code)
                if km is None and s.distance_km is not None:
                    # obere Schranke (Heim → abgefragte PLZ → Markt): lieber zu weit schätzen
                    # als einen weit entfernten Markt reservieren
                    via = plz_distance(home_plz, plz)
                    km = via + s.distance_km if via is not None else None
                if km is not None:
                    s.distance_km = round(km, 1)
                else:
                    s.ref_postal_code, s.ref_km, s.distance_km = plz, s.distance_km, None
                merged[s.store_id] = s
        return complete

    def nationwide_on(self) -> bool:
        return bool(self.s.nationwide and self.s.auto_stores and self.s.postal_code and self.store_dir.stores)

    def alarm_radius(self) -> float:
        """Umkreis für Alarm: mit „Ganz Deutschland“ jeder Markt mit bekannter Entfernung."""
        return NATIONWIDE_KM if self.nationwide_on() else float(self.s.radius_km)

    def far_stores(self) -> list[dict]:
        """Märkte außerhalb des Umkreises (nächste zuerst), wenn „Ganz Deutschland“ an ist."""
        if not self.nationwide_on():
            return []
        return [s for s in self.store_dir.in_radius(self.s.postal_code, NATIONWIDE_KM)
                if s["km"] > self.s.radius_km]

    def _far_targets(self, article: str, merged: dict, just_active: bool,
                     overflow: list[dict] | None = None) -> list[dict]:
        """Welche Märkte weit weg diese Runde abgefragt werden (nächste zuerst).

        Rollierend: pro Runde so viele Pakete, dass alle im eingestellten Abstand einmal dran sind.
        Dazu immer die Märkte mit gemeldetem Bestand. Alle auf einmal, wenn der Artikel gerade von
        offline auf aktiv gewechselt ist (dann ist Nachschub am wahrscheinlichsten).
        """
        far = [s for s in (overflow or []) + self.far_stores() if s["id"] not in merged]
        if not far:
            return []
        if just_active:
            _LOG.info("Artikel %s wieder aktiv – prüfe ganz Deutschland", article)
            self._far_pos[article] = 0
            self._far_rewind[article] = 0
            return far
        known = self._far_stock.get(article, {})
        batches = _chunks(far)
        per_round = math.ceil(len(batches) * self.s.market_interval_seconds
                              / max(60, self.s.nationwide_interval_minutes * 60))
        per_round = max(1, min(per_round, len(batches)))
        start = self._far_pos.get(article, 0) % len(batches)
        self._far_rewind[article] = start
        picked = [batches[(start + i) % len(batches)] for i in range(per_round)]
        self._far_pos[article] = (start + per_round) % len(batches)
        chosen = {s["id"] for b in picked for s in b}
        # Fundorte: höchstens ein Paket extra (die nächsten), sonst bei breitem Bestand 30+ Abfragen pro Runde
        extra = [s for s in far if s["id"] in known and s["id"] not in chosen][:MAX_STORES_PER_STOCK_QUERY]
        return extra + [s for b in picked for s in b]

    def nearby_stores(self) -> list[dict]:
        """Märkte im Umkreis laut Marktliste (leer, wenn ausgeschaltet oder Liste fehlt)."""
        if not (self.s.auto_stores and self.s.postal_code):
            return []
        return self.store_dir.in_radius(self.s.postal_code, self.s.radius_km)

    async def ensure_store_list(self) -> None:
        """Marktliste einmal pro Woche laden (eine einzige Abfrage)."""
        if not self.s.auto_stores or not self.store_dir.needs_refresh():
            return
        try:
            await self.store_dir.refresh(self.client)
        except FetchError as err:
            if err.blocked:
                raise
            _LOG.warning("Marktliste nicht geladen: %s", err)
            self.db.add_event(None, "error", "Marktliste nicht geladen", {"error": str(err)})
            return
        n = len(self.nearby_stores())
        self.db.add_event(None, "info", f"Marktliste geladen: {n} Märkte im Umkreis", None)

    async def check_markets(self) -> None:
        products = self.db.products(active_only=True)
        for p in products:
            if self.is_blocked():
                return
            obs, raw = await self._market_obs(p["article"])
            if self.db.product(p["id"]) is None:  # während der Abfrage gelöscht
                continue
            if not obs.ok:
                self.db.save_status(p["id"], last_market_check=now_iso(), last_error=obs.evidence)
                continue
            prev = self.db.status(p["id"])
            available = obs.available_within(self.alarm_radius())
            # neu im Umkreis, während weit weg schon Bestand gemeldet war: eigener Alarm
            near_new = bool(self._near(available)) and not self._near_before(p["id"], prev)
            if available and (not prev.get("market_available") or near_new):
                # Gegenprobe nur für die gemeldeten Märkte (1–2 Abfragen statt einer ganzen Runde)
                await asyncio.sleep(self.s.confirm_delay_seconds)
                if self.nearby_stores() or self.nationwide_on():
                    # war weit weg schon Bestand bestätigt: nur die neuen Märkte im Umkreis gegenprüfen,
                    # ein Aussetzer darf den bestätigten Fernbestand nicht auf „ausverkauft“ setzen
                    already = bool(prev.get("market_available"))
                    check = self._near(available) if already else available
                    confirmed = await self._recheck(p["article"], check)
                    if confirmed is not None and already:
                        confirmed = sorted([x for x in available if x not in check] + confirmed,
                                           key=lambda x: x.distance_km or 0)
                    if confirmed is not None:
                        # nicht bestätigte Märkte auch nicht speichern (Sensor und Liste)
                        ok_ids = {c.store_id for c in confirmed}
                        for st in available:
                            if st.store_id not in ok_ids:
                                st.quantity = 0
                else:  # ohne Marktliste (zusätzliche PLZ): ganze Runde wiederholen
                    obs, raw = await self._market_obs(p["article"])
                    confirmed = obs.available_within(self.alarm_radius()) if obs.ok else []
                if confirmed is None:  # Gegenprobe gestört: nächste Runde noch einmal
                    self.db.save_status(p["id"], last_market_check=now_iso(),
                                        last_error="Gegenprobe Marktbestand gestört – nächste Runde")
                    continue
                available = confirmed
            elif not available and prev.get("market_available"):
                # Gegenprobe auch vor „ausverkauft“: ein kurzer Aussetzer darf keinen zweiten Alarm
                # (und keine zweite Reservierung) auslösen
                if obs.complete:
                    await asyncio.sleep(self.s.confirm_delay_seconds)
                    obs, raw = await self._market_obs(p["article"])
                    available = obs.available_within(self.alarm_radius()) if obs.ok else []
                if not obs.ok or (not available and not obs.complete):
                    held = self._held.get(p["id"], 0) + 1
                    self._held[p["id"]] = held
                    if held < MAX_HELD_ROUNDS or not obs.ok:
                        self.db.save_status(p["id"], last_market_check=now_iso(),
                                            last_error=f"Marktbestand unvollständig ({obs.evidence}) – Stand behalten")
                        continue
            self._held.pop(p["id"], None)
            if self.db.product(p["id"]) is None:
                continue
            await self._apply_market(p, prev, obs, available, raw)
            await asyncio.sleep(random.uniform(1.0, 3.0))  # Abrufe nicht bündeln

    def _near(self, available: list) -> list:
        """Märkte mit Bestand im eigenen Umkreis."""
        return [s for s in available if s.distance_km is not None and s.distance_km <= self.s.radius_km]

    def _prev_near(self, prev: dict) -> bool:
        return any((st.get("qty") or 0) > 0 and st.get("reservable") is not False
                   and st.get("km") is not None and st["km"] <= self.s.radius_km
                   for st in prev.get("stores") or [])

    def _near_before(self, pid: int, prev: dict) -> bool:
        """Im Umkreis war schon Bestand – auch wenn OBI den Markt eine Runde lang weggelassen hat."""
        seen = self._near_seen.get(pid)
        return self._prev_near(prev) or (seen is not None and datetime.now(timezone.utc) - seen < NEAR_MEMORY)

    async def _apply_market(
        self, p: dict, prev: dict, obs: StoreObservation, available: list, raw: str,
    ) -> None:
        pid = p["id"]
        now_avail = bool(available)
        changed = bool(prev.get("market_available")) != now_avail
        stores = [
            {"id": s.store_id, "name": s.name, "qty": s.quantity, "km": s.distance_km, "price": s.price,
             "ref_plz": s.ref_postal_code, "ref_km": s.ref_km, "reservable": s.reservable}
            for s in obs.within(self.alarm_radius(), include_unknown=True)
            # weit weg nur Märkte mit Bestand (sonst über 300 leere Einträge)
            if s.distance_km is None or s.distance_km <= self.s.radius_km or s.quantity > 0
        ]
        updates: dict[str, Any] = {
            "stores": stores, "market_available": int(now_avail), "last_market_check": now_iso(),
            "last_error": None,
        }
        if changed:
            updates["market_since"] = now_iso()
        self.db.save_status(pid, **updates)
        near_before = self._near_before(pid, prev)
        if self._near(available):
            self._near_seen[pid] = datetime.now(timezone.utc)
        if changed:
            title = (
                f"Im Markt verfügbar: {available[0].name}" if now_avail
                else "In keinem Markt verfügbar" if self.nationwide_on()
                else "In keinem Markt im Umkreis verfügbar"
            )
            self.db.add_event(pid, "market", title, {
                "available": now_avail,
                "stores": [{"name": s.name, "qty": s.quantity, "km": s.distance_km} for s in available[:10]],
            })
            self._snapshot(p["article"], f"market-{'ja' if now_avail else 'nein'}", raw, "json")
            if now_avail:
                await self._alarm_market(self.db.product(pid) or p, available)
        elif now_avail and self._near(available) and not near_before:
            # Bestand weit weg war schon gemeldet, jetzt auch im Umkreis: das zählt (näher, reservierbar)
            near = self._near(available)
            self.db.add_event(pid, "market", f"Jetzt auch im Umkreis: {near[0].name}", {
                "available": True,
                "stores": [{"name": s.name, "qty": s.quantity, "km": s.distance_km} for s in near[:10]],
            })
            self._snapshot(p["article"], "market-umkreis", raw, "json")
            await self._alarm_market(self.db.product(pid) or p, available, kind="market-near")
        elif now_avail and price_dropped_below(p.get("max_price"), best_price(prev.get("stores")), available[0].price):
            self.db.add_event(pid, "market", "Preis im Markt unter Wunschpreis gefallen", {"price": available[0].price})
            await self._alarm_market(self.db.product(pid) or p, available)
        await self.publish(pid)

    async def _alarm_market(self, p: dict, available: list, kind: str = "market") -> None:
        name = p.get("name") or p["article"]
        price = available[0].price or self.db.status(p["id"]).get("price")
        if p.get("max_price") and price and price > p["max_price"]:
            self.db.add_event(p["id"], "info", "Im Markt, aber über Wunschpreis", {"price": price})
            return
        if not self._alarm_allowed(p["id"], kind):
            self.db.add_event(p["id"], "info", "Wieder im Markt (Alarm vor Kurzem schon gesendet)", None)
            return
        qty = wanted_quantity(p, price)
        best, qty_here = pick_store(available, qty, self.s.radius_km)
        dist = (f" ({best.distance_km:.0f} km)" if best.distance_km is not None
                else f" ({best.ref_km:.0f} km von {best.ref_postal_code})" if best.ref_km is not None else "")
        far = best.distance_km is not None and best.distance_km > self.s.radius_km
        more = f" und {len(available) - 1} weitere" if len(available) > 1 else ""
        # Reservierung weit weg nur, wenn eingeschaltet; sonst nur Märkte im Umkreis
        reserve_from = available if self.s.nationwide_reserve else [
            s for s in available if s.distance_km is not None and s.distance_km <= self.s.radius_km]
        will_reserve = bool(
            reserve_from and self.s.auto_reserve_enabled and p.get("auto_reserve") and self.reserver is not None
            and (not p.get("reserved_at") or self.s.auto_reserve_dry_run)
            and p["id"] not in self._reserving
        )
        msg = f"{best.name}{dist}: {best.quantity} Stück{more}."
        if far:
            msg += " Außerhalb deines Umkreises."
        if price:
            msg += f" {euro(price)} €."
        if qty > 1:
            msg += f" Ziel: {qty} Stück" + ("." if qty_here >= qty else f", dort nur {qty_here}.")
        if will_reserve:
            target, qty_target = pick_store(reserve_from, qty, self.s.radius_km)
            where = "" if target.store_id == best.store_id else f" in {target.name}"
            msg += f" Auto-Reservierung ({qty_target} Stück){where} startet" + (
                " (Testlauf)." if self.s.auto_reserve_dry_run else ".")
        elif far and not reserve_from and self.s.auto_reserve_enabled and p.get("auto_reserve"):
            msg += " Weit weg: keine Auto-Reservierung (Einstellung „Auch weit weg reservieren“)."
        await self.notifier.push(f"{name} im Markt verfügbar!", msg, p.get("url"),
                                 critical=True, tag=f"stock-{p['article']}-markt")
        self.db.add_event(p["id"], "alarm", "Push: im Markt verfügbar", {"store": best.name, "km": best.distance_km})
        if will_reserve:
            task = asyncio.create_task(self.reserve(p, reserve_from, quantity=qty))
            self._reserve_tasks.add(task)
            task.add_done_callback(self._reserve_tasks.discard)

    async def reserve(self, p: dict, stores: list, dry_run: bool | None = None, quantity: int = 1) -> dict:
        """Genau ein Reservierungsversuch im nächsten Markt mit genug Bestand."""
        if self.reserver is None:
            return {"result": "error", "message": "Reservierung nicht verfügbar"}
        if not stores:
            return {"result": "error", "message": "Kein Markt mit Bestand"}
        if p["id"] in self._reserving:
            return {"result": "error", "message": "Für dieses Produkt läuft schon eine Reservierung"}
        dry = self.s.auto_reserve_dry_run if dry_run is None else dry_run
        fresh = self.db.product(p["id"]) or p
        if not dry and fresh.get("reserved_at"):
            return {"result": "error", "message": "Schon reserviert – keine zweite Reservierung"}
        self._reserving.add(p["id"])
        try:
            return await self._reserve(fresh, stores, dry, quantity)
        finally:
            self._reserving.discard(p["id"])

    async def _reserve(self, p: dict, stores: list, dry: bool, quantity: int) -> dict:
        # Nur ein Versuch: ein zweiter Markt könnte zu einer doppelten Reservierung führen
        # (z. B. nach "unklar") und landet im selben Warenkorb.
        store, qty = pick_store(stores, quantity, self.s.radius_km)
        last = await self.reserver.reserve(p, store, dry_run=dry, quantity=qty)
        self.db.add_reservation(
            product_id=p["id"], article=p["article"], store_id=store.store_id,
            store_name=store.name, dry_run=int(dry), result=last["result"],
            message=last.get("message"), shots_dir=last.get("shots_dir"),
        )
        self.db.add_event(p["id"], "reserve", f"Reservierung {last['result']}: {qty}× {store.name}",
                          {k: v for k, v in last.items() if k != "steps"})
        result = last.get("result")
        name = p.get("name") or p["article"]
        if result in ("reserved", "unclear"):
            # auch bei "unklar" als reserviert markieren -> keine zweite automatische Reservierung
            self.db.update_product(p["id"], reserved_at=now_iso())
        if result == "unclear":
            await self.notifier.push(f"Reservierung prüfen: {name}", last.get("message", ""),
                                     p.get("url"), critical=True, tag=f"stock-{p['article']}-res")
        elif result == "reserved":
            await self.notifier.push(f"{name} reserviert!", last.get("message", ""), p.get("url"),
                                     critical=True, tag=f"stock-{p['article']}-res")
        elif result in ("dry_run_ok", "dry_run_login"):
            await self.notifier.push(f"Testlauf: {name}",
                                     f"{last.get('message', '')}. Jetzt selbst reservieren!",
                                     p.get("url"), critical=False, tag=f"stock-{p['article']}-res")
        else:
            await self.notifier.push(f"Reservierung fehlgeschlagen: {name}",
                                     f"{last.get('message', 'Unbekannter Fehler')} – bitte selbst reservieren!",
                                     p.get("url"), critical=True, tag=f"stock-{p['article']}-res")
        return last

    def _alarm_allowed(self, pid: int, kind: str) -> bool:
        now = datetime.now(timezone.utc)
        last = self._last_alarm.get((pid, kind))
        if last and now - last < ALARM_COOLDOWN:
            return False
        self._last_alarm[(pid, kind)] = now
        return True

    async def login_test(self) -> dict:
        if self.reserver is None:
            return {"result": "error", "message": "Reservierung nicht verfügbar"}
        res = await self.reserver.login_test()
        if res.get("result") == "login_ok":  # zählt auch fürs Auffrischen
            self.login_ok_at = datetime.now(timezone.utc)
            self._login_alerted = False
            self._login_fails = 0
        self.db.add_reservation(
            product_id=None, article="-", store_id="-", store_name="Anmeldung testen", dry_run=1,
            result=res["result"], message=res.get("message"), shots_dir=res.get("shots_dir"),
        )
        self.db.add_event(None, "info", f"Anmeldung testen: {res.get('message', '')}", None)
        return res

    # ------------------------------------------------------- Tracker blind
    async def _update_blind_all(self, error: str) -> None:
        try:
            for p in self.db.products(active_only=True):
                self.db.save_status(p["id"], last_error=error)
                await self._update_blind(p["id"], p, reason=error)
        except Exception:  # noqa: BLE001 – Meldung darf die Schleife nie beenden
            _LOG.exception("„Tracker blind“ konnte nicht aktualisiert werden")

    async def _update_blind(self, pid: int, p: dict, reason: str) -> None:
        since = self._blind_since.setdefault(pid, datetime.now(timezone.utc))
        minutes = (datetime.now(timezone.utc) - since).total_seconds() / 60
        if minutes >= self.s.blind_alert_minutes and pid not in self._blind_alerted:
            self._blind_alerted.add(pid)
            name = p.get("name") or p["article"]
            await self.notifier.push(
                "Stock Tracker blind",
                f"{name}: seit {int(minutes)} Min. kein gültiger Status ({reason}).",
                None, critical=False, tag=f"stock-{p['article']}-blind",
            )
            self.db.add_event(pid, "blind", "Tracker blind", {"reason": reason})

    async def _clear_blind(self, pid: int, p: dict) -> None:
        self._blind_since.pop(pid, None)
        if pid in self._blind_alerted:
            self._blind_alerted.discard(pid)
            self.db.add_event(pid, "blind", "Tracker sieht wieder", None)

    def blind(self, pid: int) -> bool:
        return pid in self._blind_alerted

    # ---------------------------------------------- Home-Assistant-Entitäten
    async def publish(self, pid: int) -> None:
        p = self.db.product(pid)
        if not p:
            return
        st = self.db.status(pid)
        key = f"stock_tracker_{slug(p['retailer'])}_{p['article']}"
        name = p.get("name") or p["article"]
        stores_avail = [s for s in st.get("stores", []) if s.get("qty", 0) > 0 and s.get("km") is not None
                        and s.get("reservable") is not False]
        online = st.get("online_state") or "unbekannt"
        available = online_available(online) or bool(st.get("market_available"))
        entities = [
            (f"sensor.{key}_online", online, {
                "friendly_name": f"{name} online", "icon": "mdi:web",
                "price": st.get("price"), "url": p.get("url"), "article": p["article"],
            }),
            (f"binary_sensor.{key}_verfuegbar", "on" if available else "off", {
                "friendly_name": f"{name} verfügbar", "icon": "mdi:package-variant-closed-check",
            }),
            (f"sensor.{key}_maerkte", str(len(stores_avail)), {
                "friendly_name": f"{name} Märkte mit Bestand", "icon": "mdi:store",
                "unit_of_measurement": "Märkte",
                "stores": stores_avail[:15],
            }),
        ]
        for entity_id, state, attrs in entities:
            sig = (state, repr(sorted(attrs.items(), key=lambda kv: kv[0])))
            if self._published.get(entity_id) == sig:
                continue
            if await self.notifier.set_state(entity_id, state, attrs):
                self._published[entity_id] = sig

    # ---------------------------------------------------------- Belege
    def _snapshot(self, article: str, label: str, raw: str, ext: str) -> None:
        if not raw:
            return
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = self.snap_dir / f"{ts}_{article}_{label}.{ext}"
        try:
            path.write_text(raw, encoding="utf-8")
            files = sorted(self.snap_dir.iterdir())
            for old in files[:-MAX_SNAPSHOTS]:
                old.unlink(missing_ok=True)
        except OSError as err:
            _LOG.warning("Beleg konnte nicht gespeichert werden: %s", err)
