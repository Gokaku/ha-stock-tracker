"""Einstellungen aus /data/options.json (vom Supervisor geschrieben)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from datetime import time
from pathlib import Path


@dataclass
class Settings:
    notify_service: str = ""
    postal_code: str = ""
    extra_postal_codes: list = field(default_factory=list)
    auto_stores: bool = True
    radius_km: int = 100
    nationwide: bool = True               # Märkte außerhalb des Umkreises (ganz Deutschland) seltener prüfen
    nationwide_interval_minutes: int = 20
    nationwide_reserve: bool = True       # Auto-Reservierung auch außerhalb des Umkreises
    market_stock_enabled: bool = True
    day_start: str = "07:00"
    day_end: str = "22:00"
    day_interval_seconds: int = 30
    night_interval_seconds: int = 120
    market_interval_seconds: int = 180
    confirm_delay_seconds: int = 15
    blind_alert_minutes: int = 60
    block_pause_minutes: int = 60
    proxy_url: str = ""
    auto_reserve_enabled: bool = False
    auto_reserve_dry_run: bool = True
    online_cart_enabled: bool = False
    obi_email: str = ""
    obi_password: str = ""
    log_level: str = "info"

    @classmethod
    def load(cls, path: Path) -> "Settings":
        data: dict = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(cls)}
        clean = {k: v for k, v in data.items() if k in known and v is not None}
        return cls(**clean)

    def obi_login_set(self) -> bool:
        return bool(self.obi_email and self.obi_password)

    def postal_codes(self) -> list[str]:
        """Heim-PLZ zuerst, dann zusätzliche (gültig, ohne Doppelte, höchstens 6)."""
        out: list[str] = []
        for plz in [self.postal_code, *(self.extra_postal_codes or [])]:
            plz = str(plz).strip()
            if len(plz) == 5 and plz.isdigit() and plz not in out:
                out.append(plz)
        return out[:7]

    @staticmethod
    def _parse_time(value: str) -> time:
        h, m = value.split(":")
        return time(int(h) % 24, int(m) % 60)

    @staticmethod
    def _minutes(value: str) -> int:
        """„HH:MM“ in Minuten; „24:00“ = 1440 (Tagesende)."""
        h, m = value.split(":")
        return min(int(h) * 60 + int(m), 1440)

    def is_day(self, now: time) -> bool:
        start, end = self._minutes(self.day_start), self._minutes(self.day_end)
        cur = now.hour * 60 + now.minute
        if start % 1440 == end % 1440:
            return True  # z. B. 00:00–24:00: immer Tag
        if start <= end:
            return start <= cur < end
        return cur >= start or cur < end  # Zeitraum über Mitternacht

    def public_dict(self) -> dict:
        """Für die Oberfläche – ohne Zugangsdaten."""
        return {
            "notify_service": self.notify_service,
            "postal_code_set": bool(self.postal_code),
            "extra_postal_codes_count": len(self.postal_codes()) - (1 if self.postal_code else 0),
            "auto_stores": self.auto_stores,
            "radius_km": self.radius_km,
            "nationwide": self.nationwide,
            "nationwide_interval_minutes": self.nationwide_interval_minutes,
            "nationwide_reserve": self.nationwide_reserve,
            "market_stock_enabled": self.market_stock_enabled,
            "day_start": self.day_start,
            "day_end": self.day_end,
            "day_interval_seconds": self.day_interval_seconds,
            "night_interval_seconds": self.night_interval_seconds,
            "market_interval_seconds": self.market_interval_seconds,
            "confirm_delay_seconds": self.confirm_delay_seconds,
            "auto_reserve_enabled": self.auto_reserve_enabled,
            "auto_reserve_dry_run": self.auto_reserve_dry_run,
            "online_cart_enabled": self.online_cart_enabled,
            "obi_login_set": bool(self.obi_email and self.obi_password),
            "block_pause_minutes": self.block_pause_minutes,
            "proxy_set": bool(self.proxy_url),
        }


def playwright_proxy(proxy_url: str) -> dict | None:
    """Proxy-Angabe für Playwright. Chromium kann SOCKS nicht mit Login."""
    from urllib.parse import unquote, urlparse

    if not proxy_url:
        return None
    u = urlparse(proxy_url)
    if not u.scheme or not u.hostname:
        return None
    if u.scheme.startswith("socks") and u.username:
        return None
    proxy: dict = {"server": f"{u.scheme}://{u.hostname}:{u.port}" if u.port else f"{u.scheme}://{u.hostname}"}
    if u.username:
        proxy["username"] = unquote(u.username)
        proxy["password"] = unquote(u.password or "")
    return proxy
