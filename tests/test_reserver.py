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
CREDS = {"obi_email": "test@example.org", "obi_password": "geheim"}


def shop(variant: str) -> web.Application:
    """Nachbau des OBI-Ablaufs mit den echten Knopftexten aus OBIs Kassen-Code."""
    state = {"store": None, "cart": 1 if variant == "already" else 0, "logged_in": False,
             "foreign": variant == "full-cart"}
    store_names = {"045": "OBI Markt Süd"}

    def html(body: str) -> web.Response:
        return web.Response(content_type="text/html", text=PAGE.format(body))

    async def pdp(_):
        if variant == "redirect":
            raise web.HTTPFound("/p/2/midea-cool")
        pickup = ("" if variant == "no-reserve" else
                  '<label><input type="radio" name="ch" value="pickup" aria-label="Reservieren &amp; Abholen"> Reservieren &amp; Abholen</label>')
        delivery = ('<label><input type="radio" name="ch" value="delivery" disabled aria-label="Lieferung nach Hause"> '
                    'Lieferung nach Hause Derzeit nicht möglich</label>' if variant == "no-delivery" else
                    '<label><input type="radio" name="ch" value="delivery" aria-label="Lieferung nach Hause"> Lieferung nach Hause</label>')
        return html(
            '<button>Alle akzeptieren</button><h1>Midea PortaSplit</h1>'
            f'<form method="post" action="/add"><div role="radiogroup">{delivery}{pickup}</div>'
            '<button type="submit">In den Warenkorb</button></form>')

    async def other(_):
        return html("<h1>Midea PortaSplit Cool</h1><button>In den Warenkorb</button>")

    async def change(request):
        state["store"] = request.query["storeNumber"]
        raise web.HTTPFound(request.query["redirectUrl"])

    async def add(request):
        form = await request.post()
        state["channel"] = form.get("ch", "pickup")
        state["cart"] += 1
        if variant == "foreign-after-add":  # z. B. am Handy gleichzeitig etwas hinzugefügt
            state["foreign"] = True
        raise web.HTTPFound("/p/1/x")

    async def cart(_):
        n = state["cart"]
        foreign = ('<a href="/p/9/fremd">Fremder Artikel</a><form method="post" action="/remove?item=9">'
                   '<button type="submit" aria-label="Entferne aus Warenkorb Fremder Artikel"></button></form>'
                   if state["foreign"] else "")
        reco = '<a href="/p/1/x?preselectedKp=true">Empfehlung</a>'  # wie echt: Empfehlungen tragen ?preselectedKp
        total = n + (1 if state["foreign"] else 0)
        if not total:
            return html(f"<h1>Warenkorb</h1><p>Dein Warenkorb ist leer.</p>{reco}")
        nxt = "/checkout/login" if variant == "login" and not state["logged_in"] else "/checkout/pickup"
        store = "OBI Markt Nord" if variant == "wrong-store" else store_names.get(state["store"], "OBI Markt ?")
        ours = (
            f'<a href="/p/1/x">Midea PortaSplit</a><p>Abholung im</p><p>{store}</p>'
            '<button type="button" aria-label="Produktanzahl reduzieren">-</button>'
            f'<input type="number" aria-label="Produktanzahl" value="{n}" readonly>'
            '<form method="post" action="/plus"><button type="submit" aria-label="Produktanzahl erhöhen">+</button></form>'
            '<form method="post" action="/remove?item=1"><button type="submit" '
            'aria-label="Entferne aus Warenkorb Midea PortaSplit"></button></form>' if n else "")
        return html(
            f'<h1>Warenkorb ({total})</h1><p>{total} Artikel zur {"Lieferung" if state.get("channel") == "delivery" else "Abholung"}</p>'
            f'{ours}{foreign}{reco}'
            f'<a href="/shop">Weiter einkaufen</a> <a href="{nxt}">Weiter zur Reservierung</a>')

    async def plus(_):
        state["cart"] += 1
        raise web.HTTPFound("/buy/cart")

    async def remove(request):
        if request.query.get("item") == "9":
            state["foreign"] = False
            state["foreign_removed"] = True
        else:
            state["cart"] = 0
        raise web.HTTPFound("/buy/cart")

    # Wie obi.de: Formular schickt per Skript an /regi/auth/api/fe/login, 401 bei falschen Daten
    login_js = (
        "document.getElementById('lf').addEventListener('submit',async e=>{e.preventDefault();"
        "const f=new FormData(e.target);"
        "const r=await fetch('/regi/auth/api/fe/login',{method:'POST',headers:{'content-type':'application/json'},"
        "body:JSON.stringify({email:f.get('email'),password:f.get('password')})});"
        "if(r.ok){location.href=(await r.json()).next}else{document.getElementById('err').textContent="
        "r.status===429?'Zu viele Versuche. Bitte warte einen Moment.':"
        "'E-Mail-Adresse oder Passwort ist falsch. Bitte überprüfe deine Eingaben.'}})")
    login_form = ('<h2>Dein OBI.de Login</h2><form id="lf">'
                  '<label for="em">E-Mail-Adresse</label><input id="em" type="email" name="email">'
                  '<label for="pw">Passwort</label><input id="pw" type="password" name="password">'
                  '<button type="submit">Anmelden</button><p id="err"></p></form>'
                  '<p>Mit der Bestätigung schließt du einen Vertrag über die Nutzung der Handelsplattform.</p>'
                  '<p>oder</p><a href="/checkout/pickup">Weiter als Gast</a>'
                  f'<script>{login_js}</script>')

    async def checkout_login(_):
        return html(login_form)

    async def login_page(_):
        # "sticky-login": Anmeldeseite zeigt das Formular auch angemeldet (Gegenprobe darf nicht daran scheitern)
        if state["logged_in"] and variant != "sticky-login":
            return html("<h1>Mein Konto</h1>")
        return html(login_form)

    async def login_api(request):
        data = await request.json()
        state["login_posts"] = state.get("login_posts", 0) + 1
        if variant == "rate-limit":
            return web.json_response({"error": "too many"}, status=429)
        state["logged_in"] = data.get("email") == CREDS["obi_email"] and data.get("password") == CREDS["obi_password"]
        state["guest"] = False
        if not state["logged_in"]:
            return web.json_response({"error": "invalid"}, status=401)
        return web.json_response({"next": "/checkout/pickup" if state["cart"] else "/"})

    async def login_status(_):
        if variant == "no-status-api":
            return web.json_response({}, status=404)
        return web.json_response({"isHeyObiUserLoggedIn": state["logged_in"]})

    async def home(_):
        return html("<h1>Startseite</h1>")

    async def pickup(_):
        if variant == "slow-checkout":  # wie OBI: erst Platzhalter, Knöpfe kommen nach dem Laden
            return html('<div id="c"><div class="skeleton">…</div></div><script>setTimeout(()=>{'
                        'document.getElementById("c").innerHTML=\'<h1>Deine Daten</h1>'
                        '<a href="/checkout/review">Reservierung prüfen</a>\'},5000)</script>')
        if variant == "missing-phone":  # Pflichtfeld leer: Kasse bleibt stehen und zeigt einen Hinweis
            return html('<h1>Deine Daten</h1><input aria-label="Telefon/Mobil"><p id="e"></p>'
                        '<button onclick="document.getElementById(\'e\').textContent='
                        '\'Bitte gib deine Telefonnummer an.\'">Reservierung prüfen</button>')
        return html('<h1>Abholung</h1><p>Du reservierst im Markt</p><a href="/checkout/review">Reservierung prüfen</a>')

    async def review(_):
        submit = "if(document.getElementById('agb').checked){location.href='/done'}"
        final = {
            "payment": '<button>Weiter zu den Zahlarten</button>',
            "mixed": '<button>Jetzt kaufen und reservieren</button>',
            "bare": f'<button onclick="{submit}">Reservieren</button>',
        }.get(variant, f'<button onclick="{submit}">Jetzt reservieren</button>')
        return html(
            '<h1>Reservierung prüfen</h1><input type="checkbox" id="agb"><label for="agb">Ich akzeptiere die AGB</label>'
            '<input type="checkbox" id="nl"><label for="nl">Newsletter mit Angeboten und AGB-Infos abonnieren</label>'
            + final)

    async def done(_):
        state["submitted"] = True
        if variant == "slow-confirm":  # wie live: erst „zusammengestellt“, Bestätigung nach ein paar Sekunden
            return html('<div id="c"><p>Deine Produkte werden zusammengestellt</p></div><script>setTimeout(()=>{'
                        'document.getElementById("c").innerHTML="<h1>Vielen Dank für deine Reservierung!</h1>"},6000)'
                        '</script>')
        if variant in ("no-confirm", "stuck-submit"):
            if variant == "no-confirm":
                state["cart"] = 0
            return html('<p>Deine Produkte werden zusammengestellt</p>')
        return html("<h1>Vielen Dank für deine Reservierung!</h1><p>So geht’s weiter:</p>")

    app = web.Application()
    app.router.add_get("/p/1/x", pdp)
    app.router.add_get("/p/2/midea-cool", other)
    app.router.add_get("/api/disc/store/change", change)
    app.router.add_post("/add", add)
    app.router.add_get("/buy/cart", cart)
    app.router.add_post("/remove", remove)
    app.router.add_post("/plus", plus)
    app.router.add_get("/checkout/login", checkout_login)
    app.router.add_get("/login", login_page)
    app.router.add_post("/regi/auth/api/fe/login", login_api)
    app.router.add_get("/api/pdp/v1/user/is-logged-in", login_status)
    app.router.add_get("/", home)
    app.router.add_get("/checkout/pickup", pickup)
    app.router.add_get("/checkout/review", review)
    app.router.add_get("/done", done)
    app[STATE_KEY] = state
    return app


