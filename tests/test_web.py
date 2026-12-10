from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from stocktracker.config import Settings
from stocktracker.storage import Storage
from stocktracker.tracker import Tracker
from stocktracker.web import _query_from_url, create_app

from test_tracker import FakeClient, FakeNotifier


@pytest.fixture
async def client(tmp_path: Path):
    s = Settings(obi_email="geheim@example.org", obi_password="geheim", postal_code="12345")
    tr = Tracker(s, Storage(tmp_path / "w.db"), FakeClient(), FakeNotifier(), tmp_path)
    c = TestClient(TestServer(create_app(tr)))
    await c.start_server()
    yield c
    await c.close()


async def test_index_and_state_hide_secrets(client):
    r = await client.get("/")
    assert r.status == 200 and "Stock Tracker" in await r.text()
    r = await client.get("/api/state")
    text = await r.text()
    assert "geheim" not in text and "12345" not in text
    data = await r.json()
    assert data["settings"]["obi_login_set"] is True
    assert data["settings"]["postal_code_set"] is True


async def test_add_update_delete_product(client):
    r = await client.post("/api/products", json={
        "input": "https://www.obi.de/p/8620890/midea-mobile-split-klimaanlage-portasplit",
        "discount_pct": "15", "max_price": "950,00",
    })
    assert r.status == 200
    pid = (await r.json())["id"]
    data = await (await client.get("/api/state")).json()
    p = data["products"][0]
    assert p["article"] == "8620890"
    assert p["search_query"] == "midea mobile split klimaanlage portasplit"
    assert p["discount_pct"] == 15 and p["max_price"] == 950

    r = await client.post("/api/products", json={"input": "8620890"})
    assert r.status == 409

    r = await client.patch(f"/api/products/{pid}", json={"auto_reserve": True, "search_query": "portasplit"})
    assert r.status == 200
    p = (await (await client.get("/api/state")).json())["products"][0]
    assert p["auto_reserve"] == 1 and p["search_query"] == "portasplit"

    assert (await client.delete(f"/api/products/{pid}", json={})).status == 200
    assert (await (await client.get("/api/state")).json())["products"] == []


async def test_invalid_input(client):
    r = await client.post("/api/products", json={"input": "hallo"})
    assert r.status == 400


async def test_shot_path_traversal_blocked(client):
    r = await client.get("/api/reservations/1/shots/..%2F..%2Fetc%2Fpasswd")
    assert r.status == 404


def test_query_from_url():
    assert _query_from_url("https://www.obi.de/p/8620890/midea-mobile-split-klimaanlage-portasplit") == \
        "midea mobile split klimaanlage portasplit"
    assert _query_from_url("8620890") == ""


async def test_state_hides_proxy(tmp_path):
    s = Settings(proxy_url="socks5://nutzer:geheimpw@proxy.example:1080")
    tr = Tracker(s, Storage(tmp_path / "p.db"), FakeClient(), FakeNotifier(), tmp_path)
    c = TestClient(TestServer(create_app(tr)))
    await c.start_server()
    try:
        text = await (await c.get("/api/state")).text()
        assert "geheimpw" not in text and "proxy.example" not in text
        assert '"proxy_set": true' in text
    finally:
        await c.close()


async def test_mutations_require_json(client):
    r = await client.post("/api/check", data="x", headers={"Content-Type": "text/plain"})
    assert r.status == 415
    r = await client.post("/api/check", json={})
    assert r.status == 200


async def test_only_obi_links_accepted(client):
    for bad in ("javascript:alert(1)", "https://evil.example/p/8620890/x", "http://www.obi.de/p/8620890/x"):
        r = await client.post("/api/products", json={"input": bad})
        assert r.status == 400, bad


async def test_security_headers(client):
    r = await client.get("/")
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"


async def test_numbers_are_bounded(client):
    r = await client.post("/api/products", json={"input": "8620890", "discount_pct": "500", "max_price": "nan"})
    assert r.status in (200, 400)
    if r.status == 200:
        p = (await (await client.get("/api/state")).json())["products"][0]
        assert p["discount_pct"] <= 100 and p["max_price"] is None


async def test_bulk_fields(client):
    r = await client.post("/api/products", json={"input": "8620890", "bulk_max_price": "900", "bulk_quantity": "2"})
    pid = (await r.json())["id"]
    p = (await (await client.get("/api/state")).json())["products"][0]
    assert p["bulk_max_price"] == 900 and p["bulk_quantity"] == 2
    r = await client.patch(f"/api/products/{pid}", json={"bulk_quantity": "50", "bulk_max_price": ""})
    p = (await (await client.get("/api/state")).json())["products"][0]
    assert p["bulk_quantity"] == 2 and p["bulk_max_price"] is None   # 50 ungültig -> Standard


async def test_login_test_without_reserver(client):
    r = await client.post("/api/login-test", json={})
    assert r.status == 200 and (await r.json())["result"] == "error"


async def test_real_reservation_needs_login(tmp_path):
    tr = Tracker(Settings(postal_code="12345"), Storage(tmp_path / "r.db"), FakeClient(), FakeNotifier(), tmp_path)
    pid = tr.db.add_product(article="1")
    tr.db.save_status(pid, stores=[{"id": "045", "name": "Süd", "qty": 2, "km": 3}])
    c = TestClient(TestServer(create_app(tr)))
    await c.start_server()
    try:
        r = await c.post(f"/api/products/{pid}/reserve-test", json={"real": True})
        assert r.status == 400 and "OBI-Konto" in (await r.json())["error"]
        tr.s.obi_email, tr.s.obi_password = "a@example.org", "x"
        tr.db.save_status(pid, stores=[{"id": "045", "name": "Süd", "qty": 0, "km": 3}])
        r = await c.post(f"/api/products/{pid}/reserve-test", json={"real": True})
        assert r.status == 400 and "Bestand" in (await r.json())["error"]
    finally:
        await c.close()


async def test_shots_without_folder_and_delete_cleans_up(tmp_path):
    s = Settings(postal_code="12345")
    db = Storage(tmp_path / "w.db")
    tr = Tracker(s, db, FakeClient(), FakeNotifier(), tmp_path)
    pid = db.add_product(article="8620890", search_query="portasplit")
    folder = tmp_path / "reservations" / "20261210-010000_8620890_240"
    folder.mkdir(parents=True)
    (folder / "01-x.png").write_bytes(b"x")
    db.add_reservation(product_id=pid, article="8620890", store_id="240", store_name="M", dry_run=1,
                       result="dry_run_ok", message="", shots_dir=str(folder))
    db.add_reservation(product_id=None, article="-", store_id="-", store_name="Anmeldung", dry_run=1,
                       result="error", message="", shots_dir=None)
    c = TestClient(TestServer(create_app(tr)))
    await c.start_server()
    try:
        rid_none = max(r["id"] for r in db.reservations())
        assert (await c.get(f"/api/reservations/{rid_none}/shots/01-x.png")).status == 404  # kein 500
        assert (await c.delete(f"/api/products/{pid}", json={})).status == 200
        assert not folder.exists()
    finally:
        await c.close()


async def test_loopback_is_not_ingress(monkeypatch):
    from stocktracker.web import INGRESS_IPS
    assert INGRESS_IPS == {"172.30.32.2"}
