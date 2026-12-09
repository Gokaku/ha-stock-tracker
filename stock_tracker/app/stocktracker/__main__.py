"""Startpunkt: python -m stocktracker --options /data/options.json --data /data"""
from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

import aiohttp
from aiohttp import web

from .adapters.obi import ObiClient
from .config import Settings
from .notifier import Notifier
from .reserver import Reserver
from .storage import Storage
from .tracker import Tracker
from .web import create_app


async def main(options: Path, data: Path, port: int, no_tracker: bool) -> None:
    settings = Settings.load(options)
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log = logging.getLogger("stocktracker")
    data.mkdir(parents=True, exist_ok=True)
    storage = Storage(data / "stocktracker.db")

    jar = aiohttp.CookieJar()
    connector = None
    if settings.proxy_url:
        from aiohttp_socks import ProxyConnector

        try:
            connector = ProxyConnector.from_url(settings.proxy_url)
        except Exception as err:  # noqa: BLE001
            # Nicht ohne Proxy weiterlaufen (sonst ginge alles über die eigene IP), Passwort nicht loggen
            raise SystemExit(f"Proxy-Angabe ungültig ({type(err).__name__}) – bitte in der Konfiguration prüfen")
        log.info("Abrufe laufen über den eingetragenen Proxy")
    # trust_env: übernimmt HTTP(S)_PROXY aus der Umgebung, falls kein eigener Proxy gesetzt ist
    async with aiohttp.ClientSession(cookie_jar=jar, connector=connector,
                                     trust_env=connector is None) as obi_session, \
            aiohttp.ClientSession() as ha_session:
        tracker = Tracker(
            settings, storage, ObiClient(obi_session), Notifier(ha_session, settings.notify_service),
            data, reserver=Reserver(settings, data),
        )
        runner = web.AppRunner(create_app(tracker))
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()
        log.info("Oberfläche auf Port %s, %s Produkt(e)", port, len(storage.products()))
        if not settings.notify_service:
            log.warning("Kein Notify-Dienst eingetragen – Meldungen nur in Home Assistant")
        if settings.market_stock_enabled and not settings.postal_code:
            log.warning("Marktbestand an, aber keine Postleitzahl eingetragen")
        if no_tracker:
            await asyncio.Event().wait()
        await tracker.run()


def cli() -> None:
    ap = argparse.ArgumentParser(prog="stocktracker")
    ap.add_argument("--options", type=Path, default=Path("/data/options.json"))
    ap.add_argument("--data", type=Path, default=Path("/data"))
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--no-tracker", action="store_true", help="nur Oberfläche (Entwicklung)")
    args = ap.parse_args()
    asyncio.run(main(args.options, args.data, args.port, args.no_tracker))


if __name__ == "__main__":
    cli()
