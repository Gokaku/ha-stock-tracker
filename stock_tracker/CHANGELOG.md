# Changelog

## 0.8.1

Zweite Prüfung über die Korrekturen von 0.8.0.

- **Online:** Die Produktseite ist jetzt maßgeblich. Sagt die Suchseite etwas anderes als die Produktseite vor höchstens 3 Minuten, gilt die Produktseite. Vorher konnte der Zustand nach einem Ausverkauf mit offline gegangener Seite auf „bestellbar“ hängen bleiben, und der Alarm beim nächsten Nachschub wäre ausgeblieben. Nach einem Neustart beendet erst die Produktseite den Zustand „offline“.
- **Bestand im Umkreis nach Fernbestand:** Die Gegenprobe prüft nur die neuen Märkte im Umkreis. Ein Aussetzer setzt den schon bestätigten Fernbestand nicht mehr auf „ausverkauft“, also kein zweiter lauter Alarm. Lässt OBI den Markt eine Runde lang weg, kommt „Jetzt auch im Umkreis“ nicht noch einmal (20 Minuten Gedächtnis).
- **Sperre während der Komplettsuche:** Die Suche über ganz Deutschland wird nachgeholt, statt verloren zu gehen.
- **Fernmärkte:** Ein Fundort, den OBI nicht mehr in der Antwort liefert, wird nach 5 Runden vergessen; vorher blieb jede Runde „unvollständig“.
- **Oberfläche:** Unter der Marktliste steht jetzt, wie viele Märkte in ganz Deutschland zusätzlich geprüft werden. Sie erscheinen in der Liste nur, wenn sie Bestand haben.

## 0.8.0

So schnell wie möglich auf dem neuesten Stand, ohne die Abfragen zu bündeln.

- **Online alle 30 Sekunden** (bisher 60), nachts alle 2 Minuten (bisher 10). Suchseite und Produktseite wechseln sich ab, für OBI ist jede Seite also nur einmal pro Minute dran.
- **Schnellere Gegenprobe:** online nach 3 Sekunden über dieselbe Seite (bisher 15 Sekunden). Bewusst nicht über die andere Seite, denn die Suche kann der Produktseite hinterherhinken und würde echte Treffer verwerfen. Im Markt werden nach 15 Sekunden nur die gemeldeten Märkte noch einmal abgefragt (1–2 Abfragen statt einer ganzen Runde).
- **Vorwarnung „Seite wieder online“:** leiser Push, wenn die Produktseite nach mindestens 30 Minuten offline wieder erreichbar ist. Live gesehen: Die Midea ist seit Mitte Dezember wieder aktiv (899,99 €, noch nirgends vorrätig).
- **Ganz Deutschland:** Alle rund 357 OBI-Märkte, rollierend in 20 Minuten einmal komplett und sofort komplett, wenn der Artikel wieder aktiv wird. Märkte mit Bestand werden in jeder Runde mitgeprüft. Lauter Alarm mit Entfernung. Auto-Reservierung auch weit weg, abschaltbar mit „Auch weit weg reservieren“.
- **Märkte im Umkreis alle 3 Minuten** (bisher 5), nachts alle 6
- **Offline wird am HTTP-Status erkannt.** Eine leere Marktliste heißt nicht mehr „offline“; OBI liefert für die Midea gerade eine leere Liste, obwohl sie aktiv ist.
- **OBI-Anmeldung wird alle 12 Stunden aufgefrischt**, wenn Auto-Reservierung oder Online-Warenkorb an ist. Im Ernstfall muss sich das Add-on nicht erst anmelden. Klappt es nicht, kommt einmal ein Push. Fotos bleiben dabei nur bei Fehlern.
- Oberfläche: Hinweise „Ganz Deutschland“ und „OBI angemeldet“; Märkte außerhalb des Umkreises sind markiert

