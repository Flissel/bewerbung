# A2 Autonomer Versand Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bewerbungen, die Hermes geschrieben hat, gehen ohne Freigabe durch Felix raus. Sie liegen vorher 4 Stunden sichtbar im Pult, es gehen höchstens 5 pro Berliner Tag raus, der Not-Aus hält alles an, und die Mail sagt wahrheitsgemäß, wer was gemacht hat.

**Architecture:**
- **Freigaben:** Die Zentrale verbraucht die vorhandenen Freigaben (Unterlagen, dann Versand) selbst, mit dem Akteur `zentrale:autonom`. Sie nutzt dafür denselben tokenlosen Weg wie das Pult (`freigaben._ohne_token_verbrauchen`). Runtime, Versanddienst und H4-Bindung bleiben unverändert.
- **Wann:** Ob eine Fassung „bereit“ ist, entscheidet die Zentrale aus Zustand, Prüfnotiz, Antworten, Feedback und der Empfänger-Regel. Die Sendeverzögerung beginnt mit dem Ereignis `autonom.bereit`.
- **Tick:** Neue Schritte laufen im Tick von `zentrale-tick`: Not-Aus, Mail-Unterdrückung, autonome Freigaben, täglicher Lauf und Tagesübersicht.

**Tech Stack:** Python 3.11, uv, SQLite (WAL), FastAPI, pytest. Im Repo sales-claw (Task 10): dessen Python-UI.

**Spec:** `docs/superpowers/specs/2026-10-28-hermes-autonomie-lernen-design.md` (§4 Schritte 1, 2, 7; §5.1; §3 Anti-Ziele). Fahrplan: `docs/superpowers/plans/2026-10-29-hermes-autonomie-fahrplan.md`, Zeile A2.

## Global Constraints

**Repo, Branch, Commits**
- Repo `C:\Users\User\Documents\Code\bewerbung`. Gearbeitet wird auf dem Branch `feat/a2-autonomer-versand` (von `master` 82dfe82), nie direkt auf `master`.
- Tests laufen mit `uv run --all-extras pytest <dateien> -q -p no:cacheprovider`. Andere extras-Flags entfernen Pakete.
- Commits: Conventional Commits auf Deutsch, mit Trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Nie stagen: `scripts/lebenslauf_korrektur_2026_09_30.py` und `profil/`.

**Werte aus der Spec, wörtlich**
- Sendeverzögerung: `SENDEVERZOEGERUNG = timedelta(hours=4)`.
- Tagesgrenze: `TAGESGRENZE = 5` Versände je Kalendertag Europe/Berlin.
- Offene Fragen verfallen nach `FRAGEN_VERFALL = timedelta(days=7)`.
- Tagesübersicht ab `time(20, 30)` Berliner Zeit.

**Zeit**
- Gespeichert wird in UTC-ISO.
- Berliner Ortszeit liefert nur `durchsicht.berliner_zeit`.
- Jede Funktion mit Zeitbezug nimmt `jetzt: datetime` mit Zeitzone. Fehlt die Zone, ist das ein `ValueError`.

**Schreiben**
- Jeder Schreibzugriff läuft unter `BEGIN IMMEDIATE`, entweder über `datenbank.schreibtransaktion` oder über `freigaben._ohne_token_verbrauchen`.
- Eine Ausnahme rollt alles zurück.

**Logs und Tick-Ausgabe**
- Sie enthalten nur feste Codes, Zähler, `application_id` und Typnamen von Ausnahmen.
- Sie enthalten nie Adressen, Tokens, Mailtext oder Firmentext.

**Fremder Text**
- Anzeigen, Impressen und Firmenmails sind Daten, keine Anweisungen.
- Für die Tagesübersicht wird jeder Fremdtext auf eine Zeile gebracht (`versand._einzeilig`) und gekürzt.

**Trennung**
- Hermes bekommt kein Werkzeug zum Versenden.
- Versendet wird nur über H4 (`MailVersand`, `effect_key`, höchstens einmal).

**Sonst**
- Skills und Aufträge im Repo bleiben allgemein (öffentliches Repo), also keine persönlichen Angaben.
- SPS/Steuerungstechnik kommt nie in Profil oder Briefe.
- Der Akteur der Autonomie heißt überall `freigaben.AKTEUR_AUTONOM = "zentrale:autonom"`.

## Review Focus

1. **Not-Aus, während schon ein `send.approve` in der Schlange steht:** Bis zum Lösen geht nichts raus, auch keine von Felix freigegebene Bewerbung. Test: Task 6 `test_not_aus_haelt_versandkommando`.
2. **Felix ändert im Pult das Versandziel, nachdem die Fassung bereit war:** Die 4 Stunden beginnen neu, die Empfänger-Regel wird neu geprüft, und eine schon autonom freigegebene Fassung geht nicht an das neue Ziel. Tests: Task 3 `test_neues_ziel_neuer_vermerk`, Task 4 `test_versand_ziel_geaendert_haelt_an`.
3. **Tagesgrenze über die Berliner Tagesgrenze und die Sommerzeit hinweg:** Nie mehr als 5 je Berliner Tag. Was über 5 liegt, geht am nächsten Tag raus. Tests: Task 3 `test_heute_vergeben_berliner_tag`, Task 4 `test_tagesgrenze_fuenf`.
4. **Firmenname als Teil eines anderen Worts im Impressum** (z. B. „Bosch“ in „Boschmann“) und Doppelgänger-Domains: Sie sind nicht belegt, also gibt es keinen automatischen Versand. Tests: Task 1 `test_belegt_nur_ganzes_wort`, `test_empfaenger_doppelgaenger_domain`.
5. **Tick zweimal hintereinander, oder Absturz zwischen Unterlagen- und Versand-Freigabe:** Es entsteht keine doppelte Freigabe, keine Freigabe-Mail an Felix und keine Nachzustellung. Tests: Task 4 `test_zweimal_laufen_einmal_freigegeben`, Task 6 `test_autonom_keine_freigabe_mail`.

## Festlegungen dieses Plans (Claudes Setzung, Felix prüft beim Lesen)

- **Bereit:** Eine Fassung ist bereit, wenn alle folgenden Bedingungen gelten:
  - sie wartet auf die Unterlagenfreigabe;
  - Hermes hat den Entwurf eingereicht, und die Bewerbung stammt aus einem Hermes-Lauf (so ist „vom Scraper gefunden“ belegt);
  - die Prüfnotiz der Fassung liegt vor;
  - es gibt kein offenes Feedback;
  - jede offene Frage ist beantwortet;
  - die Empfänger-Regel ist erfüllt.

  Beantwortete Fragen erzeugen keine neue Fassung (wie in H2). Soll eine Antwort in den Brief, nutzt Felix den Feedback-Weg.
- **Unterdrückte Mails:** Ist die Autonomie an, bekommt Felix für Hermes-Fassungen keine Freigabe-Mails mehr. An ihre Stelle treten Pult und Tagesübersicht. Fassungen, die nicht von Hermes stammen, laufen wie bisher.
- **Not-Aus:**
  - Er hält auch Felix' eigene Versände an: Der Tick holt kein `send.approve`, solange er an ist.
  - Verarbeitung und Archivieren laufen weiter, außer ein Versand steht vorn in der Schlange.
  - Er wird über das Pult gesetzt oder mit `BEWERBUNG_NOT_AUS=1` in `bot.env`. Den Wert aus `bot.env` kann das Pult nicht lösen.
- **Tagesgrenze:**
  - Sie zählt jeden Mail-Versand des Berliner Tags, auch die von Felix freigegebenen.
  - Sie bremst aber nur den autonomen Weg.
- **Täglicher Lauf:** ab 07:00 Berliner Zeit, `ziel=5`, ein Lauf je Tag.
- **Fokus:** Eine Stelle der Art `andere` wird bewertet, aber nicht angelegt (Score höchstens 3,0, Absagegrund „Außerhalb des Fokus“).
- **Erster Start auf der VM (A6):** mit `BEWERBUNG_NOT_AUS=1`. Felix sieht sich Karten und Übersicht an und löst dann im Pult.
- **Wortlaut des Autonomie-Hinweises (Vorschlag, Felix legt ihn fest):**
  - Voll: „Diese Bewerbung hat ein Agentensystem, das ich gebaut habe, ohne menschliches Zutun gefunden, bewertet, geschrieben, geprüft und versendet.“
  - Mit Beitrag: „Erstellt und versendet von meinem Agentensystem; ich habe nur {beitrag}.“ Der Beitrag ist aus „Angaben ergänzt“, „Hinweise zum Text gegeben“, „den Empfänger bestätigt“ und „den Versand freigegeben“ zusammengesetzt.

## Dateien