async def run(tmp_path: Path, variant: str, dry_run: bool, quantity: int = 1,
              settings: Settings | None = None, login_test: bool | str = False, cart: bool = False) -> tuple[dict, dict]:
    from stocktracker.reserver import Reserver

    os.environ["STOCKTRACKER_CHROMIUM"] = CHROMIUM
    app = shop(variant)
    server = TestServer(app)
    await server.start_server()
    try:
        base = str(server.make_url("")).rstrip("/")
        r = Reserver(settings or Settings(), tmp_path, base_url=base)
        if login_test:
            return await r.login_test(keep_shots=login_test != "quiet"), app[STATE_KEY]
        product = {"article": "1", "name": "Midea PortaSplit", "url": f"{base}/p/1/x"}
        if cart:
            return await r.prepare_cart(product, quantity=quantity), app[STATE_KEY]
        res = await r.reserve(product, StoreStock("045", "Süd", 5, 11.8), dry_run=dry_run, quantity=quantity)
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
    res, state = await run(tmp_path, "ok", dry_run=False)
    assert res["result"] == "reserved", res
    assert state["submitted"]
    assert any("Bedingungen bestätigt" in s for s in res["steps"])


async def test_two_pieces(tmp_path):
    res, state = await run(tmp_path, "ok", dry_run=False, quantity=2)
    assert res["result"] == "reserved", res
    assert state["cart"] == 2
    assert "2×" in res["message"]


