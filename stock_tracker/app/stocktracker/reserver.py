"""Automatische Reservierung („Reservieren & Abholen“) mit einem echten Browser.

Ablauf (best effort, über sichtbare Texte statt fester CSS-Klassen):

1. Produktseite öffnen, Cookie-Banner bestätigen.
2. Markt setzen (``/api/disc/store/change?storeNumber=…``, so macht es OBI selbst).
3. Kanal „Reservieren & Abholen“ wählen, „In den Warenkorb“.
4. Warenkorb → Reservierung durchklicken, bei Bedarf einloggen.
5. Letzter Klick („Jetzt reservieren“ o. Ä.) – im Testlauf wird hier angehalten.

Leitplanken:
* nur der eine Artikel, gewünschte Menge (höchstens 5), nur der übergebene Markt
* Warenkorb muss vorher leer sein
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
CHANNEL_DELIVERY = re.compile(r"lieferung nach hause", re.I)
DELIVERY_UNAVAILABLE = re.compile(r"lieferung nach hause\s*(derzeit\s+)?nicht möglich", re.I)
CHANNEL_RESERVE = re.compile(r"reservieren\s*(&|und)\s*(im markt\s*)?abholen", re.I)
ADD_TO_CART = re.compile(r"in den warenkorb", re.I)
# Im Bestellablauf ist ein nacktes „Reservieren“ der Absende-Knopf -> immer als letzter Schritt behandeln,
# sonst würde ein Testlauf ihn als „weiter“ anklicken und echt reservieren.
FINAL_RESERVE = re.compile(
    r"(^\s*reservieren\s*$|(jetzt|verbindlich|kostenlos|kostenfrei)\s+reservieren"
    r"|reservierung\s+(absenden|abschicken|abschließen|bestätigen|abschliessen))",
    re.I,
)
# Knopftexte aus OBIs Kassen-Code (Dezember 2026): forwardToReserve, forwardToCheckReservation,
# forwardToPickup, forwardToLastStep. Absenden: reserveNow „Jetzt reservieren“.
NEXT_STEP = re.compile(
    r"^\s*(weiter|weiter zur reservierung|zur reservierung|reservierung prüfen|weiter zur abholung"
    r"|weiter zum letzten schritt)\s*$",
    re.I,
)
# Alles, was nach Bezahlen oder Lieferung aussieht: „Jetzt kaufen und reservieren“ (gemischter Warenkorb),
# „Jetzt sicher zur Kasse“, „Weiter zu den Zahlarten“ …
FORBIDDEN = re.compile(
    r"(zahlungspflichtig|\bkaufen\b|\bjetzt bezahlen\b|\bbezahlen\b|bestellung abschicken|kostenpflichtig"
    r"|zur kasse|zahlart|zahlungsart)",
    re.I,
)
# Echt im Warenkorb: Knopf „Produktanzahl erhöhen“, Eingabefeld „Produktanzahl“
QTY_INCREASE = re.compile(r"(produktanzahl erhöhen|menge erhöhen|anzahl erhöhen)", re.I)
QTY_DECREASE = re.compile(r"(produktanzahl reduzieren|menge verringern|anzahl reduzieren)", re.I)
QTY_INPUT = re.compile(r"^(produktanzahl|menge|anzahl)$", re.I)
CART_PATH = "/buy/cart"  # /cart leitet dorthin um
CONFIRMATION = re.compile(
    r"(reservierung.{0,60}(bestätigt|eingegangen|erfolgreich)|vielen dank für deine reservierung"
    r"|reservierungsnummer)",
    re.I | re.S,
)
CONSENT_LABEL = re.compile(r"(agb|geschäftsbedingungen|reservierungsbedingungen|datenschutz)", re.I)
CONSENT_SKIP = re.compile(r"(newsletter|werbung|marketing|angebote|e-mail-informationen|kundenkonto anlegen|zahlungspflichtig)", re.I)
# Echt (Dez. 2026): aria-label „Entferne aus Warenkorb <Artikelname>“, data-ui-name="position-delete-button"
CART_REMOVE = re.compile(r"^\s*(entfernen|löschen|artikel entfernen|aus dem warenkorb entfernen|entferne aus warenkorb\b.*)\s*$", re.I)
# Echt: „1 Artikel zur Abholung“ / „2 Artikel zur Lieferung“ (zählt Stück; steht auch in der Zusammenfassung)
CART_COUNT = re.compile(r"(\d+)\s+Artikel\s+zur\s+(Abholung|Lieferung)", re.I)
CART_EMPTY = re.compile(r"warenkorb ist (noch )?leer", re.I)
KEEP_SHOT_RUNS = 40  # ältere Bildschirmfoto-Ordner werden gelöscht (Speicher auf dem Pi)
# Hinweise der Kasse, wenn ein Pflichtfeld fehlt (z. B. Telefonnummer im Konto nicht hinterlegt)
CHECKOUT_ERROR = re.compile(
    r"[^\n]*(bitte (gib|wähle|fülle|trage|überprüfe)|pflichtfeld|ist erforderlich|ungültig|fehlt)[^\n]*", re.I)
CONFIRM_WAIT_MS = 45000  # nach „Jetzt reservieren“ lädt OBI die Bestätigung erst nach einer Weile
CHECKOUT_WAIT_MS = 30000  # OBIs Kasse zeigt erst Platzhalter; auf dem Pi dauert das Laden länger


def cart_count(body: str) -> int | None:
    """Stück im Warenkorb aus dem Seitentext. „leer“ hat Vorrang (darunter stehen Empfehlungen)."""
    if CART_EMPTY.search(body):
        return 0
    per_channel: dict[str, int] = {}
    for m in CART_COUNT.finditer(body):  # je Kanal das Maximum (Zahl steht mehrfach auf der Seite)
        ch = m.group(2).lower()
        per_channel[ch] = max(per_channel.get(ch, 0), int(m.group(1)))
    return sum(per_channel.values()) if per_channel else None


class LoginRequired(Exception):
    """OBI verlangt eine Anmeldung, aber in den Einstellungen ist kein Konto hinterlegt."""


class LoginFailed(Exception):
    """OBI hat die Anmeldung abgelehnt (Meldung ist für Menschen lesbar)."""


# Anmeldung: so macht es obi.de selbst (live geprüft, Dez. 2026)
LOGIN_API = "/regi/auth/api/fe/login"           # POST; falsche Daten -> HTTP 401
LOGIN_STATUS_API = "/api/pdp/v1/user/is-logged-in"  # {"isHeyObiUserLoggedIn": true/false}
LOGIN_ERROR = re.compile(
    r"[^\n]*(passwort ist falsch|passwort falsch|zu viele|vorübergehend gesperrt|konto (ist )?gesperrt"
    r"|bestätige deine e-mail|captcha)[^\n]*", re.I)


class Reserver:
    def __init__(self, settings: Settings, data_dir: Path, base_url: str = BASE_URL):
        self.s = settings
        self.base_url = base_url.rstrip("/")
        self.profile_dir = data_dir / "browser-profile"
        self.shots_root = data_dir / "reservations"
        self.shots_root.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self.chromium = os.environ.get("STOCKTRACKER_CHROMIUM") or None

    async def reserve(
        self, product: dict[str, Any], store: StoreStock, dry_run: bool = True, quantity: int = 1,
    ) -> dict[str, Any]:
        return await self._guarded(product, store, dry_run, max(1, min(int(quantity), 5)), mode="reserve")

    async def prepare_cart(self, product: dict[str, Any], quantity: int = 1) -> dict[str, Any]:
        """Online-Warenkorb vorbereiten: Artikel mit „Lieferung nach Hause“ in den Warenkorb – nie zur Kasse."""
        return await self._guarded(product, StoreStock("online", "Online-Warenkorb", 0), False,
                                   max(1, min(int(quantity), 5)), mode="cart")

    async def login_test(self) -> dict[str, Any]:
        """Nur anmelden (nichts in den Warenkorb). Die Anmeldung bleibt im Browserprofil gespeichert."""
        return await self._guarded({"article": "login"}, StoreStock("-", "Anmeldung", 0), True, 1, mode="login")

    def _prune_shots(self) -> None:
        """Nur die letzten Läufe behalten (Ordnernamen beginnen mit Datum und Uhrzeit)."""
        import shutil

        runs = sorted(d for d in self.shots_root.iterdir() if d.is_dir())
        for old in runs[:-KEEP_SHOT_RUNS]:
            shutil.rmtree(old, ignore_errors=True)

    async def _guarded(self, product: dict, store: StoreStock, dry_run: bool, qty: int, mode: str) -> dict:
        async with self._lock:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            shots = self.shots_root / f"{ts}_{product['article']}_{store.store_id}"
            shots.mkdir(parents=True, exist_ok=True)
            self._prune_shots()
            run = _Run(self, product, store, dry_run, shots, qty)
            try:
                job = {"login": run.login_check, "cart": run.cart_prepare, "reserve": run.execute}[mode]()
                return await asyncio.wait_for(job, timeout=240)
            except asyncio.TimeoutError:
                await run.shot("zeitlimit")
                return run.result("error", "Zeitlimit (4 Min.) überschritten")
            except LoginFailed as err:
                _LOG.warning("Anmeldung bei OBI fehlgeschlagen: %s", err)
                return run.result("error", f"Anmeldung fehlgeschlagen: {err}")
            except Exception as err:  # noqa: BLE001
                _LOG.exception("Reservierung fehlgeschlagen")
                await run.shot("fehler")
                return run.result("error", f"{type(err).__name__}: {err}")
            finally:
                await run.close()


class _Run:
    def __init__(self, owner: Reserver, product: dict, store: StoreStock, dry_run: bool, shots: Path,
                 quantity: int = 1):
        self.o = owner
        self.qty = quantity
        self.p = product
        self.store = store
        self.dry_run = dry_run
        self.shots = shots
        self.n = 0
        self.ctx: Any = None
        self.page: Any = None
        self._pw: Any = None
        self.log: list[str] = []
        self.login_status: int | None = None  # HTTP-Status von OBIs Anmelde-Schnittstelle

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
            raise LoginRequired()
        self.step("Login")
        # Nur im Formular des Passwortfelds suchen (die Seite hat weitere E-Mail-Felder und „Anmelden“-Knöpfe)
        form = pw.first.locator("xpath=ancestor::form[1]")
        scope = form if await form.count() else self.page
        email = scope.locator('input[type="email"], input[name*="mail" i], input[autocomplete="username"]')
        await email.first.fill(self.o.s.obi_email)
        await pw.first.fill(self.o.s.obi_password)
        # Bildschirmfoto erst nach dem Absenden (kein Foto der ausgefüllten Zugangsdaten)
        submit = scope.get_by_role("button", name=re.compile(r"^\s*(anmelden|einloggen|login)\s*$", re.I))
        try:
            async with self.page.expect_response(
                lambda r: LOGIN_API in r.url and r.request.method == "POST", timeout=20000,
            ) as info:
                if await submit.count() and await submit.first.is_visible():
                    await submit.first.click()
                else:
                    await pw.first.press("Enter")
            self.login_status = (await info.value).status
            self.step(f"OBI-Anmeldung antwortet mit HTTP {self.login_status}")
        except Exception:  # noqa: BLE001 – Schnittstelle nicht gesehen (anderes Formular): Seite entscheidet
            self.login_status = None
        await self.page.wait_for_load_state("domcontentloaded")
        await self.page.wait_for_timeout(2500)
        await self.shot("nach-login")
        status = self.login_status
        if status in (400, 401, 403):
            raise LoginFailed(await self._login_error_text() or "E-Mail-Adresse oder Passwort ist falsch")
        if status == 429:
            raise LoginFailed("Zu viele Anmeldeversuche – bitte später noch einmal testen")
        if status is not None and status >= 500:
            raise LoginFailed(f"OBI-Anmeldung antwortet mit HTTP {status} – später noch einmal testen")
        if status is None and await self.page.locator('input[type="password"]').first.is_visible():
            raise LoginFailed(await self._login_error_text()
                              or "Passwortfeld noch sichtbar (Captcha oder Bestätigung? Bildschirmfotos ansehen)")
        return True

    async def _wait_for_checkout(self) -> bool:
        """Warten, bis die Kasse einen bekannten Knopf zeigt (statt fester Pause). False nach Zeitlimit."""
        wanted = [
            self.page.get_by_role("button", name=FINAL_RESERVE),
            self.page.get_by_role("button", name=NEXT_STEP),
            self.page.get_by_role("link", name=NEXT_STEP),
            self.page.get_by_role("button", name=FORBIDDEN),
            self.page.locator('input[type="password"]'),
        ]
        waited = 0
        while waited < CHECKOUT_WAIT_MS:
            for loc in wanted:
                try:
                    if await loc.count() and await loc.first.is_visible():
                        if waited:
                            self.step(f"Kasse nach {waited / 1000:.0f} s geladen")
                        return True
                except Exception:  # noqa: BLE001 – Seite lädt gerade neu
                    break
            await self.page.wait_for_timeout(500)
            waited += 500
        return False

    async def _wait_for_confirmation(self, final: Any) -> bool:
        """Nach dem Absenden bis zu CONFIRM_WAIT_MS auf OBIs Bestätigung warten."""
        waited = 0
        while waited < CONFIRM_WAIT_MS:
            await self.page.wait_for_timeout(1000)
            waited += 1000
            try:
                still_review = await final.count() and await final.first.is_visible()
            except Exception:  # noqa: BLE001 – Seite wechselt gerade
                still_review = False
            if not still_review and CONFIRMATION.search(await self._visible_texts()):
                self.step(f"Bestätigung nach {waited / 1000:.0f} s")
                return True
        self.step(f"Keine Bestätigung nach {waited / 1000:.0f} s (Seite: {self.page.url[:80]})")
        return False

    async def _click_next(self) -> str | None:
        """Nächsten Kassenschritt anklicken; gibt die Beschriftung zurück (None = keiner gefunden)."""
        for role in ("button", "link"):
            loc = self.page.get_by_role(role, name=NEXT_STEP)
            for i in range(await loc.count()):
                el = loc.nth(i)
                if await el.is_visible() and await el.is_enabled():
                    label = re.sub(r"\s+", " ", (await el.inner_text()).strip())[:60] or "Weiter"
                    await el.click()
                    return label
        return None

    async def _login_error_text(self) -> str | None:
        m = LOGIN_ERROR.search(await self._visible_texts())
        return m.group(0).strip()[:160] if m else None

    async def _logged_in(self) -> bool | None:
        """OBIs eigene Statusabfrage (teilt die Cookies des Browsers). None = nicht erkennbar."""
        try:
            r = await self.page.request.get(f"{self.o.base_url}{LOGIN_STATUS_API}",
                                            headers={"Accept": "application/json"})
            if r.status != 200:
                return None
            data = await r.json()
        except Exception:  # noqa: BLE001
            return None
        value = data.get("isHeyObiUserLoggedIn") if isinstance(data, dict) else None
        return value if isinstance(value, bool) else None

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

    async def _cart_count(self, shot: str | None = None) -> int | None:
        """Anzahl Artikel im Warenkorb (0 bei leerem Warenkorb, None wenn nicht erkennbar)."""
        await self.page.goto(f"{self.o.base_url}{CART_PATH}", wait_until="domcontentloaded")
        await self.page.wait_for_timeout(2000)
        await self._accept_cookies()
        if shot:
            await self.shot(shot)
        return cart_count(await self._visible_texts())

    async def _cart_positions(self) -> int:
        """Anzahl Positionen im Warenkorb = sichtbare „Entfernen“-Knöpfe."""
        buttons = self.page.get_by_role("button", name=CART_REMOVE)
        n = 0
        for i in range(await buttons.count()):
            if await buttons.nth(i).is_visible():
                n += 1
        return n

    async def _quantity_value(self) -> int | None:
        box = self.page.get_by_role("spinbutton", name=QTY_INPUT)
        if not await box.count():
            return None
        try:
            return int(await box.first.input_value())
        except (ValueError, TypeError):
            return None

    async def _set_quantity(self) -> None:
        """Menge im Warenkorb auf self.qty bringen – nach jedem Klick warten, bis OBI die Zahl übernimmt.

        OBI speichert jede Änderung per Abruf; wer zu früh erneut klickt, landet bei zu vielen Stück
        (live beobachtet: 3 statt 2).
        """
        for _ in range(self.qty + 3):
            current = await self._quantity_value()
            if current is None or current == self.qty:
                break
            name = QTY_INCREASE if current < self.qty else QTY_DECREASE
            btn = self.page.get_by_role("button", name=name)
            if not await btn.count() or not await btn.first.is_visible() or not await btn.first.is_enabled():
                break
            await btn.first.click()
            for _ in range(20):  # bis zu 10 s auf die neue Zahl warten
                await self.page.wait_for_timeout(500)
                if await self._quantity_value() != current:
                    break
        await self.page.wait_for_timeout(1000)

    async def _remove_from_cart(self) -> None:
        """Nach dem Testlauf den Artikel wieder entfernen (best effort).

        Vorher wurde geprüft, dass der Warenkorb nur unseren Artikel enthält; sonst bliebe er
        liegen und der nächste echte Lauf bräche mit „2 Artikel“ ab.
        """
        try:
            await self.page.goto(f"{self.o.base_url}{CART_PATH}", wait_until="domcontentloaded")
            await self.page.wait_for_timeout(1500)
            for _ in range(3):
                buttons = self.page.get_by_role("button", name=CART_REMOVE)
                if not await buttons.count() or not await buttons.first.is_visible():
                    break
                await buttons.first.click()
                await self.page.wait_for_load_state("domcontentloaded")
                await self.page.wait_for_timeout(1500)
            left = cart_count(await self._visible_texts())
            if left:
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
    async def _start(self) -> None:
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

    async def _ensure_login(self) -> bool:
        """Mit Konto anmelden (falls hinterlegt). False, wenn kein Konto eingetragen ist."""
        if not (self.o.s.obi_email and self.o.s.obi_password):
            return False
        await self.page.goto(f"{self.o.base_url}/login", wait_until="domcontentloaded")
        await self.page.wait_for_timeout(2000)
        await self._accept_cookies()
        if await self._login_if_needed():
            self.step("Angemeldet")
        return True

    async def cart_prepare(self) -> dict[str, Any]:
        await self._start()
        if not await self._ensure_login():
            self.step("Hinweis: kein OBI-Konto – der Warenkorb liegt nur im Browser des Add-ons")
        url = self.p.get("url") or product_url(self.p["article"])
        name = (self.p.get("name") or "")[:25].lower()

        # Liegt er schon drin (z. B. nach einem Neustart)? Dann nicht noch einmal hinzufügen.
        count = await self._cart_count()
        if count and name and name in (await self._visible_texts()).lower():
            await self.shot("schon-im-warenkorb")
            return self.result("cart_ok", "Liegt schon im Warenkorb")

        self.step(f"Produktseite öffnen ({self.p['article']})")
        resp = await self.page.goto(url, wait_until="domcontentloaded")
        if resp is not None and resp.status in (404, 410, 503):
            await self.shot("produktseite-offline")
            return self.result("error", f"Produktseite offline (HTTP {resp.status})")
        await self._accept_cookies()
        if f"/p/{self.p['article']}" not in self.page.url:
            return self.result("error", "Produktseite leitet auf einen anderen Artikel um – abgebrochen")
        if DELIVERY_UNAVAILABLE.search(await self._visible_texts()):
            await self.shot("keine-lieferung")
            return self.result("error", "„Lieferung nach Hause“ ist gerade nicht möglich")
        radio = self.page.get_by_role("radio", name=CHANNEL_DELIVERY)
        if await radio.count():
            if not await radio.first.is_enabled():
                await self.shot("keine-lieferung")
                return self.result("error", "„Lieferung nach Hause“ ist gerade nicht möglich")
            if not await radio.first.is_checked():
                await radio.first.check()
                await self.page.wait_for_timeout(800)
            self.step("„Lieferung nach Hause“ gewählt")
        elif not CHANNEL_DELIVERY.search(await self._visible_texts()):
            await self.shot("keine-lieferung")
            return self.result("error", "Option „Lieferung nach Hause“ nicht gefunden")
        await self.shot("lieferung")
        if not await self._click_first(ADD_TO_CART, roles=("button",)):
            return self.result("error", "Knopf „In den Warenkorb“ nicht gefunden")
        self.step("In den Warenkorb gelegt")
        await self.page.wait_for_timeout(2500)

        before = count or 0
        count = await self._cart_count(shot="warenkorb")
        body = (await self._visible_texts()).lower()
        if "zur abholung" in body and "lieferung" not in body:
            await self._remove_from_cart()
            return self.result("error", "Artikel landete als Abholung statt Lieferung im Warenkorb – entfernt")
        actual = 1
        if self.qty > 1:
            if await self._cart_positions() == 1:
                await self._set_quantity()
                actual = await self._cart_count(shot="warenkorb-menge") or await self._quantity_value() or 1
                if actual > self.qty:
                    await self._remove_from_cart()
                    return self.result("error", f"Menge ließ sich nicht sicher setzen ({actual} statt {self.qty}) – entfernt")
                self.step(f"Menge auf {actual} gesetzt")
            else:
                self.step("Hinweis: weitere Artikel im Warenkorb – Menge bitte selbst anpassen")
        if before:
            self.step(f"Hinweis: im Warenkorb lagen schon {before} andere Artikel")
        qty_text = f"{actual}× " if actual > 1 else ""
        return self.result("cart_ok", f"{qty_text}im Warenkorb (Lieferung) – jetzt in der OBI-App bezahlen")

    async def login_check(self) -> dict[str, Any]:
        if not (self.o.s.obi_email and self.o.s.obi_password):
            return self.result("error", "Kein OBI-Konto in den Einstellungen hinterlegt")
        await self._start()
        self.step("Anmeldeseite öffnen")
        await self.page.goto(f"{self.o.base_url}/login", wait_until="domcontentloaded")
        await self.page.wait_for_timeout(2000)
        await self._accept_cookies()
        await self.shot("anmeldeseite")
        submitted = await self._login_if_needed()  # wirft LoginFailed mit OBIs Begründung
        self.step("Anmeldedaten abgeschickt" if submitted else "Kein Anmeldeformular – vermutlich schon angemeldet")
        await self.page.wait_for_timeout(1500)
        status = await self._logged_in()
        self.step(f"OBI-Statusabfrage: {'angemeldet' if status else 'nicht angemeldet' if status is False else 'keine Antwort'}")
        if status is True:
            return self.result("login_ok", "Anmeldung klappt und bleibt gespeichert")
        if submitted and self.login_status == 200:
            note = " (OBIs Statusabfrage meldet noch „nicht angemeldet“)" if status is False else ""
            return self.result("login_ok", f"OBI hat die Anmeldung angenommen{note}")
        # Gegenprobe ohne Statusabfrage: Anmeldeseite ohne Passwortfeld heißt angemeldet
        await self.page.goto(f"{self.o.base_url}/login", wait_until="domcontentloaded")
        await self.page.wait_for_timeout(2000)
        await self.shot("gegenprobe")
        pw = self.page.locator('input[type="password"]')
        if (await pw.count() and await pw.first.is_visible()) or status is False:
            return self.result("error", "Anmeldung nicht bestätigt – Bildschirmfotos ansehen (Captcha? Bestätigungs-Mail?)")
        return self.result("login_ok", "Anmeldung klappt und bleibt gespeichert")

    async def execute(self) -> dict[str, Any]:
        await self._start()
        url = self.p.get("url") or product_url(self.p["article"])

        # 1. Produktseite – und zwar genau dieser Artikel
        self.step(f"Produktseite öffnen ({self.p['article']})")
        resp = await self.page.goto(url, wait_until="domcontentloaded")
        if resp is not None and resp.status in (404, 410, 503):
            await self.shot("produktseite-offline")
            return self.result("error", f"Produktseite offline (HTTP {resp.status})")
        await self._accept_cookies()
        await self.shot("produktseite")
        if f"/p/{self.p['article']}" not in self.page.url:
            return self.result("error", "Produktseite leitet auf einen anderen Artikel um – abgebrochen")

        # 2. Warenkorb muss leer sein (sonst landen fremde Artikel in der Reservierung)
        count = await self._cart_count()
        if count:
            return self.result("error", f"Warenkorb enthält schon {count} Artikel (evtl. vom Online-Warenkorb) – "
                                        "abgebrochen, bitte selbst reservieren")

        # 3. Markt setzen
        self.step(f"Markt setzen: {self.store.name} ({self.store.store_id})")
        change = (
            f"{self.o.base_url}/api/disc/store/change?storeNumber={quote(str(self.store.store_id), safe='')}"
            f"&redirectUrl={quote(url, safe='')}"
        )
        await self.page.goto(change, wait_until="domcontentloaded")
        await self.page.wait_for_timeout(1500)
        await self._accept_cookies()
        await self.shot("markt-gesetzt")

        # 4. Reservieren & Abholen, Menge, Warenkorb
        if await self._click_first(CHANNEL_RESERVE, roles=("radio", "button", "tab")):
            self.step("Kanal „Reservieren & Abholen“ gewählt")
            await self.page.wait_for_timeout(1000)
        elif not CHANNEL_RESERVE.search(await self._visible_texts()):
            await self.shot("kein-reservieren")
            return self.result("error", "„Reservieren & Abholen“ wird für diesen Markt nicht angeboten")
        await self.shot("kanal")
        if not await self._click_first(ADD_TO_CART, roles=("button",)):
            return self.result("error", "Knopf „In den Warenkorb“ nicht gefunden")
        self.step("In den Warenkorb gelegt")
        await self.page.wait_for_timeout(2500)
        await self.shot("warenkorb-overlay")

        # 5. Warenkorb prüfen: genau eine Position (unsere), dann Menge setzen
        count = await self._cart_count(shot="warenkorb")
        positions = await self._cart_positions()
        if positions > 1 or (positions == 0 and count is not None and count > self.qty):
            return self.result("error", f"Warenkorb enthält {max(positions, count or 0)} Artikel – abgebrochen, bitte leeren")
        if positions == 0 and count == 0:
            return self.result("error", "Artikel ist nicht im Warenkorb angekommen")
        body = await self._visible_texts()
        name = (self.p.get("name") or "")[:25]
        if name and name.lower() not in body.lower():
            self.step("Hinweis: Produktname im Warenkorb nicht gefunden")
        actual = count or 1
        if self.qty > 1:
            await self._set_quantity()
            # neu laden: „N Artikel zur Abholung“ zählt bei OBI die Stück
            actual = await self._cart_count(shot="warenkorb-menge") or await self._quantity_value() or 1
            if actual > self.qty:
                await self._remove_from_cart()
                return self.result("error", f"Menge ließ sich nicht sicher setzen ({actual} statt {self.qty}) – abgebrochen")
            if actual < self.qty:
                self.step(f"Hinweis: nur {actual} statt {self.qty} Stück im Warenkorb")
            else:
                self.step(f"Menge auf {actual} gesetzt")
        qty_text = f"{actual}× " if actual > 1 else ""

        # 6. Durch die Reservierung klicken
        last_label: str | None = None
        repeats = 0
        for attempt in range(8):
            await self._wait_for_checkout()
            try:
                await self._login_if_needed()
            except LoginRequired:
                await self.shot("anmeldung")
                if self.dry_run:
                    self.step("Testlauf: Anmeldeseite erreicht, kein OBI-Konto hinterlegt")
                    await self._remove_from_cart()
                    return self.result("dry_run_login", "Testlauf bis zur Anmeldung – für den Rest OBI-Konto eintragen")
                return self.result("error", "Login nötig, aber kein OBI-Konto in den Einstellungen hinterlegt")
            await self._check_consents()

            # Sicherheitsstopp zuerst: sieht etwas nach Bezahlen aus, wird nichts geklickt
            buttons = self.page.get_by_role("button", name=FORBIDDEN)
            for i in range(await buttons.count()):
                if await buttons.nth(i).is_visible():
                    label = (await buttons.nth(i).inner_text()).strip()
                    await self.shot("stopp-zahlung")
                    if self.dry_run:
                        await self._remove_from_cart()
                    return self.result("error", f"Abbruch: Schritt „{label}“ sieht nach Bezahlen aus")

            final = self.page.get_by_role("button", name=FINAL_RESERVE)
            if await final.count() and await final.first.is_visible():
                await self.shot("letzter-schritt")
                if self.dry_run:
                    self.step("Testlauf: vor dem letzten Klick angehalten")
                    await self._remove_from_cart()
                    return self.result("dry_run_ok", f"Testlauf bis zum letzten Klick ({qty_text}{self.store.name})")
                self.step("Letzter Klick: Reservierung absenden")
                await final.first.click()
                await self.shot("abgesendet")
                # Live: erst „Deine Produkte werden zusammengestellt“, die Bestätigung kommt später
                if await self._wait_for_confirmation(final):
                    await self.shot("bestaetigung")
                    return self.result("reserved", f"Reserviert: {qty_text}{self.store.name}")
                await self.shot("keine-bestaetigung")
                # Gegenprobe: liegt der Artikel noch im Warenkorb, ist nichts reserviert worden
                left = await self._cart_count(shot="warenkorb-danach")
                if left:
                    return self.result("error", f"Nicht reserviert – der Artikel liegt noch im Warenkorb ({left} Stück). "
                                                "Bitte in der OBI-App selbst reservieren")
                return self.result("unclear", "Abgesendet, aber keine Bestätigung erkannt – bitte in den "
                                              "E-Mails oder im OBI-Konto prüfen")

            label = await self._click_next()
            if label is None:
                await self.shot(f"kein-weiter-{attempt}")
                if self.dry_run:
                    await self._remove_from_cart()
                return self.result("error", "Nächster Schritt nicht gefunden (Kasse nach 30 s nicht geladen?)")
            repeats = repeats + 1 if label == last_label else 0
            last_label = label
            if repeats:
                # Gleicher Knopf noch einmal: kommt die Kasse nicht weiter (Pflichtangabe fehlt?)
                await self.page.wait_for_timeout(1500)
                hint = CHECKOUT_ERROR.search(await self._visible_texts())
                if hint or repeats >= 2:
                    await self.shot(f"haengt-{attempt}")
                    if self.dry_run:
                        await self._remove_from_cart()
                    why = hint.group(0).strip()[:160] if hint else "Bildschirmfotos ansehen"
                    return self.result("error", f"Kasse kommt bei „{label}“ nicht weiter: {why}")
            self.step(f"Weiter: {label} (Schritt {attempt + 1})")
            await self.page.wait_for_load_state("domcontentloaded")
            await self.page.wait_for_timeout(2000)
            await self.shot(f"schritt-{attempt + 1}")

        return self.result("error", "Zu viele Schritte – abgebrochen")
