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
| Online bestellbar | abwechselnd Produktkachel auf der OBI-Suchseite und Produktseite (503/404 = „Produktseite offline“), jeweils die andere als Ersatz | tagsüber alle 30 s, nachts alle 2 Min. |
| Marktbestand im Umkreis | OBIs Verfügbarkeitsabfrage mit deiner PLZ und Bestand nach Marktnummern (alle Märkte im Umkreis) | tagsüber alle 3 Min., nachts alle 6 Min. |
| Ganz Deutschland | Bestand nach Marktnummern, rollierend | in 20 Min. einmal komplett (nachts 40), sofort komplett, wenn der Artikel wieder aktiv wird |
| Marktliste | OBIs Marktverzeichnis | einmal pro Woche |
| OBI-Anmeldung | Anmeldung im Browser auffrischen (nur mit Auto-Reservierung oder Online-Warenkorb) | alle 12 Stunden; nach 2 Fehlschlägen Pause bis zum Neustart (Schutz vor Kontosperre) |

* Vor einem **Online-Alarm** prüft das Add-on dieselbe Seite nach 3 Sekunden noch einmal. Vor einem **Markt-Alarm** fragt es nach 15 Sekunden genau die gemeldeten Märkte noch einmal ab (1–2 Abfragen). So löst eine kurz falsch geladene Seite keinen Fehlalarm aus.
* **Vorwarnung:** Springt die Produktseite nach mindestens 30 Minuten „offline“ (HTTP 503) wieder auf aktiv, kommt ein **leiser** Push „Seite wieder online“. Dann ist Nachschub wahrscheinlich, und das Add-on prüft sofort ganz Deutschland.
* Bei normalen Fehlern (z. B. Zeitüberschreitung) wird das Intervall automatisch **verdoppelt**, bis maximal 30 Minuten.
* Findet das Add-on länger als 60 Minuten keinen gültigen Status, kommt die Warnung **„Tracker blind“**.
* Bei jeder Änderung wird ein **Beleg** (Seitenkopie) unter `/data/snapshots` gespeichert. Die Oberfläche zeigt, wie viele Minuten ein Artikel jeweils verfügbar war.

Hinweis zum Marktbestand: OBI sperrt diese Abfrage in seiner `robots.txt` für Bots. Sie läuft ohne Login. Wenn du das nicht willst, schalte **Marktbestand prüfen** aus.

## Schutz vor einer Sperre deiner IP

* **Sperr-Erkennung:** Antwortet OBI mit 401, 403 oder 429, mit seiner Seite „Access blocked“ (Fehlercode `OBI-WAF-…`), mit einer leeren 404 auf der Suchseite oder mit einer Captcha-Seite, stoppt das Add-on sofort **alle** Abfragen für die eingestellte Pause (Standard 60 Minuten). Du bekommst einen Push, und noch einen, sobald es wieder läuft. Danach versucht es genau eine Abfrage; ist die wieder gesperrt, folgt die nächste Pause ohne weiteren Push.
* **Gleichmäßig statt gebündelt:** Online wechseln sich Suchseite und Produktseite ab, jede Seite ist also nur jede Minute dran. Ganz Deutschland wird nicht auf einmal, sondern verteilt auf die Marktrunden abgefragt. Ist ein Artikel bei OBI offline, kostet eine Marktrunde nur eine Abfrage. Auch „Jetzt prüfen“ fragt höchstens alle 20 Sekunden (Markt: 60 Sekunden).
* **Menge (live gemessen, Midea aktiv, Köln 100 km):** pro Produkt tagsüber rund 120 Online-Abfragen und 200–240 Markt-Abfragen pro Stunde, nachts gut ein Drittel davon (online ein Viertel, Märkte die Hälfte). Ist der Artikel offline, fallen die Markt-Abfragen auf 20 pro Stunde. Wem das zu viel ist: **Online-Prüfung tagsüber** auf 60 s, **Ganz Deutschland komplett alle** auf 40 Min.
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

Du trägst nur **deine eigene PLZ** und den **Umkreis** ein. Das Add-on kümmert sich um den Rest:

1. Einmal pro Woche lädt es OBIs **Marktliste**. Sie enthält alle rund 360 Märkte in Deutschland mit ihrer Lage.
2. Daraus wählt es alle Märkte, die in Luftlinie im Umkreis deiner PLZ liegen. Um Köln sind das bei 100 km 56 Märkte.
3. Bei jeder Prüfung fragt es den Bestand **aller dieser Märkte** ab. OBI erlaubt bis zu 10 Märkte pro Abfrage. Dazu kommt die Abfrage für deine PLZ, die für die 12 nächsten Märkte auch Preis und genaue Entfernung liefert.