- Bestand **im Umkreis** löst einen eigenen Alarm (und die Reservierung) aus, auch wenn weit weg schon Bestand gemeldet war.
- Für 2 Stück fährt die Automatik nur innerhalb des Umkreises zu einem weiteren Markt, nicht quer durch Deutschland.
- Gegenprobe Markt: nicht bestätigter Bestand landet nicht mehr in Liste und Sensor. Fundorte weit weg bleiben nach einer leeren Abfrage noch einige Runden in der Prüfung (höchstens eine Abfrage extra pro Runde).
- Komplettsuche ganz Deutschland nur nach mindestens 30 Minuten offline und höchstens einmal pro Stunde, nicht nach einem kurzen 503.
- Auch bei sehr kleinem Umkreis läuft die Deutschland-Suche; Märkte im Umkreis über der Obergrenze von 120 kommen in die rollierende Suche.
- Online: Ist die Gegenprobe unlesbar, gibt es keinen Alarm (nächste Runde noch einmal).
- Jeder Online-Wechsel außer zu „bestellbar“ zählt erst, wenn die nächste Runde (andere Seite) ihn bestätigt. Sind sich Such- und Produktseite kurz uneinig, springt der Zustand nicht hin und her.
- Anmelden: Nach 2 Fehlschlägen (oder sofort bei „gesperrt“/„zu viele Versuche“) versucht das Add-on es bis zum nächsten Neustart nicht mehr, damit OBI das Konto nicht sperrt. Anmelde-Fotos verdrängen keine Reservierungsfotos mehr. Zugangsdaten werden auch in anderer Groß-/Kleinschreibung aus Meldungen entfernt.

**Wichtig nach dem Update:**
- Home Assistant behält deine bisherigen Werte. Für das neue Tempo in der Konfiguration setzen: **Online-Prüfung tagsüber 30**, **nachts 120**, **Märkte im Umkreis 180**.
- **Ganz Deutschland** und **Auch weit weg reservieren** sind ab jetzt an. Der Alarm kommt dann auch für weit entfernte Märkte laut (auch nachts), und die eine automatische Reservierung pro Produkt kann in einem weit entfernten Markt landen. Wer das nicht will: eins oder beide ausschalten.

## 0.7.5

Großes Review (Reservierung, Tracker, Sicherheit) mit drei unabhängigen Prüfungen.

**Reservierung**
- Nach dem Klick auf „Jetzt reservieren“ meldet das Add-on nie mehr „Fehler“, sondern „unklar“, auch bei Zeitlimit oder Absturz. Ein „Fehler“ hätte eine zweite Reservierung erlaubt. Liegt der Artikel danach noch im Warenkorb, heißt es „Vermutlich nicht reserviert – bitte prüfen“ mit lautem Push.
- Warenkorb nicht lesbar heißt jetzt Abbruch, vorher galt er als leer
- Im Warenkorb muss der Artikel mit seiner Nummer verlinkt sein (`/p/<Nummer>/…`, live geprüft). Empfehlungen zählen nicht. Steht dort ein anderer Markt als gewählt, bricht das Add-on ab.
- „In den Warenkorb“ über den Knopf der Kaufbox (live geprüft), nicht irgendeinen Knopf auf der Seite
- Aufräumen entfernt nur den eigenen Artikel, nie andere. Es läuft nach jedem Testlauf und bei jedem Abbruch vor dem Absenden, auch bei echten Läufen. Sonst würde ein liegengebliebener Artikel den nächsten Versuch blockieren.
- Pflicht-Häkchen nur noch für AGB, Reservierungs- oder Nutzungsbedingungen. „Datenschutz“ allein reicht nicht mehr, denn dahinter steckt oft eine Werbe-Einwilligung.
- Anmeldung nur über ein Formular mit „Anmelden“-Knopf, kein Abschicken per Enter in unbekannten Formularen
- Zeitlimit pro Lauf 6 statt 4 Minuten (Pi und langsame Bestätigung)
- Online-Warenkorb: „liegt schon drin“ wird an der Artikelnummer erkannt, nicht mehr am Namensanfang

**Tracker**
- Scheitert eine Teilabfrage des Marktbestands (HTTP 500, Zeitüberschreitung), wird „verfügbar“ nicht mehr zu „ausverkauft“. Vorher gab es danach einen zweiten lauten Alarm und eine zweite Auto-Reservierung. „Ausverkauft“ wird erst nach einer Gegenprobe übernommen.
- Märkte ohne bekannte Entfernung lösen keinen Alarm und keine Reservierung mehr aus (vorher zählten sie als „im Umkreis“)
- Tag/Nacht: „00:00–24:00“ bedeutet jetzt ganztags Tag, vorher war es ganztags Nacht
- Ein Produkt, das während einer Prüfung gelöscht wird, bricht die Runde nicht mehr ab
- Ist die Suche gestört, wird trotzdem die Produktseite geprüft
- Erkennt eine Schleife eine Sperre, stellt die andere ihre Abfragen sofort ein
- Fällt der Preis unter den Wunschpreis, während der Artikel verfügbar bleibt, kommt jetzt der Alarm
- „Tracker blind“ auch bei internen Fehlern. Die Prüfschleifen laufen auch dann weiter, wenn etwa die Datenbank klemmt.
- Märkte-Sensor zählt nur reservierbare Märkte mit bekannter Entfernung. Marktnummern sind einheitlich dreistellig. „0.8 km“ wird als 0,8 km gelesen.