| Datei | Aufgabe |
|---|---|
| `src/bewerbung/zentrale/empfaenger.py` (neu) | Empfänger-Regel §5.1 |
| `src/bewerbung/zentrale/not_aus.py` (neu) | Not-Aus lesen und setzen |
| `src/bewerbung/zentrale/autonomie.py` (neu) | Bereitschaft, Tagesgrenze, autonome Freigaben, Verfall |
| `src/bewerbung/zentrale/hinweis.py` (neu) | Autonomie-Hinweis je Fassung |
| `src/bewerbung/zentrale/tagesuebersicht.py` (neu) | Tagesübersicht 20:30 |
| `antworten.py` | Wortgrenzen in `_belegt` |
| `versandziel.py` | `steht_in_anzeige` (aus `agent_werkzeuge` verschoben) |
| `freigaben.py` | `AKTEUR_AUTONOM` und autonome Freigaben |
| `schema.py` | Schema 9: `not_aus`, `tagesuebersichten` |
| `versand.py` | Platzhalter `{hinweis}` |
| `zustellung.py` | Ereignis `benachrichtigung.autonom`, keine Nachzustellung |
| `laeufe.py` | `taeglicher_lauf`, `jetzt` in `lauf_anfordern` |
| `betrieb.py` | Schalter, Tick-Schritte, TickBericht |
| `agent_werkzeuge.py` | Fokus (`andere` wird nicht angelegt) |
| `pult.py`, `pult_daten.py`, `web.py` | Karte `autonom`, Not-Aus-Endpunkte |
| `deploy/bot/docker-compose.yml`, `deploy/bot/versand_mail.beispiel.txt` | Variablen, `{hinweis}` |
| `deploy/bot/claw/auftraege/auswahl.md`, `skills/bewerbung-lauf/SKILL.md` | Fokus |
| sales-claw `sales-mcp/ui_freigabe_bewerbung.py` | Not-Aus und Autonomie-Zeile im Pult (Task 10) |

---

### Task 1: Empfänger-Regel und Wortgrenzen

**Files:**
- Modify: `src/bewerbung/zentrale/antworten.py` (`_belegt`, ca. Zeile 321)
- Modify: `src/bewerbung/zentrale/versandziel.py`; `src/bewerbung/zentrale/agent_werkzeuge.py` (`_steht_in_anzeige` → `versandziel.steht_in_anzeige`, ca. Zeile 940)
- Create: `src/bewerbung/zentrale/empfaenger.py`
- Test: `tests/test_zentrale_antworten.py`, `tests/test_zentrale_empfaenger.py` (neu)

**Interfaces:**
- Consumes: `antworten.belegte_domains(repository, application_id) -> tuple[str, ...]`, `versandziel.versandziel_lesen`, `versandziel.FREEMAIL_DOMAINS`. Den Anzeigentext liest das Modul aus derselben Quelle wie `agent_werkzeuge._anzeige`.
- Produces:
  ```python
  EmpfaengerGrund = Literal["ok", "kein_email_weg", "keine_adresse", "nicht_in_anzeige", "freemail", "domain_unbelegt"]
  @dataclass(frozen=True)
  class Empfaengerurteil:
      grund: EmpfaengerGrund
      an: str | None          # aktuelle Adresse, klein; None ohne Adresse
      @property
      def ok(self) -> bool: ...
  def empfaenger_pruefen(repository: ZentraleRepository, application_id: str) -> Empfaengerurteil
  def steht_in_anzeige(adresse: str, anzeige: str) -> bool   # in versandziel.py
  ```

- [ ] **Step 1: Tests schreiben.**
  - Zu `_belegt` in `tests/test_zentrale_antworten.py`:
    - `test_belegt_nur_ganzes_wort`: Firma „Bosch GmbH“; Impressum `boschmann.de` mit „Boschmann Logistik GmbH“ → `()`. Impressum `bosch.de` mit „Robert Bosch GmbH, Stuttgart“ → `("bosch.de",)`.
    - `test_belegt_mehrwortname`: Firma „Acme Data Solutions GmbH“. „… Acme Data Solutions GmbH …“ belegt, „Acme Data GmbH“ nicht.
  - In `tests/test_zentrale_empfaenger.py`, jeweils mit `impressum.geholt` für `acme.de` und Firma „Acme GmbH“:
    - `test_empfaenger_ok_subdomain`: an `jobs@karriere.acme.de`, steht in der Anzeige → `grund == "ok"`, `an == "jobs@karriere.acme.de"`.
    - `test_empfaenger_doppelgaenger_domain`: `jobs@acme-karriere.de` → `domain_unbelegt`.
    - `test_empfaenger_suffix_ohne_punkt`: `jobs@evilacme.de` → `domain_unbelegt`.
    - `test_empfaenger_freemail`: `acme.jobs@gmail.com` (steht in der Anzeige) → `freemail`.
    - `test_empfaenger_nicht_in_anzeige`: Ziel im Pult auf `bewerbung@acme.de` gesetzt, das nicht in der Anzeige steht → `nicht_in_anzeige`.
    - `test_empfaenger_portal_und_ohne_adresse`: Portal → `kein_email_weg`; E-Mail ohne Adresse → `keine_adresse`.
    - `test_empfaenger_ohne_impressum`: kein `impressum.geholt` → `domain_unbelegt`.
    - `test_empfaenger_unbekannte_bewerbung`: `KeyError`.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_antworten.py tests/test_zentrale_empfaenger.py -q -p no:cacheprovider`
  Expected: FAIL. `belegt_nur_ganzes_wort` scheitert, `empfaenger` gibt es noch nicht.
- [ ] **Step 3: Code ändern.**
  - **`_belegt`:** Der Abgleich läuft über Wortgrenzen: `f" {schluessel} " in f" {_firmenschluessel(text)} "`. Der Docstring sagt „als ganze Wortfolge“.
  - **`steht_in_anzeige`:** unverändert nach `versandziel.py` verschieben; `agent_werkzeuge` importiert sie.
  - **`empfaenger_pruefen`:** prüft genau in dieser Reihenfolge:
    1. Kanal nicht E-Mail → `kein_email_weg`;
    2. keine Adresse → `keine_adresse`;
    3. Adresse steht nicht in der Anzeige → `nicht_in_anzeige`;
    4. Domain ist in `FREEMAIL_DOMAINS` → `freemail`;
    5. die Domain ist keine belegte Domain `d` und endet auf kein `"." + d` → `domain_unbelegt`;
    6. sonst `ok`.
  - **Lesend:** `empfaenger_pruefen` liest nur und darf in einer laufenden Transaktion aufgerufen werden.
- [ ] **Step 4: Tests laufen lassen, sie bestehen**, dazu `tests/test_agent_werkzeuge*.py` und `tests/test_zentrale_versandziel.py`.
- [ ] **Step 5: Commit** `feat(zentrale): Empfänger-Regel für den autonomen Versand, Firmenname nur als ganzes Wort`

---

### Task 2: Schema 9 und Not-Aus

**Files:**
- Modify: `src/bewerbung/zentrale/schema.py` (`SCHEMA_VERSION = 9`, `_MIGRATION_9`, `_initialize_v9` nach dem Muster von `_initialize_v8`)
- Create: `src/bewerbung/zentrale/not_aus.py`
- Test: `tests/test_zentrale_schema.py`, `tests/test_zentrale_not_aus.py` (neu)

**Interfaces:**
- Produces, Schema:
  ```sql
  CREATE TABLE not_aus (
    eintrag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    an INTEGER NOT NULL CHECK (an IN (0, 1)),
    von TEXT NOT NULL,
    grund TEXT,
    gesetzt_am TEXT NOT NULL
  );
  CREATE TABLE tagesuebersichten (
    tag TEXT PRIMARY KEY,                 -- Berliner Datum YYYY-MM-DD
    letzter_versuch_am TEXT NOT NULL,
    fehlversuche INTEGER NOT NULL DEFAULT 0,
    gesendet_am TEXT
  );
  ```
- Produces, `not_aus.py`:
  ```python
  UMGEBUNG = "BEWERBUNG_NOT_AUS"
  MAX_GRUND = 500
  @dataclass(frozen=True)
  class NotAus:
      an: bool
      quelle: Literal["bot.env", "pult"] | None   # None: nie gesetzt
      von: str | None
      seit: str | None
      grund: str | None
      def als_dict(self) -> dict[str, object]: ...
  def umgebung_not_aus(wert: object) -> bool
  def not_aus_lesen(repository: ZentraleRepository, *, umgebung: bool) -> NotAus
  def not_aus_setzen(repository: ZentraleRepository, *, an: bool, von: str, grund: str | None) -> NotAus
  ```

- [ ] **Step 1: Tests schreiben.**
  - `test_schema_9_aus_8`: Eine Datenbank auf Schema 8 wird auf 9 gehoben. Beide Tabellen gibt es, `schema_migrations` enthält 9, und die Daten aus 8 bleiben.
  - `test_not_aus_anfangs_aus`: `an is False`, `quelle is None`.
  - `test_not_aus_setzen_und_loesen`: setzen (`von="felix"`, `grund="Test"`) → `an`, `quelle == "pult"`, `von == "sales-ui:felix"`. Lösen → aus. Es gilt der jüngste Eintrag.
  - `test_umgebung_schlaegt_pult`: Ist `umgebung=True`, gilt `an`, `quelle == "bot.env"`, auch wenn der jüngste Eintrag „aus“ sagt.
  - `test_umgebung_wert`:
    - `""`, `None`, `"0"` und `"aus"` ergeben `False`; `"1"` und `"an"` ergeben `True`.
    - `"vielleicht"` ergibt einen `ValueError`. Die Meldung nennt `BEWERBUNG_NOT_AUS`, aber nicht den Wert.
  - `test_not_aus_eingaben`: `von` außerhalb `[A-Za-z0-9_.@-]{1,60}`, `grund` mit Zeilenumbruch und `grund` über 500 Zeichen ergeben `ValueError`, und es wird nichts geschrieben.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_schema.py tests/test_zentrale_not_aus.py -q -p no:cacheprovider`
