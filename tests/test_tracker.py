import asyncio
from datetime import datetime
from pathlib import Path

import pytest

from stocktracker.config import Settings
from stocktracker.models import OnlineObservation, OnlineState, StoreObservation, StoreStock
from stocktracker.notifier import android_push_payload
from stocktracker.storage import Storage
from stocktracker.tracker import Tracker, effective_price, next_delay, pick_store, wanted_quantity


def at(h, m=0):
    return datetime(2026, 12, 9, h, m)


def test_next_delay_day_night_and_jitter():
    s = Settings(day_interval_seconds=60, night_interval_seconds=600, market_interval_seconds=300)
    assert next_delay(s, at(12), 0, rng=lambda: 0.5) == pytest.approx(60)
    assert next_delay(s, at(3), 0, rng=lambda: 0.5) == pytest.approx(600)
    assert next_delay(s, at(12), 0, rng=lambda: 0.0) == pytest.approx(51)
    assert next_delay(s, at(12), 0, rng=lambda: 1.0) == pytest.approx(69)
    assert next_delay(s, at(12), 0, rng=lambda: 0.5, market=True) == pytest.approx(300)
    assert next_delay(s, at(3), 0, rng=lambda: 0.5, market=True) == pytest.approx(600)  # nachts halb so oft


def test_new_defaults_are_faster():
    s = Settings()
    assert next_delay(s, at(12), 0, rng=lambda: 0.5) == pytest.approx(30)
    assert next_delay(s, at(3), 0, rng=lambda: 0.5) == pytest.approx(120)
    assert next_delay(s, at(12), 0, rng=lambda: 0.5, market=True) == pytest.approx(180)


def test_next_delay_backoff_capped():
    s = Settings(day_interval_seconds=60)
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

    async def reserve(self, product, store, dry_run=True, quantity=1):
        self.calls.append((product["article"], store.store_id, dry_run))
        self.quantities = getattr(self, "quantities", []) + [quantity]
        return {"result": "dry_run_ok" if dry_run else "reserved", "message": "ok", "shots_dir": "/tmp/x"}

    async def prepare_cart(self, product, quantity=1):
        self.carts = getattr(self, "carts", []) + [(product["article"], quantity)]
        return {"result": "cart_ok", "message": f"{quantity}× im Warenkorb", "shots_dir": "/tmp/x"}

    async def login_test(self, keep_shots=True):
        self.logins = getattr(self, "logins", 0) + 1
        return getattr(self, "login_result", {"result": "login_ok", "message": "ok", "shots_dir": None})


def obs(state, price=899.99):
    return {"8620890": OnlineObservation("8620890", state, price=price, name="Midea PortaSplit",
                                         url="https://www.obi.de/p/8620890/x", source="search-tile")}


@pytest.fixture
def env(tmp_path: Path):
    s = Settings(confirm_delay_seconds=0, postal_code="12345", notify_service="mobile_app_test")
    db = Storage(tmp_path / "t.db")
    client, notifier, reserver = FakeClient(), FakeNotifier(), FakeReserver()
    tr = Tracker(s, db, client, notifier, tmp_path, reserver=reserver)
    tr.online_modes = ("search",)  # die Attrappe liefert die Suche; Wechsel siehe eigene Tests
    tr.online_confirm_seconds = 0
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

    # wieder weg (nur eine Quelle) -> sofort übernommen, Verfügbarkeitsfenster wird gemessen
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    assert db.status(pid)["online_state"] == "nicht_bestellbar"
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
    client.pdp = OnlineObservation("8620890", OnlineState.UNBEKANNT, evidence="nichts gefunden")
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

    async def unclear(product, store, dry_run=True, quantity=1):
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


# ------------------------------------------------------------------ v0.4


