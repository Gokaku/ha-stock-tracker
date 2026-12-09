# Stock Tracker

Überwacht, ob ein Artikel bei OBI online bestellbar oder in einem Markt in deiner Nähe vorrätig ist. Meldet sich per lautem Push auf dem Handy und reserviert auf Wunsch automatisch.

## Einrichten

1. Add-on starten und **In Seitenleiste anzeigen** aktivieren.
2. Unter **Konfiguration** mindestens eintragen:
   - **Notify-Dienst** ohne `notify.`, z. B. `mobile_app_galaxy_s25_ultra`. Den Namen findest du unter Entwicklerwerkzeuge → Aktionen, wenn du `mobile_app` eintippst.
   - **Postleitzahl** für den Marktbestand.
   - **Weitere Postleitzahlen**, wenn du mehr als die nächsten Märkte willst (siehe unten).
3. In der Seitenleiste **Stock Tracker** öffnen → **Produkt hinzufügen** → OBI-Link einfügen. Als Suchbegriff ein Wort, mit dem die OBI-Suche den Artikel auf der ersten Seite zeigt (für die Midea PortaSplit: `portasplit`).
4. **Test-Push senden** antippen. Das Handy sollte auch im Lautlos-Modus klingeln.

## So prüft das Add-on

| Was | Quelle | Wie oft (Standard) |
|---|---|---|
| Online bestellbar | Produktkachel auf der OBI-Suchseite | tagsüber jede Minute, nachts alle 10 Min. |
| Ersatz, falls die Kachel fehlt | Produktseite (503/404 = „Produktseite offline“) | wie oben |
| Marktbestand im Umkreis | OBIs Verfügbarkeitsabfrage mit deiner PLZ | tagsüber alle 5 Min. |

* Vor jedem Alarm wird nach 15 Sekunden **noch einmal geprüft**, damit eine kurz falsch geladene Seite keinen Fehlalarm auslöst.
* Bei normalen Fehlern (z. B. Zeitüberschreitung) wird das Intervall automatisch **verdoppelt**, bis maximal 30 Minuten.
* Findet das Add-on länger als 60 Minuten keinen gültigen Status, kommt die Warnung **„Tracker blind“**.
* Bei jeder Änderung wird ein **Beleg** (Seitenkopie) unter `/data/snapshots` gespeichert. Die Oberfläche zeigt, wie viele Minuten ein Artikel jeweils verfügbar war.

Hinweis zum Marktbestand: OBI sperrt diese Abfrage in seiner `robots.txt` für Bots. Sie läuft ohne Login. Wenn du das nicht willst, schalte **Marktbestand prüfen** aus.

## Schutz vor einer Sperre deiner IP

* **Sperr-Erkennung:** Antwortet OBI mit 401, 403 oder 429, mit seiner Seite „Access blocked“ (Fehlercode `OBI-WAF-…`), mit einer leeren 404 auf der Suchseite oder mit einer Captcha-Seite, stoppt das Add-on sofort **alle** Abfragen für die eingestellte Pause (Standard 60 Minuten). Du bekommst einen Push, und noch einen, sobald es wieder läuft. Danach versucht es genau eine Abfrage; ist die wieder gesperrt, folgt die nächste Pause ohne weiteren Push.
* **Zurückhaltende Intervalle:** Online-Status über die erlaubte Suchseite jede Minute, die für Bots gesperrte Marktbestands-Abfrage nur alle 5 Minuten. Auch „Jetzt prüfen“ fragt höchstens alle 20 Sekunden (Markt: 60 Sekunden).
* **VPN meist keine Lösung:** OBI sperrt Rechenzentrums-Adressen von sich aus (Seite „Access blocked“, Fehlercode `OBI-WAF-HOSTING`). Das trifft die meisten VPN-Anbieter, Cloud-Server und günstige Proxys, auch ohne dass du viele Abfragen schickst. Am zuverlässigsten läuft das Add-on über deinen normalen Heimanschluss.
* **Proxy (optional):** Unter **Proxy** kannst du einen SOCKS5- oder HTTP-Proxy eintragen. Sinnvoll ist das nur mit einer privaten Anschluss-IP (z. B. ein zweiter Anschluss oder ein „Residential“-Proxy); einen VPN-Proxy blockt OBI wie oben beschrieben (`socks5://benutzer:passwort@host:1080`). Dann laufen nur die Abfragen des Trackers darüber, nicht dein restliches Internet. Der Browser für die Reservierung kann SOCKS5 nicht mit Benutzername/Passwort nutzen und läuft in dem Fall direkt; ein HTTP-Proxy mit Login funktioniert für beides.
* **Falls es doch passiert:** Zum Bestellen das Handy über mobile Daten nutzen (andere IP). Bei den meisten Anschlüssen bringt ein Neuverbinden des Routers eine neue IP (Fritz!Box: Internet → Online-Monitor → Neu verbinden).

