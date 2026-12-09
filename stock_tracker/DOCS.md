# Stock Tracker

Überwacht, ob ein Artikel bei OBI online bestellbar oder in einem Markt in deiner Nähe vorrätig ist. Meldet sich per lautem Push auf dem Handy und reserviert auf Wunsch automatisch.

## Einrichten

1. Add-on starten und **In Seitenleiste anzeigen** aktivieren.
2. Unter **Konfiguration** mindestens eintragen:
   - **Notify-Dienst** ohne `notify.`, z. B. `mobile_app_galaxy_s25_ultra`. Den Namen findest du unter Entwicklerwerkzeuge → Aktionen, wenn du `mobile_app` eintippst.
   - **Postleitzahl** für den Marktbestand.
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
* **Zurückhaltende Intervalle:** Online-Status über die erlaubte Suchseite jede Minute, die für Bots gesperrte Marktbestands-Abfrage nur alle 5 Minuten.
* **VPN meist keine Lösung:** OBI sperrt Rechenzentrums-Adressen von sich aus (Seite „Access blocked“, Fehlercode `OBI-WAF-HOSTING`). Das trifft die meisten VPN-Anbieter, Cloud-Server und günstige Proxys, auch ohne dass du viele Abfragen schickst. Am zuverlässigsten läuft das Add-on über deinen normalen Heimanschluss.
* **Proxy (optional):** Unter **Proxy** kannst du einen SOCKS5- oder HTTP-Proxy eintragen. Sinnvoll ist das nur mit einer privaten Anschluss-IP (z. B. ein zweiter Anschluss oder ein „Residential“-Proxy); einen VPN-Proxy blockt OBI wie oben beschrieben (`socks5://benutzer:passwort@host:1080`). Dann laufen nur die Abfragen des Trackers darüber, nicht dein restliches Internet. Der Browser für die Reservierung kann SOCKS5 nicht mit Benutzername/Passwort nutzen und läuft in dem Fall direkt; ein HTTP-Proxy mit Login funktioniert für beides.
* **Falls es doch passiert:** Zum Bestellen das Handy über mobile Daten nutzen (andere IP). Bei den meisten Anschlüssen bringt ein Neuverbinden des Routers eine neue IP (Fritz!Box: Internet → Online-Monitor → Neu verbinden).

## Entitäten in Home Assistant

Pro Produkt (Beispiel Artikel 8620890):

* `sensor.stock_tracker_obi_8620890_online` – `bestellbar`, `nicht_bestellbar`, `seite_offline` oder `unbekannt`, mit Preis als Attribut
* `binary_sensor.stock_tracker_obi_8620890_verfuegbar` – `on`, sobald online bestellbar oder in einem Markt im Umkreis vorrätig
* `sensor.stock_tracker_obi_8620890_maerkte` – Anzahl Märkte mit Bestand, Liste als Attribut

Damit kannst du eigene Automationen bauen. Die Entitäten erscheinen nach dem ersten Check und nach jedem Neustart von Home Assistant erneut.

## Automatische Reservierung

Nutzt „Reservieren & Abholen“: kostenlos, bezahlt wird im Markt. OBI hält die Ware laut Produktseite 3 Werktage für dich zurück.

1. In der Konfiguration **Automatisch reservieren** einschalten und **OBI-Konto E-Mail/Passwort** eintragen. Die Daten bleiben nur auf deinem Gerät.
2. **Nur Testlauf** angeschaltet lassen.
3. Einen günstigen Artikel hinzufügen, der gerade in einem Markt vorrätig ist, und unter ⓘ → **Reservierung testen** antippen.
4. Unter **Reservierungen** die Bildschirmfotos ansehen. Wenn der Testlauf bis „letzter Schritt“ gekommen ist, **Nur Testlauf** ausschalten.
5. Beim gewünschten Produkt den Schalter **Auto-Reservierung** einschalten.

Leitplanken: nur dieser eine Artikel, Menge 1, nur der nächstgelegene Markt im Umkreis, genau ein Versuch, maximal eine echte Reservierung pro Produkt (auch ein unklares Ergebnis zählt, dann kommt ein Push zum Prüfen), Abbruch bei allem, was nach Bezahlen aussieht, und bei mehr als einem Artikel im Warenkorb. Nur Pflicht-Häkchen (AGB, Datenschutz) werden gesetzt, nie Newsletter oder Werbung. Nach einem Testlauf entfernt das Add-on den Artikel wieder aus dem Warenkorb. Leere vorher deinen OBI-Warenkorb.

**Wichtig:** Der Reservierungsablauf bei OBI wurde beim Bau nicht live durchgeklickt, sondern gegen einen nachgebauten Test-Shop geprüft. Der erste Testlauf zeigt, ob OBIs Button-Texte passen. Klemmt er, helfen die Bildschirmfotos beim Anpassen. Der Push-Alarm kommt immer zuerst, die Reservierung läuft nur zusätzlich.

Risiko: OBI sperrt Warenkorb und Kasse in der `robots.txt` für Bots. Eine Sperre deines Kontos ist nicht ausgeschlossen.

## Datenschutz

Alle Einstellungen, die Datenbank, Belege, Bildschirmfotos und das Browser-Profil liegen ausschließlich im Datenordner des Add-ons auf deinem Gerät. Das Add-on sendet nichts an Dritte außer den Abrufen bei OBI und den Meldungen an deine Home-Assistant-Instanz.

## Hinweise

* Das Image ist rund 1,5 GB groß (Chromium für die Reservierung). Der erste Build auf einem Raspberry Pi kann 10–20 Minuten dauern.
* Unterstützt: Raspberry Pi 4/5 (aarch64) und amd64.
