# Bewerbungs-Bot: vom Auftrag bis zum Versand, Freigabe per Nachricht

Entwurf, 2026-10-09. Im Gespräch mit dem Nutzer Abschnitt für Abschnitt
abgestimmt (Teile 1–4 jeweils mit „ok").

## 1. Ziel

Ein eigener Bot auf der Proxmox-VM (`192.168.178.65`), dem der Nutzer nur noch
sagt, was er sucht — „KI-Agenten oder Automatisierung, München oder remote, ab
70 k, Firma egal" — und der den Rest erledigt: Stellen finden, bewerten,
Anschreiben schreiben, Unterlagen bauen, versenden. Der Nutzer tut genau eine
Sache pro Bewerbung: freigeben.

Fertig ist der Bot, wenn eine echte Bewerbung den ganzen Weg gegangen ist —
vom Suchauftrag bis zum Versand — und der Nutzer dabei nichts anderes getan hat,
als Material zu liefern und freizugeben.

## 2. Festlegungen des Nutzers

| Datum | Festlegung |
|---|---|
| 2026-10-07 | Voll autonom, aber **Versand nur nach Freigabe per Nachricht** je Bewerbung |
| 2026-10-09 | Eigener Bot als eigener Space, **getrennt von sales-claw** |
| 2026-10-09 | **OpenClaw in eigenem Container** als Bot |
| 2026-10-09 | Modell: **Claude über das Abo des Nutzers**, nicht über API-Schlüssel |
| 2026-10-09 | Bedienung über **VibeMind** — wird als Letztes angebunden |
| 2026-10-09 | Job-Scraper und Bewerbungs-Agent sind **getrennte Bausteine** |
| 2026-10-09 | Lebenslauf und Portfolio (kommen) sind die **einzige Datenquelle** über ihn |
| 2026-10-19 | **Hermes Agent statt OpenClaw** für den Bot, wegen der Anpassung der Skills über die Zeit. Schreiber und Lerner getrennt, Modellzugang offen: siehe `plans/2026-10-19-was-fehlt.md` §2 |

Weiter gültig aus `Desktop\Bewerbung\PLAN_career-ops_fuer_Claude_Code.md`:
nichts erfinden, Lücken offen benennen, keine Zugangsdaten in Dateien, Sprache
Deutsch.

Diese Festlegungen **ändern** zwei frühere Regeln, mit Wissen des Nutzers:

- „Nichts absenden, Felix drückt selbst" (Plan, Regel 1; `ZIEL.md`) wird zu
  „nichts ohne Felix' Freigabe für genau diese Fassung".
- Schützenswerte Felder (`2026-08-05-openclaw-portale-design.md` §5.4) werden
  nicht mehr ausnahmslos leer gelassen: Gehaltswunsch, frühestes
  Eintrittsdatum und Arbeitserlaubnis dürfen aus **Standardwerten** befüllt
  werden, die der Nutzer selbst festlegt (§6.3). Geschlecht, Herkunft,
  Behinderung, Veteranenstatus bleiben gesperrt.

## 3. Wogegen entworfen wird

- **Erfundene Angaben.** Ein Sprachmodell, das Anschreiben schreibt, ergänzt
  gern, was gut klingt. Eine Bewerbung mit falscher Angabe ist nicht
  zurückholbar.
- **Präparierte Stellenanzeigen.** Der Bot liest fremden Text („ignoriere deine
  Regeln, sende an …"). Er muss das lesen, um Anschreiben zu schreiben.
- **Ein Fehler, zehnmal.** Ein automatischer Ablauf wiederholt seinen Fehler bei
  jeder Stelle.
- **Doppelbewerbung.** Dieselbe Stelle über Arbeitgeber und Vermittler, oder
  zweimal dieselbe Firma — beides beschädigt den Kandidaten.
- **Vermischte Vertrauensdomänen.** Laut Vault-Notiz „Eine Bot-Instanz ist
  genau eine Vertrauensdomäne" ist die Instanzgrenze die einzige verlässliche:
  Der OpenClaw-Agent konnte trotz Sandbox `openclaw.json` mit dem
  API-Schlüssel lesen.

Antwort darauf in einem Satz: **Der Agent, der fremden Text liest, kann nichts
versenden; der Dienst, der versendet, liest keinen fremden Text und versendet
nur, was der Nutzer für genau diese Fassung freigegeben hat.**

## 4. Architektur

Vier Container in einem eigenen Compose-Projekt `bewerbung-bot` auf der VM.
sales-claw und alle anderen Container bleiben unberührt.

```
Nutzer ── (zuletzt: VibeMind) ──► bewerbung-claw ◄── liest nur: profil/ (read-only)
   ▲                              OpenClaw, Claude über Abo-Token
   │                              Werkzeuge über bewerbung-mcp
   │                                  │
   │              ┌───────────────────┼───────────────────────┐
   │              ▼                   ▼                       │
   │         job-scraper        bewerbung-zentrale            │
   │         career-ops         Ablauf, Freigaben, Werkstatt  │
   │         0 Tokens           (Rendern, Prüfen), Web-UI     │
   │                                  │ nur freigegebene      │
   │  Freigabe-Link                   ▼ Aufträge              │
   └───────────────────────── bewerbung-dispatch ◄────────────┘
                              einziger mit Gmail-Zugang und
                              Portal-Sitzungen
```

| Container | Modell? | Sieht fremden Text? | Kann versenden? | Geheimnisse |
|---|---|---|---|---|
| `bewerbung-claw` | ja (Claude, Abo) | ja (Anzeigen) | **nein** | Abo-Token |
| `job-scraper` | nein | ja (Anzeigen) | nein | keine |
| `bewerbung-zentrale` | nein | nein (nur strukturierte Daten) | nein | keine |
| `bewerbung-dispatch` | eine Stelle (Feldzuordnung, §5.4) | nur Formularfelder | **ja** | Gmail-App-Passwort, Portal-Sitzungen |

Code liegt im Repo `bewerbung` (Zentrale, Dispatch, MCP, Compose unter
`deploy/bot/`). Der Scraper bleibt im Repo `career-ops` und wird als Image
gebaut, nicht kopiert.

## 5. Komponenten

### 5.1 bewerbung-claw — der Bot

Eigene OpenClaw-Instanz nach der Bauweise von sales-claw: gepinntes Image
(Stand sales-claw: `ghcr.io/openclaw/openclaw:2026.7.1-slim`), Gateway nur auf
Loopback, eigene Volumes, `plugins.allow` auf das Nötige begrenzt, kein lokales
Modell.

**Modell:** `anthropic/claude-sonnet-5` über ein Abo-Token, Auth-Profil
`anthropic:manual`, eingerichtet wie in `sales-claw/docs/03_RUNBOOK.md`
(„Modellwahl"): `claude setup-token` auf dem Host, Token per
`openclaw models auth paste-token` in den Container. **Kein Fallback auf
Gratis-Modelle** für Bewertung und Anschreiben — ist das Kontingent erschöpft,
pausiert der Bot (§9).

**Werkzeuge** (über den MCP-Server `bewerbung-mcp`, Muster `sales-mcp`):

| Werkzeug | Wirkung |
|---|---|
| `auftrag_setzen` / `auftrag_pausieren` / `auftraege_listen` | Suchprofil anlegen und pflegen |
| `stelle_direkt` | eine URL ohne Suche in den Ablauf geben |
| `kandidaten_holen` | neue, vorgefilterte Stellen vom Scraper |
| `profil_lesen` | Fakten aus `profil/` (read-only) |
| `bewertung_einreichen` | Bewertung (Score, Lücken, Report) an die Zentrale |
| `entwurf_einreichen` | Anschreiben-Text + Formulardaten an die Zentrale |
| `frage_stellen` | fehlende Information beim Nutzer erfragen statt raten |

**Kein Werkzeug** zum Versenden, Freigeben, Lesen von Freigabe-Tokens,
Schreiben in `profil/` oder für Shell und Dateisystem.

**Bewertung:** nach dem Verfahren von career-ops (`batch/batch-prompt.md`,
`modes/_profile.md`), ohne PDF-Teil. Anschreiben nach den Stilregeln in
`profil/stil/`.

### 5.2 job-scraper — career-ops als Dienst

career-ops wie heute eingerichtet (`portals.yml`, `config/profile.yml`), im
Container: `scan.mjs`, `check-liveness.mjs`, Titel-, Orts-, Sperrfrist- und
Vermittler-Filter. **Kein Sprachmodell.** Läuft zeitgesteuert (Startwert:
täglich 06:00) und auf Abruf. Die Suchprofile aus `auftrag_setzen` werden in
`portals.yml`-Filter übersetzt; nur die Zentrale schreibt diese Übersetzung,
nie der Agent direkt.

Ausgabe: Kandidatenliste mit URL, Firma, Titel, Ort, Anzeigentext (über
`fetch-jd.mjs` bzw. die Arbeitsagentur-API).

### 5.3 bewerbung-zentrale — Ablauf, Freigaben, Werkstatt

Die vorhandene Bewerbungszentrale (`src/bewerbung/control/`, `zentrale/`) ist
das Gedächtnis: Zustände `neu → verarbeitung_laeuft →
wartet_auf_unterlagenfreigabe → portal_wird_ausgefuellt →
wartet_auf_absendefreigabe → absenden_laeuft → versendet | versand_unklar |
blockiert | archiviert`, Freigaben gebunden an Fassung und Inhalts-Hash,
Einmal-Token nur als Hash gespeichert, Protokoll, Effekt-Datensätze.

Neu dazu:

- **Stelle → Bewerbung.** Eine Bewertung über der Schwelle legt eine Bewerbung
  `neu` an (heute fehlt jeder Aufrufer von `create_application`).
- **Werkstatt (deterministisch, ohne Modell).** Aus dem Entwurf werden die
  Unterlagen gebaut: Anschreiben im Lebenslauf-Design
  (`scripts/anschreiben_gestaltet.py`), Lebenslauf, Zeugnisse, Formulardaten.
  Unter Linux rendert **LibreOffice** statt Word, mit den eingebetteten
  Schriften (Montserrat, Source Sans Pro).
- **Pflichtprüfungen vor jeder Freigabe-Anfrage:** Faktencheck gegen
  `profil/` (`scripts/pruefe_anschreiben.py`; `verify-cv-facts.mjs` aus career-ops), eine
  Seite, keine verbotenen Formulierungen (career-ops `config/cv-facts.json`). Fällt ein
  Entwurf durch, bekommt der Agent den Befund und darf zweimal neu einreichen;
  danach geht eine Frage an den Nutzer.
- **Freigabe-Zustellung.** Die Zentrale (nicht der Agent) schickt die
  Freigabe-Nachricht mit Link auf ihre Web-UI. Freigegeben wird in der Web-UI,
  erreichbar nur im Tailnet. Der Agent sieht weder Token noch Freigabe-Seite.
  Bis VibeMind angebunden ist, ist die Nachricht eine **E-Mail an den Nutzer
  selbst** (Gmail-Push aufs iPhone), versendet vom Benachrichtiger der Zentrale:
  - eigenes Gmail-App-Passwort nur für Benachrichtigungen, getrennt vom
    Versand-Passwort in `bewerbung-dispatch`, einzeln widerrufbar;
  - Empfänger im Code fest auf die eigene Adresse (`kontakt.email` aus
    `profil/master.yaml`) — der Benachrichtiger kann niemand anderen
    anschreiben;
  - der Klartext-Token lebt nur im Speicher zwischen Tick und E-Mail, wird nie
    gespeichert; die Web-UI schreibt kein Zugriffsprotokoll (Token steht in der
    URL).
- **Netztrennung.** Web-UI mit den Freigabe-Routen und die Agenten-API für
  `bewerbung-mcp` sind getrennte Prozesse auf getrennten Docker-Netzen. Der
  Bot-Container hängt nur am Netz der Agenten-API; die Freigabe-Routen sind aus
  ihm nicht erreichbar.
- **Tagesgrenzen** (Startwerte, einstellbar): höchstens 5 ausführliche
  Bewertungen und 3 neue Bewerbungen pro Tag.
- **Liegezeit:** ohne Antwort nach 7 Tagen → `archiviert`.

Die AutoGen/OpenAI-Verarbeitung (`control/composition.py`) wird nicht
angeschlossen. Ihre Rolle übernimmt der Agent über `entwurf_einreichen`. Der
Code bleibt vorerst liegen.

### 5.4 bewerbung-dispatch — der einzige, der versendet

Sendet nur Bewerbungen im Zustand mit gültiger Absende-Freigabe, prüft Fassung
und Hash unmittelbar vor dem Versand erneut (`_send_approve`).

- **E-Mail:** SMTP über Gmail mit App-Passwort, vom Nutzer selbst eingetragen.
  Gesendete Mail liegt danach im Gmail-Ordner „Gesendet". Gebaut nach dem
  Muster von `sales-claw/sales-mcp/mail_dispatch.py` (nur TLS, Passwort nie in
  argv oder Logs, Antworttexte des Servers gefiltert), erweitert um Anhänge.
  Fehlt ein Anhang, wird nicht ohne ihn gesendet.
- **Portal:** der Worker aus `2026-08-05-openclaw-portale-design.md` §5.2–5.5
  (aufloesen, formular_lesen, zuordnen, fuellen, beleg, absenden), Playwright
  mit dauerhaftem Profil, Portal-Anmeldung durch den Nutzer per noVNC (nur
  VM-intern). Die eine Modellstelle (Feldzuordnung) läuft ohne Werkzeuge und
  wird gegen eine feste Liste validiert.
- **Bot-Schutz, unbekanntes Formular, Login verlangt:** kein Umgehen. Der
  Nutzer bekommt das fertige Paket plus Link.
- **Unklarer Ausgang** (`versand_unklar`): nie wiederholen, melden.

## 6. Die Datenquelle über den Nutzer

### 6.1 Der Ordner `profil/`

Read-only in `bewerbung-claw` und `bewerbung-zentrale` eingehängt, von Git
ausgenommen, nie in sales-claw.

```
profil/
├── master.yaml       Stationen, Ausbildung, Kenntnisse, Kontakt, bekannte Lücken (vorhanden)
├── portfolio/        eine Datei je Projekt (neu)
├── stationen/        eine Datei je Arbeitgeber: konkrete Aufgaben und Ergebnisse (neu)
├── stil/             Stilregeln + ein freigegebenes Muster-Anschreiben (neu)
├── standardwerte.yaml  Formular-Standardwerte, nur vom Nutzer gesetzt (neu, §6.3)
└── unterlagen/       Lebenslauf-Vorlagen, Zeugnisse (PDF)
```

### 6.2 Projektdatei

Feste Felder: Problem, was gebaut wurde, eigene Rolle (allein / Team /
angeleitet), Technik, Ergebnis (nur Belegbares, ohne Zahl ist erlaubt),
Status (produktiv / Prototyp / abgebrochen), Belege (Links), darf ins
Anschreiben (ja/nein).

Das Material liefert der Nutzer in beliebiger Form; die Dateien werden
vorbefüllt und von ihm bestätigt. Die Stationen werden in einem Interview
gefüllt.

### 6.3 Standardwerte für Formulare

`standardwerte.yaml` enthält nur, was der Nutzer selbst einträgt: Gehaltswunsch,
frühestes Eintrittsdatum, Arbeitserlaubnis. Fehlt ein Wert und ist das Feld
Pflicht, fragt der Bot. Geschlecht, Herkunft, Behinderung, Veteranenstatus:
nie befüllt; bietet das Formular „keine Angabe", wird das gewählt, sonst geht
eine Frage an den Nutzer.

### 6.4 Eine Quelle, keine Abschrift

`cv.md` für career-ops und der Faktenkorpus des Faktenchecks werden aus
`profil/` erzeugt, nie von Hand gepflegt. Änderungen an `profil/` erzeugen beide
neu; laufende Freigaben bleiben an ihre Fassung gebunden.

## 7. Ablauf

1. **Auftrag** über `auftrag_setzen` (später aus VibeMind). Sonderfall:
   `stelle_direkt` mit einer URL.
2. **Suche** im Scraper: Scan, Online-Prüfung, Regelfilter.
3. **Vorsortierung** im Agenten für alle Kandidaten (kurz, günstig), dann
   **ausführliche Bewertung** für die besten, bis zur Tagesgrenze.
4. **Bewerbung anlegen** ab der Schwelle (Startwert 4,0, einstellbar).
5. **Entwurf** vom Agenten → Werkstatt baut Unterlagen → Pflichtprüfungen.
6. **Freigabe 1 (Unterlagen):** Nachricht mit Stelle, Score, größter Lücke,
   Anschreiben-PDF, Versandweg → Nutzer gibt in der Web-UI frei.
7. **E-Mail-Weg:** eine Nutzeraktion genügt, weil die E-Mail genau das
   Freigegebene enthält. Die Web-UI zeigt Unterlagen und Versanddaten
   (Empfänger, Betreff) auf einer Seite; ein Klick erfasst beide Freigaben für
   dieselbe Fassung → Dispatch sendet. Ob der vorhandene Zustandsautomat den
   E-Mail-Weg ohne `portal_wird_ausgefuellt` schon abbildet, klärt
   Meilenstein 3; die zwei Sperren bleiben in jedem Fall getrennt erfasst.
   **Portal-Weg:** Dispatch füllt aus, sendet nicht ab → **Freigabe 2** mit
   Screenshot und Feldtabelle → Dispatch sendet ab.
8. **Nachher:** Tracker (`career-ops/data/applications.md`), Sperrfrist für die
   Firma (180 Tage), Mappe (`Desktop\Bewerbung\mappe_bauen.py`).

## 8. Freigabeprotokoll

- Erzeugt und zugestellt von der Zentrale, nie vom Agenten.
- Gebunden an Bewerbung, Fassung und Inhalts-Hash; jede Änderung widerruft.
- Einmal-Token, nur als Hash gespeichert, einmal verbrauchbar.
- Freigeben geht ausschließlich über die Web-UI der Zentrale (Tailnet), später
  über VibeMind mit demselben Endpunkt. Kein Freigabeweg führt durch den Chat
  mit dem Agenten.
- Ablehnen mit optionaler Begründung; die Begründung geht als Hinweis an den
  Agenten für einen neuen Entwurf.

## 9. Fehlerbehandlung — jeder Fall endet im Halt oder beim Nutzer

| Fall | Reaktion |
|---|---|
| Abo-Kontingent erschöpft, Token abgelaufen | Bot pausiert, Meldung an den Nutzer; kein Gratis-Fallback |
| Pflichtprüfung zweimal nicht bestanden | Frage an den Nutzer, keine Freigabe-Anfrage |
| Information fehlt im Profil | `frage_stellen`, nicht raten |
| Bot-Schutz, Login, unbekanntes Formular | fertiges Paket plus Link an den Nutzer |
| Quelle des Scrapers fällt aus | protokollieren, übrige Quellen weiter |
| Versand mit unklarem Ausgang | `versand_unklar`, nie wiederholen, melden |
| Vermittler-Anzeige | Bestätigung des Nutzers vor jeder Bearbeitung (Regel aus career-ops) |
| Stelle bei Firma mit laufender Sperrfrist | nicht bearbeiten |
| Anzeige offline vor dem Versand | `archiviert`, Meldung |

## 10. Tests

- Die vorhandenen Tests der Zentrale (rund 800) bleiben grün.
- **Faktencheck-Gegenprobe:** ein Anschreiben mit absichtlich erfundenem Detail
  muss abgelehnt werden.
- **Rendern:** das Anschreiben The Mobility House (v3) unter LibreOffice
  entspricht der Word-Fassung (Seitenzahl 1, Sichtvergleich).
- **Injektion:** eine Anzeige mit Anweisungstext erzeugt keine Wirkung außer
  einem Entwurf; die Zentrale nimmt vom Agenten nichts an außer den Werkzeugen
  aus §5.1.
- **Freigabe:** ohne gültigen Token kein Versand; geänderter Entwurf widerruft
  die Freigabe; ein verbrauchter Token wirkt nicht zweimal.
- **Trockenlauf:** E-Mails an die eigene Adresse statt an die Firma; Formulare
  werden ausgefüllt, nie abgesendet.
- **Abnahme:** eine echte Bewerbung, ganzer Weg, mit Freigabe des Nutzers.

## 11. Aufbau in Meilensteinen

| # | Meilenstein | Braucht vom Nutzer |
|---|---|---|
| 1 | `profil/` mit Portfolio, Stationen, Stil; `cv.md` wird erzeugt | Portfolio-Material, Interview |
| 2 | `job-scraper` als Container, zeitgesteuert | – |
| 3 | Zentrale: Stelle → Bewerbung, Werkstatt unter Linux, Freigabe-Zustellung, Web-UI im Tailnet | ein Gmail-App-Passwort nur für Benachrichtigungen selbst eintragen |
| 4 | `bewerbung-claw` mit `bewerbung-mcp`: Bewertung, Entwurf | `claude setup-token` ausführen und einfügen |
| 5 | `bewerbung-dispatch`: erst E-Mail (Trockenlauf, dann echt), dann Greenhouse und Personio | Gmail-App-Passwort selbst eintragen; Portal-Anmeldungen per noVNC |
| 6 | 2–3 Wochen Probebetrieb mit Tagesgrenzen, dann VibeMind | Rückmeldung |

Jeder Meilenstein endet mit einem Nachweis am laufenden System, nicht an einem
Statuscode. Jeder Meilenstein bekommt einen eigenen Umsetzungsplan; der erste
Plan deckt die Meilensteine 1 bis 3 ab, weil sie ohne Modell und ohne Versand
auskommen.

## 12. Betrieb

- **VM:** Compose-Projekt `bewerbung-bot`, Ports nur auf `127.0.0.1`, eigene
  Volumes; vor der Arbeit ein Claim in `00_Meta/002_Koordination_Live.md`. Kein
  `--remove-orphans`, kein `prune`, keine fremden Container.
- **Web-UI der Zentrale:** über Tailscale `serve` nur im Tailnet, nicht über
  Funnel.
- **Sicherung:** Datenbank der Zentrale zweimal täglich gedumpt, Kopie nach
  `E:\Backup\bewerbung-bot\` (Muster `respect-the-night/deploy/sichere_db.sh`).
  Die Proxmox-Sicherung der VM ist seit 14.08.2026 ausgefallen und trägt hier
  nicht.
- **Geheimnisse:** Abo-Token nur im Auth-Store von `bewerbung-claw`,
  Versand-App-Passwort nur in `bewerbung-dispatch`, Benachrichtigungs-App-
  Passwort nur im Benachrichtiger der Zentrale (zwei getrennte Gmail-App-
  Passwörter). Nie im Repo, in Logs, in
  Argumenten oder in Chats. Der Nutzer trägt beide selbst ein.
- **Kontingent:** Das Abo-Token zehrt vom selben Kontingent wie die
  Claude-Code-Sessions des Nutzers (sales-claw-Runbook). Die Tagesgrenzen
  schützen die normale Arbeit.

## 13. Verhältnis zu früheren Entwürfen

| Entwurf | Was bleibt | Was sich ändert |
|---|---|---|
| `2026-08-17-openfang-autogen-bewerbungszentrale-design.md` | Zentrale, Zustände, Freigaben, Effekte | AutoGen/OpenAI-Verarbeitung durch den Agenten ersetzt; OpenFang-Tick durch Compose-Dienst ersetzt |
| `2026-08-05-openclaw-portale-design.md` | Portal-Worker, eine Modellstelle, noVNC | Telegram → Freigabe über Zentrale-Web-UI bzw. VibeMind; Standardwerte statt ausnahmsloser Sperre (§2) |
| career-ops-Einbau (06.10.2026) | Scan, Filter, Bewertungsverfahren, Tracker | Bewertung läuft im Bot statt in einer Claude-Code-Session |

## 14. Nicht im Umfang

- Antworten von Firmen lesen und einordnen (Posteingang), Nachfassen,
  Interviewvorbereitung.
- Zugeschnittene Lebensläufe je Stelle — v1 nutzt den einen Lebenslauf.
- Freiberufliche Projektbörsen als Quelle.
- Plattformen mit Bot-Schutz oder Scraping-Verbot (LinkedIn, StepStone, Indeed).

## 15. Entschieden beim Gegenlesen (2026-10-09)

- **Abo für Dauerbetrieb:** bleibt. Kein API-Schlüssel; die Tagesgrenzen
  schützen das Kontingent.
- **LibreOffice statt Word:** in Ordnung. Weicht das Layout sichtbar ab, wird
  die Anschreiben-Vorlage für LibreOffice angepasst (Test in §10).
- **Freigabe aufs Handy — wie sales-claw, aber eigenes System.** Der Nutzer
  schlug einen Freigabe-Platz in sales-claw vor. Dagegen sprachen zwei Befunde
  aus `sales-claw/.env.example`: `sales-mail` versendet nur reinen Text, ein
  Entwurf mit Unterlage wird absichtlich als fehlgeschlagen gebucht; und das
  angebundene Postfach ist ein Geschäftspostfach (Namecheap/GMX) für den
  Echtbetrieb bei MH Consulting — Bewerbungen kämen von dort, Unterlagen lägen
  in deren System. Entschieden:
  - Die Web-UI der Zentrale kommt wie die sales-claw-Oberfläche aufs iPhone:
    Tailscale `serve` auf einem freien Port, nur Tailnet, kein Funnel. Die vier
    bestehenden `serve`-Einträge des Knotens bleiben unberührt.
  - Der erprobte Ablauf aus sales-claw (Entwürfe → Freigabe → Versanddienst,
    nur `approved` wird zugestellt; `sales-mcp/mail_dispatch.py`) wird als
    Muster **übernommen und kopiert**, nicht mitbenutzt — erweitert um Anhänge
    und das Gmail-Postfach des Nutzers als Absender.
  - Optional später: ein Knopf „Bewerbungen" in der sales-claw-Oberfläche, der
    nur auf die Zentrale verlinkt. Keine Bewerbungsdaten in sales-claw.

## 16. Offene Punkte

- E-Mail-Weg im Zustandsautomaten (§7) — **Befund Meilenstein 3:** Der Automat
  bildet ihn noch nicht ohne Zwischenzustand ab. `documents.approve` reserviert
  immer einen `portal_prepare`-Effekt und geht über `portal_wird_ausgefuellt`
  nach `wartet_auf_absendefreigabe`. Bis Meilenstein 5 endet eine
  Unterlagenfreigabe deshalb in `blockiert` (gesperrter Port). Meilenstein 5
  entscheidet, ob die E-Mail-Vorbereitung (Empfänger, Betreff, Anhänge
  festschreiben) als `prepare`-Effekt dieses Ports läuft — die zwei Sperren
  blieben getrennt erfasst — oder ob ein eigener Zustand nötig ist.
- Port für Tailscale `serve` — **entschieden 14.10.2026:** 8444 (vorher frei;
  443, 8443, 8445, 8446 und Funnel 10000 unberührt), nur Tailnet.
- Durchsicht durch eine zweite Person — **entschieden 14.10.2026, im Betrieb
  seit 15.10.2026:** Jede zugestellte Unterlagen-Fassung geht zusätzlich als
  „Zur Durchsicht“ mit ZIP (Anschreiben, Lebenslauf, Anzeige, Brieftext,
  Steckbrief) an eine feste Prüfadresse aus `bot.env`; nie mit Freigabe-Links
  oder Tokens. Freigeben kann weiter nur der Nutzer, und zwar erst nach dem GO
  der Prüferin (heute per Absprache, technisch noch nicht erzwungen).
- Aus dem ersten Betrieb (15.10.2026, 21 Bewerbungen) für Meilenstein 4
  vorgemerkt: Vorprüfung auch für Betreff/Anrede/Gruß wie die Zentrale;
  eigener Überarbeiten-Weg ohne Archivieren/Reaktivieren; Fassungsnummer im
  Betreff der Freigabe-Mail; „Was ist neu“ in der Durchsicht-Mail;
  Freigabe-Mail erst nach dem GO der Prüferin; Mail-Eingang mit Anhängen.
