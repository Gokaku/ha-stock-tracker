<img src="stock_tracker/icon.png" width="96" alt="Stock Tracker">

# Stock Tracker für Home Assistant

Home-Assistant-Add-on, das die Verfügbarkeit von Artikeln überwacht – online und im Markt um die Ecke – und sich sofort per Push meldet. Optional reserviert es automatisch („Reservieren & Abholen“).

Erster unterstützter Händler: **OBI**. Weitere Händler lassen sich als Adapter ergänzen (`stock_tracker/app/stocktracker/adapters/`).

## Installation

1. Home Assistant → Einstellungen → Add-ons → Add-on-Store → ⋮ → **Repositories**
2. `https://github.com/Gokaku/ha-stock-tracker` hinzufügen
3. **Stock Tracker** installieren (wird auf dem Gerät gebaut, beim ersten Mal 10–20 Min. auf einem Raspberry Pi)
4. Konfigurieren und starten – Details in [`stock_tracker/DOCS.md`](stock_tracker/DOCS.md)

## Entwicklung

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
# Oberfläche lokal ohne Abrufe:
cd stock_tracker/app && python -m stocktracker --options /tmp/st/options.json --data /tmp/st --no-tracker
```

Die Reservierungs-Tests laufen gegen einen nachgebauten Mini-Shop und brauchen ein Chromium (`STOCKTRACKER_CHROMIUM=/pfad/zu/chromium`).

Weitere Planung: [`PLAN.md`](PLAN.md).

## Datenschutz

Das Repo enthält nur Code und anonyme Test-Seiten. Alle persönlichen Angaben (Notify-Dienst, Postleitzahl, OBI-Konto, Produktliste) trägt man in Home Assistant ein; sie bleiben im Datenordner des Add-ons.

## Hinweis

Inoffizielles Projekt, nicht mit OBI verbunden. Die Abfragen orientieren sich an dem, was die OBI-Webseite selbst lädt; OBI kann das jederzeit ändern. Marktbestand und automatische Reservierung nutzen Bereiche, die OBI in der `robots.txt` für Bots sperrt – beides ist abschaltbar, die automatische Reservierung ist standardmäßig aus und startet im Testlauf.

Lizenz: MIT. Mitgelieferte PLZ-Koordinaten: [GeoNames](https://www.geonames.org), CC BY 4.0.