def test_wanted_quantity():
    p = {"bulk_max_price": 900, "bulk_quantity": 2}
    assert wanted_quantity(p, 899.99) == 2
    assert wanted_quantity(p, 900.0) == 2          # „gleich oder unter“
    assert wanted_quantity(p, 900.01) == 1
    assert wanted_quantity(p, None) == 1           # Preis unbekannt -> vorsichtig 1
    assert wanted_quantity({}, 100) == 1           # Regel aus
    assert wanted_quantity({"bulk_max_price": 900, "bulk_quantity": 99}, 10) == 5  # Obergrenze


def test_pick_store_prefers_enough_stock():
    near = StoreStock("1", "Nah", 1, 5)
    far = StoreStock("2", "Weiter", 4, 30)
    assert pick_store([near, far], 2) == (far, 2)
    assert pick_store([near, far], 1) == (near, 1)
    assert pick_store([near], 2) == (near, 1)


async def test_other_listing_in_search_is_ignored(env):
    """Die kleinere „Cool“-Variante (andere Artikelnummer) darf nie Alarm auslösen."""
    tr, db, client, notifier, _, pid = env
    cool = OnlineObservation("2191158911022", OnlineState.BESTELLBAR, price=899.99,
                             name="Midea PortaSplit Cool", source="search-tile")
    mine = obs(OnlineState.NICHT_BESTELLBAR)["8620890"]
    client.tiles = [{"2191158911022": cool, "8620890": mine}]
    await tr.check_online()
    await tr.check_online()
    assert notifier.pushes == []
    assert db.status(pid)["online_state"] == "nicht_bestellbar"


async def test_other_listing_does_not_replace_missing_tile(env):
    tr, db, client, notifier, _, pid = env
    cool = OnlineObservation("2191158911022", OnlineState.BESTELLBAR, price=899.99, source="search-tile")
    client.tiles = [{"2191158911022": cool}]          # unsere Kachel fehlt -> Produktseite (503)
    await tr.check_online()
    assert notifier.pushes == []
    assert db.status(pid)["online_state"] == "seite_offline"


async def test_tile_without_marker_falls_back_to_product_page(env):
    tr, db, client, notifier, _, pid = env
    client.tiles = [obs(OnlineState.UNBEKANNT)]
    await tr.check_online()
    assert db.status(pid)["source"] == "pdp-status"


async def test_unknown_keeps_last_state_and_no_second_alarm(env):
    tr, db, client, notifier, _, pid = env
    client.tiles = [obs(OnlineState.BESTELLBAR)]
    await tr.check_online()
    assert len(notifier.pushes) == 1
    client.pdp = OnlineObservation("8620890", OnlineState.UNBEKANNT, evidence="nichts gefunden")
    client.tiles = [obs(OnlineState.UNBEKANNT)]
    await tr.check_online()
    assert db.status(pid)["online_state"] == "bestellbar"
    client.tiles = [obs(OnlineState.BESTELLBAR)]
    await tr.check_online()
    assert len(notifier.pushes) == 1


async def test_flapping_alarm_cooldown(env):
    tr, db, client, notifier, _, pid = env
    for state in (OnlineState.BESTELLBAR, OnlineState.NICHT_BESTELLBAR, OnlineState.BESTELLBAR):
        client.tiles = [obs(state)]
        await tr.check_online()
    assert len(notifier.pushes) == 1
    assert any("vor Kurzem" in e["title"] for e in db.events(pid))


async def test_pdp_error_of_one_product_does_not_stop_others(env):
    from stocktracker.models import FetchError
    tr, db, client, notifier, _, pid = env
    other = db.add_product(article="999", search_query="portasplit")

    async def pdp(article, url=None):
        if article == "999":
            raise FetchError("Produktseite antwortet mit HTTP 500", 500)
        return client.pdp, ""

    client.product_page = pdp
    client.tiles = [obs(OnlineState.BESTELLBAR)]
    await tr.check_online()
    assert db.status(pid)["online_state"] == "bestellbar"
    assert "500" in db.status(other)["last_error"]