async def test_payment_step_aborts(tmp_path):
    res, state = await run(tmp_path, "payment", dry_run=False)
    assert res["result"] == "error" and "Bezahlen" in res["message"]
    assert not state.get("submitted")


async def test_mixed_cart_buy_button_aborts(tmp_path):
    res, state = await run(tmp_path, "mixed", dry_run=False)
    assert res["result"] == "error" and "kaufen" in res["message"]
    assert not state.get("submitted")


async def test_cart_with_other_items_aborts_before_adding(tmp_path):
    res, state = await run(tmp_path, "full-cart", dry_run=False)
    assert res["result"] == "error"
    assert "schon 1 Artikel" in res["message"]
    assert state["cart"] == 0 and state["foreign"] and state["store"] is None  # nichts verändert


async def test_redirect_to_other_article_aborts(tmp_path):
    res, state = await run(tmp_path, "redirect", dry_run=False)
    assert res["result"] == "error" and "anderen Artikel" in res["message"]
    assert state["cart"] == 0


async def test_store_without_reserve_option_aborts(tmp_path):
    res, state = await run(tmp_path, "no-reserve", dry_run=False)
    assert res["result"] == "error" and "nicht angeboten" in res["message"]
    assert state["cart"] == 0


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


async def test_login_during_checkout(tmp_path):
    res, state = await run(tmp_path, "login", dry_run=False, settings=Settings(**CREDS))
    assert res["result"] == "reserved", res
    assert state["logged_in"] and "Login" in res["steps"]


