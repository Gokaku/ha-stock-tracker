import asyncio
from datetime import datetime
from pathlib import Path

import pytest

from stocktracker.config import Settings
from stocktracker.models import OnlineObservation, OnlineState, StoreObservation, StoreStock
from stocktracker.notifier import android_push_payload
from stocktracker.storage import Storage
from stocktracker.tracker import Tracker, effective_price, next_delay


def at(h, m=0):
    return datetime(2026, 12, 9, h, m)


def test_next_delay_day_night_and_jitter():
    s = Settings()
    assert next_delay(s, at(12), 0, rng=lambda: 0.5) == pytest.approx(60)
    assert next_delay(s, at(3), 0, rng=lambda: 0.5) == pytest.approx(600)
    assert next_delay(s, at(12), 0, rng=lambda: 0.0) == pytest.approx(51)
    assert next_delay(s, at(12), 0, rng=lambda: 1.0) == pytest.approx(69)
    assert next_delay(s, at(12), 0, rng=lambda: 0.5, market=True) == pytest.approx(300)


def test_next_delay_backoff_capped():
    s = Settings()
    assert next_delay(s, at(12), 1, rng=lambda: 0.5) == pytest.approx(120)
    assert next_delay(s, at(12), 3, rng=lambda: 0.5) == pytest.approx(480)
    assert next_delay(s, at(12), 20, rng=lambda: 0.5) == pytest.approx(1800)


def test_day_window_over_midnight():
    s = Settings(day_start="22:00", day_end="06:00")
    assert s.is_day(at(23).time()) and s.is_day(at(2).time()) and not s.is_day(at(12).time())


def test_effective_price():
    assert effective_price(899.99, 15) == 764.99
    assert effective_price(None, 15) is None


def test_android_payload_critical():
    p = android_push_payload("T", "M", "https://x", True, "tag")
    assert p["data"]["channel"] == "alarm_stream_max"
    assert p["data"]["ttl"] == 0 and p["data"]["priority"] == "high"
    assert p["data"]["clickAction"] == "https://x"


# ------------------------------------------------------------------ Ablauf


class FakeClient:
    def __init__(self):
        self.tiles: list[dict] = []
        self.pdp = OnlineObservation("1", OnlineState.SEITE_OFFLINE, source="pdp-status", evidence="HTTP 503")
        self.stores: list[StoreObservation] = []
        self.search_calls = 0

    async def search(self, query):
        self.search_calls += 1
        tiles = self.tiles.pop(0) if len(self.tiles) > 1 else self.tiles[0]
        return tiles, "<html>snapshot</html>"

    async def product_page(self, article, url=None):
        return self.pdp, "<html>503</html>"

    async def store_stock(self, article, postal_code):
        obs = self.stores.pop(0) if len(self.stores) > 1 else self.stores[0]
        return obs, '{"pickupStores": []}'


class FakeNotifier:
    connected = True

    def __init__(self):
        self.pushes: list[tuple] = []
        self.states: dict[str, str] = {}

    async def push(self, title, message, url=None, critical=True, tag=""):
        self.pushes.append((title, message, url, critical))
        return True

    async def set_state(self, entity_id, state, attributes):
        self.states[entity_id] = state
        return True


class FakeReserver:
    def __init__(self):
        self.calls = []

    async def reserve(self, product, store, dry_run=True):
        self.calls.append((product["article"], store.store_id, dry_run))
        return {"result": "dry_run_ok" if dry_run else "reserved", "message": "ok", "shots_dir": "/tmp/x"}


def obs(state, price=899.99):
    return {"8620890": OnlineObservation("8620890", state, price=price, name="Midea PortaSplit",
                                         url="https://www.obi.de/p/8620890/x", source="search-tile")}


@pytest.fixture
def env(tmp_path: Path):
    s = Settings(confirm_delay_seconds=0, postal_code="12345", notify_service="mobile_app_test")
    db = Storage(tmp_path / "t.db")
    client, notifier, reserver = FakeClient(), FakeNotifier(), FakeReserver()
    tr = Tracker(s, db, client, notifier, tmp_path, reserver=reserver)
    pid = db.add_product(article="8620890", search_query="portasplit")
    return tr, db, client, notifier, reserver, pid


async def test_online_alarm_only_on_confirmed_change(env):
    tr, db, client, notifier, _, pid = env
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    assert notifier.pushes == []
    assert db.status(pid)["online_state"] == "nicht_bestellbar"
    assert db.product(pid)["name"] == "Midea PortaSplit"

    # bestellbar, Bestätigung sagt auch bestellbar -> genau ein Alarm
    client.tiles = [obs(OnlineState.BESTELLBAR), obs(OnlineState.BESTELLBAR)]
    await tr.check_online()
    assert len(notifier.pushes) == 1
    assert "verfügbar" in notifier.pushes[0][0] and notifier.pushes[0][3] is True
    assert notifier.states["binary_sensor.stock_tracker_obi_8620890_verfuegbar"] == "on"

    # bleibt bestellbar -> kein zweiter Alarm
    client.tiles = [obs(OnlineState.BESTELLBAR)]
    await tr.check_online()
    assert len(notifier.pushes) == 1

    # wieder weg -> Verfügbarkeitsfenster wird gemessen
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    windows = db.availability_windows(pid, "online")
    assert len(windows) == 1 and windows[0]["minutes"] is not None


