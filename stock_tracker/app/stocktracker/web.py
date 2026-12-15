"""Weboberfläche (Home-Assistant-Ingress) und JSON-API."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from aiohttp import web

from . import __version__
import math
import sqlite3

from .adapters.obi import article_from_input, safe_obi_url
from .models import StoreStock
from .tracker import Tracker, effective_price, wanted_quantity

STATIC = Path(__file__).parent / "static"
# Nur der Ingress-Proxy des Supervisors. Bewusst nicht 127.0.0.1: sonst könnte eine Seite im
# eingebauten Browser (DNS-Rebinding) die Oberfläche erreichen.
INGRESS_IPS = {"172.30.32.2"}


CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'"
)


@web.middleware
async def ingress_only(request: web.Request, handler):
    # Unter dem Supervisor nur Zugriffe über Ingress zulassen
    if os.environ.get("SUPERVISOR_TOKEN") and request.remote not in INGRESS_IPS:
        raise web.HTTPForbidden(text="Nur über Home Assistant erreichbar")
    # Ändernde Anfragen nur als JSON: erzwingt bei fremden Seiten einen CORS-Preflight (CSRF-Schutz)
    if request.method in ("POST", "PATCH", "DELETE", "PUT"):
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Nur application/json")
    resp = await handler(request)
    resp.headers.setdefault("Content-Security-Policy", CSP)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


def _query_from_url(text: str) -> str:
    path = urlparse(text).path if "://" in text else text
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3 and parts[0] == "p":
        words = [w for w in parts[2].split("-") if not w.isdigit()]
        return " ".join(words[:6])
    return ""


def _num(value: Any, lo: float = 0.0, hi: float = 1_000_000.0) -> float | None:
    """Zahl aus Eingabe lesen; ungültig, unendlich oder außerhalb [lo, hi] -> None."""
    if value in (None, ""):
        return None
    try:
        num = float(str(value).replace(",", "."))
    except ValueError:
        return None
    if not math.isfinite(num) or not lo <= num <= hi:
        return None
    return num


async def _json(request: web.Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="Ungültiges JSON")
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="JSON-Objekt erwartet")
    return body


def create_app(tracker: Tracker) -> web.Application:
    db = tracker.db
    app = web.Application(middlewares=[ingress_only])

    async def no_icon(_: web.Request) -> web.Response:
        return web.Response(status=204)

    async def index(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    def product_view(p: dict) -> dict:
        st = db.status(p["id"])
        online_w = db.availability_windows(p["id"], "online")
        market_w = db.availability_windows(p["id"], "market")
        closed = [w["minutes"] for w in online_w + market_w if w["minutes"] is not None]
        return {
            **p,
            "status": st,
            "effective_price": effective_price(st.get("price"), p.get("discount_pct")),
            "wanted_quantity": wanted_quantity(p, st.get("price")),
            "windows": {
                "online": online_w[-5:],
                "market": market_w[-5:],
                "count": len(closed),
                "avg_minutes": round(sum(closed) / len(closed), 1) if closed else None,
                "min_minutes": min(closed) if closed else None,
            },
            "blind": tracker.blind(p["id"]),
            "events": db.events(p["id"], limit=8),
        }

    async def state(_: web.Request) -> web.Response:
        return web.json_response({
            "version": __version__,
            "settings": tracker.s.public_dict(),
            "ha_connected": tracker.notifier.connected,
            "next_online": tracker.next_online.isoformat() if tracker.next_online else None,
            "next_market": tracker.next_market.isoformat() if tracker.next_market else None,
            "online_errors": tracker.online_errors,
            "blocked_until": tracker.blocked_until.isoformat() if tracker.is_blocked() else None,
            "block_reason": tracker.block_reason if tracker.is_blocked() else None,
            "market_errors": tracker.market_errors,
            "store_dir": tracker.store_dir.summary(tracker.s.postal_code, tracker.s.radius_km),
            "nationwide": tracker.nationwide_on(),
            "login_ok_at": tracker.login_ok_at.isoformat(timespec="seconds") if tracker.login_ok_at else None,
            "products": [product_view(p) for p in db.products()],
            "events": db.events(limit=15),
            "reservations": db.reservations(limit=10),
        })

    async def add_product(request: web.Request) -> web.Response:
        body = await _json(request)
        raw = str(body.get("input", "")).strip()[:500]
        article = article_from_input(raw)
        if not article:
            return web.json_response({"error": "Bitte OBI-Link oder Artikelnummer eingeben"}, status=400)
        url = None
        if raw.lower().startswith(("http:", "https:", "www.")):
            url = safe_obi_url(raw if raw.lower().startswith("http") else "https://" + raw)
            if url is None:
                return web.json_response({"error": "Nur Links zu https://www.obi.de/ werden akzeptiert"}, status=400)
        query = str(body.get("search_query") or "").strip()[:100] or _query_from_url(raw)
        try:
            pid = db.add_product(
                article=article, search_query=query or None, url=url,
                max_price=_num(body.get("max_price")),
                discount_pct=_num(body.get("discount_pct"), 0, 100) or 0,
                auto_reserve=int(bool(body.get("auto_reserve"))),
                bulk_max_price=_num(body.get("bulk_max_price")),
                bulk_quantity=int(_num(body.get("bulk_quantity"), 1, 5) or 2),
            )
        except sqlite3.IntegrityError:
            return web.json_response({"error": "Produkt ist schon in der Liste"}, status=409)
        db.add_event(pid, "info", "Produkt hinzugefügt", {"article": article})
        tracker.check_now()
        return web.json_response({"id": pid})

    async def update_product(request: web.Request) -> web.Response:
        pid = int(request.match_info["pid"])
        body = await _json(request)
        changes: dict[str, Any] = {}
        for key in ("search_query", "name"):
            if key in body:
                changes[key] = str(body[key]).strip()[:200] or None
        if "max_price" in body:
            changes["max_price"] = _num(body["max_price"])
        if "discount_pct" in body:
            changes["discount_pct"] = _num(body["discount_pct"], 0, 100) or 0
        if "bulk_max_price" in body:
            changes["bulk_max_price"] = _num(body["bulk_max_price"])
        if "bulk_quantity" in body:
            changes["bulk_quantity"] = int(_num(body["bulk_quantity"], 1, 5) or 2)
        for key in ("auto_reserve", "active"):
            if key in body:
                changes[key] = int(bool(body[key]))
        if body.get("reset_reserved"):
            changes["reserved_at"] = None
        db.update_product(pid, **changes)
        return web.json_response({"ok": True})

    async def delete_product(request: web.Request) -> web.Response:
        root = (tracker.data_dir / "reservations").resolve()
        for folder in db.delete_product(int(request.match_info["pid"])):
            path = Path(folder).resolve()
            if path.parent == root and path.is_dir():  # nur Ordner direkt unter reservations/
                shutil.rmtree(path, ignore_errors=True)
        return web.json_response({"ok": True})

    async def check(_: web.Request) -> web.Response:
        tracker.check_now()
        return web.json_response({"ok": True})

    async def notify_test(_: web.Request) -> web.Response:
        ok = await tracker.notifier.push(
            "Stock Tracker Test", "So klingt ein Verfügbarkeits-Alarm.", None,
            critical=True, tag="stock-tracker-test",
        )
        return web.json_response({"ok": ok})

    async def reserve_test(request: web.Request) -> web.Response:
        pid = int(request.match_info["pid"])
        body = await _json(request)
        real = body.get("real") is True
        p = db.product(pid)
        if not p:
            raise web.HTTPNotFound()
        stores = [s for s in db.status(pid).get("stores", [])]
        with_stock = [s for s in stores if s.get("qty", 0) > 0]
        pick = (with_stock or stores)[:1]
        if not pick:
            return web.json_response(
                {"error": "Noch kein Marktbestand bekannt – Postleitzahl gesetzt und Marktbestand an?"},
                status=400,
            )
        s = pick[0]
        store = StoreStock(store_id=s["id"], name=s["name"], quantity=s.get("qty") or 0,
                           distance_km=s.get("km"), price=s.get("price"))
        price = s.get("price") or db.status(pid).get("price")
        if real and not tracker.s.obi_login_set():
            return web.json_response({"error": "Für eine echte Reservierung erst das OBI-Konto eintragen"}, status=400)
        if real and with_stock == []:
            return web.json_response({"error": "Kein Markt mit Bestand im Umkreis"}, status=400)
        result = await tracker.reserve(p, [store], dry_run=not real, quantity=wanted_quantity(p, price))
        return web.json_response(result)

    async def cart_test(request: web.Request) -> web.Response:
        p = db.product(int(request.match_info["pid"]))
        if not p:
            raise web.HTTPNotFound()
        if not tracker.s.obi_login_set():
            return web.json_response({"error": "Erst das OBI-Konto in den Einstellungen eintragen"}, status=400)
        return web.json_response(await tracker.prepare_cart(p, wanted_quantity(p, db.status(p["id"]).get("price"))))

    async def login_test(_: web.Request) -> web.Response:
        return web.json_response(await tracker.login_test())

    async def shots(request: web.Request) -> web.Response:
        res = db.reservation(int(request.match_info["rid"]))
        if not res or not res.get("shots_dir"):
            raise web.HTTPNotFound()
        folder = Path(res["shots_dir"])
        if not folder.resolve().is_relative_to(tracker.data_dir.resolve()):
            raise web.HTTPNotFound()
        files = sorted(f.name for f in folder.glob("*.png")) if folder.exists() else []
        return web.json_response({"files": files})

    async def shot_file(request: web.Request) -> web.FileResponse:
        res = db.reservation(int(request.match_info["rid"]))
        name = request.match_info["name"]
        if not res or not re.fullmatch(r"[\w.-]+\.png", name):
            raise web.HTTPNotFound()
        if not res.get("shots_dir"):
            raise web.HTTPNotFound()
        path = Path(res["shots_dir"]) / name
        root = tracker.data_dir.resolve()
        if not path.resolve().is_relative_to(root) or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    app.router.add_get("/", index)
    app.router.add_get("/favicon.ico", no_icon)
    app.router.add_static("/static", STATIC)
    app.router.add_get("/api/state", state)
    app.router.add_post("/api/products", add_product)
    app.router.add_patch("/api/products/{pid:\\d+}", update_product)
    app.router.add_delete("/api/products/{pid:\\d+}", delete_product)
    app.router.add_post("/api/products/{pid:\\d+}/reserve-test", reserve_test)
    app.router.add_post("/api/check", check)
    app.router.add_post("/api/notify-test", notify_test)
    app.router.add_post("/api/login-test", login_test)
    app.router.add_post("/api/products/{pid:\\d+}/cart-test", cart_test)
    app.router.add_get("/api/reservations/{rid:\\d+}/shots", shots)
    app.router.add_get("/api/reservations/{rid:\\d+}/shots/{name}", shot_file)
    return app
