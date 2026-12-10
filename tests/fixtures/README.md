# Test-Fixtures

| Datei | Herkunft |
|---|---|
| `obi_search_portasplit.html` | Echte OBI-Suchseite „portasplit“ (Dez. 2026, mit der Cool-Variante 2191158911022), auf die Produktkacheln gekürzt |
| `obi_search_klimaanlage_mixed.html` | Echte OBI-Suchseite, gekürzt auf eine bestellbare und eine nicht bestellbare Kachel |
| `obi_pdp_instore_only.html` | Echte OBI-Produktseite, gekürzt auf JSON-LD und Nuxt-Payload |
| `obi_pdp_error_503.html` | Echte Antwort der Midea-Produktseite (HTTP 503) |
| `obi_store_availability_koeln.json` | Echte Antwort der Marktbestands-Abfrage (Blumenerde, PLZ 50667, Dez. 2026) – öffentliche Marktadressen |
| `obi_access_blocked_404.html` | Echte OBI-Sperrseite („Access blocked“, Fehlercode OBI-WAF-HOSTING) bei Abruf aus einem Rechenzentrum |
| `obi_store_list_nrw.json` | Echte OBI-Marktliste (`/api/disc/store/locator/country/de`, Dez. 2026), gekürzt auf die 71 Märkte bis 130 km um Köln und auf Nummer, Name, Adresse, Koordinaten und Reservierbarkeit |

Alle Seiten wurden anonym abgerufen. Persönliche Angaben, die OBI in Produktdaten mitliefert (z. B. die Kontakt-E-Mail eines Herstellers), sind durch Platzhalter wie `kontakt@example.org` ersetzt.