Live geprüft (Köln, 100 km): **6 Abfragen** für alle 56 Märkte, Dauer rund 10 Sekunden. Höchstens 12 Pakete pro Produkt und Durchlauf, also 120 Märkte, die nächsten zuerst. Ist ein Artikel ganz offline (HTTP 503), bricht die Prüfung nach dem ersten Paket ab.

Reserviert wird im **nächstgelegenen** Markt mit genug Bestand. Für weiter entfernte Märkte kennt das Add-on den Preis nicht und nimmt für Preisgrenzen den Online-Preis.

**Weitere Postleitzahlen** brauchst du nur, wenn du **Alle Märkte im Umkreis** ausschaltest. Dann gilt wieder: pro PLZ nur die 12 nächsten Märkte.

Reservierte Ware holst du **im Markt** ab, OBI liefert sie nicht nach Hause.

## Ganz Deutschland

OBI hat keine Abfrage „irgendwo vorrätig?“ (live geprüft). Mit **Ganz Deutschland** (Standard: an) prüft das Add-on deshalb zusätzlich alle Märkte außerhalb des Umkreises:

* **rollierend:** pro Marktrunde ein Teil, sodass alle rund 300 übrigen Märkte in **20 Minuten** einmal dran sind (nachts 40; weil jede Runde selbst etwa eine halbe Minute dauert, real eher 25 bzw. 45). Pro Runde sind das etwa 5 zusätzliche Abfragen.
* **sofort komplett**, wenn der Artikel bei OBI nach mindestens 30 Minuten offline wieder aktiv wird (live: 38 Abfragen in 90 Sekunden). Dann ist Nachschub am wahrscheinlichsten. Höchstens einmal pro Stunde, ein kurzer Aussetzer von OBI löst das nicht aus.
* **Fundorte:** Märkte, in denen Bestand gemeldet wurde, fragt das Add-on danach in jeder Runde mit ab (die 10 nächsten, eine Abfrage). So merkt es schnell, wenn sie leer sind oder wieder etwas da ist.
* Ist der Artikel offline, wird nichts davon abgefragt.

Der Alarm ist auch für weit entfernte Märkte laut und nennt die Entfernung („Außerhalb deines Umkreises“). Mit **Auch weit weg reservieren** (Standard: an) reserviert die Automatik im nächsten Markt mit Bestand, egal wo. Ausgeschaltet gibt es für Märkte außerhalb des Umkreises nur den Alarm. Bedenke die Fahrt: OBI hält reservierte Ware 3 Werktage. Pro Produkt gibt es nur eine automatische Reservierung. Taucht später Bestand **in deinem Umkreis** auf, kommt ein eigener lauter Alarm („Jetzt auch im Umkreis“). War weit weg schon reserviert, buchst du selbst um; war es nur ein Alarm (weit weg aus), reserviert die Automatik jetzt im Umkreis. Für 2 Stück fährt die Automatik nur innerhalb deines Umkreises zu einem weiteren Markt; sonst nimmt sie lieber 1 Stück im nächsten Markt.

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
* nur dieser eine Artikel; leitet die Produktseite auf einen anderen Artikel um, bricht es ab. Im Warenkorb muss der Artikel mit seiner Nummer verlinkt sein
* nur der eine gewählte Markt, genau ein Versuch, höchstens 5 Stück. Steht im Warenkorb ein anderer Markt, bricht es ab
* nur Märkte mit bekannter Entfernung im Umkreis
* Abbruch, wenn der Markt „Reservieren & Abholen“ nicht anbietet
* Abbruch, wenn der Warenkorb vorher nicht leer ist oder sich nicht lesen lässt
* Abbruch, wenn mehr Stück im Warenkorb landen als gewünscht
* Abbruch bei allem, was nach Bezahlen aussieht („Jetzt kaufen und reservieren“, „Zur Kasse“, „Zahlart“ …)
* maximal eine echte Reservierung pro Produkt. Alles nach dem Klick auf „Jetzt reservieren“ ohne klare Bestätigung gilt als „unklar“ und zählt ebenfalls: Es kommt ein lauter Push zum Prüfen, aber keine zweite automatische Reservierung. Danach unter ⓘ **Reserviert-Markierung löschen**, wenn nichts reserviert wurde
* nur Pflicht-Häkchen (AGB, Reservierungs- oder Nutzungsbedingungen), nie Newsletter, Werbung oder Einwilligungen
* nach einem Testlauf und bei jedem Abbruch vor dem Absenden nimmt das Add-on seinen Artikel wieder aus dem Warenkorb, nie andere Artikel

**Stand der Prüfung (Dezember 2026):**