async def test_dry_run_without_account_stops_at_login(tmp_path):
    res, state = await run(tmp_path, "login", dry_run=True)
    assert res["result"] == "dry_run_login", res
    assert state["cart"] == 0 and not state.get("submitted")


async def test_real_run_without_account_fails_clearly(tmp_path):
    res, state = await run(tmp_path, "login", dry_run=False)
    assert res["result"] == "error" and "OBI-Konto" in res["message"]
    assert not state.get("submitted")


async def test_login_test(tmp_path):
    res, state = await run(tmp_path, "ok", dry_run=True, settings=Settings(**CREDS), login_test=True)
    assert res["result"] == "login_ok", res
    assert state["logged_in"] and state["cart"] == 0


async def test_login_refresh_keeps_no_photos(tmp_path):
    """Regelmäßiges Auffrischen soll die Fotos echter Reservierungen nicht verdrängen."""
    res, state = await run(tmp_path, "ok", dry_run=True, settings=Settings(**CREDS), login_test="quiet")
    assert res["result"] == "login_ok" and res["shots_dir"] is None, res
    assert not any((tmp_path / "reservations").iterdir())


async def test_login_test_wrong_password(tmp_path):
    bad = Settings(obi_email=CREDS["obi_email"], obi_password="Falsch-Pw-123")
    res, state = await run(tmp_path, "ok", dry_run=True, settings=bad, login_test=True)
    assert res["result"] == "error", res
    assert "Passwort ist falsch" in res["message"] and "RuntimeError" not in res["message"]
    assert state["login_posts"] == 1          # kein zweiter Versuch (Kontosperre vermeiden)


async def test_login_test_rate_limited(tmp_path):
    res, state = await run(tmp_path, "rate-limit", dry_run=True, settings=Settings(**CREDS), login_test=True)
    assert res["result"] == "error" and "Zu viele Anmeldeversuche" in res["message"], res
    assert state["login_posts"] == 1


async def test_login_test_trusts_status_api_not_login_page(tmp_path):
    """Zeigt /login trotz Anmeldung das Formular, entscheidet OBIs Statusabfrage."""
    res, state = await run(tmp_path, "sticky-login", dry_run=True, settings=Settings(**CREDS), login_test=True)
    assert res["result"] == "login_ok", res
    assert "OBI-Anmeldung antwortet mit HTTP 200" in res["steps"]


async def test_login_test_without_status_api(tmp_path):
    res, state = await run(tmp_path, "no-status-api", dry_run=True, settings=Settings(**CREDS), login_test=True)
    assert res["result"] == "login_ok", res


async def test_wrong_password_during_reservation_stops_clearly(tmp_path):
    bad = Settings(obi_email=CREDS["obi_email"], obi_password="Falsch-Pw-123")
    res, state = await run(tmp_path, "login", dry_run=False, settings=bad)
    assert res["result"] == "error" and "Passwort ist falsch" in res["message"], res
    assert not state.get("submitted") and state["login_posts"] == 1


async def test_waits_for_slow_checkout(tmp_path):
    res, state = await run(tmp_path, "slow-checkout", dry_run=True)
    assert res["result"] == "dry_run_ok", res
    assert any(s.startswith("Kasse nach") for s in res["steps"]), res["steps"]


async def test_stuck_checkout_reports_missing_field(tmp_path):
    res, state = await run(tmp_path, "missing-phone", dry_run=True)
    assert res["result"] == "error", res
    assert "Telefonnummer" in res["message"] and "Reservierung prüfen" in res["message"]
    assert state["cart"] == 0 and not state.get("submitted")


# ------------------------------------------------------------------ Online-Warenkorb


async def test_cart_prepare_delivery(tmp_path):
    res, state = await run(tmp_path, "ok", dry_run=False, settings=Settings(**CREDS), cart=True)
    assert res["result"] == "cart_ok", res
    assert state["logged_in"] and state["channel"] == "delivery" and state["cart"] == 1
    assert not state.get("submitted")


async def test_cart_prepare_two_pieces(tmp_path):
    res, state = await run(tmp_path, "ok", dry_run=False, settings=Settings(**CREDS), cart=True, quantity=2)
    assert res["result"] == "cart_ok" and "2×" in res["message"], res
    assert state["cart"] == 2


