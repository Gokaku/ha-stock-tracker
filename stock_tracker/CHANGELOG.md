# Changelog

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