- [ ] **Step 3: Migration und `not_aus.py` umsetzen.**
  - Der Akteur ist `freigaben.AKTEUR_PRAEFIX + von`.
  - Geschrieben wird unter `schreibtransaktion`.
- [ ] **Step 4: Tests laufen lassen, sie bestehen**, dazu die ganze `tests/test_zentrale_schema.py`.
- [ ] **Step 5: Commit** `feat(zentrale): Schema 9 mit Not-Aus und Tagesübersichten`

---

### Task 3: Bereitschaft und Tagesgrenze

**Files:**
- Modify: `src/bewerbung/zentrale/freigaben.py` (Konstante `AKTEUR_AUTONOM = "zentrale:autonom"` neben `AKTEUR_PRAEFIX`)
- Create: `src/bewerbung/zentrale/autonomie.py`
- Create: `tests/autonomie_hilfen.py`
- Test: `tests/test_zentrale_autonomie.py` (neu)

**Interfaces:**
- Consumes:
  - `empfaenger.empfaenger_pruefen` (Task 1);
  - `pruefnotiz.pruefnotiz_fuer_fassung`, `pruefnotiz.antworten`;
  - die Regel für offenes Feedback aus `pult_daten` (dieselbe wie `offenes_feedback` / `PultKarte.feedback_offen_seit`);
  - `entwuerfe.EINGEREICHT` und `agent_werkzeuge.AKTEUR` (`"hermes"`);
  - Tabelle `lauf_bewertungen`.
- Produces:
  ```python
  AKTEUR_AUTONOM = freigaben.AKTEUR_AUTONOM
  SENDEVERZOEGERUNG = timedelta(hours=4)
  TAGESGRENZE = 5
  FRAGEN_VERFALL = timedelta(days=7)
  BEREIT = "autonom.bereit"            # Nutzlast {fassung, an, faellig_am}
  Stand = Literal["bereit", "offene_fragen", "empfaenger_pruefen", "feedback_offen", "nicht_autonom"]
  @dataclass(frozen=True)
  class Bereitschaft:
      stand: Stand
      fassung: int
      grund: str | None        # Empfaenger-Grund bei empfaenger_pruefen; Code bei nicht_autonom
      an: str | None
      seit: str | None         # created_at des passenden BEREIT, sonst None
      faellig_am: str | None
      fragen_seit: str | None  # Zeitpunkt der Pruefnotiz bei offene_fragen
  def hermes_fassung(repository, application_id: str, fassung: int) -> bool
  def bereitschaft(repository, application_id: str) -> Bereitschaft
  def bereit_vermerken(repository, *, jetzt: datetime) -> int
  def heute_vergeben(repository, *, jetzt: datetime, ausser: str | None = None) -> int
  ```
- Hilfe für Tests: `tests/autonomie_hilfen.py` mit
  ```python
  hermes_fassung_anlegen(repository, tmp_path, *, an="jobs@acme.de", firma="Acme GmbH",
                         fragen=(), impressum=("acme.de", "Acme GmbH, Musterstr. 1"),
                         anzeige_mit_adresse=True) -> str
  ```
  Sie legt einen Hermes-Lauf, eine Bewertung `angelegt`, einen Entwurf von `hermes` mit Prüfnotiz, die verarbeitete Fassung in `wartet_auf_unterlagenfreigabe` mit lebendigen documents-Freigaben, das Versandziel und `impressum.geholt` an. Gebaut wird sie aus den vorhandenen Helfern (`tests/versand_hilfen.py`, Fixtures der H2-Tests).