async def test_cart_prepare_is_idempotent(tmp_path):
    res, state = await run(tmp_path, "already", dry_run=False, settings=Settings(**CREDS), cart=True)
    assert res["result"] == "cart_ok" and "schon" in res["message"]
    assert state["cart"] == 1


async def test_cart_prepare_with_foreign_item_still_adds_ours(tmp_path):
    """Ein anderer Artikel (oder eine Empfehlung mit unserem Link) heißt nicht „liegt schon drin“."""
    res, state = await run(tmp_path, "full-cart", dry_run=False, settings=Settings(**CREDS), cart=True)
    assert res["result"] == "cart_ok" and "schon" not in res["message"], res
    assert state["cart"] == 1 and state["foreign"]


async def test_wrong_store_in_cart_aborts(tmp_path):
    res, state = await run(tmp_path, "wrong-store", dry_run=False, settings=Settings(**CREDS))
    assert res["result"] == "error" and "nicht der Markt" in res["message"], res
    assert not state.get("submitted")
    assert state["cart"] == 0  # eigener Artikel wieder raus, blockiert keinen späteren Versuch


async def test_dry_run_cleanup_never_removes_foreign_items(tmp_path):
    res, state = await run(tmp_path, "foreign-after-add", dry_run=True, settings=Settings(**CREDS))
    assert res["result"] == "error" and "2 Artikel" in res["message"], res
    assert state["cart"] == 0                                   # unserer wieder raus
    assert state["foreign"] and not state.get("foreign_removed")  # fremder bleibt


async def test_error_after_submit_is_unclear(tmp_path, monkeypatch):
    """Nach „Jetzt reservieren“ darf ein Fehler nie „nicht reserviert“ heißen (sonst zweite Reservierung)."""
    import stocktracker.reserver as rs

    async def boom(self, final):
        raise RuntimeError("Seite abgestürzt")
    monkeypatch.setattr(rs._Run, "_wait_for_confirmation", boom)
    res, state = await run(tmp_path, "ok", dry_run=False, settings=Settings(**CREDS))
    assert state.get("submitted") and res["result"] == "unclear", res


async def test_cart_prepare_without_delivery(tmp_path):
    res, state = await run(tmp_path, "no-delivery", dry_run=False, settings=Settings(**CREDS), cart=True)
    assert res["result"] == "error" and "nicht möglich" in res["message"]
    assert state["cart"] == 0


async def test_waits_for_slow_confirmation(tmp_path):
    res, state = await run(tmp_path, "slow-confirm", dry_run=False, settings=Settings(**CREDS))
    assert res["result"] == "reserved", res
    assert any(s.startswith("Bestätigung nach") for s in res["steps"]), res["steps"]


async def test_missing_confirmation_is_unclear(tmp_path, monkeypatch):
    import stocktracker.reserver as rs
    monkeypatch.setattr(rs, "CONFIRM_WAIT_MS", 3000)
    res, state = await run(tmp_path, "no-confirm", dry_run=False, settings=Settings(**CREDS))
    assert res["result"] == "unclear" and state["submitted"], res


async def test_item_left_in_cart_means_not_reserved(tmp_path, monkeypatch):
    """Live gesehen: nach „Jetzt reservieren“ zu früh raus – Artikel lag noch im Warenkorb."""
    import stocktracker.reserver as rs
    monkeypatch.setattr(rs, "CONFIRM_WAIT_MS", 3000)
    res, state = await run(tmp_path, "stuck-submit", dry_run=False, settings=Settings(**CREDS))
    # „unklar“ statt „Fehler“: verhindert eine automatische zweite Reservierung
    assert res["result"] == "unclear" and "noch im Warenkorb" in res["message"], res


# ------------------------------------------------------------------ Warenkorb-Text, Aufräumen


def test_cart_count_from_real_texts():
    from stocktracker.reserver import cart_count
    # wie im echten Warenkorb: Zahl steht links und in der Zusammenfassung
    real = "Warenkorb (1)\nAbholung im OBI Markt Siegburg\n1 Artikel zur Abholung\nZusammenfassung\n1 Artikel zur Abholung\n3,49 €"
    assert cart_count(real) == 1
    assert cart_count("2 Artikel zur Lieferung\nZusammenfassung\n2 Artikel zur Lieferung") == 2
    assert cart_count("1 Artikel zur Abholung\n2 Artikel zur Lieferung") == 3      # gemischter Warenkorb
    # leerer Warenkorb mit Empfehlungen darunter darf nicht als voll gelten
    assert cart_count("Dein Warenkorb ist leer\nUnsere Empfehlungen für dich\nSet mit 5 Artikel") == 0
    assert cart_count("Irgendeine Seite mit 3 Artikel") is None