## Nur genau dein Artikel

Der Tracker wertet nur die eingetragene Artikelnummer aus. Ähnliche Angebote in derselben Suche, z. B. die kleinere „PortaSplit Cool“ (2191158911022, kann nicht heizen), lösen nie einen Alarm aus.

Kommt das Produkt kurz rein und wieder raus, klingelt es höchstens alle 10 Minuten einmal. Jede Änderung steht trotzdem im Verlauf.

## Entitäten in Home Assistant

Pro Produkt (Beispiel Artikel 8620890):

* `sensor.stock_tracker_obi_8620890_online` – `bestellbar`, `nicht_bestellbar`, `seite_offline` oder `unbekannt`, mit Preis als Attribut
* `binary_sensor.stock_tracker_obi_8620890_verfuegbar` – `on`, sobald online bestellbar oder in einem Markt im Umkreis vorrätig
* `sensor.stock_tracker_obi_8620890_maerkte` – Anzahl Märkte mit Bestand, Liste als Attribut

Damit kannst du eigene Automationen bauen. Die Entitäten erscheinen nach dem ersten Check und nach jedem Neustart von Home Assistant erneut.

## Märkte im Umkreis

OBI meldet pro Postleitzahl nur die **12 nächsten Märkte**. In Köln reicht das nur bis rund 25 km, auf dem Land weiter. Für 100 km trägst du unter **Weitere Postleitzahlen** die PLZ von 2–4 Orten ein, die etwa 40–80 km entfernt in verschiedenen Richtungen liegen. Das Add-on fragt alle ab und führt die Märkte zusammen. Märkte aus weiteren PLZ zählen immer und stehen als „x km von PLZ“ in der Liste. Reserviert wird trotzdem im nächstgelegenen Markt mit genug Bestand, zuerst um deine Heim-PLZ.

Jede weitere PLZ ist eine zusätzliche Abfrage alle 5 Minuten. Mehr als 3–4 sind nicht nötig.

Reservierte Ware holst du **im Markt** ab, OBI liefert sie nicht nach Hause. Weiter weg zu reservieren lohnt sich nur, wenn du auch hinfahren würdest.

## Mehrere Stück bei gutem Preis

Pro Produkt kannst du unter ⓘ **Mehr Stück bis Preis** und **Stückzahl** eintragen, z. B. 900 € und 2. Liegt der OBI-Preis (ohne Rabatt) bei 900 € oder darunter, reserviert das Add-on 2 Stück, sonst 1. Ist der Preis unbekannt, bleibt es vorsichtig bei 1. Der Alarm nennt die Zielmenge.

Hat der nächste Markt nicht genug, nimmt es den nächsten Markt, der die ganze Menge hat. Hat keiner genug, reserviert es im nächsten Markt so viele, wie dort sind.

## Automatische Reservierung

Nutzt „Reservieren & Abholen“: kostenlos, bezahlt wird im Markt. OBI hält die Ware 3 Werktage für dich zurück.