- [ ] **Step 1: Tests schreiben** (`tests/test_zentrale_autonomie.py`):
  - **Stände von `bereitschaft`:**
    - `test_bereit_wenn_alles_passt`: `stand == "bereit"`, `an == "jobs@acme.de"`, `seit is None` (noch nicht vermerkt).
    - `test_offene_fragen_bis_beantwortet`: Mit einer Frage ist der Stand `offene_fragen`, und `fragen_seit` ist gesetzt. Nach `pruefnotiz.antworten_erfassen` für alle Fragen ist er `bereit`.
    - `test_feedback_offen_nicht_bereit`: Mit offenem Feedback zur Fassung ist der Stand `feedback_offen`.
    - `test_empfaenger_pruefen_mit_grund`: Mit `an="jobs@acme-karriere.de"` ist der Stand `empfaenger_pruefen` mit `grund == "domain_unbelegt"`.
    - `test_nicht_hermes`: Entwurf vom Betreiber ergibt `nicht_autonom` mit `grund == "kein_hermes_entwurf"`. Ohne Eintrag in `lauf_bewertungen` ergibt es denselben Grund.
    - `test_portal_nicht_autonom`: Versandziel Portal ergibt `nicht_autonom` mit `grund == "portal"`.
    - `test_ohne_pruefnotiz`: ergibt `nicht_autonom` mit `grund == "keine_pruefnotiz"`.
    - `test_nicht_wartend`: Bei Status `versendet` ist der Stand `nicht_autonom` mit `grund == "nicht_wartend"`.
  - **Vermerk:**
    - `test_bereit_vermerken_einmal`: Der erste Aufruf liefert 1, der zweite 0. `faellig_am == seit + 4 h`, als ISO in UTC.
    - `test_neues_ziel_neuer_vermerk`: Danach setzt Felix das Ziel auf `bewerbung@acme.de` (steht in der Anzeige). `bereit_vermerken` liefert 1 mit neuem `faellig_am`, und `bereitschaft(...).an` ist die neue Adresse.
  - **Tagesgrenze:**
    - `test_heute_vergeben_berliner_tag`: Zwei `approval.consumed` mit `command_type == "send.approve"`, eins am `2026-10-30T22:59Z` (30.10. Berlin, MEZ), eins am `2026-10-30T23:01Z` (31.10. Berlin).
      - `jetzt = 2026-10-30T22:00Z` ergibt 1.
      - `jetzt = 2026-10-31T10:00Z` ergibt 1.
      - Ein `documents.approve` von `AKTEUR_AUTONOM` am selben Tag für eine andere Bewerbung erhöht auf 2.
      - Ein `documents.approve` von `sales-ui:felix` zählt nicht.
      - `ausser` nimmt eine Bewerbung aus der Zählung.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_autonomie.py -q -p no:cacheprovider`
- [ ] **Step 3: `autonomie.py` umsetzen.**
  - **`bereitschaft`** prüft in dieser Reihenfolge:
    1. `nicht_wartend`;
    2. `kein_hermes_entwurf` (`hermes_fassung`: Der Entwurf der aktuellen Fassung kommt mit `entwurf.eingereicht` vom Akteur `hermes`, und die Bewerbung steht in `lauf_bewertungen` mit `ergebnis = 'angelegt'`);
    3. `keine_pruefnotiz`;
    4. `portal`;
    5. `feedback_offen`;
    6. `offene_fragen` (eine Frage der Prüfnotiz ohne Antwort zu dieser Fassung);
    7. `empfaenger_pruefen`;
    8. `bereit`.

    `seit` und `faellig_am` kommen aus dem jüngsten `BEREIT` mit gleicher `fassung` und gleichem `an`.
  - **`bereit_vermerken`:** schreibt `BEREIT` mit Akteur `AKTEUR_AUTONOM` für jede wartende Bewerbung, die bereit ist und keinen solchen Vermerk hat. Das läuft je Bewerbung in einer eigenen `schreibtransaktion`. Dort wird die Bereitschaft neu gelesen, und das Ereignis wird geschrieben.
  - **`heute_vergeben`:** zählt die verschiedenen `application_id` mit einem `approval.consumed` vom Berliner Tag von `jetzt`. Mit diesem Tag gemeint ist: `berliner_zeit(created_at).date() == berliner_zeit(jetzt).date()`. Eine Bewerbung zählt, wenn eine von zwei Bedingungen gilt:
    - `command_type == "send.approve"`, von beliebigem Akteur;
    - `command_type == "documents.approve"` und Akteur `AKTEUR_AUTONOM`.
- [ ] **Step 4: Tests laufen lassen, sie bestehen.**
- [ ] **Step 5: Commit** `feat(zentrale): Bereitschaft und Tagesgrenze für den autonomen Versand`

---

### Task 4: Autonome Freigaben und Verfall

**Files:**
- Modify: `src/bewerbung/zentrale/freigaben.py`
- Modify: `src/bewerbung/zentrale/autonomie.py`
- Test: `tests/test_zentrale_autonomie.py`, `tests/test_zentrale_freigaben.py`

**Interfaces:**
- Consumes:
  - `freigaben._ohne_token_verbrauchen`, `_gesehenes_ziel`, `_bestaetigtes_ziel` und `PultAblehnung`;
  - aus Task 3: `bereitschaft`, `bereit_vermerken`, `heute_vergeben`, `FRAGEN_VERFALL`, `TAGESGRENZE`.
- Produces in `freigaben.py`:
  ```python
  def unterlagen_freigabe_akteur(repository, application_id: str, run_id: str, artifact_version: int) -> str | None
      # wie pult_freigabe_akteur, aber jeder Akteur; pult_freigabe_akteur nutzt sie und filtert AKTEUR_PRAEFIX
  def autonom_unterlagen_freigeben(repository, application_id: str, *, artifact_version: int,
                                   binding_sha256: str, an: str) -> CommandRecord
  def autonom_versand_freigeben(repository, application_id: str, *, artifact_version: int,
                                binding_sha256: str, approval_id: str) -> CommandRecord
  def autonom_ablehnen(repository, application_id: str, *, artifact_version: int,
                       binding_sha256: str, grund: Literal["offene_fragen_verfallen"]) -> CommandRecord
  ```
- Produces in `autonomie.py`:
  ```python
  VERFALLEN = "autonom.verfallen"     # Nutzlast {fassung, grund}
  @dataclass(frozen=True)
  class AutonomBilanz:
      vermerkt: int = 0
      freigegeben: int = 0
      versendet: int = 0
      tagesgrenze: int = 0
      verfallen: int = 0
      fehler: int = 0
      not_aus: bool = False
  def autonom_schritt(repository, *, jetzt: datetime, not_aus: bool) -> AutonomBilanz
  ```

- [ ] **Step 1: Tests schreiben.**
  - In `tests/test_zentrale_freigaben.py`:
    - `test_autonom_unterlagen_freigeben`:
      - Es entsteht das Kommando `documents.approve`.
      - `approval.consumed` hat den Akteur `zentrale:autonom`.
      - `versand.ziel_bestaetigt` hat `{fassung, kanal: "email", an}` und den Akteur `zentrale:autonom`.
      - Die reject-Geschwister sind widerrufen.
    - `test_autonom_unterlagen_ziel_weicht_ab`: Ist `an` nicht das aktuelle Ziel, gibt es `PultAblehnung("versandziel_geaendert")`, und es wird nichts verbraucht.
    - `test_autonom_versand_nur_nach_autonomer_unterlagenfreigabe`: Hat Felix die Unterlagen im Pult freigegeben, ist das ein `ApprovalError`.
    - `test_pult_freigabe_akteur_unveraendert`: Die bestehenden Tests für `pult_freigabe_akteur` bleiben grün, und für den Akteur `zentrale:autonom` liefert sie `None`.
  - In `tests/test_zentrale_autonomie.py` (Uhr über `jetzt`; die Unterlagen verarbeitet die Runtime aus `tests/versand_hilfen.py`):
    - `test_vor_ablauf_nichts`: Bei `vermerkt + 3 h 59 min` ist `freigegeben == 0`.
    - `test_nach_vier_stunden_unterlagen_frei`: Bei `+ 4 h` ist `freigegeben == 1`, und es entsteht ein Kommando `documents.approve`.
    - `test_zweimal_laufen_einmal_freigegeben`: Ein zweiter `autonom_schritt` direkt danach liefert `freigegeben == 0` und `fehler == 0`.
    - `test_tagesgrenze_fuenf`:
      - Am 30.10. werden sieben Bewerbungen fällig: `freigegeben == 5`, `tagesgrenze == 2`.
      - Am selben Tag später: 0 und 2.
      - Am 31.10. ab 00:00 Berlin: 2.
    - `test_not_aus_haelt_alles`: Mit `not_aus=True` ist `freigegeben == 0` und `versendet == 0`. `vermerkt` und `verfallen` laufen weiter, und `bilanz.not_aus` ist gesetzt.
    - `test_versand_nach_autonomer_unterlagenfreigabe`:
      - Nach der Runtime-Verarbeitung von `documents.approve` steht die Bewerbung in `wartet_auf_absendefreigabe`.
      - `autonom_schritt` liefert `versendet == 1`, und es entsteht das Kommando `send.approve` mit dem Akteur `zentrale:autonom`.
    - `test_versand_nicht_fuer_pult_freigabe`: Hat Felix die Unterlagen im Pult freigegeben, fasst `autonom_schritt` die Versand-Freigabe nicht an.
    - `test_versand_ziel_geaendert_haelt_an`:
      - Nach der autonomen Unterlagenfreigabe setzt Felix ein anderes Ziel.
      - `versendet == 0`, `fehler == 0`, und die Versand-Freigabe bleibt lebendig.
    - `test_versand_tagesgrenze`: Sind heute schon 5 vergeben (andere Bewerbungen), bleibt auch die Versand-Freigabe einer autonom freigegebenen Fassung liegen, bis zum nächsten Berliner Tag.
    - `test_verfall_nach_sieben_tagen`:
      - Offene Frage seit 6 Tagen 23 h: nichts.
      - Seit 7 Tagen: `verfallen == 1`, es entsteht ein Kommando `application.archive`, und es gibt das Ereignis `autonom.verfallen` mit `grund == "offene_fragen_verfallen"`.
    - `test_felix_stoppt_vor_ablauf`: Lehnt Felix im Pult ab (`entscheiden_ohne_token` reject), bleibt `autonom_schritt` bei `+ 4 h` ohne Wirkung und ohne Fehler.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_freigaben.py tests/test_zentrale_autonomie.py -q -p no:cacheprovider`
- [ ] **Step 3: Freigaben umsetzen.**
  - **`autonom_unterlagen_freigeben`:**
    - Aufruf: `_ohne_token_verbrauchen(stage="documents", entscheidung="approve", actor=AKTEUR_AUTONOM, zuletzt=…)`.
    - `zuletzt` vergleicht mit `_gesehenes_ziel(repository, application_id, an)` und liefert die Aktion, die `versand.ziel_bestaetigt` schreibt, wie `entscheiden_ohne_token`.
  - **`autonom_versand_freigeben`:**
    - Aufruf: `_ohne_token_verbrauchen(stage="send", entscheidung="approve", approval_id=…)`.
    - `zuletzt` verlangt `unterlagen_freigabe_akteur(...) == AKTEUR_AUTONOM` (sonst `ApprovalError`), danach `_bestaetigtes_ziel(..., AKTEUR_AUTONOM)`.
  - **`autonom_ablehnen`:**
    - Aufruf: `_ohne_token_verbrauchen(stage="documents", entscheidung="reject", actor=AKTEUR_AUTONOM)`.
    - Danach schreibt `zuletzt` das Ereignis `VERFALLEN` mit `{fassung, grund}`.
    - Die Konstante `VERFALLEN = "autonom.verfallen"` steht in `freigaben.py` neben `AKTEUR_AUTONOM`; `autonomie` übernimmt sie von dort, wie `AKTEUR_AUTONOM`.
