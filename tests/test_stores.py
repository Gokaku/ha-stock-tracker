"""Alle Märkte im Umkreis: OBI-Marktliste + Bestandsabfrage nach Marktnummern (max. 10 pro Abfrage)."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from stocktracker.adapters.obi import looks_blocked, parse_stock, parse_store_list
from stocktracker.config import Settings
from stocktracker.geo import plz_coords, plz_distance
from stocktracker.models import FetchError, StoreObservation, StoreStock
from stocktracker.storage import Storage
from stocktracker.stores import StoreDirectory
from stocktracker.tracker import MAX_STOCK_QUERIES, Tracker

from test_tracker import FakeNotifier, FakeReserver

FIX = Path(__file__).parent / "fixtures"
REAL = json.loads((FIX / "obi_store_list_nrw.json").read_text(encoding="utf-8"))


def real_stores():
    return parse_store_list(REAL)


# ------------------------------------------------------------------ Parser


def test_parse_real_store_list():
    stores = real_stores()
    assert len(stores) == 71
    niehl = next(s for s in stores if s["id"] == "240")
    assert niehl["name"] == "OBI Markt Köln-Niehl" and niehl["reservable"] is True
    assert 50 < niehl["lat"] < 52 and 6 < niehl["lon"] < 8


def test_parse_store_list_rejects_junk():
    data = {"stores": [
        {"storeNumber": "240", "name": "Gut", "lat": 50.9, "lon": 6.9},
        {"storeNumber": "../x", "name": "Pfad", "lat": 50.9, "lon": 6.9},
        {"storeNumber": "241", "name": "Ohne Koordinaten"},
        {"storeNumber": "242", "name": "Zu", "lat": 50.9, "lon": 6.9, "isActive": False},
        {"storeNumber": "243", "name": "Kaputt", "lat": 500, "lon": 6.9},
        "kein dict",
    ]}
    assert [s["id"] for s in parse_store_list(data)] == ["240"]
    assert parse_store_list([]) == [] and parse_store_list({"stores": "x"}) == []


def test_parse_stock():
    rows = [{"storeId": "240", "availableQuantity": 180}, {"storeId": "999", "availableQuantity": 0},
            {"storeId": "x;y", "availableQuantity": 1}, {"storeId": "1", "availableQuantity": True},
            {"storeId": "2", "availableQuantity": -3}, "kaputt"]
    assert parse_stock(rows) == {"240": 180, "999": 0, "002": 0}  # dreistellig wie in der Marktliste
    assert parse_stock({"message": "Array exceeds maximum allowed length of 10."}) == {}


def test_json_is_never_a_block_page():
    body = json.dumps({"stores": [{"name": "captcha-Markt"}]})
    assert not looks_blocked(200, body)
    assert looks_blocked(403, body)


# ------------------------------------------------------------------ Verzeichnis


class ListClient:
    def __init__(self, stores=None, error=None):
        self.stores, self.error, self.calls = stores, error, 0

    async def store_list(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.stores


async def test_directory_radius_and_persistence(tmp_path):
    d = StoreDirectory(tmp_path / "stores.json")
    assert d.needs_refresh() and d.in_radius("50667", 100) == []
    await d.refresh(ListClient(real_stores()))
    near = d.in_radius("50667", 100)
    assert len(near) == 56
    assert near[0]["id"] == "240" and near[0]["km"] < 6            # Köln-Niehl zuerst
    assert all(a["km"] <= b["km"] for a, b in zip(near, near[1:]))
    assert all(s["km"] <= 100 for s in near)
    assert len(d.in_radius("50667", 30)) < len(near)
    assert d.in_radius("00000", 100) == []                          # unbekannte PLZ

    again = StoreDirectory(tmp_path / "stores.json")
    assert len(again.stores) == 71 and not again.needs_refresh()
    assert again.needs_refresh(now=datetime.now(timezone.utc) + timedelta(days=8))
    info = again.summary("50667", 100)
    assert info["stores_in_radius"] == 56 and info["home_known"] and info["stores_total"] == 71


async def test_directory_failure_waits_before_retry(tmp_path):
    d = StoreDirectory(tmp_path / "stores.json")
    with pytest.raises(FetchError):
        await d.refresh(ListClient(error=FetchError("HTTP 500", 500)))
    assert not d.needs_refresh()
    assert d.needs_refresh(now=datetime.now(timezone.utc) + timedelta(hours=7))


@pytest.mark.parametrize("content", [
    "kaputt", "[]", '{"stores": []}', '{"loaded_at": "gestern", "stores": [{"id": "1", "name": "a", "lat": 1, "lon": 2}]}',
    '{"loaded_at": "2026-12-01T00:00:00+00:00", "stores": [{"id": "../1", "name": "a", "lat": 1, "lon": 2}]}',
])
def test_corrupt_directory_file_is_ignored(tmp_path, content):
    (tmp_path / "stores.json").write_text(content)
    d = StoreDirectory(tmp_path / "stores.json")
    assert d.stores == [] and d.needs_refresh()


# ------------------------------------------------------------------ Tracker


class StockClient:
    """OBI-Attrappe: Heim-PLZ liefert die 12 nächsten Märkte, dazu Bestand nach Marktnummern."""

    def __init__(self, stock=None, offline=False):
        self.stock = stock or {}
        self.offline = offline
        self.batches: list[list[str]] = []
        self.plz_calls: list[str] = []
        self.fail_batch: int | None = None
        self.block_batch: int | None = None

    async def store_list(self):
        return real_stores()

    async def store_stock(self, article, plz):
        self.plz_calls.append(plz)
        home = plz_coords()[plz]
        from stocktracker.geo import km_between
        near = sorted(real_stores(), key=lambda s: km_between(home, (s["lat"], s["lon"])))[:12]
        return StoreObservation(article, [
            StoreStock(s["id"], s["name"], self.stock.get(s["id"], 0),
                       round(km_between(home, (s["lat"], s["lon"])), 1), price=899.99, postal_code=s["plz"])
            for s in near
        ]), "{}"

    async def stock_by_stores(self, article, ids):
        assert len(ids) <= 10
        self.batches.append(ids)
        n = len(self.batches)
        if self.block_batch == n:
            raise FetchError("gesperrt", 403, blocked=True)
        if self.fail_batch == n:
            raise FetchError("HTTP 500", 500)
        if self.offline:
            return None, "<html>503</html>"
        return {i: self.stock.get(i, 0) for i in ids}, "[]"


@pytest.fixture
async def senv(tmp_path):
    s = Settings(confirm_delay_seconds=0, postal_code="50667", radius_km=100, notify_service="mobile_app_test",
                 auto_reserve_enabled=True, auto_reserve_dry_run=True)
    db = Storage(tmp_path / "t.db")
    client, notifier, reserver = StockClient(), FakeNotifier(), FakeReserver()
    tr = Tracker(s, db, client, notifier, tmp_path, reserver=reserver)
    tr.query_pause = (0, 0)
    await tr.ensure_store_list()
    pid = db.add_product(article="8620890", search_query="portasplit")
    db.update_product(pid, auto_reserve=1)
    return tr, db, client, notifier, reserver, pid


def far_store(stores, min_km=60):
    from stocktracker.geo import km_between
    home = plz_coords()["50667"]
    return next(s for s in sorted(stores, key=lambda s: km_between(home, (s["lat"], s["lon"])))
                if km_between(home, (s["lat"], s["lon"])) > min_km)


async def test_all_stores_in_radius_are_checked(senv):
    tr, db, client, notifier, reserver, pid = senv
    assert any("Marktliste geladen: 56" in e["title"] for e in db.events(limit=5))
    obs, _ = await tr._market_obs("8620890")
    assert client.plz_calls == ["50667"]                       # eine PLZ-Abfrage
    checked = [i for b in client.batches for i in b]
    assert len(client.batches) == 5 and len(checked) == 44     # 56 - 12 aus der PLZ-Abfrage
    assert len(set(checked)) == 44
    assert len(obs.within(100)) == 56


async def test_far_store_alarm_and_reservation(senv):
    tr, db, client, notifier, reserver, pid = senv
    target = far_store(real_stores())
    client.stock = {target["id"]: 3}
    await tr.check_markets()
    st = db.status(pid)
    assert st["market_available"] == 1
    row = next(s for s in st["stores"] if s["id"] == target["id"])
    assert row["qty"] == 3 and 60 < row["km"] <= 100 and row["ref_plz"] is None
    assert target["name"] in notifier.pushes[0][1]
    await __import__("asyncio").sleep(0)
    for t in list(tr._reserve_tasks):
        await t
    assert reserver.calls and reserver.calls[0][1] == target["id"]


async def test_store_outside_radius_is_ignored(senv):
    tr, db, client, notifier, reserver, pid = senv
    tr.s.radius_km = 30
    target = far_store(real_stores(), min_km=40)
    client.stock = {target["id"]: 3}
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 0 and notifier.pushes == []
    assert target["id"] not in [i for b in client.batches for i in b]


async def test_offline_article_stops_after_first_batch(senv):
    tr, db, client, notifier, reserver, pid = senv
    client.offline = True
    obs, _ = await tr._market_obs("8620890")
    assert len(client.batches) == 1 and obs.ok


async def test_batch_error_does_not_stop_other_batches(senv):
    tr, db, client, notifier, reserver, pid = senv
    client.fail_batch = 2
    obs, _ = await tr._market_obs("8620890")
    assert len(client.batches) == 5 and len(obs.stores) == 46


async def test_batch_block_is_passed_on(senv):
    tr, db, client, notifier, reserver, pid = senv
    client.block_batch = 1
    with pytest.raises(FetchError) as err:
        await tr._market_obs("8620890")
    assert err.value.blocked


async def test_queries_are_capped(senv):
    tr, db, client, notifier, reserver, pid = senv
    tr.s.radius_km = 300
    await tr._market_obs("8620890")
    assert len(client.batches) <= MAX_STOCK_QUERIES


async def test_store_list_off_uses_extra_codes(senv):
    tr, db, client, notifier, reserver, pid = senv
    tr.s.auto_stores = False
    tr.s.extra_postal_codes = ["53111"]
    await tr._market_obs("8620890")
    assert client.batches == [] and client.plz_calls == ["50667", "53111"]


async def test_store_list_error_is_logged_not_raised(tmp_path):
    s = Settings(postal_code="50667")
    db = Storage(tmp_path / "t.db")
    client = ListClient(error=FetchError("HTTP 500", 500))
    tr = Tracker(s, db, client, FakeNotifier(), tmp_path, reserver=None)
    await tr.ensure_store_list()
    await tr.ensure_store_list()                                # kein zweiter Versuch sofort
    assert client.calls == 1
    assert any(e["title"] == "Marktliste nicht geladen" for e in db.events(limit=5))


async def test_store_list_block_is_passed_on(tmp_path):
    tr = Tracker(Settings(postal_code="50667"), Storage(tmp_path / "t.db"),
                 ListClient(error=FetchError("x", 403, blocked=True)), FakeNotifier(), tmp_path, reserver=None)
    with pytest.raises(FetchError):
        await tr.ensure_store_list()


# ------------------------------------------------------------ Lücken in der Abfrage (Review Dez. 2026)


async def test_failed_batch_does_not_mean_sold_out(senv):
    """Ein Paket mit HTTP 500 darf „verfügbar“ nicht auf „ausverkauft“ kippen (sonst zweiter Alarm)."""
    from stocktracker.models import FetchError
    tr, db, client, notifier, reserver, pid = senv
    far = far_store(tr.nearby_stores())
    client.stock = {far["id"]: 3}
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 1
    pushes = len(notifier.pushes)

    orig = client.stock_by_stores

    async def failing(article, ids):
        if far["id"] in ids:
            raise FetchError("Marktbestand antwortet mit HTTP 500", 500)
        return await orig(article, ids)

    client.stock_by_stores = failing
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 1           # Stand behalten
    assert "unvollständig" in (db.status(pid)["last_error"] or "")
    client.stock_by_stores = orig
    tr._last_alarm.clear()                                     # als wären 10 Min. vergangen
    await tr.check_markets()
    assert len(notifier.pushes) == pushes and len(reserver.calls) == 1  # kein zweiter Alarm


async def test_sold_out_is_applied_after_repeated_gaps(senv):
    """Bleibt die Abfrage dauerhaft lückenhaft, wird „ausverkauft“ nach ein paar Runden doch übernommen."""
    from stocktracker.models import FetchError
    from stocktracker.tracker import MAX_HELD_ROUNDS
    tr, db, client, notifier, reserver, pid = senv
    far = far_store(tr.nearby_stores())
    client.stock = {far["id"]: 3}
    await tr.check_markets()
    client.stock = {}
    orig = client.stock_by_stores

    async def failing(article, ids):
        if far["id"] in ids:
            raise FetchError("HTTP 500", 500)
        return await orig(article, ids)

    client.stock_by_stores = failing
    for _ in range(MAX_HELD_ROUNDS):
        await tr.check_markets()
    assert db.status(pid)["market_available"] == 0


async def test_real_sold_out_is_confirmed_and_applied(senv):
    tr, db, client, notifier, reserver, pid = senv
    far = far_store(tr.nearby_stores())
    client.stock = {far["id"]: 3}
    await tr.check_markets()
    client.stock = {}
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 0


async def test_block_stops_other_batches(senv):
    """Erkennt die andere Schleife eine Sperre, gehen keine weiteren Pakete mehr raus."""
    from datetime import datetime, timedelta, timezone
    tr, db, client, notifier, reserver, pid = senv
    orig = client.stock_by_stores

    async def blocking(article, ids):
        tr.blocked_until = datetime.now(timezone.utc) + timedelta(minutes=30)
        return await orig(article, ids)

    client.stock_by_stores = blocking
    await tr.check_markets()
    assert len(client.batches) == 1
