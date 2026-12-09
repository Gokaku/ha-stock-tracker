# Plan

Universeller Verfügbarkeits-Tracker als Home-Assistant-Add-on. Ein Adapter pro Händler; Oberfläche, Datenbank, Zeitsteuerung, Benachrichtigungen und Reservierung sind gemeinsam. Erster Händler: OBI.

## Erkenntnisse zu OBI (Dezember 2026)

| Signal | Wo | Status |
|---|---|---|
| Online bestellbar | Suchseite `/search/<begriff>/`, Kachel mit `data-find-artikelnummer` und `data-ui-name="find-online-bestellbar"` bzw. `find-online-nicht_bestellbar` | Hauptquelle, laut robots.txt erlaubt |
| Online bestellbar (Ersatz) | Produktseite: Nuxt-Payload `buyboxStates.homeDeliveryAvailable`, JSON-LD `availability` | Zusatzquelle |
| Produktseite offline | Produktseite antwortet mit 503 (so z. B. bei nicht verfügbaren Artikeln beobachtet) | eigener Zustand, kein Fehler |
| Marktbestand | `/api/pdp/v1/availability/sp/<artikel>?postalCode=…&quantity=1` → `pickupStores[]` mit `pickupId`, `pickupName`, `availableQuantity`, `pickupDistance` (km), Preis, Öffnungszeiten; 503, wenn der Artikel offline ist | in robots.txt für Bots gesperrt, deshalb abschaltbar |
| Märkte pro Abfrage | Verfügbarkeitsabfrage: höchstens 12 nächste Märkte pro PLZ (Köln: bis 25 km). Besser: `/api/pdp/v1/stock/<art>?storeIds=…` mit bis zu 10 Marktnummern; Marktliste mit Koordinaten unter `/api/disc/store/locator/country/de` (358 Märkte) | live geprüft |
| Markt wählen | `/api/disc/store/change?storeNumber=…&redirectUrl=…` (so macht es die Webseite) | für die Reservierung |
| Reservieren & Abholen | Produktseite → „Reservieren & Abholen“ → In den Warenkorb → `/buy/cart` („N Artikel zur Abholung“ zählt Stück, „Produktanzahl erhöhen“, „Entferne aus Warenkorb …“) → „Weiter zur Reservierung“ → Anmeldefenster („Weiter als Gast“ oder E-Mail/Passwort/„Anmelden“) → „Reservierung prüfen“ → „Jetzt reservieren“ | live bis zur Anmeldung, danach aus OBIs Seitencode |
| Bot-Erkennung | Anfragen ohne Browser-User-Agent bekommen eine leere 404 | Browser-User-Agent nötig |
| IP-Sperre | Rechenzentrums-/VPN-IPs bekommen „Access blocked“ (404, `OBI-WAF-HOSTING`) | VPN hilft nicht, Heimanschluss nötig |
| Keine Treffer | Suche ohne Treffer: 404 mit normaler Seite „Keine Treffer für …“ | keine Sperre |

## Grundsätze

- Zustände statt Ja/Nein: `bestellbar`, `nicht_bestellbar`, `seite_offline`, `unbekannt`; Marktbestand getrennt.
- Alarm nur beim Wechsel zu „verfügbar“, nach einer Bestätigungsabfrage.
- `unbekannt` oder Dauerfehler → Warnung „Tracker blind“, nie ein Bestandsalarm.
- Tagsüber kurze Intervalle, nachts lange, Zufallsversatz, Verdoppeln bei Fehlern.
- Tests mit echten (gekürzten) OBI-Seiten; künstliche Daten sind als solche gekennzeichnet.
- Keine persönlichen Daten im Repo.

## Stand

### v0.1.0 (fertig)
- [x] OBI-Adapter: Suchkachel, Produktseite, Marktbestand
- [x] Zeitsteuerung, Bestätigung, Bremse, „Tracker blind“
- [x] SQLite, Ereignisse, Verfügbarkeitsfenster (wie lange war ein Artikel da?)
- [x] Android-Push über den Wecker-Kanal, Entitäten in Home Assistant
- [x] Auto-Reservierung mit Testlauf, Leitplanken, Bildschirmfotos
- [x] Oberfläche im Onyx-Stil (Ingress)
- [x] Tests: Parser, Ablauf, API, Reservierung gegen Test-Shop; CI

### v0.2.0 (fertig)
- [x] Sperr-Erkennung mit gemeinsamer Pause und Push
- [x] Marktbestand alle 5 statt 2 Minuten
- [x] Optionaler Proxy nur für den Tracker

### v0.3.0 (fertig)
- [x] Live gegen obi.de geprüft (Suche, Produktseite, Marktbestand, Marktwechsel)
- [x] Fehler- und Sicherheits-Review umgesetzt (siehe CHANGELOG)

### v0.4.0 (fertig)
- [x] Reservierung live bis zur Anmeldung geprüft, echte Knopftexte
- [x] Mehrere Stück bis Preisgrenze, Anmeldung testen
- [x] Zweites Review (Alarm-Cooldown, unbekannt ≠ Wechsel, Fehler-Isolierung, Rate-Limit)

### v0.5.0 (fertig)
- [x] Weitere PLZ für echten 100-km-Umkreis
- [x] Echte Test-Reservierung aus der Oberfläche

### v0.6.0 (fertig)
- [x] Online-Warenkorb vorbereiten (Lieferung, Zielmenge, nie zur Kasse) – live geprüft

### v0.7.0 (fertig)
- [x] Alle Märkte im Umkreis über Marktliste + Bestand nach Marktnummern (Köln 100 km: 56 Märkte, 6 Abfragen) – live geprüft

### Als Nächstes
1. **Auf dem Pi verifizieren:** Antwortet OBI vom Heimanschluss genauso? 
2. **Mit Konto testen:** „Anmeldung testen“, dann Testlauf mit günstigem Artikel; Schritte nach der Anmeldung anhand der Bildschirmfotos prüfen.
3. **Messdaten auswerten:** Wie viele Minuten bleibt ein Artikel verfügbar? Danach Intervalle feinjustieren.
4. Entitäten über MQTT Discovery (bleiben über Neustarts erhalten, mit `unique_id`).

### Später
- Neue Listungen erkennen: Suchbegriff beobachten, neue Artikelnummer → Alarm (z. B. für noch nicht gelistete Geräte).
- Mehrere Händler pro Produkt, Versandkosten und Gutscheine im Effektivpreis.
- Weitere Adapter (MediaMarkt, Cyberport, …) nach demselben Vorgehen: robots.txt prüfen, maschinenlesbares Signal finden, echte Fixtures sammeln, dann Adapter. Amazon zuletzt oder gar nicht (Bot-Schutz, Nutzungsbedingungen).
- Vorgefertigte Images über GitHub Container Registry, damit der Build auf dem Pi entfällt.
- Betrieb als eigenständiger Container (z. B. Proxmox): HA-URL + Long-Lived-Token statt Supervisor-API.