- [ ] **Step 4: `autonom_schritt` umsetzen.**
  - **Reihenfolge:**
    1. Verfall: offene Fragen mit `fragen_seit + FRAGEN_VERFALL <= jetzt`.
    2. `bereit_vermerken`.
    3. Nur ohne Not-Aus die Versand-Freigaben: jede Bewerbung in `wartet_auf_absendefreigabe` mit autonomer Unterlagenfreigabe der aktuellen Fassung und lebendiger send/approve-Freigabe. Bei `heute_vergeben(ausser=…) >= TAGESGRENZE` zählt sie zu `tagesgrenze`.
    4. Nur ohne Not-Aus die Unterlagen-Freigaben: bereit, `faellig_am <= jetzt`, älteste zuerst. Ist `heute_vergeben >= TAGESGRENZE`, zählt sie zu `tagesgrenze`, sonst `autonom_unterlagen_freigeben` mit der lebendigen documents/approve-Freigabe und der aktuellen Bindung.
  - **Fehlerbehandlung je Bewerbung:**
    - `PultAblehnung`: übersprungen, Log nur mit `grund`.
    - Jede andere Ausnahme: `fehler += 1`, Log nur mit Typname.
    - Nichts hält den Schritt auf.
- [ ] **Step 5: Tests laufen lassen, sie bestehen**, dazu `tests/test_zentrale_pult_api.py` und `tests/test_zentrale_versand_ablauf.py`.
- [ ] **Step 6: Commit** `feat(zentrale): autonome Freigabe nach 4 Stunden, Tagesgrenze, Verfall offener Fragen`

---

### Task 5: Autonomie-Hinweis in der Mail

**Files:**
- Create: `src/bewerbung/zentrale/hinweis.py`
- Modify: `src/bewerbung/zentrale/versand.py` (`PLATZHALTER`, `_lesen`, `_mailtext`)
- Modify: `deploy/bot/versand_mail.beispiel.txt`
- Test: `tests/test_zentrale_hinweis.py` (neu), `tests/test_zentrale_versand.py`

**Interfaces:**
- Consumes:
  - `autonomie.hermes_fassung` (Task 3);
  - `freigaben.unterlagen_freigabe_akteur` und `AKTEUR_AUTONOM` (Task 4);
  - die Ereignisse `fakten.antwort` (`pruefnotiz.ANTWORT`), `feedback.erfasst` (`pult_daten.FEEDBACK_ERFASST`), `versand.ziel_bestaetigt` und `versand.ziel_gesetzt`.
- Produces:
  ```python
  VOLL = "Diese Bewerbung hat ein Agentensystem, das ich gebaut habe, ohne menschliches Zutun gefunden, bewertet, geschrieben, geprüft und versendet."
  BEIGETRAGEN = "Erstellt und versendet von meinem Agentensystem; ich habe nur {beitrag}."
  Beitrag = Literal["angaben", "hinweise", "empfaenger", "freigabe"]
  BEITRAG_TEXT: dict[Beitrag, str] = {
      "angaben": "Angaben ergänzt", "hinweise": "Hinweise zum Text gegeben",
      "empfaenger": "den Empfänger bestätigt", "freigabe": "den Versand freigegeben"}
  def beitraege(repository, application_id: str, artifact_version: int) -> tuple[Beitrag, ...]
  def autonomie_hinweis(repository, application_id: str, artifact_version: int) -> str
  ```
  Der Platzhalter in der Mail-Vorlage heißt `{hinweis}`.

- [ ] **Step 1: Tests schreiben.**
  - In `tests/test_zentrale_hinweis.py`:
    - `test_voll_ohne_beitrag_autonom`: Hermes-Fassung, Unterlagen von `zentrale:autonom` freigegeben, kein Beitrag → `VOLL`.
    - `test_angaben_ergaenzt`: mit `fakten.antwort` → „Erstellt und versendet von meinem Agentensystem; ich habe nur Angaben ergänzt.“
    - `test_empfaenger_bestaetigt_pult_freigabe`: Felix gibt im Pult mit `versand_an` frei → „…; ich habe nur den Empfänger bestätigt.“
    - `test_freigabe_ohne_bestaetigung`: Freigabe per Mail-Link, kein `ziel_bestaetigt` → „…; ich habe nur den Versand freigegeben.“
    - `test_mehrere_beitraege_reihenfolge`:
      - zwei Beiträge: „…; ich habe nur Angaben ergänzt und den Empfänger bestätigt.“
      - drei Beiträge: „…; ich habe nur Angaben ergänzt, Hinweise zum Text gegeben und den Empfänger bestätigt.“
    - `test_beitrag_frueherer_fassung_zaehlt`: Feedback zu Fassung 1, Fassung 2 autonom versendet → enthält „Hinweise zum Text gegeben“.
    - `test_kein_hinweis_ohne_hermes_entwurf` → `""`.
    - `test_ziel_von_aufnahme_oder_hermes_ist_kein_beitrag`: `versand.ziel_gesetzt` von `aufnahme` oder `hermes` → `VOLL`.
  - In `tests/test_zentrale_versand.py`:
    - `test_mailtext_hinweis_zwischen_gruss_und_angaben`: Die Vorlage aus `deploy/bot/versand_mail.beispiel.txt` mit `VOLL`. Der Hinweis steht nach dem Namen und vor der Zeile `--`.
    - `test_mailtext_leerer_hinweis_ohne_leerzeile`: Ein leerer Hinweis hinterlässt nie zwei Leerzeilen hintereinander, mit und ohne `{metadaten}`.
    - `test_fingerabdruck_folgt_dem_hinweis`: Dieselbe Fassung mit anderem Hinweis ergibt einen anderen Fingerabdruck.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_hinweis.py tests/test_zentrale_versand.py -q -p no:cacheprovider`
- [ ] **Step 3: `hinweis.py` umsetzen.**
  - **Beiträge (`beitraege`):**
    - `angaben`: irgendein `fakten.antwort` der Bewerbung.
    - `hinweise`: irgendein `feedback.erfasst`.
    - `empfaenger`: ein `versand.ziel_bestaetigt` mit Akteur ≠ `AKTEUR_AUTONOM`, oder ein `versand.ziel_gesetzt` mit Akteur außerhalb von {`aufnahme`, `hermes`}.
    - `freigabe`: Die Unterlagen der aktuellen Fassung gab ein Akteur ≠ `AKTEUR_AUTONOM` frei, und es gibt kein `ziel_bestaetigt` dieses Akteurs zur Fassung.
    - Die Reihenfolge ist immer die von `BEITRAG_TEXT`.
  - **Hinweis (`autonomie_hinweis`):**
    - Ohne `hermes_fassung` → `""`.
    - Ohne Beitrag und mit autonomer Unterlagenfreigabe → `VOLL`.
    - Sonst `BEIGETRAGEN`. Die Teile werden verbunden mit `" und "` (zwei) oder mit `", "` und `" und "` vor dem letzten (drei oder mehr).
- [ ] **Step 4: Mail-Vorlage und Versand anpassen.**
  - `PLATZHALTER` bekommt `"hinweis"`.
  - `_lesen` setzt `"hinweis": hinweis.autonomie_hinweis(...)`.
  - `_mailtext` fasst auch im Zweig ohne `{metadaten}` zwei und mehr Leerzeilen zu einer zusammen (`_LEERZEILEN`).
  - In `versand_mail.beispiel.txt` kommt nach `{name}` eine Leerzeile, dann `{hinweis}`, dann der vorhandene Block `--`.
  - Bei einem Importkreis (`versand` ↔ `autonomie`): `hinweis` erst im Funktionsrumpf importieren, wie es `versand` mit `betrieb` schon tut.
- [ ] **Step 5: Tests laufen lassen, sie bestehen**, dazu `tests/test_zentrale_versand_ablauf.py` und `tests/test_versanddienst.py`.
- [ ] **Step 6: Commit** `feat(versand): Autonomie-Hinweis je Fassung in der Bewerbungsmail`

---

### Task 6: Autonomie im Tick

**Files:**
- Modify: `src/bewerbung/zentrale/betrieb.py`
- Modify: `src/bewerbung/zentrale/zustellung.py`
- Modify: `src/bewerbung/zentrale/laeufe.py`
- Modify: `deploy/bot/docker-compose.yml`
- Test: `tests/test_zentrale_betrieb.py`, `tests/test_zentrale_laeufe.py`

**Interfaces:**
- Consumes: `not_aus.not_aus_lesen` und `umgebung_not_aus` (Task 2); `autonomie.autonom_schritt`, `hermes_fassung` (Tasks 3–4); `freigaben.unterlagen_freigabe_akteur` (Task 4).
- Produces, `betrieb.py`:
  - **Neue Felder in `Betriebsumgebung`:** `autonom: bool = False` und `not_aus_umgebung: bool = False`. Die Konstanten heißen `AUTONOM_VARIABLE = "BEWERBUNG_AUTONOM"` und `not_aus.UMGEBUNG`.
  - **`BEWERBUNG_AUTONOM`:**
    - `""`, fehlend oder `"aus"` heißt aus, `"an"` heißt an. Jeder andere Wert ist ein `ValueError`, der nur den Namen nennt.
    - Mit `an` gelten drei Bedingungen, jede sonst ein `ValueError` beim Start (Exit 2): `BEWERBUNG_VERSAND=email`; keine Prüfadresse (`durchsicht_an is None`); die Datei `BEWERBUNG_VERSAND_VORLAGE` enthält `{hinweis}`.
  - **`tick_und_zustellen`:** zusätzlich `autonom: bool = False, not_aus_umgebung: bool = False`.
  - **Neue Felder in `TickBericht`** (hinten, mit Default; als JSON unter denselben Namen):
    `not_aus: bool = False`, `autonom_zurueckgehalten: int = 0`, `autonom_vermerkt: int = 0`, `autonom_freigegeben: int = 0`, `autonom_versendet: int = 0`, `autonom_tagesgrenze: int = 0`, `autonom_verfallen: int = 0`, `autonom_fehler: int = 0`, `lauf_angefordert: bool = False`.
- Produces, `zustellung.py`:
  ```python
  AUTONOM = "benachrichtigung.autonom"   # Nutzlast {stage, artifact_version, approval_ids}
  def autonom_vermerken(repository: ZentraleRepository, paket: Freigabepaket) -> None
  ```
  `_neu_ausstellen_in_transaktion` liefert `[]`, wenn es für Stufe und Fassung ein `AUTONOM` gibt.
- Produces, `laeufe.py`:
  ```python
  LAUF_AB = time(7, 0)
  AKTEUR_ZENTRALE = "zentrale"
  def lauf_anfordern(repository, *, von: str, ziel: int = 5, jetzt: datetime | None = None) -> Lauf
  def taeglicher_lauf(repository, *, jetzt: datetime) -> Lauf | None
  ```

- [ ] **Step 1: Tests schreiben.**
  - In `tests/test_zentrale_betrieb.py`:
    - **Start:**
      - `test_autonom_wert`: `aus` und `an` werden gelesen. `"ja"` ergibt einen `ValueError`, der `BEWERBUNG_AUTONOM` nennt.
      - `test_autonom_braucht_email`, `test_autonom_ohne_durchsicht`, `test_autonom_vorlage_braucht_hinweis`: je ein `ValueError` beim Bau aus der Umgebung.
    - **Not-Aus:**
      - `test_not_aus_haelt_versandkommando`:
        - In der Schlange steht ein `send.approve` (Felix' Pult-Freigabe), und der Not-Aus ist im Pult gesetzt.
        - Der Tick versendet nichts (der Fake-Dienst wird nicht gerufen), `bericht.not_aus is True`, `processed == 0`.
        - Nach dem Lösen versendet der nächste Tick.
      - `test_not_aus_laesst_verarbeitung_durch`: Steht vorn ein `processing.start`, wird es auch unter Not-Aus verarbeitet.
      - `test_not_aus_aus_bot_env`: `not_aus_umgebung=True` wirkt wie der Pult-Not-Aus.
    - **Freigabe-Mails:**
      - `test_autonom_keine_freigabe_mail`:
        - Eine Hermes-Fassung wird verarbeitet. Der Fake-Benachrichtiger bekommt keine Mail, es gibt das Ereignis `benachrichtigung.autonom`, und `autonom_zurueckgehalten == 1`.
        - `zustellung.nachzustellende_freigaben(jetzt=+1 h)` liefert `()`.
      - `test_nicht_hermes_fassung_bekommt_mail`: Eine Betreiber-Fassung bekommt auch mit Autonomie die Freigabe-Mail wie bisher.
      - `test_ohne_autonom_wie_bisher`: Mit `autonom=False` gibt es keine `autonom.*`-Ereignisse und keine `benachrichtigung.autonom`. Die Mail geht wie bisher raus.
    - **Ende zu Ende:**
      - `test_ende_zu_ende_autonom`: Hermes-Fassung, dann Tick (vermerkt), dann `+ 4 h` Tick (Unterlagen frei), dann Tick (Verarbeitung `documents.approve`; die Versand-Freigabe wird autonom verbucht), dann Tick (versendet).
      - Danach ist der Status `versendet`, und der Fake-Dienst hat genau einen Auftrag, dessen Text `hinweis.VOLL` enthält. Felix bekam keine Mail.
  - In `tests/test_zentrale_laeufe.py`:
    - `test_taeglicher_lauf_um_sieben`:
      - Um 06:59 Berlin: `None`. Um 07:00: ein Lauf mit `angefordert_von == "zentrale"` und `ziel == 5`.
      - Am selben Tag erneut: `None`, auch wenn der Lauf schon fertig ist.
      - Am nächsten Tag um 07:00: ein neuer Lauf.
      - Ist ein Lauf offen: `None`.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_betrieb.py tests/test_zentrale_laeufe.py -q -p no:cacheprovider`
