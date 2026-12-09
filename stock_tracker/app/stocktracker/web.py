"""Weboberfläche (Home-Assistant-Ingress) und JSON-API."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from aiohttp import web

from . import __version__
from .adapters.obi import article_from_input
from .models import StoreStock
from .tracker import Tracker, effective_price

STATIC = Path(__file__).parent / "static"
INGRESS_IPS = {"172.30.32.2", "127.0.0.1", "::1"}


@web.middleware
async def ingress_only(request: web.Request, handler):
    # Unter dem Supervisor nur Zugriffe über Ingress zulassen
    if os.environ.get("SUPERVISOR_TOKEN") and request.remote not in INGRESS_IPS:
        raise web.HTTPForbidden(text="Nur über Home Assistant erreichbar")
    return await handler(request)


def _query_from_url(text: str) -> str:
    path = urlparse(text).path if "://" in text else text
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3 and parts[0] == "p":
        words = [w for w in parts[2].split("-") if not w.isdigit()]
        return " ".join(words[:6])
    return ""


def _num(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


def create_app(tracker: Tracker) -> web.Application:
    db = tracker.db
    app = web.Application(middlewares=[ingress_only])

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
            "products": [product_view(p) for p in db.products()],
            "events": db.events(limit=15),
            "reservations": db.reservations(limit=10),
        })

    async def add_product(request: web.Request) -> web.Response:
        body = await request.json()
        raw = str(body.get("input", "")).strip()
        article = article_from_input(raw)
        if not article:
            return web.json_response({"error": "Bitte OBI-Link oder Artikelnummer eingeben"}, status=400)
        query = str(body.get("search_query") or "").strip() or _query_from_url(raw)
        url = raw if raw.startswith("http") else None
        try:
            pid = db.add_product(
                article=article, search_query=query or None, url=url,
                max_price=_num(body.get("max_price")),
                discount_pct=_num(body.get("discount_pct")) or 0,
                auto_reserve=int(bool(body.get("auto_reserve"))),
            )
        except Exception:  # noqa: BLE001 – UNIQUE-Verletzung
            return web.json_response({"error": "Produkt ist schon in der Liste"}, status=409)
        db.add_event(pid, "info", "Produkt hinzugefügt", {"article": article})
        tracker.check_now()
        return web.json_response({"id": pid})

    async def update_product(request: web.Request) -> web.Response:
        pid = int(request.match_info["pid"])
        body = await request.json()
        changes: dict[str, Any] = {}
        for key in ("search_query", "name"):
            if key in body:
                changes[key] = str(body[key]).strip() or None
        for key in ("max_price", "discount_pct"):
            if key in body:
                changes[key] = _num(body[key]) if key == "max_price" else (_num(body[key]) or 0)
        for key in ("auto_reserve", "active"):
            if key in body:
                changes[key] = int(bool(body[key]))
        if body.get("reset_reserved"):
            changes["reserved_at"] = None
        db.update_product(pid, **changes)
        return web.json_response({"ok": True})

    async def delete_product(request: web.Request) -> web.Response:
        db.delete_product(int(request.match_info["pid"]))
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
        store = StoreStock(store_id=s["id"], name=s["name"], quantity=s.get("qty", 0), distance_km=s.get("km"))
        result = await tracker.reserve(p, [store], dry_run=True)
        return web.json_response(result)

    async def shots(request: web.Request) -> web.Response:
        res = db.reservation(int(request.match_info["rid"]))
        if not res or not res.get("shots_dir"):
            raise web.HTTPNotFound()
        folder = Path(res["shots_dir"])
        files = sorted(f.name for f in folder.glob("*.png")) if folder.exists() else []
        return web.json_response({"files": files})

    async def shot_file(request: web.Request) -> web.FileResponse:
        res = db.reservation(int(request.match_info["rid"]))
        name = request.match_info["name"]
        if not res or not re.fullmatch(r"[\w.-]+\.png", name):
            raise web.HTTPNotFound()
        path = Path(res["shots_dir"]) / name
        if not path.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    app.router.add_get("/", index)
    app.router.add_static("/static", STATIC)
    app.router.add_get("/api/state", state)
    app.router.add_post("/api/products", add_product)
    app.router.add_patch("/api/products/{pid:\\d+}", update_product)
    app.router.add_delete("/api/products/{pid:\\d+}", delete_product)
    app.router.add_post("/api/products/{pid:\\d+}/reserve-test", reserve_test)
    app.router.add_post("/api/check", check)
    app.router.add_post("/api/notify-test", notify_test)
    app.router.add_get("/api/reservations/{rid:\\d+}/shots", shots)
    app.router.add_get("/api/reservations/{rid:\\d+}/shots/{name}", shot_file)
    return app
