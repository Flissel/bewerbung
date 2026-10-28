# Hermes als Prüfer: Fahrplan

Spec: `docs/superpowers/specs/2026-10-20-hermes-pruefer-design.md`. Der Entwurf umfasst mehrere Teilsysteme, deshalb gibt es je Teilsystem einen eigenen Plan. Jeder Teilplan endet mit einem Nachweis am laufenden System (Spec §9).

| # | Teilplan | Braucht vorher | Nachweis | Braucht von Felix |
|---|---|---|---|---|
| V | **Voraussetzung:** PR #2 und #3 mergen, M4 Teil 1 in Betrieb (Plan `2026-10-19-bot-m4-zentrale-durchsicht.md`, Task 7) | – | `/healthz` Schema 6; Durchsicht-Schleife läuft über `durchsicht-go` | Merge; OK für die VM |
| H0 | **Durchstich Hermes mit Max-Abo über den Shim** (kein Code im Repo, Runbook unten) | – | Hermes schreibt im Container ein Anschreiben mit den Skills; Kosten und Fehler gemessen | Claude-Code-Anmeldung (Abo) dort, wo die Shim-Instanz läuft |
| H1 | **Pult-API der Zentrale und Freigabeseite „Bewerbungen“** — `2026-10-20-hermes-h1-pult-freigabeseite.md` | V | Eine heutige Fassung erscheint in der sales-ui (Laden `sales`). Felix gibt dort frei, die Zentrale verbucht es. | Pult-Schlüssel selbst in `bot.env` und sales-claw `.env` eintragen |
| H2 | **Hermes schreibt und prüft** — `2026-10-27-hermes-h2-schreiber-pruefer.md`: `bewerbung-mcp`, Container `bewerbung-claw`, Knopf „Neuer Lauf“ (Tabelle `laeufe`), Auswahl mit Untergrenze 3,5, Vollständigkeit, `impressum_holen`, Fakten je Bewerbung (Antwortfeld), Prüfnotiz und offene Fragen auf der Karte | H0, H1 | Knopf → bis zu 5 Bewerbungen auf der Seite, alle mit bestandener Pflichtprüfung und Prüfnotiz; Kosten je Lauf | – |
| H3 | **Feedback und Lernen:** Hermes setzt Feedback (Kommentar, geänderter Text) über `entwurf-ueberarbeiten` um; Lerner `bewerbung-lerner` mit Stil-Repo auf der VM; „Was Hermes zuletzt gelernt hat“ mit Zurücknehmen | H2 | Kommentar → neue Fassung mit Was-ist-neu; Textänderung → neue Fassung; Lern-Commit sichtbar und zurücknehmbar | – |
| H4 | **Abgabe per Mail** (`bewerbung-dispatch`, Meilenstein 5a): E-Mail-Weg im Zustandsautomaten, Trockenlauf an Felix, dann echt | H1 | Freigabe → Mail an die Bewerbungsadresse; Ausgang auf der Karte | eigenes Gmail-App-Passwort für den Versanddienst |
| H5 | **Abgabe über Portal** (Meilenstein 5b): Playwright mit dauerhaftem Profil, Personio, dann Greenhouse; sonst „Handarbeit nötig“ | H4 | Freigabe → Portal ausgefüllt und abgeschickt; CAPTCHA führt zu Handarbeit | einmal je Portal per noVNC anmelden |
| H6 | **Umschalten und Probebetrieb:** Prüfadresse aus, Durchsicht-Cron aus, Abschiedsentwurf an Mama; zwei Wochen Betrieb | H2, H3, H4 | Kennzahl Fassungen bis Freigabe auf der Seite, sinkt | Abschiedsmail senden |

Die Reihenfolge ist V → H0 → H1 → H2 → H3, dann H4 → H5 → H6. H1 hängt nicht an H0 und kann parallel laufen. Den Detailplan für H2 und die folgenden schreibe ich erst nach dem Durchstich H0, weil dessen Ergebnis die Schnittstelle zu Hermes festlegt (MCP-Anbindung, Skills-Ordner, Auth).

## H0: Durchstich (Runbook)

1. **Claim:** Eintrag im Koordinations-Board (VM).
2. **Container:** Hermes-Agent-Image gepinnt, eigenes Compose-Projekt `bewerbung-hermes-test`, Gateway nur Loopback, keine Ports nach außen.
3. **Modell:** eigene Shim-Instanz (Claude-Code-Shim wie :8114/:8117) mit Tagesbudget für den Bewerbungs-Bot. Hermes im Container mit `model.provider=custom` und `base_url` auf diese Instanz. Läuft die Instanz auf der VM, meldet Felix die Claude-Code-CLI dort selbst an (`claude login` bzw. `claude setup-token`); Claude tippt keine Zugangsdaten. Alternative für den Durchstich: Hermes auf dem PC mit dem vorhandenen Shim :8114.
4. **Skills einhängen** (schreibgeschützt):
   - `skills/bewerbung-durchsicht`
   - `profil/stil/durchsicht.md`
   - `profil/` als Fakten
   Selbstlernen und Gedächtnis sind aus.
5. **Aufgabe:** eine echte Stelle aus `scraper-daten/kandidaten` bewerten und ein Anschreiben samt `brief.json` schreiben. Danach `pruefe_anschreiben.py` (mit `brief.json`) laufen lassen.
6. **Messen:**
   - Dauer und Verbrauch im Tagesbudget der Shim-Instanz.
   - Läuft alles über das Abo (keine Extra Usage im Konto sichtbar)?
   - Hält Hermes die Faktenregeln ein (MUSS 0, verboten 0)?
7. **Ergebnis:**
   - Go: Hermes bleibt.
   - No-Go: Felix entscheidet den Ausweichweg (Spec §11).
   - Container wieder abbauen; Claim schließen.