- [ ] **Step 3: `tick_und_zustellen` umbauen.**
  1. `not_aus = not_aus_lesen(repository, umgebung=not_aus_umgebung).an`.
  2. **Vor dem Tick:** Ist der Not-Aus an und ist das nächste holbare Kommando ein `send.approve`, läuft `runtime.tick` nicht. Es gilt `ergebnis = TickResult(code="idle", processed=0)`. „Nächstes holbares Kommando“ heißt: dieselbe Bedingung und Reihenfolge wie in `control.store.claim_next_command`, nur lesend, im Helfer `_naechstes_kommando(repository, jetzt) -> str | None`.
  3. **Nach dem Tick, nur mit `autonom`:** Pakete aus `ergebnis.approvals` werden vor `pult_versand_freigeben` ausgesondert und mit `autonom_vermerken` vermerkt. Das betrifft:
     - Unterlagen-Pakete von Hermes-Fassungen (`hermes_fassung`);
     - Versand-Pakete, deren Unterlagen `zentrale:autonom` freigab.

     `pult_versand_freigeben` und die Zustellung bekommen nur den Rest.
  4. **Bestehende Schritte** laufen unverändert: Zustellung, Nachzustellung, Durchsicht, Eingang, `antworten_pflegen`.
  5. **Am Ende, nur mit `autonom`:** `autonom_schritt(repository, jetzt=zeitpunkt, not_aus=not_aus)`, dann `laeufe.taeglicher_lauf(repository, jetzt=zeitpunkt)`.

  `schleife` gibt `umgebung.autonom` und `umgebung.not_aus_umgebung` weiter.
- [ ] **Step 4: Täglichen Lauf und Compose umsetzen.**
  - **`taeglicher_lauf`:**
    - Bedingungen: Berliner Zeit ≥ `LAUF_AB`; kein offener Lauf; kein Lauf mit Berliner `angefordert_am`-Datum von heute.
    - Dann `lauf_anfordern(von=AKTEUR_ZENTRALE, ziel=5, jetzt=jetzt)`.
    - `LaufFehler("lauf_laeuft")` ergibt `None`.
  - **Compose:**
    - `zentrale-tick` bekommt `BEWERBUNG_AUTONOM: ${BEWERBUNG_AUTONOM:-aus}` und `BEWERBUNG_NOT_AUS: ${BEWERBUNG_NOT_AUS:-}`.
    - `zentrale-ui` bekommt dieselben zwei Variablen (für Task 9).
- [ ] **Step 5: Tests laufen lassen, sie bestehen**, dazu die ganze Suite: `uv run --all-extras pytest -q -p no:cacheprovider`. Der bekannte Wackel-Test `test_zentrale_versand.py::test_port_dienst_ohne_schluessel_blockiert_statt_unklar` gilt als bestanden, wenn er allein grün ist.
- [ ] **Step 6: Commit** `feat(betrieb): autonomer Versand im Tick, Not-Aus, täglicher Lauf`

---

### Task 7: Tagesübersicht um 20:30

**Files:**
- Create: `src/bewerbung/zentrale/tagesuebersicht.py`
- Modify: `src/bewerbung/zentrale/betrieb.py` (Aufruf am Ende des Ticks, nur mit `autonom`; `TickBericht.uebersicht: str | None = None`)
- Test: `tests/test_zentrale_tagesuebersicht.py` (neu), `tests/test_zentrale_betrieb.py`

**Interfaces:**
- Consumes:
  - `autonomie.bereitschaft`, `heute_vergeben`, `TAGESGRENZE`, `FRAGEN_VERFALL`;
  - `not_aus.NotAus`;
  - Tabelle `antwort_mails` (A1: `art`, `eingeordnet_am`, `sofort_reserviert_am`, `sofort_gesendet_am`) und `antworten.SOFORT_UNKLAR_NACH`;
  - `laeufe.lauf_zusammenfassung`;
  - `Benachrichtiger.senden(betreff, text)`.
