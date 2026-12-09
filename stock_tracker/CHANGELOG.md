# Changelog

## 0.3.0

Geprüft gegen die echte OBI-Seite, dazu ein Fehler- und Sicherheits-Review.

- OBI-Sperrseite „Access blocked“ (`OBI-WAF-…`) wird als Sperre erkannt, auch auf der Produktseite (vorher: „Produktseite offline“)
- Suche ohne Treffer (404 mit Inhalt) ist keine Sperre mehr; Suche nach Artikelnummer, die direkt auf die Produktseite leitet, wird erkannt
- Marktbestand: Entfernung aus `pickupDistance`; 503 der Abfrage gilt als „Artikel offline“ statt Fehler
- Systemweiter Proxy von Home Assistant wird genutzt, wenn kein eigener Proxy eingetragen ist
- Reservierung: ein nackter Knopf „Reservieren“ gilt als letzter Schritt (der Testlauf konnte ihn vorher als „weiter“ anklicken), Newsletter- und Werbe-Häkchen bleiben aus, nur noch ein Versuch im nächstgelegenen Markt, „unklar“ zählt als reserviert, Warenkorb wird nach dem Testlauf geleert
- Entitäten werden alle 30 Minuten neu gesendet (überstehen einen Neustart von Home Assistant)
- Alte Fehler-Ereignisse werden aufgeräumt
- Sicherheit: nur Links zu `https://www.obi.de` werden angenommen und angezeigt, strenge Content-Security-Policy, schreibende Anfragen nur als JSON (Schutz vor CSRF), Zahlen begrenzt, Name des Benachrichtigungsdienstes geprüft, Zugangsdaten in Fehlermeldungen geschwärzt

## 0.2.0

- Sperr-Erkennung: Bei 401/403/429, 404 auf der Suche oder Captcha stoppen alle Abfragen für eine einstellbare Pause (Standard 60 Min.), mit Push beim Sperren und beim Freiwerden
- Marktbestand standardmäßig nur noch alle 5 Minuten
- Optionaler Proxy (HTTP oder SOCKS5) nur für die Abfragen des Trackers und den Reservierungs-Browser
- Oberfläche zeigt Sperre und Proxy-Status

## 0.1.0

- Erste Version
- OBI: Online-Status aus der Suchkachel, Produktseite als Ersatz (503 = „Produktseite offline“)
- OBI: Marktbestand im Umkreis über die Verfügbarkeitsabfrage (abschaltbar)
- Tagsüber/nachts unterschiedliche Intervalle, Zufallsversatz, automatische Bremse bei Fehlern
- Bestätigungsabfrage vor jedem Alarm, Warnung „Tracker blind“
- Laute Android-Push-Nachricht (Wecker-Kanal), Entitäten in Home Assistant
- Automatische Reservierung („Reservieren & Abholen“) mit Testlauf, Leitplanken und Bildschirmfotos
- Oberfläche im Onyx-Stil
