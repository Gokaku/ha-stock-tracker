"""Zeitsteuerung, Zustandswechsel, Alarme."""
from __future__ import annotations

import asyncio
import logging
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .adapters.obi import ObiClient
from .config import Settings
from .models import FetchError, OnlineObservation, OnlineState, StoreObservation
from .notifier import Notifier
from .storage import Storage, now_iso

_LOG = logging.getLogger(__name__)

MAX_BACKOFF_SECONDS = 1800
MAX_SNAPSHOTS = 300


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


def online_available(state: str | None) -> bool:
    return state == OnlineState.BESTELLBAR.value


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def effective_price(price: float | None, discount_pct: float | None) -> float | None:
    if price is None:
        return None
    return round(price * (1 - (discount_pct or 0) / 100), 2)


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
        self.blocked_until: datetime | None = None
        self.block_reason: str | None = None

    # ------------------------------------------------------------- Steuerung
    def check_now(self) -> None:
        self._wake.set()

    async def run(self) -> None:
        await asyncio.gather(self._online_loop(), self._market_loop())

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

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
            try:
                await self.check_online()
                self.online_errors = 0
                await self.on_unblocked()
            except FetchError as err:
                if err.blocked:
                    await self.on_blocked(err)
                    continue
                self.online_errors += 1
                _LOG.warning("Online-Prüfung fehlgeschlagen (%s): %s", self.online_errors, err)
                self.db.add_event(None, "error", "Online-Prüfung fehlgeschlagen", {"error": str(err)})
                await self._update_blind_all(error=str(err))
            except Exception:  # noqa: BLE001
                self.online_errors += 1
                _LOG.exception("Unerwarteter Fehler in der Online-Prüfung")
            delay = next_delay(self.s, datetime.now(), self.online_errors)
            self.next_online = datetime.now(timezone.utc) + timedelta(seconds=delay)
            await self._sleep(delay)
            self._wake.clear()

    async def _market_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            await self._wait_if_blocked()
            if self.s.market_stock_enabled and self.s.postal_code:
                try:
                    await self.check_markets()
                    self.market_errors = 0
                except FetchError as err:
                    if err.blocked:
                        await self.on_blocked(err)
                        continue
                    self.market_errors += 1
                    _LOG.warning("Marktbestand fehlgeschlagen (%s): %s", self.market_errors, err)
                    self.db.add_event(None, "error", "Marktbestand fehlgeschlagen", {"error": str(err)})
                except Exception:  # noqa: BLE001
                    self.market_errors += 1
                    _LOG.exception("Unerwarteter Fehler beim Marktbestand")
            delay = next_delay(self.s, datetime.now(), self.market_errors, market=True)
            self.next_market = datetime.now(timezone.utc) + timedelta(seconds=delay)
            await asyncio.sleep(delay)

    # -------------------------------------------------------- Online-Prüfung
    async def _observe_online(self, products: list[dict]) -> dict[int, tuple[OnlineObservation, str]]:
        """Eine Suche pro Suchbegriff, Produktseite nur als Ersatz."""
        out: dict[int, tuple[OnlineObservation, str]] = {}
        by_query: dict[str, list[dict]] = {}
        for p in products:
            by_query.setdefault((p.get("search_query") or "").strip(), []).append(p)
        for query, group in by_query.items():
            tiles: dict[str, OnlineObservation] = {}
            html = ""
            if query:
                tiles, html = await self.client.search(query)
            for p in group:
                obs = tiles.get(p["article"])
                raw = html
                if obs is None:
                    obs, raw = await self.client.product_page(p["article"], p.get("url"))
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
        eff = effective_price(price, p.get("discount_pct"))
        msg = "Jetzt online bestellbar"
        if price:
            msg += f" – {price:.2f} €".replace(".", ",")
            if p.get("discount_pct"):
                msg += f" (mit Rabatt {eff:.2f} €)".replace(".", ",")
        await self.notifier.push(f"{name} bei OBI verfügbar!", msg, p.get("url") or obs.url,
                                 critical=True, tag=f"stock-{p['article']}")
        self.db.add_event(p["id"], "alarm", "Push: online bestellbar", {"price": price})

    # --------------------------------------------------------- Marktbestand
    async def check_markets(self) -> None:
        products = self.db.products(active_only=True)
        for p in products:
            obs, raw = await self.client.store_stock(p["article"], self.s.postal_code)
            if not obs.ok:
                self.db.save_status(p["id"], last_market_check=now_iso(), last_error=obs.evidence)
                continue
            prev = self.db.status(p["id"])
            available = obs.available_within(self.s.radius_km)
            if available and not prev.get("market_available"):
                await asyncio.sleep(self.s.confirm_delay_seconds)
                obs, raw = await self.client.store_stock(p["article"], self.s.postal_code)
                available = obs.available_within(self.s.radius_km) if obs.ok else []
            await self._apply_market(p, prev, obs, available, raw)
            await asyncio.sleep(random.uniform(1.0, 3.0))  # Abrufe nicht bündeln

    async def _apply_market(
        self, p: dict, prev: dict, obs: StoreObservation, available: list, raw: str,
    ) -> None:
        pid = p["id"]
        now_avail = bool(available)
        changed = bool(prev.get("market_available")) != now_avail
        stores = [
            {"id": s.store_id, "name": s.name, "qty": s.quantity, "km": s.distance_km}
            for s in obs.within(self.s.radius_km)
        ]
        updates: dict[str, Any] = {
            "stores": stores, "market_available": int(now_avail), "last_market_check": now_iso(),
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
        await self.publish(pid)

    async def _alarm_market(self, p: dict, available: list) -> None:
        name = p.get("name") or p["article"]
        best = available[0]
        dist = f" ({best.distance_km:.0f} km)" if best.distance_km is not None else ""
        more = f" und {len(available) - 1} weitere" if len(available) > 1 else ""
        will_reserve = (
            self.s.auto_reserve_enabled and p.get("auto_reserve") and self.reserver is not None
            and (not p.get("reserved_at") or self.s.auto_reserve_dry_run)
        )
        price = self.db.status(p["id"]).get("price")
        if p.get("max_price") and price and price > p["max_price"]:
            will_reserve = False
        msg = f"{best.name}{dist}: {best.quantity} Stück{more}."
        if will_reserve:
            msg += " Auto-Reservierung startet" + (" (Testlauf)." if self.s.auto_reserve_dry_run else ".")
        await self.notifier.push(f"{name} im Markt verfügbar!", msg, p.get("url"),
                                 critical=True, tag=f"stock-{p['article']}-markt")
        self.db.add_event(p["id"], "alarm", "Push: im Markt verfügbar", {"store": best.name})
        if will_reserve:
            task = asyncio.create_task(self.reserve(p, available))
            self._reserve_tasks.add(task)
            task.add_done_callback(self._reserve_tasks.discard)

    async def reserve(self, p: dict, stores: list, dry_run: bool | None = None) -> dict:
        """Reservierung in den nächstgelegenen Märkten versuchen (nacheinander)."""
        if self.reserver is None:
            return {"result": "error", "message": "Reservierung nicht verfügbar"}
        dry = self.s.auto_reserve_dry_run if dry_run is None else dry_run
        # Nur ein Versuch im nächstgelegenen Markt: ein zweiter Markt könnte zu einer
        # doppelten Reservierung führen (z. B. nach "unklar") und landet im selben Warenkorb.
        store = stores[0]
        last = await self.reserver.reserve(p, store, dry_run=dry)
        self.db.add_reservation(
            product_id=p["id"], article=p["article"], store_id=store.store_id,
            store_name=store.name, dry_run=int(dry), result=last["result"],
            message=last.get("message"), shots_dir=last.get("shots_dir"),
        )
        self.db.add_event(p["id"], "reserve", f"Reservierung {last['result']}: {store.name}",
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
        elif result == "dry_run_ok":
            await self.notifier.push(f"Testlauf erfolgreich: {name}",
                                     "Bis kurz vor dem letzten Klick durchgelaufen. Jetzt selbst reservieren!",
                                     p.get("url"), critical=False, tag=f"stock-{p['article']}-res")
        else:
            await self.notifier.push(f"Reservierung fehlgeschlagen: {name}",
                                     f"{last.get('message', 'Unbekannter Fehler')} – bitte selbst reservieren!",
                                     p.get("url"), critical=True, tag=f"stock-{p['article']}-res")
        return last

    # ------------------------------------------------------- Tracker blind
    async def _update_blind_all(self, error: str) -> None:
        for p in self.db.products(active_only=True):
            self.db.save_status(p["id"], last_error=error)
            await self._update_blind(p["id"], p, reason=error)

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
        stores_avail = [s for s in st.get("stores", []) if s.get("qty", 0) > 0]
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