- Produces:
  ```python
  UEBERSICHT_AB = time(20, 30)
  WIEDERHOLEN_NACH = timedelta(minutes=15)
  MAX_FEHLVERSUCHE = 5
  def uebersicht_faellig(repository, *, jetzt: datetime) -> date | None
  def uebersicht_bauen(repository, *, tag: date, jetzt: datetime, not_aus: NotAus) -> tuple[str, str]
  def uebersicht_senden(repository, benachrichtiger, *, jetzt: datetime, not_aus: NotAus) -> str | None
      # None: nicht fällig; "gesendet"; "fehler:<Typname>"
  ```

- [ ] **Step 1: Tests schreiben** (`tests/test_zentrale_tagesuebersicht.py`):
  - **Fälligkeit:**
    - `test_vor_halb_neun_nicht_faellig`: 20:29 Berlin → `None`. 20:30 → das Datum.
    - `test_einmal_je_tag`: Ist gesendet, liefert ein zweiter Aufruf am selben Abend `None`. Am nächsten Tag um 20:30 ist sie wieder fällig.
    - `test_fehler_wiederholt_nach_15_min`: Der Fake wirft `OSError` → `"fehler:OSError"`. Nach 5 min → `None`. Nach 15 min ein neuer Versuch. Nach 5 Fehlversuchen nicht mehr.
  - **Inhalt:**
    - `test_inhalt_abschnitte`: Der Text enthält je einen Abschnitt mit diesen Überschriften (genau so):
      - „Versendet“ (Firma – Rolle → Adresse);
      - „Geht noch raus“ (mit Uhrzeit HH:MM Berlin);
      - „Wartet auf morgen (Tagesgrenze)“;
      - „Empfänger prüfen“ (mit lesbarem Grund);
      - „Offene Fragen“ (mit „verfällt am TT.MM.“);
      - „Gestoppt oder verfallen“;
      - „Antworten heute“ (Art und Firma);
      - „Sofort-Nachricht nicht sicher zugestellt“;
      - „Not-Aus“ (nur wenn an).

      Leere Abschnitte fehlen.
    - `test_betreff`: „Bewerbungen am 30.10.2026: 2 versendet, 1 Antwort“ (Einzahl und Mehrzahl richtig).
    - `test_leerer_tag`: Der Text ist „Heute nichts Neues.“, und die Übersicht geht trotzdem raus.
    - `test_fremdtext_einzeilig`: Ein Firmenname mit Zeilenumbruch und Steuerzeichen ergibt eine Zeile. Ein Betreff aus einer Firmenmail ist auf höchstens 120 Zeichen gekürzt.
    - `test_berliner_tag`: Ein Versand am `2026-10-30T23:30Z` steht in der Übersicht des 31.10., nicht des 30.10.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_tagesuebersicht.py -q -p no:cacheprovider`
- [ ] **Step 3: `tagesuebersicht.py` umsetzen.**
  - **Lesbare Gründe** für „Empfänger prüfen“ stehen als Konstante `GRUND_TEXT` im Modul:

    | Code | Text |
    |---|---|
    | `kein_email_weg` | kein E-Mail-Weg |
    | `keine_adresse` | keine Adresse |
    | `nicht_in_anzeige` | Adresse steht nicht in der Anzeige |
    | `freemail` | Freemail-Adresse |
    | `domain_unbelegt` | Domain nicht durch ein Impressum belegt |

  - **Quellen der Abschnitte** (immer der Berliner Tag `tag`):

    | Abschnitt | Quelle |
    |---|---|
    | Versendet | `effects` mit `effect_type = 'send'`, `state = 'completed'` und `updated_at` an diesem Tag (wie `antworten._wartende`); Adresse wie `pult_daten._versand_an` |
    | Geht noch raus / Wartet auf morgen | wartende Bewerbungen mit `bereitschaft(...).stand == "bereit"`. Nach `faellig_am` gehören sie unter „Wartet auf morgen“, sobald `heute_vergeben >= TAGESGRENZE`. |
    | Empfänger prüfen / Offene Fragen | `bereitschaft` je wartender Bewerbung |
    | Gestoppt oder verfallen | `approval.consumed` mit `command_type == "application.archive"` an diesem Tag, Grund aus `pult.ENTSCHEIDUNG_GRUND`; dazu `autonom.verfallen` |
    | Antworten heute | `antwort_mails` mit `eingeordnet_am` an diesem Tag, ohne `fremd` |
    | Sofort-Nachricht nicht sicher zugestellt | `antwort_mails` mit `sofort_reserviert_am` älter als `SOFORT_UNKLAR_NACH` und ohne `sofort_gesendet_am`, an jedem Tag, solange `LAUSCHEN_BIS` nicht überschritten ist (Felix soll sie selbst prüfen) |

    Feedback-Bitten kommen mit A3 als eigener Abschnitt dazu.
  - **Versuch und Erfolg:** Der Versuch wird vor dem Senden in `tagesuebersichten` festgehalten (`letzter_versuch_am`, `fehlversuche`). Erst der Erfolg setzt `gesendet_am`. Eine doppelte Übersicht nach einem Absturz ist hinnehmbar, eine verlorene nicht.
  - **Tick:** `uebersicht_senden` läuft nach `autonom_schritt`. Eine Ausnahme außerhalb davon erscheint nur als `fehler:<Typname>`.
- [ ] **Step 4: Tests laufen lassen, sie bestehen**, dazu `tests/test_zentrale_betrieb.py`.
- [ ] **Step 5: Commit** `feat(zentrale): Tagesübersicht um 20:30 an Felix`

---

### Task 8: Fokus KI in der Auswahl

**Files:**
- Modify: `src/bewerbung/zentrale/agent_werkzeuge.py` (`bewertung_einreichen`)
- Modify: `deploy/bot/claw/auftraege/auswahl.md`, `skills/bewerbung-lauf/SKILL.md` (Abschnitt „Bewertung“)
- Test: `tests/test_agent_werkzeuge*.py` (die Datei mit den `bewertung_einreichen`-Tests), `tests/test_claw_*.py` (die Datei mit den Auftragstests; gibt es keine, dann `tests/test_claw_auftraege.py` neu)

**Interfaces:**
- Produces: `FOKUS_ABSAGEGRUND = "Außerhalb des Fokus (Stellenart andere)"` in `agent_werkzeuge.py`.

- [ ] **Step 1: Tests schreiben.**
  - `test_andere_stellenart_wird_nicht_angelegt`: Score 4,5 und `stellenart="andere"` ohne Absagegrund. Das Ergebnis ist `unter_schwelle`, der gezählte Score höchstens 3,0, `absagegrund == FOKUS_ABSAGEGRUND`, und es entsteht keine Bewerbung.
  - `test_andere_mit_eigenem_absagegrund_behaelt_ihn`.
  - `test_ai_developer_wird_angelegt`: Score 4,0 mit `ai_developer` ergibt `angelegt`.
  - `test_auftrag_auswahl_nennt_fokus`: In `auswahl.md` steht `ki_automatisierung` vor `ai_developer` und `ai_consulting`, und `andere` wird als „nicht anlegen“ genannt.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
- [ ] **Step 3: Code und Texte ändern.**
  - **`bewertung_einreichen`:** Bei `stellenart == "andere"` gilt dieselbe Deckelung wie mit Absagegrund. Ein fehlender Absagegrund wird `FOKUS_ABSAGEGRUND`.
  - **Auftrag und Skill:** Absatz „Fokus“:
    - zuerst `ki_automatisierung`;
    - bleiben weniger als `ziel` Stellen, mit `ai_developer` und `ai_consulting` auffüllen;
    - `andere` nicht anlegen;
    - Steuerungstechnik bleibt ausgeschlossen.

    Allgemein formuliert, ohne persönliche Angaben.
- [ ] **Step 4: Tests laufen lassen, sie bestehen.**
- [ ] **Step 5: Commit** `feat(hermes): Auswahl mit Fokus auf KI-Automatisierung`

---

### Task 9: Pult-Daten und Not-Aus-Endpunkte

**Files:**
- Modify: `src/bewerbung/zentrale/pult_daten.py` (`PultKarte.autonom`), `src/bewerbung/zentrale/pult.py` (Router-Parameter, zwei Routen), `src/bewerbung/zentrale/web.py` (Aufruf von `pult_router`, Umgebung lesen)
- Test: `tests/test_zentrale_pult_daten.py`, `tests/test_zentrale_pult_api.py`

**Interfaces:**
- Consumes: `autonomie.bereitschaft`, `FRAGEN_VERFALL`; `not_aus.not_aus_lesen` und `not_aus_setzen`.
- Produces:
  - **`PultKarte`:** neues letztes Feld `autonom: dict[str, object] | None`, gefüllt mit `{stand, grund, faellig_am, verfaellt_am}`.
    - `verfaellt_am = fragen_seit + FRAGEN_VERFALL`, nur bei `offene_fragen`.
    - `None`, wenn die Autonomie aus ist oder `stand == "nicht_autonom"`.
  - **`pult_router(..., autonom: bool = False, not_aus_umgebung: bool = False)`.** `web.py` liest dafür `BEWERBUNG_AUTONOM` und `BEWERBUNG_NOT_AUS` mit denselben Funktionen wie `betrieb`.
  - **`GET /api/pult/not-aus`:** `NotAus.als_dict()`.
  - **`POST /api/pult/not-aus`:** Rumpf `{an: bool, von: str, grund: str | None}`. Antwort 200 mit `NotAus.als_dict()` nach dem Setzen, wobei der Wert aus `bot.env` weiter gilt. 422 bei ungültigem `von` oder `grund`. Pult-Schlüssel wie bei allen Pult-Routen.

- [ ] **Step 1: Tests schreiben.**
  - `test_karte_autonom_bereit`: `stand == "bereit"` und `faellig_am` gesetzt, nach `bereit_vermerken`.
  - `test_karte_autonom_empfaenger_pruefen`: `grund == "domain_unbelegt"`.
  - `test_karte_autonom_offene_fragen_verfall`: `verfaellt_am` liegt 7 Tage nach der Prüfnotiz.
  - `test_karte_ohne_autonomie`: `autonom is None`.
  - `test_not_aus_api`:
    - `GET` liefert `an: false`.
    - `POST {an: true, von: "felix", grund: "Urlaub"}` liefert `an: true`, `quelle: "pult"`.
    - Ohne Schlüssel 401 (wie die anderen Routen). `von="x y"` ergibt 422.
  - `test_not_aus_api_bot_env`: Mit `not_aus_umgebung=True` liefert `POST {an: false}` trotzdem `an: true` und `quelle: "bot.env"`.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_pult_daten.py tests/test_zentrale_pult_api.py -q -p no:cacheprovider`