**Sicherheit und Datenschutz**
- Der Browser lädt nur noch obi.de: keine Werbung, kein Tracking, weniger Angriffsfläche. Live geprüft: Warenkorb und Kasse funktionieren so.
- Der Browser bekommt keine Umgebungsvariablen des Add-ons, also auch nicht den Home-Assistant-Token
- E-Mail- und Passwortfelder sind auf Bildschirmfotos geschwärzt. Zugangsdaten werden aus Meldungen und Protokoll entfernt.
- Marktnummern aus OBIs Antworten werden geprüft (keine Pfade wie `../` in Ordnernamen)
- Oberfläche nur noch über den Ingress-Proxy erreichbar, nicht über 127.0.0.1 (Schutz vor DNS-Rebinding)
- Unendliche oder unsinnige Zahlen von OBI (Preis, Entfernung) werden verworfen
- Produktnamen in Home-Assistant-Benachrichtigungen können keine Links mehr einschleusen (Markdown wird entschärft)
- Bildschirmfotos: höchstens 20 Läufe und 30 Tage, beim Entfernen eines Produkts mit gelöscht
- Foto-Ansicht ohne Ordner gibt 404 statt Serverfehler
- Testdaten: die Kontakt-E-Mail eines Herstellers aus OBIs Produktdaten durch einen Platzhalter ersetzt

## 0.7.4

- **Nach „Jetzt reservieren“ nicht zu früh aufhören.** Erste echte Reservierung mit Konto (Blumenerde): Der Ablauf kam bis „Jetzt reservieren“, OBI zeigte danach „Deine Produkte werden zusammengestellt“. Das Add-on hat den Browser nach 3 Sekunden geschlossen, und der Artikel blieb im Warenkorb, ohne Reservierung. Jetzt wartet es bis zu 45 Sekunden auf die Bestätigung. Als Bestätigung zählt nur eine Seite ohne den „Jetzt reservieren“-Knopf.
- Ohne Bestätigung prüft das Add-on den Warenkorb. Liegt der Artikel noch drin, meldet es „Nicht reserviert“ statt „Unklar“.
- Warenkorb-Zählung nur noch über OBIs Angabe „N Artikel zur Abholung/Lieferung“. „Warenkorb ist leer“ hat Vorrang, denn Empfehlungen darunter konnten einen leeren Warenkorb als voll erscheinen lassen.
- Bildschirmfotos: nur die letzten 40 Läufe bleiben gespeichert (Speicher auf dem Pi)

## 0.7.3

- **Kasse: warten statt raten.** Nach „Weiter zur Reservierung“ zeigt OBIs Kasse zuerst Platzhalter. Das Add-on wartet jetzt bis zu 30 Sekunden, bis ein bekannter Knopf erscheint, statt fest 2 Sekunden. Gefunden im ersten echten Testlauf mit Konto (Markt Siegburg): Anmeldung, Markt, Kanal und Warenkorb klappten, die Kasse war beim Suchen noch nicht geladen.
- **Hängt die Kasse** (gleicher Schritt noch einmal), meldet das Add-on OBIs Hinweis, z. B. eine fehlende Telefonnummer. Live geprüft: Im Schritt „Deine Daten“ ist „Telefon/Mobil“ Pflicht.
- Zeitlimit pro Lauf 4 statt 3 Minuten (Raspberry Pi)

## 0.7.2

- **Anmeldung repariert und klarer:** Das Add-on liest OBIs Antwort auf die Anmeldung (`/regi/auth/api/fe/login`) und meldet den Grund, z. B. „E-Mail-Adresse oder Passwort ist falsch“ (HTTP 401) oder „Zu viele Anmeldeversuche“ (429). Es gibt keinen automatischen zweiten Versuch, damit das Konto nicht gesperrt wird. Live mit einem erfundenen Konto geprüft.
- **Anmeldung testen** prüft über OBIs eigene Statusabfrage (`user/is-logged-in`), ob die Anmeldung gilt. Vorher hat ein erneutes Öffnen der Anmeldeseite gelegentlich fälschlich „nicht bestätigt“ gemeldet.
- Leerer grauer Balken oben entfernt (Hinweisbereich wurde trotz `hidden` angezeigt)
- Marktkachel erklärt, wenn OBI für einen offline-Artikel keinen Markt meldet; Marktliste zeigt „+ N weitere Märkte“

## 0.7.1

