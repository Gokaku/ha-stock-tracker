"""Automatische Abdeckung des Umkreises (OBI liefert pro PLZ nur die nächsten Märkte)."""
from datetime import datetime, timedelta, timezone

import pytest

from stocktracker.coverage import Coverage
from stocktracker.geo import plz_coords, plz_distance
from stocktracker.models import FetchError, StoreObservation, StoreStock

# Märkte an echten PLZ (Mittelpunkt), Heim: Köln 50667
STORES = {
    "1": "50667", "2": "53111", "3": "40210", "4": "42103", "5": "45127", "6": "44135",
    "7": "52062", "8": "41061", "9": "51373", "10": "57072", "11": "33602", "12": "48143",
}
CAP = 4


class FakeObi:
    def __init__(self, cap=CAP):
        self.cap = cap
        self.calls: list[tuple[str, str]] = []

    async def store_stock(self, article, plz):
        self.calls.append((article, plz))
        near = sorted(STORES.items(), key=lambda kv: plz_distance(plz, kv[1]))[: self.cap]
        return StoreObservation(article, [
            StoreStock(sid, f"Markt {sid}", 1, round(plz_distance(plz, p), 1), postal_code=p) for sid, p in near
        ]), "{}"


def test_geo_data():
    assert len(plz_coords()) > 8000
    assert 20 < plz_distance("50667", "53111") < 30        # Köln–Bonn
    assert plz_distance("50667", "00000") is None


async def test_discovery_finds_all_stores_in_radius(tmp_path):
    cov = Coverage(tmp_path / "c.json")
    fake = FakeObi()
    await cov.build(fake, "50667", 100, ["8620890"], pause=(0, 0))
    inside = {sid for sid, s in cov.data["stores"].items() if s["inside"]}
    expected = {sid for sid, p in STORES.items() if plz_distance("50667", p) <= 100}
    assert inside == expected
    assert "11" not in inside                              # Bielefeld liegt weiter weg
    # Die gewählten PLZ liefern zusammen alle Märkte im Umkreis
    got = set()
    for plz in cov.query_codes():
        obs, _ = await fake.store_stock("x", plz)
        got |= {s.store_id for s in obs.stores}
    assert expected <= got
    assert cov.query_codes()[0] == "50667"
    assert len(cov.query_codes()) < len(cov.data["queries"])   # weniger Abfragen als beim Erkunden
    assert (tmp_path / "c.json").exists()


async def test_coverage_persisted_and_rebuild_rules(tmp_path):
    cov = Coverage(tmp_path / "c.json")
    assert cov.needs_build("50667", 100)
    await cov.build(FakeObi(), "50667", 100, [], pause=(0, 0))
    again = Coverage(tmp_path / "c.json")
    assert not again.needs_build("50667", 100)
    assert again.needs_build("50667", 50)                   # Umkreis geändert
    assert again.needs_build("53111", 100)                  # andere Heim-PLZ
    assert again.needs_build("50667", 100, now=datetime.now(timezone.utc) + timedelta(days=8))


async def test_discovery_is_bounded(tmp_path):
    cov = Coverage(tmp_path / "c.json")
    fake = FakeObi(cap=2)
    await cov.build(fake, "50667", 300, [], pause=(0, 0))
    assert len(cov.data["queries"]) <= 60


async def test_discovery_complete_flag(tmp_path):
    cov = Coverage(tmp_path / "c.json")
    await cov.build(FakeObi(), "50667", 100, [], pause=(0, 0))
    assert cov.summary()["complete"] is True


async def test_discovery_passes_block_on(tmp_path):
    class Blocked:
        async def store_stock(self, article, plz):
            raise FetchError("gesperrt", 403, blocked=True)

    with pytest.raises(FetchError):
        await Coverage(tmp_path / "c.json").build(Blocked(), "50667", 100, [], pause=(0, 0))


async def test_tracker_uses_coverage_and_real_distances(tmp_path):
    from stocktracker.config import Settings
    from stocktracker.storage import Storage
    from stocktracker.tracker import Tracker
    from test_tracker import FakeNotifier

    class Client(FakeObi):
        async def search(self, q):
            return {}, ""

    client = Client()
    s = Settings(postal_code="50667", radius_km=100, confirm_delay_seconds=0)
    tr = Tracker(s, Storage(tmp_path / "t.db"), client, FakeNotifier(), tmp_path)
    tr.query_pause = (0, 0)
    pid = tr.db.add_product(article="8620890")
    await tr.coverage.build(client, "50667", 100, [], pause=(0, 0))
    await tr.check_markets()
    stores = {x["id"]: x for x in tr.db.status(pid)["stores"]}
    expected = {sid for sid, p in STORES.items() if plz_distance("50667", p) <= 100}
    assert set(stores) == expected
    assert 20 < stores["2"]["km"] < 30 and stores["2"]["ref_plz"] is None   # Bonn mit echter Entfernung


def test_auto_off_uses_manual_codes(tmp_path):
    from stocktracker.config import Settings
    from stocktracker.storage import Storage
    from stocktracker.tracker import Tracker
    from test_tracker import FakeNotifier

    s = Settings(postal_code="50667", extra_postal_codes=["53111"], auto_postal_codes=False)
    tr = Tracker(s, Storage(tmp_path / "t.db"), FakeObi(), FakeNotifier(), tmp_path)
    assert tr.market_codes() == ["50667", "53111"]


async def test_failed_discovery_is_not_repeated_every_run(tmp_path):
    """Liefert kein Artikel Märkte, nicht bei jedem Durchlauf neu erkunden, sondern nach 12 h."""
    class Empty:
        calls = 0

        async def store_stock(self, article, plz):
            Empty.calls += 1
            return StoreObservation(article, []), "{}"

    cov = Coverage(tmp_path / "c.json")
    await cov.build(Empty(), "50667", 100, ["8620890"], pause=(0, 0))
    assert cov.summary()["failed"] is True and cov.query_codes() == ["50667"]
    assert not cov.needs_build("50667", 100)
    assert cov.needs_build("50667", 100, now=datetime.now(timezone.utc) + timedelta(hours=13))
    assert Empty.calls == 2   # nur die beiden Artikel einmal probiert


async def test_unknown_home_plz_saves_failed(tmp_path):
    cov = Coverage(tmp_path / "c.json")
    fake = FakeObi()
    await cov.build(fake, "00000", 100, [], pause=(0, 0))
    assert fake.calls == [] and cov.summary()["failed"] is True


@pytest.mark.parametrize("content", [
    "kaputt", "[]", '{"home": "50667"}',
    '{"home": "50667", "radius": 100, "cover": ["50667", "../x"], "stores": {}}',
    '{"home": "50667", "radius": "100", "cover": [], "stores": {}}',
    '{"home": "50667", "radius": 100, "cover": [], "stores": {"1": 5}}',
])
def test_corrupt_coverage_file_is_ignored(tmp_path, content):
    (tmp_path / "c.json").write_text(content)
    cov = Coverage(tmp_path / "c.json")
    assert cov.data == {} and cov.needs_build("50667", 100) and cov.query_codes() == []
    cov.summary()