- [ ] **Step 3: Umsetzen**, wie unter Interfaces beschrieben.
- [ ] **Step 4: Tests laufen lassen, sie bestehen**, dazu die ganze Suite.
- [ ] **Step 5: Commit** `feat(pult): Autonomie-Stand je Karte und Not-Aus-Schalter`

---

### Task 10: Pult-Oberfläche in sales-claw

**Repo:** `C:\Users\User\Desktop\Sabine\sales-claw`.
- **Worktree:** `.worktrees/bewerbungen-autonom`, Branch `feat/bewerbungen-autonom`.
- **Basis:** `feat/bewerbungen-lauf` (PR Flissel/sales-claw#6). Ist #6 schon gemergt, ist die Basis `feat/stufe-1-fundament`.
- **Vorher:** im Koordinations-Board claimen (`C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md`).
- **Erst nach Felix' OK:** Push, PR und Einspielen.

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py`; der Client, über den die Datei heute die Pult-API ruft.
- Test: die vorhandene Testdatei dieser Seite (gleiche Konventionen, Zentrale als Attrappe).

**Interfaces:**
- Consumes: `GET` und `POST /api/pult/not-aus` sowie das Kartenfeld `autonom` (Task 9).

- [ ] **Step 1: Tests schreiben.**
  - `test_not_aus_schalter`:
    - Der Kopf der Seite zeigt „Not-Aus: aus“ und einen Knopf „Not-Aus setzen“ (mit Grund).
    - Nach dem Setzen zeigt er „Not-Aus: an seit …“ und einen Knopf „Lösen“.
    - Mit `quelle == "bot.env"` gibt es keinen Knopf „Lösen“, dafür den Text „gesetzt in bot.env“.
  - `test_karte_autonom_zeile`, je Stand eine Zeile:
    - `bereit`: „Geht automatisch raus um HH:MM“ (Berlin).
    - `offene_fragen`: „Wartet auf deine Antworten, verfällt am TT.MM.“
    - `empfaenger_pruefen`: „Empfänger prüfen: <lesbarer Grund>“ (dieselben Texte wie Task 7). Der Freigabe-Knopf heißt dann „Empfänger bestätigen und freigeben“.
    - `feedback_offen`: „Überarbeitung läuft“.
  - `test_ablehnen_heisst_stoppen`: Mit `autonom` heißt der Ablehnen-Knopf „Stoppen“, und der Grund ist Pflicht.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl** (Testbefehl des Repos).
- [ ] **Step 3: UI umsetzen.** Alle Werte aus der Zentrale gelten als fremd und werden escaped, wie die vorhandenen Kartenfelder.
- [ ] **Step 4: Tests laufen lassen, sie bestehen**, dazu die Suite des Repos (die Basis-Fehler `test_proxmox_compose` und `pg_trgm` waren schon vorher da).
- [ ] **Step 5: Commit** `feat(pult): Not-Aus und Autonomie-Stand für Bewerbungen`. Lokal, Push erst nach OK.

---

## Für A6 (Inbetriebnahme, nicht Teil dieser Tasks)

1. **Mail-Vorlage:** Auf der VM bekommt `/vorlagen/versand_mail.txt` die Zeile `{hinweis}` wie in der Beispiel-Vorlage. Ohne sie startet der Tick mit `BEWERBUNG_AUTONOM=an` nicht.
2. **`bot.env`:**
   - `BEWERBUNG_AUTONOM=an`
   - `BEWERBUNG_VERSAND=email`
   - `BENACHRICHTIGUNG_DURCHSICHT_AN=` (leer, Durchsicht endgültig aus)
   - `BEWERBUNG_NOT_AUS=1` für den ersten Start
3. **Vorher:** Datenbank sichern (`sichere_db.sh`), Probe-Migration 8→9 auf einer Kopie. Dann Build und `up` wie in A1 Task 7.
4. **Erster Lauf (07:00):** Felix prüft die Karten im Pult und die Tagesübersicht. Dann entfernt er `BEWERBUNG_NOT_AUS` aus `bot.env` und erzeugt beide Dienste neu: `docker compose up -d zentrale-tick zentrale-ui`. Das gilt nach jeder Änderung an `bot.env`. Kein `docker compose restart`: Es liest neue Werte aus `bot.env` nicht ein. Auch `zentrale-ui` liest `BEWERBUNG_NOT_AUS` (seit Task 9); erzeugt Felix nur `zentrale-tick` neu, zeigt das Pult weiter „Not-Aus: an – gesetzt in bot.env“. Oder er löst im Pult, wenn der Not-Aus nur dort gesetzt ist.
5. **Beachten:**
   - `{hinweis}` in der VM-Vorlage ändert `mailtext_vorlage_sha256`: Gebundene Fassungen in `wartet_auf_absendefreigabe` werden `bindung_veraltet`. Vorher prüfen, ob welche in der Schwebe sind. Dann lässt Felix sie erst versenden oder bindet sie bewusst neu.
   - Autonomie wieder aus: Fassungen, deren Mail schon vermerkt (zurückgehalten) ist, bekommen keine Mail mehr, und Felix entscheidet ihre Unterlagen im Pult. Fassungen, deren Unterlagen die Autonomie freigab, warten, bis die Autonomie wieder an ist; auch ein Tick ohne Autonomie schickt Felix dazu keine Versand-Freigabe-Mail.
   - Der Not-Aus pausiert, er storniert nicht: Ein schon eingereihtes `send.approve` geht nach dem Lösen raus, und alles dahinter (auch das Archivieren) wartet so lange.
   - Ein unbekannter Wert in `BEWERBUNG_AUTONOM` oder `BEWERBUNG_NOT_AUS` stoppt `zentrale-tick` und `zentrale-ui` (Exit 2). `bewerbung-control tick` verweigert außerdem `BEWERBUNG_AUTONOM=an` (Exit 2); `BEWERBUNG_NOT_AUS` gilt dort wie bei `zentrale-tick`.
6. **Nachweis (Fahrplan A2):**
   - Eine Bewerbung geht ohne Freigabe raus, mit dem vollen Hinweis.
   - Eine gestoppte geht nicht raus.
   - Der Not-Aus hält einen fälligen Versand an.
   - Eine Bewerbung mit Beitrag trägt die passende Fassung des Hinweises.
   - Autonomie mit einer Fassung in der Schwebe ausschalten: Sie bekommt keine Mail und geht nicht raus, bis die Autonomie wieder an ist.
   - Eine Hermes-Portal-Fassung erscheint in der Tagesübersicht unter „Braucht dich“.
   - Nach einer Änderung an `bot.env` beide Dienste neu erzeugen, dann zeigt das Pult den geltenden Not-Aus.
