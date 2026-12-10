"""Zeitsteuerung, Zustandswechsel, Alarme."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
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
MAX_STOCK_QUERIES = 12   # höchstens 12 × 10 Märkte pro Produkt und Durchlauf (nächste zuerst)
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
        base = settings.market_interval_seconds if day else settings.night_interval_seconds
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


def pick_store(available: list, qty: int):
    """Nächster Markt mit genug Bestand für die ganze Menge, sonst der nächste überhaupt."""
    for s in available:
        if s.quantity >= qty:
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
        self._held: dict[int, int] = {}  # Runden, in denen „ausverkauft“ wegen Lücken nicht übernommen wurde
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
        await asyncio.gather(self._online_loop(), self._market_loop())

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
    async def _observe_online(self, products: list[dict]) -> dict[int, tuple[OnlineObservation, str]]:
        """Eine Suche pro Suchbegriff, Produktseite nur als Ersatz."""
        out: dict[int, tuple[OnlineObservation, str]] = {}
        by_query: dict[str, list[dict]] = {}
        for p in products:
            by_query.setdefault((p.get("search_query") or "").strip(), []).append(p)
        for query, group in by_query.items():
            if self.is_blocked():  # die andere Schleife hat eine Sperre erkannt: nichts mehr abfragen
                break
            tiles: dict[str, OnlineObservation] = {}
            html = ""
            if query:
                try:
                    tiles, html = await self.client.search(query)
                except FetchError as err:
                    if err.blocked:
                        raise
                    # Suche gestört: Produktseite trotzdem versuchen
                    _LOG.warning("Suche „%s“: %s – weiter mit der Produktseite", query, err)
            for p in group:
                if self.is_blocked():
                    break
                # Nur die exakte Artikelnummer zählt – andere Angebote in derselben Suche
                # (z. B. die kleinere „Cool“-Variante eines Marktplatz-Händlers) werden ignoriert.
                obs = tiles.get(p["article"])
                raw = html
                if obs is None or obs.state == OnlineState.UNBEKANNT:
                    try:
                        obs, raw = await self.client.product_page(p["article"], p.get("url"))
                    except FetchError as err:
                        if err.blocked or len(products) == 1:
                            raise
                        # nur dieses Produkt betroffen – die anderen trotzdem auswerten
                        _LOG.warning("Produktseite %s: %s", p["article"], err)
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
        results = await self._observe_online(products)
        for p in products:
            if p["id"] not in results:
                continue
            obs, raw = results[p["id"]]
            prev = self.db.status(p["id"])
            if obs.state == OnlineState.BESTELLBAR and not online_available(prev.get("online_state")):
                # Bestätigungsabfrage vor dem Alarm
                await asyncio.sleep(self.s.confirm_delay_seconds)
                again = await self._observe_online([p])
                if p["id"] in again:
                    obs, raw = again[p["id"]]
            await self._apply_online(p, prev, obs, raw)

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
        """Marktbestand aller Märkte im Umkreis.

        Die Abfrage für die Heim-PLZ liefert die 12 nächsten Märkte mit Preis und genauer
        Entfernung. Alle weiteren Märkte im Umkreis (aus der Marktliste) werden in Paketen zu
        10 Marktnummern abgefragt. Ohne Marktliste: zusätzliche PLZ wie bisher.
        """
        codes = self.s.postal_codes()
        home_plz = codes[0]
        home, raw = await self.client.store_stock(article, home_plz)
        if not home.ok:
            return home, raw
        merged = {s.store_id: s for s in home.stores}
        raws: dict[str, str] = {home_plz: raw}
        complete = True
        nearby = self.nearby_stores()
        by_id = {s["id"]: s for s in nearby}
        for s in merged.values():  # Heim-Märkte ohne Entfernungsangabe: aus der Marktliste ergänzen
            if s.distance_km is None and s.store_id in by_id:
                s.distance_km = by_id[s.store_id]["km"]
        if nearby:
            rest = [s for s in nearby if s["id"] not in merged]
            batches = [rest[i:i + MAX_STORES_PER_STOCK_QUERY]
                       for i in range(0, len(rest), MAX_STORES_PER_STOCK_QUERY)][:MAX_STOCK_QUERIES]
            home_offline = not home.stores  # Heim-Abfrage: HTTP 404/503 = Artikel offline
            for n, batch in enumerate(batches, 1):
                if self.is_blocked():
                    complete = False
                    break
                await asyncio.sleep(random.uniform(*self.query_pause))  # Abrufe nicht bündeln
                try:
                    qty, raws[f"maerkte-{n}"] = await self.client.stock_by_stores(article, [s["id"] for s in batch])
                except FetchError as err:
                    if err.blocked:
                        raise
                    _LOG.warning("Marktbestand Paket %s: %s", n, err)
                    complete = False
                    continue
                if qty is None:  # Artikel offline – die übrigen Pakete sagen dasselbe
                    if not home_offline:
                        # Heim-Abfrage lieferte Märkte, dieses Paket nicht: Störung, nicht „0 Stück“
                        _LOG.warning("Marktbestand Paket %s: Artikel offline, Heim-Abfrage aber nicht", n)
                        complete = False
                    break
                for s in batch:
                    if s["id"] not in qty:
                        complete = False  # Markt fehlt in der Antwort: Bestand unbekannt, nicht 0
                        continue
                    merged[s["id"]] = StoreStock(s["id"], s["name"], qty[s["id"]], s["km"],
                                                 reservable=s["reservable"], postal_code=s["plz"] or None)
        else:
            complete = await self._merge_extra_codes(article, codes, merged, raws)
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
            available = obs.available_within(self.s.radius_km)
            if available and not prev.get("market_available"):
                await asyncio.sleep(self.s.confirm_delay_seconds)
                obs, raw = await self._market_obs(p["article"])
                available = obs.available_within(self.s.radius_km) if obs.ok else []
            elif not available and prev.get("market_available"):
                # Gegenprobe auch vor „ausverkauft“: ein kurzer Aussetzer darf keinen zweiten Alarm
                # (und keine zweite Reservierung) auslösen
                if obs.complete:
                    await asyncio.sleep(self.s.confirm_delay_seconds)
                    obs, raw = await self._market_obs(p["article"])
                    available = obs.available_within(self.s.radius_km) if obs.ok else []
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

    async def _apply_market(
        self, p: dict, prev: dict, obs: StoreObservation, available: list, raw: str,
    ) -> None:
        pid = p["id"]
        now_avail = bool(available)
        changed = bool(prev.get("market_available")) != now_avail
        stores = [
            {"id": s.store_id, "name": s.name, "qty": s.quantity, "km": s.distance_km, "price": s.price,
             "ref_plz": s.ref_postal_code, "ref_km": s.ref_km, "reservable": s.reservable}
            for s in obs.within(self.s.radius_km, include_unknown=True)
        ]
        updates: dict[str, Any] = {
            "stores": stores, "market_available": int(now_avail), "last_market_check": now_iso(),
            "last_error": None,
        }
        if changed:
            updates["market_since"] = now_iso()
        self.db.save_status(pid, **updates)
        if changed:
            title = (
                f"Im Markt verfügbar: {available[0].name}" if now_avail
                else "In keinem Markt im Umkreis verfügbar"
            )
            self.db.add_event(pid, "market", title, {
                "available": now_avail,
                "stores": [{"name": s.name, "qty": s.quantity, "km": s.distance_km} for s in available[:10]],
            })
            self._snapshot(p["article"], f"market-{'ja' if now_avail else 'nein'}", raw, "json")
            if now_avail:
                await self._alarm_market(self.db.product(pid) or p, available)
        elif now_avail and price_dropped_below(p.get("max_price"), best_price(prev.get("stores")), available[0].price):
            self.db.add_event(pid, "market", "Preis im Markt unter Wunschpreis gefallen", {"price": available[0].price})
            await self._alarm_market(self.db.product(pid) or p, available)
        await self.publish(pid)

    async def _alarm_market(self, p: dict, available: list) -> None:
        name = p.get("name") or p["article"]
        price = available[0].price or self.db.status(p["id"]).get("price")
        if p.get("max_price") and price and price > p["max_price"]:
            self.db.add_event(p["id"], "info", "Im Markt, aber über Wunschpreis", {"price": price})
            return
        if not self._alarm_allowed(p["id"], "market"):
            self.db.add_event(p["id"], "info", "Wieder im Markt (Alarm vor Kurzem schon gesendet)", None)
            return
        qty = wanted_quantity(p, price)
        best, qty_here = pick_store(available, qty)
        dist = (f" ({best.distance_km:.0f} km)" if best.distance_km is not None
                else f" ({best.ref_km:.0f} km von {best.ref_postal_code})" if best.ref_km is not None else "")
        more = f" und {len(available) - 1} weitere" if len(available) > 1 else ""
        will_reserve = (
            self.s.auto_reserve_enabled and p.get("auto_reserve") and self.reserver is not None
            and (not p.get("reserved_at") or self.s.auto_reserve_dry_run)
            and p["id"] not in self._reserving
        )
        msg = f"{best.name}{dist}: {best.quantity} Stück{more}."
        if price:
            msg += f" {euro(price)} €."
        if qty > 1:
            msg += f" Ziel: {qty} Stück" + ("." if qty_here >= qty else f", dort nur {qty_here}.")
        if will_reserve:
            msg += f" Auto-Reservierung ({qty_here} Stück) startet" + (
                " (Testlauf)." if self.s.auto_reserve_dry_run else ".")
        await self.notifier.push(f"{name} im Markt verfügbar!", msg, p.get("url"),
                                 critical=True, tag=f"stock-{p['article']}-markt")
        self.db.add_event(p["id"], "alarm", "Push: im Markt verfügbar", {"store": best.name})
        if will_reserve:
            task = asyncio.create_task(self.reserve(p, available, quantity=qty))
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
        store, qty = pick_store(stores, quantity)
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