| Schritt | Geprüft |
|---|---|
| Produktseite, Markt setzen, Reservieren & Abholen, In den Warenkorb, Menge auf 2, Weiter zur Reservierung, Anmeldefenster, Warenkorb leeren | live auf obi.de (Testlauf ohne Konto) |
| Anmeldeformular (E-Mail, Passwort, „Anmelden“) | live erkannt, nicht abgeschickt |
| Schritte nach der Anmeldung („Reservierung prüfen“, „Jetzt reservieren“) | Knopftexte aus OBIs Seitencode, im Test-Shop geprüft, live noch nicht |

Der letzte Teil lässt sich nur mit deinem Konto prüfen. Dafür sind „Anmeldung testen“ und der Testlauf da. Der Push-Alarm kommt immer zuerst, die Reservierung läuft nur zusätzlich. Scheitert sie, bekommst du sofort einen zweiten Push mit Link zum selbst Reservieren.

Risiko: OBI sperrt Warenkorb und Kasse in der `robots.txt` für Bots. Eine Sperre deines Kontos ist nicht ausgeschlossen.

## Online bestellen: Warenkorb vorbereiten

Online bestellt und bezahlt das Add-on **nicht**. Es kann dir aber den Warenkorb vorbereiten:

1. In der Konfiguration **Online-Warenkorb vorbereiten** einschalten. Das OBI-Konto muss eingetragen sein.
2. Beim Produkt den Schalter **Automatik** einschalten.
3. Wird das Produkt online bestellbar, kommt zuerst der laute Alarm. Danach meldet sich das Add-on an, wählt **Lieferung nach Hause** und legt die Zielmenge in **deinen** OBI-Warenkorb, z. B. 2 Stück bis 900 €.
4. Ein zweiter Push „liegt im Warenkorb“ öffnet den Warenkorb. In der OBI-App angemeldet siehst du ihn dort ebenfalls. **„Jetzt sicher zur Kasse“ und Bezahlen machst du selbst.**

Gut zu wissen:
* Ein Artikel im Warenkorb ist **nicht reserviert**. Wer schneller bezahlt, bekommt ihn.
* Liegt der Artikel schon im Warenkorb, legt das Add-on ihn kein zweites Mal hinein.
* Zum Ausprobieren: unter ⓘ **In Online-Warenkorb legen** bei einem günstigen, online bestellbaren Artikel. Danach im Warenkorb wieder entfernen.
* Eine **Auto-Reservierung** bricht ab, solange etwas im Warenkorb liegt. So landet nichts versehentlich mit in der Reservierung. Wenn beides gleichzeitig verfügbar wird, bestellst du online oder leerst den Warenkorb und reservierst selbst.
* Gezahlt wird bei OBI über Klarna (Rechnung, Sofort, Raten), Kreditkarte, PayPal, Apple Pay oder Google Pay. Diese Schritte bestätigst du selbst, deshalb gibt es keinen automatischen Kauf.

Geprüft im Dezember 2026, live auf obi.de ohne Konto, mit einem günstigen Artikel: „Lieferung nach Hause“ gewählt, 2 Stück im Warenkorb („2 Artikel zur Lieferung“), Halt vor „Jetzt sicher zur Kasse“.

## Datenschutz

Alle Einstellungen, die Datenbank, Belege, Bildschirmfotos und das Browser-Profil liegen ausschließlich im Datenordner des Add-ons auf deinem Gerät. Das Add-on sendet nichts an Dritte außer den Abrufen bei OBI und den Meldungen an deine Home-Assistant-Instanz. Die Entfernungen berechnet es lokal.

Der Browser für Reservierung und Warenkorb lädt nur Seiten von obi.de. Werbung, Tracking und andere fremde Skripte blockiert das Add-on. Er bekommt auch keine Zugangsschlüssel des Add-ons (z. B. den Home-Assistant-Token). Auf Bildschirmfotos sind E-Mail- und Passwortfelder geschwärzt.

Bildschirmfotos der Reservierungen (Kasse und Konto, also z. B. Name und Telefonnummer) bleiben 30 Tage, höchstens die letzten 20 Läufe. Beim Entfernen eines Produkts werden seine Fotos mit gelöscht. Fotos und Browser-Profil (Anmeldung bei OBI) landen in Home-Assistant-Backups. Wer das nicht möchte, schließt das Add-on vom Backup aus oder löscht die Fotos vorher.

Die Lage der Postleitzahlen stammt von [GeoNames](https://www.geonames.org) (Lizenz [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)) und liegt dem Add-on bei.

## Hinweise

* Das Image ist rund 1,5 GB groß (Chromium für die Reservierung). Der erste Build auf einem Raspberry Pi kann 10–20 Minuten dauern.
* Unterstützt: Raspberry Pi 4/5 (aarch64) und amd64.