1. In der Konfiguration **Automatisch reservieren** einschalten und **OBI-Konto E-Mail/Passwort** eintragen. Die Daten bleiben nur auf deinem Gerät.
2. In der Oberfläche unter Einstellungen auf **Anmeldung testen** tippen. Das Add-on meldet sich an, ohne etwas in den Warenkorb zu legen, und bleibt angemeldet. Im Ernstfall muss es sich dann nicht erst anmelden.
3. **Nur Testlauf** angeschaltet lassen. Einen günstigen Artikel hinzufügen, der gerade in einem Markt vorrätig ist, und unter ⓘ → **Reservierung testen** antippen.
4. Unter **Reservierungen** die Bildschirmfotos ansehen. Ist der Testlauf bis „letzter Schritt“ gekommen, **Nur Testlauf** ausschalten.
5. **Echter Test:** einen günstigen Artikel hinzufügen, z. B. eine kleine Pflanze, die im Markt vorrätig ist, und unter ⓘ **Echt reservieren** antippen. Das Add-on reserviert mit deinem Konto im nächsten Markt mit Bestand. Danach in der OBI-App oder im OBI-Konto unter deinen Bestellungen stornieren, oder einfach nicht abholen: Nach 3 Werktagen verfällt die Reservierung. Das Add-on storniert nicht selbst. Den Test-Artikel danach in der Liste entfernen.
6. Beim gewünschten Produkt den Schalter **Auto-Reservierung** einschalten.

Leitplanken:
* nur dieser eine Artikel; leitet die Produktseite auf einen anderen Artikel um, bricht es ab
* nur der eine gewählte Markt, genau ein Versuch, höchstens 5 Stück
* Abbruch, wenn der Markt „Reservieren & Abholen“ nicht anbietet
* Abbruch, wenn der Warenkorb vorher nicht leer ist
* Abbruch, wenn mehr Stück im Warenkorb landen als gewünscht
* Abbruch bei allem, was nach Bezahlen aussieht („Jetzt kaufen und reservieren“, „Zur Kasse“, „Zahlart“ …)
* maximal eine echte Reservierung pro Produkt; auch ein unklares Ergebnis zählt, dann kommt ein Push zum Prüfen
* nur Pflicht-Häkchen (AGB, Datenschutz), nie Newsletter oder Werbung
* nach einem Testlauf wird der Warenkorb wieder geleert

**Stand der Prüfung (Dezember 2026):**

| Schritt | Geprüft |
|---|---|
| Produktseite, Markt setzen, Reservieren & Abholen, In den Warenkorb, Menge auf 2, Weiter zur Reservierung, Anmeldefenster, Warenkorb leeren | live auf obi.de (Testlauf ohne Konto) |
| Anmeldeformular (E-Mail, Passwort, „Anmelden“) | live erkannt, nicht abgeschickt |
| Schritte nach der Anmeldung („Reservierung prüfen“, „Jetzt reservieren“) | Knopftexte aus OBIs Seitencode, im Test-Shop geprüft, live noch nicht |

Der letzte Teil lässt sich nur mit deinem Konto prüfen. Dafür sind „Anmeldung testen“ und der Testlauf da. Der Push-Alarm kommt immer zuerst, die Reservierung läuft nur zusätzlich. Scheitert sie, bekommst du sofort einen zweiten Push mit Link zum selbst Reservieren.

Risiko: OBI sperrt Warenkorb und Kasse in der `robots.txt` für Bots. Eine Sperre deines Kontos ist nicht ausgeschlossen.

## Online bestellen

Das Add-on bestellt **nicht** automatisch online. Bei Online-Bestellstatus kommt der laute Alarm mit Link und Zielmenge, bestellen musst du selbst. Gründe:

* Bezahlt wird über Klarna (Rechnung, Sofort, Raten), Kreditkarte oder PayPal. Klarna und PayPal fragen in eigenen Fenstern oft eine Bestätigung per SMS-Code oder App ab. Das lässt sich nicht verlässlich automatisieren.
* Ein Fehlklick ist hier ein echter, kostenpflichtiger Kauf, keine kostenlose Reservierung.

Am schnellsten geht es, wenn in deinem OBI-Konto Adresse und Zahlart schon gespeichert sind und du in der OBI-App angemeldet bist.

## Datenschutz

Alle Einstellungen, die Datenbank, Belege, Bildschirmfotos und das Browser-Profil liegen ausschließlich im Datenordner des Add-ons auf deinem Gerät. Das Add-on sendet nichts an Dritte außer den Abrufen bei OBI und den Meldungen an deine Home-Assistant-Instanz.

## Hinweise

* Das Image ist rund 1,5 GB groß (Chromium für die Reservierung). Der erste Build auf einem Raspberry Pi kann 10–20 Minuten dauern.
* Unterstützt: Raspberry Pi 4/5 (aarch64) und amd64.
