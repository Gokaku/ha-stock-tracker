"""SQLite-Speicher im Datenordner des Add-ons (/data)."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    retailer TEXT NOT NULL DEFAULT 'obi',
    article TEXT NOT NULL,
    name TEXT,
    search_query TEXT,
    url TEXT,
    max_price REAL,
    discount_pct REAL NOT NULL DEFAULT 0,
    auto_reserve INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    reserved_at TEXT,
    bulk_quantity INTEGER NOT NULL DEFAULT 2,
    bulk_max_price REAL,
    created_at TEXT NOT NULL,
    UNIQUE(retailer, article)
);
CREATE TABLE IF NOT EXISTS status (
    product_id INTEGER PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
    online_state TEXT,
    online_since TEXT,
    price REAL,
    source TEXT,
    evidence TEXT,
    stores_json TEXT,
    market_available INTEGER NOT NULL DEFAULT 0,
    market_since TEXT,
    last_check TEXT,
    last_market_check TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS events_product_ts ON events(product_id, ts);
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER,
    article TEXT NOT NULL,
    ts TEXT NOT NULL,
    store_id TEXT,
    store_name TEXT,
    dry_run INTEGER NOT NULL,
    result TEXT NOT NULL,
    message TEXT,
    shots_dir TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._migrate()

    # Spalten, die nach 0.1.0 dazugekommen sind (ältere Datenbanken nachrüsten)
    MIGRATIONS = {
        "products": {
            "bulk_quantity": "INTEGER NOT NULL DEFAULT 2",
            "bulk_max_price": "REAL",
        },
    }

    def _migrate(self) -> None:
        for table, cols in self.MIGRATIONS.items():
            have = {r[1] for r in self._db.execute(f"PRAGMA table_info({table})")}
            for col, decl in cols.items():
                if col not in have:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        # Links aus Versionen vor 0.3.0 nicht ungeprüft weiterverwenden
        from .adapters.obi import safe_obi_url
        for pid, url in self._db.execute("SELECT id, url FROM products WHERE url IS NOT NULL").fetchall():
            if safe_obi_url(url) is None:
                self._db.execute("UPDATE products SET url = NULL WHERE id = ?", (pid,))
        self._db.commit()

    def _exec(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, params)
            self._db.commit()
            return cur

    def _all(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, params).fetchall()]

    # ------------------------------------------------------------- Produkte
    PRODUCT_FIELDS = {
        "name", "search_query", "url", "max_price", "discount_pct",
        "auto_reserve", "active", "reserved_at", "bulk_quantity", "bulk_max_price",
    }

    def add_product(self, **p: Any) -> int:
        p = {k: v for k, v in p.items() if k in self.PRODUCT_FIELDS | {"article", "retailer"}}
        p.setdefault("retailer", "obi")
        p["created_at"] = now_iso()
        cols = ", ".join(p)
        marks = ", ".join(f":{k}" for k in p)
        cur = self._exec(f"INSERT INTO products ({cols}) VALUES ({marks})", p)
        return int(cur.lastrowid)

    def update_product(self, product_id: int, **p: Any) -> None:
        p = {k: v for k, v in p.items() if k in self.PRODUCT_FIELDS}
        if not p:
            return
        sets = ", ".join(f"{k} = :{k}" for k in p)
        self._exec(f"UPDATE products SET {sets} WHERE id = :id", {**p, "id": product_id})

    def delete_product(self, product_id: int) -> list[str]:
        """Produkt mit Status, Ereignissen und Reservierungen löschen. Gibt die Fotoordner zurück."""
        dirs = [r["shots_dir"] for r in self._all(
            "SELECT shots_dir FROM reservations WHERE product_id = ?", (product_id,)) if r["shots_dir"]]
        self._exec("DELETE FROM reservations WHERE product_id = ?", (product_id,))
        self._exec("DELETE FROM status WHERE product_id = ?", (product_id,))
        self._exec("DELETE FROM events WHERE product_id = ?", (product_id,))
        self._exec("DELETE FROM products WHERE id = ?", (product_id,))
        return dirs

    def products(self, active_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM products"
        if active_only:
            sql += " WHERE active = 1"
        return self._all(sql + " ORDER BY id")

    def product(self, product_id: int) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM products WHERE id = ?", (product_id,))
        return rows[0] if rows else None

    # --------------------------------------------------------------- Status
    def status(self, product_id: int) -> dict[str, Any]:
        rows = self._all("SELECT * FROM status WHERE product_id = ?", (product_id,))
        if rows:
            row = rows[0]
            row["stores"] = json.loads(row.pop("stores_json") or "[]")
            return row
        return {"product_id": product_id, "stores": [], "market_available": 0}

    def save_status(self, product_id: int, **s: Any) -> None:
        if "stores" in s:
            s["stores_json"] = json.dumps(s.pop("stores"), ensure_ascii=False)
        s["product_id"] = product_id
        cols = ", ".join(s)
        marks = ", ".join(f":{k}" for k in s)
        updates = ", ".join(f"{k} = excluded.{k}" for k in s if k != "product_id")
        self._exec(
            f"INSERT INTO status ({cols}) VALUES ({marks}) "
            f"ON CONFLICT(product_id) DO UPDATE SET {updates}",
            s,
        )

    # --------------------------------------------------------------- Events
    MAX_EVENTS = 5000

    def add_event(self, product_id: int | None, kind: str, title: str, detail: Any = None) -> None:
        cur = self._exec(
            "INSERT INTO events (product_id, ts, kind, title, detail) VALUES (?, ?, ?, ?, ?)",
            (product_id, now_iso(), kind, title,
             json.dumps(detail, ensure_ascii=False) if detail is not None else None),
        )
        if cur.lastrowid and cur.lastrowid % 100 == 0:
            # Fehler-Ereignisse älterer Zeit aufräumen; Verfügbarkeits-Ereignisse bleiben
            self._exec(
                "DELETE FROM events WHERE kind IN ('error', 'info', 'blocked') AND id <= ?",
                (cur.lastrowid - self.MAX_EVENTS,),
            )
            # alles andere (Verfügbarkeit, Alarme) erst viel später, damit die Datenbank nicht endlos wächst
            self._exec("DELETE FROM events WHERE id <= ?", (cur.lastrowid - self.MAX_EVENTS * 10,))

    def events(self, product_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if product_id is None:
            rows = self._all("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = self._all(
                "SELECT * FROM events WHERE product_id = ? ORDER BY id DESC LIMIT ?",
                (product_id, limit),
            )
        for r in rows:
            r["detail"] = json.loads(r["detail"]) if r["detail"] else None
        return rows

    def availability_windows(self, product_id: int, kind: str) -> list[dict[str, Any]]:
        """Zeitfenster, in denen ein Artikel verfügbar war (aus den Events)."""
        rows = self._all(
            "SELECT ts, detail FROM events WHERE product_id = ? AND kind = ? ORDER BY id",
            (product_id, kind),
        )
        windows: list[dict[str, Any]] = []
        start: str | None = None
        for r in rows:
            detail = json.loads(r["detail"]) if r["detail"] else {}
            if detail.get("available") and start is None:
                start = r["ts"]
            elif not detail.get("available") and start is not None:
                windows.append({"start": start, "end": r["ts"]})
                start = None
        if start is not None:
            windows.append({"start": start, "end": None})
        for w in windows:
            if w["end"]:
                a = datetime.fromisoformat(w["start"])
                b = datetime.fromisoformat(w["end"])
                w["minutes"] = round((b - a).total_seconds() / 60, 1)
            else:
                w["minutes"] = None
        return windows

    # --------------------------------------------------------- Reservierungen
    def add_reservation(self, **r: Any) -> int:
        r["ts"] = now_iso()
        cols = ", ".join(r)
        marks = ", ".join(f":{k}" for k in r)
        return int(self._exec(f"INSERT INTO reservations ({cols}) VALUES ({marks})", r).lastrowid)

    def reservations(self, limit: int = 20) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM reservations ORDER BY id DESC LIMIT ?", (limit,))

    def reservation(self, res_id: int) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM reservations WHERE id = ?", (res_id,))
        return rows[0] if rows else None
