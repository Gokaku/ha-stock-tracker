"""Reservierungs-Mechanik gegen einen nachgebauten Mini-Shop (kein Zugriff auf OBI).

Läuft nur, wenn Playwright und ein Chromium vorhanden sind
(STOCKTRACKER_CHROMIUM oder /opt/pw-browsers/chromium).
"""
import os
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from stocktracker.config import Settings
from stocktracker.models import StoreStock

CHROMIUM = os.environ.get("STOCKTRACKER_CHROMIUM") or "/opt/pw-browsers/chromium"
pytest.importorskip("playwright")
if not Path(CHROMIUM).exists():
    pytest.skip("kein Chromium vorhanden", allow_module_level=True)

STATE_KEY = web.AppKey("state", dict)
PAGE = """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><title>t</title></head><body>{}</body></html>"""


def shop(variant: str) -> web.Application:
    state = {"store": None, "cart": 0}

    async def pdp(_):
        return web.Response(content_type="text/html", text=PAGE.format(
            '<button>Alle akzeptieren</button><h1>Midea PortaSplit</h1>'
            '<div role="radiogroup"><label><input type="radio" name="ch"> Lieferung</label>'
            '<label><input type="radio" name="ch" aria-label="Reservieren &amp; Abholen"> Reservieren &amp; Abholen</label></div>'
            '<form method="post" action="/add"><button type="submit">In den Warenkorb</button></form>'))

    async def change(request):
        state["store"] = request.query["storeNumber"]
        raise web.HTTPFound(request.query["redirectUrl"])

    async def add(_):
        state["cart"] += 1
        raise web.HTTPFound("/p/1/x")

    async def cart(_):
        n = state["cart"] + (1 if variant == "full-cart" else 0)
        remove = '<form method="post" action="/remove"><button type="submit">Entfernen</button></form>' if n else ""
        return web.Response(content_type="text/html", text=PAGE.format(
            f'<h1>Warenkorb</h1><p>{n} Artikel</p><p>Midea PortaSplit – Markt {state["store"]}</p>{remove}'
            '<a href="/shop">Weiter einkaufen</a> <a href="/checkout">Zur Reservierung</a>'))

    async def remove(_):
        state["cart"] = max(0, state["cart"] - 1)
        raise web.HTTPFound("/cart")

    async def checkout(_):
        submit = "if(document.getElementById('agb').checked){location.href='/done'}"
        if variant == "payment":
            final = '<button>Zahlungspflichtig bestellen</button>'
        elif variant == "bare":
            final = f'<button onclick="{submit}">Reservieren</button>'
        else:
            final = f'<button onclick="{submit}">Jetzt reservieren</button>'
        return web.Response(content_type="text/html", text=PAGE.format(
            '<h1>Deine Reservierung</h1><input type="checkbox" id="agb"><label for="agb">Ich akzeptiere die AGB</label>'
            '<input type="checkbox" id="nl"><label for="nl">Newsletter mit Angeboten und AGB-Infos abonnieren</label>'
            + final))

    async def done(request):
        state["submitted"] = True
        return web.Response(content_type="text/html", text=PAGE.format(
            "<h1>Vielen Dank für deine Reservierung!</h1><p>Deine Reservierung ist eingegangen.</p>"))

    app = web.Application()
    app.router.add_get("/p/1/x", pdp)
    app.router.add_get("/api/disc/store/change", change)
    app.router.add_post("/add", add)
    app.router.add_get("/cart", cart)
    app.router.add_post("/remove", remove)
    app.router.add_get("/checkout", checkout)
    app.router.add_get("/done", done)
    app[STATE_KEY] = state
    return app


async def run(tmp_path: Path, variant: str, dry_run: bool) -> tuple[dict, dict]:
    from stocktracker.reserver import Reserver

    os.environ["STOCKTRACKER_CHROMIUM"] = CHROMIUM
    app = shop(variant)
    server = TestServer(app)
    await server.start_server()
    try:
        base = str(server.make_url("")).rstrip("/")
        r = Reserver(Settings(), tmp_path, base_url=base)
        product = {"article": "1", "name": "Midea PortaSplit", "url": f"{base}/p/1/x"}
        res = await r.reserve(product, StoreStock("045", "Süd", 2, 11.8), dry_run=dry_run)
        return res, app[STATE_KEY]
    finally:
        await server.close()


async def test_dry_run_stops_before_last_click(tmp_path):
    res, state = await run(tmp_path, "ok", dry_run=True)
    assert res["result"] == "dry_run_ok", res
    assert state["store"] == "045"
    assert state["cart"] == 0, "Testlauf muss den Artikel wieder entfernen"
    assert not state.get("submitted")
    assert any(f.name.endswith("letzter-schritt.png") for f in Path(res["shots_dir"]).iterdir())


async def test_real_run_reserves(tmp_path):
    res, _ = await run(tmp_path, "ok", dry_run=False)
    assert res["result"] == "reserved", res
    assert any("Bedingungen bestätigt" in s for s in res["steps"])


async def test_payment_step_aborts(tmp_path):
    res, _ = await run(tmp_path, "payment", dry_run=False)
    assert res["result"] == "error"
    assert "Bezahlen" in res["message"]


async def test_cart_with_other_items_aborts(tmp_path):
    res, _ = await run(tmp_path, "full-cart", dry_run=False)
    assert res["result"] == "error"
    assert "Warenkorb enthält 2 Artikel" in res["message"]


async def test_dry_run_never_clicks_bare_reservieren(tmp_path):
    res, state = await run(tmp_path, "bare", dry_run=True)
    assert res["result"] == "dry_run_ok", res
    assert not state.get("submitted")


async def test_bare_reservieren_is_final_button(tmp_path):
    res, state = await run(tmp_path, "bare", dry_run=False)
    assert res["result"] == "reserved", res
    assert state.get("submitted")


async def test_newsletter_checkbox_not_ticked(tmp_path):
    res, _ = await run(tmp_path, "ok", dry_run=False)
    ticked = [s for s in res["steps"] if "Bedingungen bestätigt" in s]
    assert len(ticked) == 1 and "Newsletter" not in ticked[0]