async def test_flapping_is_filtered_by_confirmation(env):
    tr, db, client, notifier, _, pid = env
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    client.tiles = [obs(OnlineState.BESTELLBAR), obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    assert notifier.pushes == []
    assert db.status(pid)["online_state"] == "nicht_bestellbar"


async def test_missing_tile_falls_back_to_product_page(env):
    tr, db, client, notifier, _, pid = env
    client.tiles = [{}]
    await tr.check_online()
    assert db.status(pid)["online_state"] == "seite_offline"


async def test_max_price_blocks_alarm(env):
    tr, db, client, notifier, _, pid = env
    db.update_product(pid, max_price=800)
    client.tiles = [obs(OnlineState.BESTELLBAR)]
    await tr.check_online()
    assert notifier.pushes == []


async def test_market_alarm_and_auto_reserve_dry_run(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.auto_reserve_enabled = True
    db.update_product(pid, auto_reserve=1)
    none = StoreObservation("8620890", [StoreStock("045", "Süd", 0, 11.8)])
    some = StoreObservation("8620890", [StoreStock("045", "Süd", 2, 11.8), StoreStock("678", "Weit", 5, 140)])
    client.stores = [none]
    await tr.check_markets()
    assert notifier.pushes == []

    client.stores = [some, some]
    await tr.check_markets()
    await asyncio.gather(*tr._reserve_tasks)
    assert any("im Markt verfügbar" in p[0] for p in notifier.pushes)
    assert reserver.calls == [("8620890", "045", True)]  # nur Markt im Umkreis, Testlauf
    assert db.reservations()[0]["result"] == "dry_run_ok"
    assert db.product(pid)["reserved_at"] is None  # Testlauf markiert nicht als reserviert


async def test_real_reservation_marks_product(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.auto_reserve_enabled = True
    tr.s.auto_reserve_dry_run = False
    db.update_product(pid, auto_reserve=1)
    some = StoreObservation("8620890", [StoreStock("045", "Süd", 2, 11.8)])
    client.stores = [some]
    await tr.check_markets()
    await asyncio.gather(*tr._reserve_tasks)
    assert db.product(pid)["reserved_at"] is not None
    assert any("reserviert" in p[0] for p in notifier.pushes)


async def test_blind_alert_after_threshold(env):
    tr, db, client, notifier, _, pid = env
    tr.s.blind_alert_minutes = 0
    client.tiles = [obs(OnlineState.UNBEKANNT)]
    await tr.check_online()
    assert any("blind" in p[0] for p in notifier.pushes)
    assert tr.blind(pid)
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    assert not tr.blind(pid)


# ------------------------------------------------------------- Sperre/Proxy
from stocktracker.config import playwright_proxy  # noqa: E402
from stocktracker.models import FetchError  # noqa: E402


async def test_block_pauses_and_notifies_once(env):
    tr, db, client, notifier, _, pid = env
    err = FetchError("Suche gesperrt? (HTTP 404)", 404, blocked=True)
    await tr.on_blocked(err)
    await tr.on_blocked(err)
    assert tr.is_blocked()
    assert [p[0] for p in notifier.pushes] == ["OBI blockiert den Tracker"]
    assert notifier.pushes[0][3] is False  # kein Wecker-Alarm für Sperren
    await tr.on_unblocked()
    assert not tr.is_blocked()
    assert notifier.pushes[-1][0] == "OBI-Tracker läuft wieder"
    await tr.on_unblocked()
    assert len(notifier.pushes) == 2


async def test_online_loop_pauses_on_block(env, monkeypatch):
    tr, db, client, notifier, _, pid = env

    async def blocked_search(query):
        raise FetchError("Suche gesperrt? (HTTP 404)", 404, blocked=True)

    client.search = blocked_search
    task = asyncio.create_task(tr._online_loop())
    await asyncio.sleep(0.2)
    task.cancel()
    assert tr.is_blocked()
    assert client.search_calls == 0  # nur ein Versuch, dann Pause
    assert tr.online_errors == 0      # Sperre zählt nicht als normaler Fehler


def test_playwright_proxy():
    assert playwright_proxy("") is None
    assert playwright_proxy("http://u:p%40w@host:8080") == {
        "server": "http://host:8080", "username": "u", "password": "p@w"}
    assert playwright_proxy("socks5://host:1080") == {"server": "socks5://host:1080"}
    assert playwright_proxy("socks5://u:p@host:1080") is None  # Chromium: SOCKS ohne Login


async def test_reserve_only_nearest_store_and_unclear_blocks_retry(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.auto_reserve_enabled = True
    tr.s.auto_reserve_dry_run = False
    db.update_product(pid, auto_reserve=1)

    async def unclear(product, store, dry_run=True):
        reserver.calls.append((product["article"], store.store_id, dry_run))
        return {"result": "unclear", "message": "keine Bestätigung"}

    reserver.reserve = unclear
    some = StoreObservation("8620890", [StoreStock("045", "Süd", 2, 11.8), StoreStock("046", "Nord", 3, 20)])
    client.stores = [some]
    await tr.check_markets()
    await asyncio.gather(*tr._reserve_tasks)
    assert reserver.calls == [("8620890", "045", False)]  # nur ein Markt, kein zweiter Versuch
    assert db.product(pid)["reserved_at"] is not None     # kein erneuter Automatik-Versuch
    assert any("prüfen" in p[0] for p in notifier.pushes)


async def test_entities_republished_periodically(env):
    from datetime import timedelta
    tr, db, client, notifier, _, pid = env
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    assert notifier.states
    notifier.states.clear()
    await tr.check_online()
    assert not notifier.states                   # unverändert -> nicht erneut gesendet
    tr._published_at -= timedelta(minutes=31)
    await tr.check_online()
    assert notifier.states                       # nach 30 Min wieder gesendet (HA-Neustart)
