"""Automatische Reservierung („Reservieren & Abholen“) mit einem echten Browser.

Ablauf (best effort, über sichtbare Texte statt fester CSS-Klassen):

1. Produktseite öffnen, Cookie-Banner bestätigen.
2. Markt setzen (``/api/disc/store/change?storeNumber=…``, so macht es OBI selbst).
3. Kanal „Reservieren & Abholen“ wählen, „In den Warenkorb“.
4. Warenkorb → Reservierung durchklicken, bei Bedarf einloggen.
5. Letzter Klick („Jetzt reservieren“ o. Ä.) – im Testlauf wird hier angehalten.

Leitplanken:
* nur der eine Artikel, Menge 1, nur der übergebene Markt
* bricht ab, sobald etwas nach Bezahlen aussieht („zahlungspflichtig“, „kaufen“ …)
* bricht ab, wenn der Warenkorb mehr als einen Artikel enthält
* jeder Schritt wird als Bildschirmfoto gespeichert
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .adapters.obi import BASE_URL, USER_AGENT, product_url
from .config import Settings, playwright_proxy
from .models import StoreStock

_LOG = logging.getLogger(__name__)

COOKIE_ACCEPT = re.compile(r"^(alle akzeptieren|alles akzeptieren|akzeptieren|alle cookies akzeptieren|zustimmen)$", re.I)
CHANNEL_RESERVE = re.compile(r"reservieren\s*(&|und)\s*(im markt\s*)?abholen", re.I)
ADD_TO_CART = re.compile(r"in den warenkorb", re.I)
# Im Bestellablauf ist ein nacktes „Reservieren“ der Absende-Knopf -> immer als letzter Schritt behandeln,
# sonst würde ein Testlauf ihn als „weiter“ anklicken und echt reservieren.
FINAL_RESERVE = re.compile(
    r"(^\s*reservieren\s*$|(jetzt|verbindlich|kostenlos|kostenfrei)\s+reservieren"
    r"|reservierung\s+(absenden|abschicken|abschließen|bestätigen|abschliessen))",
    re.I,
)
NEXT_STEP = re.compile(r"^\s*(weiter|weiter zur reservierung|zur reservierung|zur kasse|weiter zur kasse)\s*$", re.I)
FORBIDDEN = re.compile(r"(zahlungspflichtig|\bkaufen\b|\bjetzt bezahlen\b|\bbezahlen\b|bestellung abschicken|kostenpflichtig)", re.I)
CONFIRMATION = re.compile(
    r"(reservierung.{0,60}(bestätigt|eingegangen|erfolgreich)|vielen dank für deine reservierung)",
    re.I | re.S,
)
CONSENT_LABEL = re.compile(r"(agb|geschäftsbedingungen|reservierungsbedingungen|datenschutz)", re.I)
CONSENT_SKIP = re.compile(r"(newsletter|werbung|marketing|angebote|e-mail-informationen|kundenkonto anlegen|zahlungspflichtig)", re.I)
CART_REMOVE = re.compile(r"^\s*(entfernen|löschen|artikel entfernen|aus dem warenkorb entfernen)\s*$", re.I)
CART_COUNT = re.compile(r"(\d+)\s+Artikel", re.I)


class Reserver:
    def __init__(self, settings: Settings, data_dir: Path, base_url: str = BASE_URL):
        self.s = settings
        self.base_url = base_url.rstrip("/")
        self.profile_dir = data_dir / "browser-profile"
        self.shots_root = data_dir / "reservations"
        self.shots_root.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self.chromium = os.environ.get("STOCKTRACKER_CHROMIUM") or None

    async def reserve(self, product: dict[str, Any], store: StoreStock, dry_run: bool = True) -> dict[str, Any]:
        async with self._lock:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            shots = self.shots_root / f"{ts}_{product['article']}_{store.store_id}"
            shots.mkdir(parents=True, exist_ok=True)
            run = _Run(self, product, store, dry_run, shots)
            try:
                return await asyncio.wait_for(run.execute(), timeout=180)
            except asyncio.TimeoutError:
                await run.shot("zeitlimit")
                return run.result("error", "Zeitlimit (3 Min.) überschritten")
            except Exception as err:  # noqa: BLE001
                _LOG.exception("Reservierung fehlgeschlagen")
                await run.shot("fehler")
                return run.result("error", f"{type(err).__name__}: {err}")
            finally:
                await run.close()


class _Run:
    def __init__(self, owner: Reserver, product: dict, store: StoreStock, dry_run: bool, shots: Path):
        self.o = owner
        self.p = product
        self.store = store
        self.dry_run = dry_run
        self.shots = shots
        self.n = 0
        self.ctx: Any = None
        self.page: Any = None
        self._pw: Any = None
        self.log: list[str] = []

    def result(self, result: str, message: str) -> dict[str, Any]:
        return {"result": result, "message": message, "shots_dir": str(self.shots), "steps": self.log}

    async def shot(self, label: str) -> None:
        if self.page is None:
            return
        self.n += 1
        try:
            await self.page.screenshot(path=str(self.shots / f"{self.n:02d}-{label}.png"), full_page=False)
        except Exception:  # noqa: BLE001
            pass

    def step(self, text: str) -> None:
        _LOG.info("Reservierung: %s", text)
        self.log.append(text)

    async def close(self) -> None:
        try:
            if self.ctx is not None:
                await self.ctx.close()
        finally:
            if self._pw is not None:
                await self._pw.stop()

    # ------------------------------------------------------------------ Hilfen
    async def _click_first(self, pattern: re.Pattern, roles=("button", "link", "radio", "tab")) -> bool:
        for role in roles:
            loc = self.page.get_by_role(role, name=pattern)
            count = await loc.count()
            for i in range(count):
                el = loc.nth(i)
                if await el.is_visible() and await el.is_enabled():
                    await el.click()
                    return True
        text_loc = self.page.get_by_text(pattern)
        for i in range(await text_loc.count()):
            el = text_loc.nth(i)
            if await el.is_visible():
                await el.click()
                return True
        return False

    async def _visible_texts(self) -> str:
        try:
            return await self.page.inner_text("body", timeout=5000)
        except Exception:  # noqa: BLE001
            return ""

    async def _accept_cookies(self) -> None:
        for _ in range(2):
            if await self._click_first(COOKIE_ACCEPT, roles=("button",)):
                self.step("Cookie-Banner bestätigt")
                await self.page.wait_for_timeout(800)
                return
            await self.page.wait_for_timeout(1000)

    async def _login_if_needed(self) -> bool:
        pw = self.page.locator('input[type="password"]')
        if not await pw.count() or not await pw.first.is_visible():
            return False
        if not (self.o.s.obi_email and self.o.s.obi_password):
            raise RuntimeError("Login nötig, aber kein OBI-Konto in den Einstellungen hinterlegt")
        self.step("Login")
        email = self.page.locator('input[type="email"], input[name*="mail" i], input[autocomplete="username"]')
        await email.first.fill(self.o.s.obi_email)
        await pw.first.fill(self.o.s.obi_password)
        await self.shot("login-ausgefuellt")
        if not await self._click_first(re.compile(r"^(anmelden|einloggen|login|weiter)$", re.I), roles=("button",)):
            await pw.first.press("Enter")
        await self.page.wait_for_load_state("domcontentloaded")
        await self.page.wait_for_timeout(2500)
        await self.shot("nach-login")
        if await self.page.locator('input[type="password"]').first.is_visible():
            raise RuntimeError("Login fehlgeschlagen (Passwort/Captcha?)")
        return True

    async def _check_consents(self) -> None:
        boxes = self.page.get_by_role("checkbox")
        for i in range(await boxes.count()):
            box = boxes.nth(i)
            try:
                if not await box.is_visible() or await box.is_checked():
                    continue
                label = (await box.get_attribute("aria-label")) or ""
                box_id = await box.get_attribute("id")
                if box_id:
                    lab = self.page.locator(f'label[for="{box_id}"]')
                    if await lab.count():
                        label += " " + await lab.first.inner_text()
                if CONSENT_LABEL.search(label) and not CONSENT_SKIP.search(label):
                    await box.check()
                    self.step(f"Bedingungen bestätigt: {label.strip()[:60]}")
            except Exception:  # noqa: BLE001
                continue

    async def _remove_from_cart(self) -> None:
        """Nach dem Testlauf den Artikel wieder entfernen (best effort).

        Vorher wurde geprüft, dass der Warenkorb nur unseren Artikel enthält; sonst bliebe er
        liegen und der nächste echte Lauf bräche mit „2 Artikel“ ab.
        """
        try:
            await self.page.goto(f"{self.o.base_url}/cart", wait_until="domcontentloaded")
            await self.page.wait_for_timeout(1500)
            for _ in range(3):
                buttons = self.page.get_by_role("button", name=CART_REMOVE)
                if not await buttons.count() or not await buttons.first.is_visible():
                    break
                await buttons.first.click()
                await self.page.wait_for_load_state("domcontentloaded")
                await self.page.wait_for_timeout(1500)
            body = await self._visible_texts()
            m = CART_COUNT.search(body)
            if m and int(m.group(1)) > 0:
                self.step("Hinweis: Artikel konnte nicht aus dem Warenkorb entfernt werden – bitte selbst leeren")
            else:
                self.step("Warenkorb nach dem Testlauf geleert")
            await self.shot("warenkorb-geleert")
        except Exception as err:  # noqa: BLE001
            self.step(f"Hinweis: Warenkorb nicht geleert ({type(err).__name__})")

    def _proxy(self) -> dict | None:
        if not self.o.s.proxy_url:
            return None
        proxy = playwright_proxy(self.o.s.proxy_url)
        if proxy is None:
            self.step("Hinweis: Proxy für den Browser nicht nutzbar (SOCKS mit Login) – Reservierung läuft direkt")
        return proxy

    # ------------------------------------------------------------------ Ablauf
    async def execute(self) -> dict[str, Any]:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self.ctx = await self._pw.chromium.launch_persistent_context(
            str(self.o.profile_dir),
            headless=True,
            executable_path=self.o.chromium,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
            locale="de-DE",
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 900},
            proxy=self._proxy(),
        )
        self.page = self.ctx.pages[0] if self.ctx.pages else await self.ctx.new_page()
        self.page.set_default_timeout(15000)
        url = self.p.get("url") or product_url(self.p["article"])

        # 1. Produktseite
        self.step(f"Produktseite öffnen ({self.p['article']})")
        resp = await self.page.goto(url, wait_until="domcontentloaded")
        if resp is not None and resp.status in (404, 410, 503):
            await self.shot("produktseite-offline")
            return self.result("error", f"Produktseite offline (HTTP {resp.status})")
        await self._accept_cookies()
        await self.shot("produktseite")

        # 2. Markt setzen
        self.step(f"Markt setzen: {self.store.name} ({self.store.store_id})")
        change = (
            f"{self.o.base_url}/api/disc/store/change?storeNumber={self.store.store_id}"
            f"&redirectUrl={quote(url, safe='')}"
        )
        await self.page.goto(change, wait_until="domcontentloaded")
        await self.page.wait_for_timeout(1500)
        await self._accept_cookies()
        await self.shot("markt-gesetzt")

        # 3. Reservieren & Abholen + Warenkorb
        if await self._click_first(CHANNEL_RESERVE, roles=("radio", "button", "tab")):
            self.step("Kanal „Reservieren & Abholen“ gewählt")
            await self.page.wait_for_timeout(1000)
        await self.shot("kanal")
        if not await self._click_first(ADD_TO_CART, roles=("button",)):
            return self.result("error", "Knopf „In den Warenkorb“ nicht gefunden")
        self.step("In den Warenkorb gelegt")
        await self.page.wait_for_timeout(2500)
        await self.shot("warenkorb-overlay")

        # 4. Warenkorb prüfen
        await self.page.goto(f"{self.o.base_url}/cart", wait_until="domcontentloaded")
        await self.page.wait_for_timeout(2000)
        await self._accept_cookies()
        await self.shot("warenkorb")
        body = await self._visible_texts()
        m = CART_COUNT.search(body)
        if m and int(m.group(1)) > 1:
            return self.result("error", f"Warenkorb enthält {m.group(1)} Artikel – abgebrochen, bitte leeren")
        name = (self.p.get("name") or "")[:25]
        if name and name.lower() not in body.lower():
            self.step("Hinweis: Produktname im Warenkorb nicht gefunden")

        # 5. Durch die Reservierung klicken
        for attempt in range(8):
            await self._login_if_needed()
            await self._check_consents()

            final = self.page.get_by_role("button", name=FINAL_RESERVE)
            if await final.count() and await final.first.is_visible():
                await self.shot("letzter-schritt")
                if self.dry_run:
                    self.step("Testlauf: vor dem letzten Klick angehalten")
                    await self._remove_from_cart()
                    return self.result("dry_run_ok", f"Testlauf bis zum letzten Klick ({self.store.name})")
                self.step("Letzter Klick: Reservierung absenden")
                await final.first.click()
                await self.page.wait_for_load_state("domcontentloaded")
                await self.page.wait_for_timeout(3000)
                await self.shot("abgesendet")
                body = await self._visible_texts()
                if CONFIRMATION.search(body):
                    return self.result("reserved", f"Reserviert in {self.store.name}")
                return self.result("unclear", "Abgesendet, aber keine Bestätigung erkannt – bitte im Konto prüfen")

            # Sicherheitsstopp: sieht nach Bezahlen aus?
            buttons = self.page.get_by_role("button", name=FORBIDDEN)
            for i in range(await buttons.count()):
                if await buttons.nth(i).is_visible():
                    label = (await buttons.nth(i).inner_text()).strip()
                    await self.shot("stopp-zahlung")
                    return self.result("error", f"Abbruch: Schritt „{label}“ sieht nach Bezahlen aus")

            if not await self._click_first(NEXT_STEP, roles=("button", "link")):
                await self.shot(f"kein-weiter-{attempt}")
                return self.result("error", "Nächster Schritt nicht gefunden")
            self.step(f"Weiter (Schritt {attempt + 1})")
            await self.page.wait_for_load_state("domcontentloaded")
            await self.page.wait_for_timeout(2000)
            await self.shot(f"schritt-{attempt + 1}")

        return self.result("error", "Zu viele Schritte – abgebrochen")