def test_old_screenshot_runs_are_pruned(tmp_path):
    from stocktracker.reserver import KEEP_SHOT_RUNS, Reserver
    r = Reserver(Settings(), tmp_path)
    for i in range(KEEP_SHOT_RUNS + 5):
        d = r.shots_root / f"20261209-{i:06d}_1_045"
        d.mkdir()
        (d / "01-x.png").write_bytes(b"x")
    r._prune_shots()
    left = sorted(p.name for p in r.shots_root.iterdir())
    assert len(left) == KEEP_SHOT_RUNS and left[0] == "20261209-000005_1_045"


# ------------------------------------------------------------------ Sicherheit


def test_browser_env_has_no_tokens(monkeypatch):
    from stocktracker.reserver import browser_env
    monkeypatch.setenv("SUPERVISOR_TOKEN", "abc")
    monkeypatch.setenv("HOME", "/root")
    env = browser_env()
    assert "SUPERVISOR_TOKEN" not in env and env["HOME"] == "/root" and env["PATH"]


def test_only_obi_hosts_allowed():
    from stocktracker.reserver import allowed_host
    assert allowed_host("www.obi.de", "www.obi.de") and allowed_host("assets.obi.de", "www.obi.de")
    assert allowed_host("127.0.0.1", "127.0.0.1")
    for bad in ("www.googletagmanager.com", "obi.de.evil.com", "evilobi.de", "pay.google.com"):
        assert not allowed_host(bad, "www.obi.de"), bad


def test_shot_folder_cannot_escape(tmp_path):
    from stocktracker.reserver import safe_part
    assert safe_part("x/../../../../tmp/pwn") == "x-tmp-pwn"
    assert safe_part("240") == "240" and safe_part("") == "x"


def test_article_link_is_exact():
    from stocktracker.reserver import article_link
    rx = article_link("2166700")
    assert rx.search("https://www.obi.de/p/2166700/universal-blumenerde")
    assert rx.search("/p/2166700?x=1") and rx.search("/p/2166700")
    assert not rx.search("/p/21667001/andere") and not rx.search("/p/1216670/x")


def test_secrets_are_scrubbed(tmp_path):
    from stocktracker.reserver import Reserver, _Run
    r = Reserver(Settings(**CREDS), tmp_path)
    run_ = _Run(r, {"article": "1"}, StoreStock("045", "Süd", 1), True, tmp_path)
    res = run_.scrub({"message": "Fehler bei test@example.org mit geheim", "steps": ["geheim"]})
    assert "test@example.org" not in res["message"] and "geheim" not in res["message"]
    assert res["steps"] == ["***"]


def test_login_runs_do_not_push_out_reservation_photos(tmp_path):
    from stocktracker.reserver import KEEP_LOGIN_RUNS, KEEP_SHOT_RUNS, Reserver
    r = Reserver(Settings(), tmp_path)
    for i in range(KEEP_SHOT_RUNS):
        (r.shots_root / f"20261201-{i:06d}_8620890_240").mkdir()
    for i in range(KEEP_LOGIN_RUNS + 3):
        (r.shots_root / f"20261202-{i:06d}_login_-").mkdir()
    r._prune_shots()
    names = [d.name for d in r.shots_root.iterdir()]
    assert len([n for n in names if "_login_" not in n]) == KEEP_SHOT_RUNS
    assert len([n for n in names if "_login_" in n]) == KEEP_LOGIN_RUNS


def test_credentials_scrubbed_in_any_case(tmp_path):
    from stocktracker.reserver import Reserver, _Run
    r = Reserver(Settings(obi_email="a@example.org", obi_password="pw-1234"), tmp_path)
    run = _Run(r, {"article": "1"}, StoreStock("1", "x", 0), True, tmp_path)
    assert run.scrub_text("Konto A@Example.ORG / PW-1234 unbekannt") == "Konto *** / *** unbekannt"
