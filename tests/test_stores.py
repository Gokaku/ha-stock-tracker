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
        self.home_offline = False

    async def store_list(self):
        return real_stores()

    async def store_stock(self, article, plz):
        self.plz_calls.append(plz)
        if self.home_offline:  # wie echt: HTTP 503, Artikel deaktiviert
            return StoreObservation(article, [], ok=True, offline=True, evidence="HTTP 503"), "503"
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
    s = Settings(confirm_delay_seconds=0, postal_code="50667", radius_km=100, notify_service="mobile_app_test", nationwide=False,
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


# ------------------------------------------------------------ Ganz Deutschland (rollierend)


@pytest.fixture
async def nenv(tmp_path):
    """Umkreis 30 km um Köln, Rest der (gekürzten) Marktliste gilt als „ganz Deutschland“."""
    s = Settings(confirm_delay_seconds=0, postal_code="50667", radius_km=30, notify_service="mobile_app_test",
                 nationwide=True, nationwide_interval_minutes=20, market_interval_seconds=180,
                 auto_reserve_enabled=True, auto_reserve_dry_run=True)
    db = Storage(tmp_path / "t.db")
    client, notifier, reserver = StockClient(), FakeNotifier(), FakeReserver()
    tr = Tracker(s, db, client, notifier, tmp_path, reserver=reserver)
    tr.query_pause = (0, 0)
    await tr.ensure_store_list()
    pid = db.add_product(article="8620890", search_query="portasplit")
    db.update_product(pid, auto_reserve=1)
    return tr, db, client, notifier, reserver, pid


def queried(client):
    return {i for b in client.batches for i in b}


async def test_nationwide_rolls_through_all_far_stores(nenv):
    import math
    tr, db, client, notifier, reserver, pid = nenv
    far = {s["id"] for s in tr.far_stores()}
    assert far and all(s["km"] > 30 for s in tr.far_stores())
    batches = math.ceil(len(far) / 10)
    per_round = math.ceil(batches * 180 / 1200)
    await tr._market_obs("8620890")              # erste Runde: alles (Artikel neu gesehen? nein) – Teil
    first = queried(client) & far
    assert 0 < len(first) <= per_round * 10       # nur ein Teil pro Runde
    for _ in range(math.ceil(batches / per_round)):
        await tr._market_obs("8620890")
    assert far <= queried(client)                 # nach genug Runden alle einmal dran


async def test_far_stock_alarms_and_is_rechecked_every_round(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    target = max(tr.far_stores(), key=lambda s: s["km"])   # der am weitesten entfernte
    client.stock = {target["id"]: 2}
    for _ in range(10):
        await tr.check_markets()
        if db.status(pid)["market_available"]:
            break
    assert db.status(pid)["market_available"] == 1
    alarm = next(x for x in notifier.pushes if "im Markt verfügbar" in x[0])
    assert "Außerhalb deines Umkreises" in alarm[1] and alarm[3] is True
    for t in list(tr._reserve_tasks):
        await t
    assert reserver.calls and reserver.calls[0][1] == target["id"]   # „Auch weit weg reservieren“ an
    client.batches.clear()
    await tr._market_obs("8620890")
    assert target["id"] in queried(client)       # Fundort wird jede Runde mitgeprüft
    row = next(s for s in db.status(pid)["stores"] if s["id"] == target["id"])
    assert row["qty"] == 2
    # leere Märkte weit weg werden nicht gespeichert
    assert all(s["km"] <= 30 or s["qty"] > 0 for s in db.status(pid)["stores"] if s["km"] is not None)


async def test_far_stock_without_far_reservation(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    tr.s.nationwide_reserve = False
    target = max(tr.far_stores(), key=lambda s: s["km"])
    client.stock = {target["id"]: 2}
    for _ in range(10):
        await tr.check_markets()
        if db.status(pid)["market_available"]:
            break
    alarm = next(x for x in notifier.pushes if "im Markt verfügbar" in x[0])
    assert "keine Auto-Reservierung" in alarm[1]
    assert reserver.calls == []


async def test_offline_article_costs_one_query(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    client.home_offline = True
    await tr.check_markets()
    assert len(client.plz_calls) == 1 and client.batches == []


async def test_activation_checks_all_of_germany_at_once(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    client.home_offline = True
    await tr._market_obs("8620890")
    tr._offline["8620890"] -= timedelta(minutes=31)  # lange offline
    client.home_offline = False
    await tr._market_obs("8620890")              # gerade wieder aktiv
    assert {s["id"] for s in tr.far_stores()} <= queried(client)
    # höchstens einmal pro Stunde
    client.home_offline = True
    await tr._market_obs("8620890")
    tr._offline["8620890"] -= timedelta(minutes=31)
    client.home_offline = False
    client.batches.clear()
    await tr._market_obs("8620890")
    assert len(client.batches) < 10


async def test_short_503_does_not_start_full_sweep(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    await tr._market_obs("8620890")
    normal = len(client.batches)
    for _ in range(4):                            # 503 und 200 im Wechsel
        client.home_offline = True
        await tr._market_obs("8620890")
        client.home_offline = False
        client.batches.clear()
        await tr._market_obs("8620890")
        assert len(client.batches) <= normal + 1


async def test_near_stock_after_far_stock_alarms_and_reserves(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    tr.s.nationwide_reserve = False
    far = max(tr.far_stores(), key=lambda s: s["km"])
    client.stock = {far["id"]: 2}
    for _ in range(10):
        await tr.check_markets()
        if db.status(pid)["market_available"]:
            break
    for t in list(tr._reserve_tasks):
        await t
    assert reserver.calls == []                   # weit weg: nur Alarm
    n = len(notifier.pushes)
    near = tr.nearby_stores()[-1]                 # im Umkreis, nicht aus der Heim-Abfrage
    client.stock[near["id"]] = 1
    await tr.check_markets()
    alarms = [x for x in notifier.pushes[n:] if "im Markt verfügbar" in x[0]]
    assert len(alarms) == 1 and near["name"] in alarms[0][1] and alarms[0][3] is True
    for t in list(tr._reserve_tasks):
        await t
    assert reserver.calls and reserver.calls[0][1] == near["id"]
    assert any("Jetzt auch im Umkreis" in e["title"] for e in db.events(pid))
    await tr.check_markets()                       # bleibt: kein weiterer Alarm
    assert len([x for x in notifier.pushes[n:] if "im Markt verfügbar" in x[0]]) == 1


async def test_single_zero_of_far_store_does_not_flip_state(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    far = max(tr.far_stores(), key=lambda s: s["km"])
    client.stock = {far["id"]: 2}
    for _ in range(10):
        await tr.check_markets()
        if db.status(pid)["market_available"]:
            break
    orig = client.stock_by_stores
    glitch = {"left": 1}

    async def once_zero(article, ids):
        qty, raw = await orig(article, ids)
        if far["id"] in ids and glitch["left"]:
            glitch["left"] -= 1
            qty[far["id"]] = 0
        return qty, raw

    client.stock_by_stores = once_zero
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 1       # Gegenprobe fragt den Fundort noch einmal
    assert far["id"] in tr._far_stock["8620890"]
    events = [e for e in db.events(pid) if e["title"].startswith("In keinem Markt")]
    assert events == []


async def test_rejected_stock_is_not_saved(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    near = tr.nearby_stores()[-1]
    client.stock = {near["id"]: 1}
    orig = client.stock_by_stores

    async def vanish(article, ids):
        qty, raw = await orig(article, ids)
        client.stock = {}                                 # bei der Gegenprobe schon weg
        return qty, raw

    client.stock_by_stores = vanish
    await tr.check_markets()
    st = db.status(pid)
    assert st["market_available"] == 0
    assert not any((s.get("qty") or 0) > 0 for s in st["stores"])
    assert notifier.pushes == [] or not any("im Markt" in x[0] for x in notifier.pushes)


async def test_tiny_radius_still_scans_germany(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    tr.s.radius_km = 1
    assert tr.nearby_stores() == []
    target = max(tr.far_stores(), key=lambda s: s["km"])
    client.stock = {target["id"]: 1}
    for _ in range(12):
        await tr.check_markets()
        if db.status(pid)["market_available"]:
            break
    assert db.status(pid)["market_available"] == 1


async def test_known_far_stores_cost_at_most_one_extra_query(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    client.stock = {s["id"]: 1 for s in tr.far_stores()}  # überall Bestand
    for _ in range(12):
        await tr._market_obs("8620890")
    client.batches.clear()
    await tr._market_obs("8620890")
    near_batches = -(-len([s for s in tr.nearby_stores() if s["id"] not in tr._home_ids["8620890"]]) // 10)
    import math
    far_batches = math.ceil(len(tr.far_stores()) / 10)
    per_round = max(1, math.ceil(far_batches * 180 / 1200))
    assert len(client.batches) <= near_batches + per_round + 1


async def test_bulk_quantity_does_not_drive_far_for_two(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    from stocktracker.tracker import pick_store
    near = StoreStock("1", "Nah", 1, 4.0)
    far = StoreStock("2", "Weit", 3, 400.0)
    mid = StoreStock("3", "Mittel", 2, 25.0)
    assert pick_store([near, far], 2, 30) == (near, 1)
    assert pick_store([near, mid, far], 2, 30) == (mid, 2)
    assert pick_store([near, far], 2) == (far, 2)          # ohne Grenze wie bisher


async def test_confirmation_rechecks_only_reported_stores(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    near = [s for s in tr.nearby_stores() if s["id"] not in {x.store_id for x in (await client.store_stock("x", "50667"))[0].stores}]
    target = near[0]
    client.stock = {target["id"]: 1}
    client.batches.clear()
    orig = client.stock_by_stores
    calls = []

    async def counting(article, ids):
        calls.append(list(ids))
        return await orig(article, ids)

    client.stock_by_stores = counting
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 1
    assert calls[-1] == [target["id"]]           # Gegenprobe: nur der gemeldete Markt


async def test_confirmation_rejects_vanished_stock(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    target = [s for s in tr.nearby_stores()][-1]
    client.stock = {target["id"]: 1}
    orig = client.stock_by_stores

    async def vanish(article, ids):
        if ids == [target["id"]]:                # die Gegenprobe sieht nichts mehr
            client.stock = {}
        return await orig(article, ids)

    client.stock_by_stores = vanish
    await tr.check_markets()
    assert db.status(pid)["market_available"] == 0 and notifier.pushes == []


async def _until_available(tr, db, pid):
    for _ in range(12):
        await tr.check_markets()
        if db.status(pid)["market_available"]:
            return
    raise AssertionError("nie verfügbar")


def _loud(notifier):
    return [x for x in notifier.pushes if "im Markt verfügbar" in x[0]]


async def test_near_alarm_not_repeated_after_store_left_out_once(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    tr.s.nationwide_reserve = False
    far = max(tr.far_stores(), key=lambda s: s["km"])
    client.stock = {far["id"]: 2}
    await _until_available(tr, db, pid)
    near = tr.nearby_stores()[-1]
    client.stock[near["id"]] = 1
    await tr.check_markets()
    n = len(_loud(notifier))
    orig = client.stock_by_stores

    async def omit(article, ids):                 # OBI lässt den Markt einmal weg
        qty, raw = await orig(article, ids)
        qty.pop(near["id"], None)
        return qty, raw

    client.stock_by_stores = omit
    await tr.check_markets()
    client.stock_by_stores = orig
    tr._last_alarm.clear()
    await tr.check_markets()
    assert len(_loud(notifier)) == n


async def test_near_recheck_glitch_keeps_confirmed_far_stock(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    tr.s.nationwide_reserve = False
    far = max(tr.far_stores(), key=lambda s: s["km"])
    client.stock = {far["id"]: 2}
    await _until_available(tr, db, pid)
    n = len(_loud(notifier))
    near = tr.nearby_stores()[-1]
    client.stock[near["id"]] = 1
    orig = client.stock_by_stores
    calls = {"n": 0}

    async def glitch(article, ids):
        qty, raw = await orig(article, ids)
        if ids == [near["id"]] and calls["n"] == 0:   # Gegenprobe nur für den Markt im Umkreis
            calls["n"] += 1
            return {}, raw
        return qty, raw

    client.stock_by_stores = glitch
    await tr.check_markets()
    assert calls["n"] == 1
    assert db.status(pid)["market_available"] == 1
    assert not any(e["title"].startswith("In keinem Markt") for e in db.events(pid))
    client.stock_by_stores = orig
    client.stock.pop(near["id"])
    tr._last_alarm.clear()
    await tr.check_markets()
    assert len(_loud(notifier)) == n


async def test_block_during_full_sweep_repeats_sweep(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    client.home_offline = True
    await tr._market_obs("8620890")
    tr._offline["8620890"] -= timedelta(minutes=31)
    client.home_offline = False
    client.block_batch = 3
    with pytest.raises(FetchError):
        await tr._market_obs("8620890")
    client.block_batch = None
    client.batches.clear()
    await tr._market_obs("8620890")
    assert {s["id"] for s in tr.far_stores()} <= queried(client)


async def test_far_store_left_out_by_obi_is_forgotten(nenv):
    tr, db, client, notifier, reserver, pid = nenv
    far = max(tr.far_stores(), key=lambda s: s["km"])
    client.stock = {far["id"]: 2}
    for _ in range(12):
        await tr._market_obs("8620890")
        if far["id"] in tr._far_stock.get("8620890", {}):
            break
    client.stock = {}
    orig = client.stock_by_stores

    async def omit(article, ids):
        qty, raw = await orig(article, ids)
        qty.pop(far["id"], None)
        return qty, raw

    client.stock_by_stores = omit
    results = [await tr._market_obs("8620890") for _ in range(10)]
    assert far["id"] not in tr._far_stock["8620890"]
    assert results[-1][0].complete