- App-Logo und Icon (Onyx-Stil), auch als Tab-Icon der Oberfläche

## 0.7.0

- **Alle Märkte im Umkreis automatisch:** Nur noch die eigene PLZ eintragen. Das Add-on lädt einmal pro Woche OBIs Marktliste und prüft jeden Markt im Umkreis über OBIs Bestandsabfrage nach Marktnummern (10 Märkte pro Abfrage). Live geprüft: Köln, 100 km = 56 Märkte mit 6 Abfragen.
- Entfernungen in Luftlinie aus den Marktkoordinaten. Die PLZ-Daten stammen von GeoNames (CC BY 4.0).
- „Weitere Postleitzahlen“ nur noch als Ersatz, wenn die Marktliste aus ist. Märkte aus weiteren PLZ zählen nicht mehr ungeprüft als „im Umkreis“, sondern bekommen eine geschätzte Entfernung.
- Eine gültige JSON-Antwort von OBI wird nie als Sperrseite gewertet.
- Die Marktliste wird erst nach der ersten Prüfung geladen. Klappt das nicht, folgt der nächste Versuch nach 6 Stunden.

## 0.6.0

- **Online-Warenkorb vorbereiten:** Wird ein Produkt mit Automatik online bestellbar, legt das Add-on es mit „Lieferung nach Hause“ in der Zielmenge in deinen OBI-Warenkorb und schickt einen Push mit Link. Bezahlen machst du selbst. Live auf obi.de geprüft (2 Stück, Halt vor „Jetzt sicher zur Kasse“).
- Knopf **In Online-Warenkorb legen** zum Ausprobieren
- Der Produktschalter heißt jetzt **Automatik** (Reservieren und/oder Warenkorb)

## 0.5.0

- **Weitere Postleitzahlen:** OBI meldet pro PLZ nur die 12 nächsten Märkte (live geprüft: Köln bis 25 km). Mit bis zu 6 weiteren PLZ wird der Umkreis wirklich abgedeckt; die Märkte werden zusammengeführt.
- **Echt reservieren** (mit Rückfrage) für einen Test mit einem günstigen Artikel und deinem Konto
- Doku: Online-Bestellung bleibt manuell (Klarna/PayPal-Bestätigung), reservierte Ware wird nicht geliefert

## 0.4.0

Reservierung live auf obi.de geprüft (Testlauf ohne Konto bis zur Anmeldung), zweites Review.

- **Mehrere Stück bei gutem Preis:** pro Produkt „Mehr Stück bis Preis“ und „Stückzahl“ (z. B. 2 Stück bis 900 €)
- **Anmeldung testen:** meldet sich mit dem OBI-Konto an, ohne etwas in den Warenkorb zu legen; die Anmeldung bleibt gespeichert
- Reservierung nutzt OBIs echte Knopftexte („Weiter zur Reservierung“, „Reservierung prüfen“, „Jetzt reservieren“) und den Warenkorb unter `/buy/cart`
- Menge wird im Warenkorb gesetzt und nachgeprüft; zu viele Stück → Abbruch (live gefunden: zu schnelles Klicken ergab 3 statt 2)
- Warenkorb muss vorher leer sein, Abbruch bei Umleitung auf einen anderen Artikel oder ohne „Reservieren & Abholen“
- Testlauf ohne Konto endet sauber an der Anmeldung; Warenkorb wird danach geleert (echter Entfernen-Knopf)
- Anmeldung nur im Formular des Passwortfelds, kein Bildschirmfoto der ausgefüllten Zugangsdaten
- Nur die exakte Artikelnummer zählt; ähnliche Angebote (z. B. PortaSplit Cool) werden ignoriert, mit echter Suchseite getestet
- Kachel ohne Status → Produktseite als Ersatz; „unbekannt“ überschreibt den letzten Zustand nicht mehr (kein zweiter Alarm)
- Alarm höchstens alle 10 Minuten pro Produkt und Art, auch wenn es hin- und herspringt
- Fehler bei einem Produkt stoppen die Prüfung der anderen nicht mehr
- Marktpreis wird gelesen und für Wunschpreis und Stückzahl genutzt; über Wunschpreis kein Markt-Alarm
- „Jetzt prüfen“ höchstens alle 20 s (Markt 60 s), prüft jetzt auch den Marktbestand
- Keine parallele oder zweite echte Reservierung desselben Produkts
- Ungültige Proxy-Angabe stoppt das Add-on, statt ungeschützt direkt zu laufen
- Alte Datenbanken werden automatisch nachgerüstet, unsichere Links entfernt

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