async def test_market_two_pieces_under_price_limit(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.auto_reserve_enabled = True
    db.update_product(pid, auto_reserve=1, bulk_max_price=900, bulk_quantity=2)
    near = StoreStock("045", "Süd", 1, 11.8, price=899.99)
    far = StoreStock("046", "Nord", 3, 20, price=899.99)
    client.stores = [StoreObservation("8620890", [near, far])]
    await tr.check_markets()
    await asyncio.gather(*tr._reserve_tasks)
    assert reserver.calls == [("8620890", "046", True)]   # nächster Markt mit 2 Stück
    assert reserver.quantities == [2]
    assert "Ziel: 2 Stück" in notifier.pushes[0][1]


async def test_market_one_piece_over_price_limit(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.auto_reserve_enabled = True
    db.update_product(pid, auto_reserve=1, bulk_max_price=900, bulk_quantity=2)
    client.stores = [StoreObservation("8620890", [StoreStock("045", "Süd", 3, 11.8, price=949.0)])]
    await tr.check_markets()
    await asyncio.gather(*tr._reserve_tasks)
    assert reserver.quantities == [1]


async def test_market_over_max_price_no_alarm(env):
    tr, db, client, notifier, reserver, pid = env
    db.update_product(pid, max_price=800)
    client.stores = [StoreObservation("8620890", [StoreStock("045", "Süd", 3, 11.8, price=899.99)])]
    await tr.check_markets()
    assert notifier.pushes == []


async def test_no_second_real_reservation(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.auto_reserve_dry_run = False
    store = StoreStock("045", "Süd", 3, 11.8)
    assert (await tr.reserve(db.product(pid), [store]))["result"] == "reserved"
    again = await tr.reserve(db.product(pid), [store])
    assert again["result"] == "error" and "Schon reserviert" in again["message"]
    assert len(reserver.calls) == 1
    assert (await tr.reserve(db.product(pid), []))["result"] == "error"


async def test_check_now_rate_limited():
    import time
    ev = asyncio.Event()
    ev.set()
    loop = asyncio.get_running_loop()
    start = time.monotonic()
    await Tracker._sleep_or_wake(ev, 100, loop.time(), 0.3)
    assert 0.25 < time.monotonic() - start < 2
    assert not ev.is_set()


def test_storage_migrates_old_db(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""CREATE TABLE products (id INTEGER PRIMARY KEY AUTOINCREMENT, retailer TEXT NOT NULL DEFAULT 'obi',
        article TEXT NOT NULL, name TEXT, search_query TEXT, url TEXT, max_price REAL, discount_pct REAL NOT NULL DEFAULT 0,
        auto_reserve INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, reserved_at TEXT,
        created_at TEXT NOT NULL, UNIQUE(retailer, article));
        INSERT INTO products (article, url, created_at) VALUES ('1', 'javascript:alert(1)', 'x'),
                                                            ('2', 'https://www.obi.de/p/2/x', 'x');""")
    con.commit()
    con.close()
    db = Storage(path)
    rows = {p["article"]: p for p in db.products()}
    assert rows["1"]["url"] is None and rows["2"]["url"] == "https://www.obi.de/p/2/x"
    assert rows["1"]["bulk_quantity"] == 2 and rows["1"]["bulk_max_price"] is None
    db.update_product(1, bulk_max_price=900)
    assert db.product(1)["bulk_max_price"] == 900


def test_delete_product_removes_events(tmp_path):
    db = Storage(tmp_path / "d.db")
    pid = db.add_product(article="1")
    db.add_event(pid, "info", "x")
    db.delete_product(pid)
    assert db.events(pid) == []


async def test_real_search_cool_variant_orderable_no_alarm(env):
    from stocktracker.adapters import obi as obi_adapter
    tr, db, client, notifier, _, pid = env
    html = (Path(__file__).parent / "fixtures" / "obi_search_portasplit.html").read_text(encoding="utf-8")
    tiles = obi_adapter.parse_search_tiles(html)
    tiles["2191158911022"].state = OnlineState.BESTELLBAR   # nur die Cool-Variante kommt rein
    client.tiles = [tiles]
    await tr.check_online()
    assert notifier.pushes == []
    assert db.status(pid)["online_state"] == "nicht_bestellbar"


# ------------------------------------------------------------------ v0.5


def test_postal_codes_cleaned():
    s = Settings(postal_code="50667", extra_postal_codes=["53111", "50667", "abc", " 42103 ", "1234"])
    assert s.postal_codes() == ["50667", "53111", "42103"]
    assert Settings().postal_codes() == []


async def test_extra_postal_codes_are_merged(env):
    """OBI liefert pro PLZ nur 12 Märkte – weitere PLZ erweitern den Umkreis."""
    tr, db, client, notifier, reserver, pid = env
    tr.s.extra_postal_codes = ["14467", "53111"]
    calls = []

    async def store_stock(article, plz):
        calls.append(plz)
        if plz == "12345":
            return StoreObservation(article, [StoreStock("045", "Heim", 0, 3.0), StoreStock("046", "Grenze", 0, 25.0)]), "{}"
        if plz == "14467":  # Märkte ohne eigene PLZ: Entfernung höchstens Heim→14467 (26 km) + 4 km
            return StoreObservation(article, [StoreStock("046", "Grenze", 0, 9.0), StoreStock("300", "Potsdam", 2, 4.0, price=899.99)]), "{}"
        return StoreObservation(article, [StoreStock("301", "Bonn", 5, 2.0, price=899.99)]), "{}"

    client.store_stock = store_stock
    await tr.check_markets()
    assert calls[:3] == ["12345", "14467", "53111"]
    stores = {s["id"]: s for s in db.status(pid)["stores"]}
    assert stores["046"]["km"] == 25.0 and stores["046"]["ref_plz"] is None   # Heim-Entfernung bleibt
    assert 29 < stores["300"]["km"] < 31 and stores["300"]["ref_plz"] is None  # obere Schranke
    assert "301" not in stores   # Bonn liegt ~480 km entfernt: außerhalb des Umkreises
    assert db.status(pid)["market_available"] == 1
    assert "Potsdam" in notifier.pushes[0][1] and "Bonn" not in notifier.pushes[0][1]


async def test_unknown_plz_falls_back_to_reference_distance(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.extra_postal_codes = ["00001"]   # nicht in den GeoNames-Daten

    async def store_stock(article, plz):
        if plz == "12345":
            return StoreObservation(article, [StoreStock("045", "Heim", 0, 3.0)]), "{}"
        return StoreObservation(article, [StoreStock("300", "Fern", 0, 4.0)]), "{}"

    client.store_stock = store_stock
    await tr.check_markets()
    stores = {s["id"]: s for s in db.status(pid)["stores"]}
    assert stores["300"]["km"] is None and stores["300"]["ref_plz"] == "00001" and stores["300"]["ref_km"] == 4.0


async def test_extra_postal_code_error_does_not_stop_home(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.extra_postal_codes = ["53111"]

    async def store_stock(article, plz):
        if plz == "53111":
            raise FetchError("Marktbestand antwortet mit HTTP 500", 500)
        return StoreObservation(article, [StoreStock("045", "Heim", 1, 3.0)]), "{}"

    client.store_stock = store_stock
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 1



async def test_online_alarm_prepares_cart(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.online_cart_enabled = True
    tr.s.obi_email, tr.s.obi_password = "a@example.org", "x"
    db.update_product(pid, auto_reserve=1, bulk_max_price=900, bulk_quantity=2)
    client.tiles = [obs(OnlineState.BESTELLBAR, price=899.99)]
    await tr.check_online()
    await asyncio.gather(*tr._reserve_tasks)
    assert reserver.carts == [("8620890", 2)]
    assert "Jetzt 2 Stück bestellen" in notifier.pushes[0][1] and "Warenkorb" in notifier.pushes[0][1]
    assert notifier.pushes[1][0].endswith("liegt im Warenkorb") and notifier.pushes[1][2] == "https://www.obi.de/buy/cart"
    assert db.reservations()[0]["result"] == "cart_ok"


async def test_online_cart_needs_switch_and_login(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.online_cart_enabled = True                    # aber kein Konto
    db.update_product(pid, auto_reserve=1)
    client.tiles = [obs(OnlineState.BESTELLBAR)]
    await tr.check_online()
    await asyncio.gather(*tr._reserve_tasks)
    assert not getattr(reserver, "carts", [])


# ------------------------------------------------------------ Review Dez. 2026


async def test_store_with_unknown_distance_never_alarms(env):
    """Markt ohne bekannte Entfernung (PLZ fehlt in den Daten) darf weder Alarm noch Reservierung auslösen."""
    tr, db, client, notifier, reserver, pid = env
    tr.s.extra_postal_codes = ["00001"]
    tr.s.radius_km = 10
    tr.s.auto_stores = False

    async def store_stock(article, plz):
        if plz == "12345":
            return StoreObservation(article, [StoreStock("045", "Heim", 0, 3.0)]), "{}"
        return StoreObservation(article, [StoreStock("300", "Fern", 5, 400.0)]), "{}"

    client.store_stock = store_stock
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 0 and notifier.pushes == []
    assert notifier.states["sensor.stock_tracker_obi_8620890_maerkte"] == "0"


async def test_product_deleted_during_check(env):
    tr, db, client, notifier, reserver, pid = env
    other = db.add_product(article="1234567", search_query="portasplit")
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    orig = client.search

    async def search(q):
        db.delete_product(pid)
        return await orig(q)

    client.search = search
    await tr.check_online()                      # kein IntegrityError, Rest läuft weiter
    assert db.product(pid) is None and db.product(other)


async def test_search_error_falls_back_to_product_page(env):
    tr, db, client, notifier, reserver, pid = env

    async def broken(q):
        raise FetchError("Suche antwortet mit HTTP 500", 500)

    client.search = broken
    client.pdp = OnlineObservation("8620890", OnlineState.NICHT_BESTELLBAR, source="pdp-nuxt", evidence="x")
    await tr.check_online()
    assert db.status(pid)["online_state"] == "nicht_bestellbar"


async def test_price_drop_below_limit_alarms(env):
    tr, db, client, notifier, reserver, pid = env
    db.update_product(pid, max_price=900)
    client.tiles = [obs(OnlineState.BESTELLBAR, price=999.0)]
    await tr.check_online()
    assert notifier.pushes == []                 # zu teuer
    client.tiles = [obs(OnlineState.BESTELLBAR, price=899.0)]
    await tr.check_online()
    assert len(notifier.pushes) == 1 and "899" in notifier.pushes[0][1]


def test_day_window_edge_cases():
    from datetime import time
    assert Settings(day_start="00:00", day_end="24:00").is_day(time(12))
    assert Settings(day_start="07:00", day_end="07:00").is_day(time(3))
    s = Settings(day_start="06:00", day_end="24:00")
    assert s.is_day(time(23, 59)) and not s.is_day(time(5, 59))
    s = Settings(day_start="22:00", day_end="06:00")
    assert s.is_day(time(23)) and not s.is_day(time(12))


async def test_loop_survives_error_in_error_handler(env, monkeypatch):
    tr, db, client, notifier, reserver, pid = env

    async def broken():
        raise RuntimeError("kaputt")

    def broken_event(*a, **k):
        raise RuntimeError("Datenbank voll")

    monkeypatch.setattr(tr, "check_online", broken)
    monkeypatch.setattr(tr.db, "add_event", broken_event)
    await tr._online_round()                     # darf nicht werfen
    assert tr.online_errors == 1


# ------------------------------------------------------------ schneller Tracker (Dez. 2026)


async def test_online_alternates_search_and_product_page(env):
    tr, db, client, notifier, reserver, pid = env
    tr.online_modes = ("search", "pdp")
    pdp_calls = []
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    orig = client.product_page

    async def product_page(article, url=None):
        pdp_calls.append(article)
        return OnlineObservation(article, OnlineState.NICHT_BESTELLBAR, source="pdp-nuxt", evidence="x"), "<html>"

    client.product_page = product_page
    for _ in range(4):
        await tr.check_online()
    assert client.search_calls == 2 and len(pdp_calls) == 2


async def test_online_confirmation_uses_same_source(env):
    """Die Suche kann der Produktseite hinterherhinken: Gegenprobe über dieselbe Seite."""
    tr, db, client, notifier, reserver, pid = env
    tr.online_modes = ("pdp",)
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]  # veraltete Suche

    async def product_page(article, url=None):
        return OnlineObservation(article, OnlineState.BESTELLBAR, price=899.99, source="pdp-nuxt", evidence="x"), "<html>"

    client.product_page = product_page
    await tr.check_online()
    assert db.status(pid)["online_state"] == "bestellbar" and len(notifier.pushes) == 1


async def test_activation_notice_after_long_offline(env):
    tr, db, client, notifier, reserver, pid = env
    db.save_status(pid, online_state="seite_offline", online_since="2026-12-01T00:00:00+00:00")
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    assert len(notifier.pushes) == 1 and "wieder online" in notifier.pushes[0][0]
    assert notifier.pushes[0][3] is False                       # leise
    assert "8620890" in tr._activated and tr._wake_market.is_set()


async def test_no_activation_notice_after_short_503(env):
    """Ein kurzer 503 der Produktseite ist keine Freischaltung."""
    from stocktracker.storage import now_iso
    tr, db, client, notifier, reserver, pid = env
    db.save_status(pid, online_state="seite_offline", online_since=now_iso())
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    assert notifier.pushes == [] and not tr._activated


async def test_login_refresh(env):
    tr, db, client, notifier, reserver, pid = env
    assert await tr.refresh_login() is None                     # kein Konto: nichts tun
    tr.s.obi_email, tr.s.obi_password, tr.s.auto_reserve_enabled = "a@example.org", "pw-1234", True
    await tr.refresh_login()
    assert reserver.logins == 1 and tr.login_ok_at is not None
    reserver.login_result = {"result": "error", "message": "Passwort falsch", "shots_dir": None}
    await tr.refresh_login()
    await tr.refresh_login()
    assert len(notifier.pushes) == 1 and "Anmeldung" in notifier.pushes[0][0]  # nur einmal melden


async def test_search_and_product_page_disagreeing_do_not_flap(env):
    """Produktseite 503, Suche zeigt „nicht bestellbar“: Zustand bleibt, keine Ereignisflut, kein Push."""
    tr, db, client, notifier, reserver, pid = env
    tr.online_modes = ("search", "pdp")
    db.save_status(pid, online_state="seite_offline", online_since="2026-12-01T00:00:00+00:00")
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    for _ in range(10):
        await tr.check_online()
    assert db.status(pid)["online_state"] == "seite_offline"
    assert notifier.pushes == []
    assert not [e for e in db.events(pid) if e["kind"] == "online"]


async def test_stale_search_does_not_flap_bestellbar(env):
    tr, db, client, notifier, reserver, pid = env
    tr.online_modes = ("search", "pdp")
    client.pdp = OnlineObservation("8620890", OnlineState.BESTELLBAR, price=899.99, source="pdp-json")
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]     # Suche hinkt hinterher
    for _ in range(20):
        await tr.check_online()
    assert len([x for x in notifier.pushes if x[3]]) == 1      # genau ein lauter Alarm
    assert len([e for e in db.events(pid) if e["kind"] == "online"]) == 1


async def test_unreadable_confirmation_means_no_alarm(env):
    tr, db, client, notifier, reserver, pid = env
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    client.pdp = OnlineObservation("8620890", OnlineState.UNBEKANNT, source="pdp-json", evidence="kaputt")
    client.tiles = [obs(OnlineState.BESTELLBAR), {}]           # Gegenprobe: Kachel fehlt
    await tr.check_online()
    assert notifier.pushes == [] and db.status(pid)["online_state"] == "nicht_bestellbar"


async def test_login_refresh_stops_after_failures(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.obi_email, tr.s.obi_password, tr.s.auto_reserve_enabled = "a@example.org", "pw-1234", True
    reserver.login_result = {"result": "error", "message": "Passwort falsch", "shots_dir": None}
    for _ in range(5):
        await tr.refresh_login()
    assert reserver.logins == 2                                  # danach Pause bis zum Neustart
    reserver.login_result = {"result": "login_ok", "message": "ok", "shots_dir": None}
    await tr.login_test()                                        # manuell geklappt: wieder an
    await tr.refresh_login()
    assert reserver.logins == 4 and tr.login_ok_at is not None


async def test_login_refresh_stops_at_once_when_locked(env):
    tr, db, client, notifier, reserver, pid = env
    tr.s.obi_email, tr.s.obi_password, tr.s.auto_reserve_enabled = "a@example.org", "pw-1234", True
    reserver.login_result = {"result": "error", "message": "Zu viele Versuche", "shots_dir": None}
    for _ in range(3):
        await tr.refresh_login()
    assert reserver.logins == 1


async def test_sold_out_and_offline_page_does_not_stick_on_bestellbar(env):
    """Ausverkauft, Produktseite offline, Suche „nicht bestellbar“: Zustand geht runter, Nachschub alarmiert."""
    tr, db, client, notifier, reserver, pid = env
    tr.online_modes = ("search", "pdp")
    client.pdp = OnlineObservation("8620890", OnlineState.BESTELLBAR, price=899.99, source="pdp-json")
    client.tiles = [obs(OnlineState.BESTELLBAR)]
    for _ in range(2):
        await tr.check_online()
    assert db.status(pid)["online_state"] == "bestellbar" and len(notifier.pushes) == 1
    client.pdp = OnlineObservation("8620890", OnlineState.SEITE_OFFLINE, source="pdp-status", evidence="HTTP 503")
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    for _ in range(4):
        await tr.check_online()
    assert db.status(pid)["online_state"] == "seite_offline"
    client.pdp = OnlineObservation("8620890", OnlineState.BESTELLBAR, price=899.99, source="pdp-json")
    client.tiles = [obs(OnlineState.BESTELLBAR)]
    tr._last_alarm.clear()
    for _ in range(2):
        await tr.check_online()
    assert db.status(pid)["online_state"] == "bestellbar"
    assert len([x for x in notifier.pushes if x[3]]) == 2      # Nachschub wieder laut gemeldet


async def test_unreadable_rounds_do_not_block_state_change(env):
    tr, db, client, notifier, reserver, pid = env
    tr.online_modes = ("search", "pdp")
    db.save_status(pid, online_state="bestellbar", online_since="2026-12-01T00:00:00+00:00")
    client.pdp = OnlineObservation("8620890", OnlineState.NICHT_BESTELLBAR, price=899.99, source="pdp-json")
    client.tiles = [{}]                                         # Suche: Kachel fehlt -> Produktseite
    for _ in range(2):
        await tr.check_online()
    assert db.status(pid)["online_state"] == "nicht_bestellbar"


async def test_after_restart_search_alone_does_not_end_offline(env):
    tr, db, client, notifier, reserver, pid = env
    tr.online_modes = ("search", "pdp")
    tr._online_rounds = -1                                      # erste Runde: Suche
    db.save_status(pid, online_state="seite_offline", online_since="2026-12-01T00:00:00+00:00")
    client.tiles = [obs(OnlineState.NICHT_BESTELLBAR)]
    await tr.check_online()
    assert db.status(pid)["online_state"] == "seite_offline" and notifier.pushes == []
