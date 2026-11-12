# Portal-Abgabe, Teil 1: Fenster-Weg — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eine Portal-Bewerbung läuft nach der Unterlagen-Freigabe von selbst bis kurz vor dem Absenden. Felix übernimmt sie im Fenster im Reiter *Bewerbungen* der Sales-Oberfläche und schickt selbst ab. Die Karte zeigt danach verlässlich „abgeschickt“, „fehlgeschlagen“ oder „unklar“.

**Architecture:**
- **Worker:** Ein neuer Container `bewerbung-portal` (Worker, Chromium, Xvfb, x11vnc, websockify) im Compose-Projekt `bewerbung-bot`. Er hat kein Netz zu Zentrale, Agent oder Shim.
- **Austausch:** Zentrale und Worker tauschen sich nur über zwei Volumes aus, je eines pro Richtung:
  - `portal-auftraege`: die Zentrale schreibt, der Worker liest nur.
  - `portal-meldungen`: der Worker schreibt, die Zentrale liest nur. Der Tick liest die Meldungen; `zentrale-ui` hängt das Volume `:ro` ein und liest dort nur Dateinamen (das Pult verweigert `fenster`, solange eine Meldung des Laufs unverarbeitet liegt; R61/R67).
  - Das Format steht allein in `portal/protokoll.py`.
- **Kontrollpfad:**
  - Die Zentrale führt je Bewerbung einen Portal-Lauf (Tabelle `portal_laeufe`, Schema 10).
  - Der Kontrollpfad bleibt: `portal_prepare` heißt „Auftrag übergeben“, `send` heißt „verbuchen, was der Worker als abgeschickt gemeldet hat“.
  - Versand-Freigaben von Portal-Bewerbungen gehen weder als Mail an Felix noch werden sie aus dem Pult automatisch verbucht.
- **Sales-Oberfläche:**
  - Sie zeigt Portal-Karten und reicht Aktionen an neue Pult-Routen durch.
  - Sie führt das noVNC-Fenster hinter ihrer Anmeldung. Die noVNC-Dateien liefert sie selbst aus.
  - Der WebSocket geht über das interne Docker-Netz `bewerbung-fenster` zum Container.

**Tech Stack:**
- bewerbung: Python ≥3.11, uv, SQLite, pydantic 2.13, FastAPI (Pult), pypdf, Playwright 1.49.1 (nur im Container).
- sales-claw: Starlette, Postgres-Tests, `websockets`, noVNC 1.5.0.

**Spec:** `docs/superpowers/specs/2026-11-09-portal-abgabe-design.md`, freigegeben am 09.11.2026 einschließlich §13.

## Umfang: Teil 1 von 2

Teil 1 deckt die Testphase ab. Felix schickt jede Portal-Bewerbung selbst im Fenster ab (§13 Nr. 0). Einen Ja-Weg gibt es in Teil 1 nicht, auch keinen Schalter dafür.

Teil 2 bekommt einen eigenen Plan nach der Abnahme von Teil 1:
- Ja-Weg hinter dem Pult-Schalter, mit Abgleich der Feldtabelle (§5 Schritt 4, §6.3).
- Feste Zuordnung und Erkennung von „200 mit Fehlerliste“ für Umantis, Ashby und Recruitee, mit aufgezeichneten Seiten (§6.4, §6.5).
- Eigene Shim-Instanz für unbekannte Formulare, mit Tagesgrenze (§6.5).
- „Als Standardwert merken“ (§5 Schritt 2, §13 Nr. 5).
- „Portal-Sitzungen löschen“ (§6.6, §13 Nr. 11).
- „Neu erstellen“ bei altem Briefdatum (§7). Teil 1 zeigt dazu nur den Hinweis.

Bis dahin gilt §6.5 „Kein Ersatzmodell“: Unbekannte Formulare gehen ins Fenster. Vorbefüllt werden nur eindeutige Felder (Task 7).

## Global Constraints

**Repos, Branches, Reihenfolge**
- bewerbung:
  - Repo `C:\Users\User\Documents\Code\bewerbung`, Branch `feat/portal-abgabe` von `docs/portal-abgabe-design` (enthält Spec und Plan).
  - Worktree `.worktrees/portal-abgabe`. Nie direkt auf `master`.
- sales-claw:
  - Repo `C:\Users\User\Desktop\Sabine\sales-claw`, Branch `feat/portal-fenster` von `origin/feat/stufe-1-fundament`.
  - Worktree `.worktrees/portal-fenster`. Die Haupt-Arbeitskopie nie benutzen, sie ist veraltet.
- Reihenfolge: Tasks 1–9 in bewerbung, 10–12 in sales-claw, dann 13 Ausrollen. Push, Merge und Ausrollen erst nach Felix' OK.

**Tests**
- bewerbung:
  - Befehl: `uv run --all-extras pytest <dateien> -q -p no:cacheprovider`. Die volle Suite läuft vor jedem Commit.
  - Kein Test startet einen echten Browser. Playwright-Objekte sind Fakes (Muster: `tests/test_portal_browser.py`).
  - Der Wackel-Test `tests/test_zentrale_versand.py::test_port_dienst_ohne_schluessel_blockiert_statt_unklar` gilt als bestanden, wenn er allein grün ist.
- sales-claw:
  - Postgres-Wegwerf-Container `pg-portal-fenster*` wie in CI (`.github/workflows/tests.yml`: `pgvector/pgvector:pg16`, `db/provision.sql`, `db/kalender-verbinden.sql`).
  - Lokal zusätzlich: Schema `extensions` mit `pg_trgm`, sowie `db/freigabe-eingang.sql` und `db/post-sammelstelle.sql` mit `-v schema=sales_test`.
  - Vergleich gegen einen Ausgangslauf auf `origin/feat/stufe-1-fundament`. Kein Test darf neu rot werden.
  - Die Container werden am Ende entfernt.

**Commits**
- Conventional Commits auf Deutsch, Trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Nie stagen: `scripts/lebenslauf_korrektur_2026_09_30.py`, `profil/`.

**Sicherheit und Inhalt** (Spec §2, §3, §6.3, bindend)
- **Keine Tarnung:** keine CAPTCHA-Umgehung, kein Stealth.
  - `navigator.webdriver` und der Chromium-Hinweis „wird von automatisierter Software gesteuert“ bleiben.
  - Honeypots werden nicht gezielt gemieden. Der Worker füllt nur sichtbare Felder.
- **Nicht anfassen:** Das AGB- oder Datenschutz-Häkchen setzt der Worker nie. Einen Absenden-Knopf klickt er in Teil 1 nie.
- **Sperre:** Vor der Freigabe verlässt nichts von Felix den Browser.
  - Jede Anfrage außer GET, HEAD und OPTIONS wird abgebrochen.
  - Ausgenommen sind nur `/cdn-cgi/challenge-platform/` und `https://challenges.cloudflare.com/`.
- **Interne Ziele:** Der Browser erreicht keine internen Ziele, unabhängig von der Sperre (Task 5).
- **Konten:** Kein Agent sieht oder tippt Passwörter. Zugangsdaten stehen in keiner Datei. Konten legt Felix im Fenster an.
- **Plattformen:** Kein LinkedIn, kein StepStone, kein Indeed. Für solche Hosts wird nie ein Auftrag geschrieben (Task 3).
- **Logs:** Sie nennen Lauf-IDs, Codes und Hosts, nie Feldwerte, Namen oder Adressen.
- **Fremddaten:** Meldungen des Workers sind Fremddaten. Die Zentrale liest sie nur über `portal/protokoll.py`, mit Größengrenzen.
- **Autonomie:** `autonomie.nicht_autonom("portal")` bleibt unverändert. Portal-Bewerbungen sind nie autonom.

**Feste Werte**
- Balkentexte: „Bot füllt aus, Absenden gesperrt“, „Du bist dran“, „Abgeschickt – Fenster wird geschlossen“.
- Zusammengelegte PDF: `Felix_Baumann_Bewerbung.pdf`.
- `SITZUNG_RUHE_S = 900`: Die Sitzung endet 15 Minuten nach der letzten Eingabe im Fenster.
- Bildschirm 1280×900, Tastatur `setxkbmap -layout de -variant nodeadkeys`.
- Briefdatum-Hinweis bei mehr als 7 Tagen: „Datum im Anschreiben ist N Tage alt“.
- Schalter `BEWERBUNG_PORTAL`: `an` oder `aus`, Vorgabe `aus`. Ein anderer Wert ist ein Startfehler.
- Lauf-ID: `pl-` + `secrets.token_urlsafe(18)`.

## Review Focus

1. **Eine Portal-Freigabe sendet nie von selbst.** Nach dem Vorbereiten stellt die Kontrolle eine Versand-Freigabe aus. Solange der Worker nicht „abgeschickt“ gemeldet hat, gilt:
   - Sie geht nicht per Mail an Felix, auch nicht über die Nachzustellung.
   - `pult_versand_freigeben` verbucht sie nicht.

   Sonst landet die Bewerbung in `blockiert` oder gilt als versendet. Test: Task 3 `test_portal_freigabe_wird_weder_gemailt_noch_verbucht`.
2. **Kaputte oder fremde Meldung im Volume.** Die Zentrale überspringt Meldungen, die:
   - zu groß oder kein JSON sind;
   - eine falsche Lauf-ID tragen;
   - unter einem Ordnernamen mit `..` oder einem Symlink liegen;
   - ein Bild ohne PNG-Kopf mitbringen.

   Sie zählt die Nummer trotzdem weiter und läuft weiter. Test: Task 1 `test_meldungen_lesen_ueberspringt_kaputte_und_fremde`.
3. **Der Browser greift nach innen.** Eine fremde Seite lädt `http://sales-ui:8791/`, `ws://172.18.0.5/` oder `http://localhost/`. Das wird immer abgebrochen, auch nach der Freigabe und auch bei GET. Test: Task 5 `test_interne_ziele_immer_gesperrt`.
4. **WebSocket ohne Anmeldung.** sales-ui reicht WebSocket-Verbindungen heute ungeprüft an den Wachen vorbei. Der Fenster-WebSocket wird geschlossen, bevor er den Container erreicht, wenn:
   - keine Sitzung besteht;
   - die Rolle `lesen` ist;
   - der `Origin` fremd ist;
   - der `Host` falsch ist.

   Test: Task 10 `test_websocket_ohne_anmeldung_wird_geschlossen`.
5. **Doppelte Bewerbung.** Nach erkanntem Erfolg ist die Sperre wieder zu, und ein zweiter Klick schickt nichts. Auch ein Neustart von Worker oder Browser öffnet einen abgeschickten Lauf nie wieder. Test: Task 8 `test_nach_erfolg_bleibt_gesperrt_auch_nach_neustart`.

## Entscheidungen in diesem Plan (zum Gegenlesen)

- **Übergabe:** Zwischen Zentrale und Worker gibt es kein Netz, nur die zwei gerichteten Volumes (§6.5 „kein Weg zur Datenbank“, §12 „Abläufe“).
- **Bewerbungsstatus:** Die Bewerbung bleibt während des ganzen Portal-Ablaufs in `wartet_auf_absendefreigabe`.
  - „Abgeschickt“ verbucht die vorhandene Versand-Freigabe (`versand_freigeben_ohne_token`). Der nächste Tick führt `send` aus: `PortalUebergabe.send_once` meldet `sent`, und die Bewerbung wird `versendet`.
  - Den Status `versand_unklar` benutzt der Portal-Weg nicht. „Unklar“ ist ein Zustand des Portal-Laufs.
- **Pult-Freigabe ist Pflicht:** Der Portal-Weg braucht die Unterlagen-Freigabe aus dem Pult (`pult_freigabe_akteur`). Wurde per Mail-Link freigegeben, blockiert die Bewerbung wie heute.
- **Ein Lauf im Fenster (§13 Nr. 6):** Ist das Fenster belegt, lehnt die Zentrale eine zweite Übernahme mit `fenster_belegt` ab. Formulare werden nicht im Fenster gewechselt.
- **Nach Erfolg:** Der Worker sperrt wieder, zeigt 30 s „Abgeschickt – Fenster wird geschlossen“ und beendet die Sitzung.
- **Neue Verbindung zum Fenster:** Sie ersetzt die alte. Ein Reload des Reiters bricht sonst das Fenster ab.
- **Unbekannte Pflichtfelder:** Ohne Modell (Teil 1) bleiben sie leer. Felix füllt sie im Fenster. Fragen im Pult gibt es nur für gesperrte Felder (§5 Schritt 2).
- **Pflicht-Upload, der weder Lebenslauf noch Anschreiben ist** (etwa Zeugnisse): Die Zeile bleibt leer, mit Hinweis „im Fenster hochladen“. Eine Antwort im Pult könnte keine Datei liefern.
- **Not-Aus:** Er beendet eine laufende Fenster-Sitzung (Sperre zu, Meldung `sitzung_ende`, Fehler `not_aus`).

---

## Dateien

**bewerbung, neu**
- `src/bewerbung/portal/protokoll.py`: Austauschformat, Lesen und Schreiben.
- `src/bewerbung/portal/sperre.py`: Sperre und interne Ziele.
- `src/bewerbung/portal/absenden.py`: Absende-Erkennung und Bewertung der Antwort.
- `src/bewerbung/portal/portale.py`: Portalart, Zuordnung, Hindernis, Cookie-Abfrage, Formular finden.
- `src/bewerbung/portal/worker.py`: Ablauf im Container.
- `src/bewerbung/zentrale/portal_laeufe.py`: Portal-Lauf mit Zuständen und Übergängen.
- `src/bewerbung/zentrale/portal_weg.py`: Port, Bindung, Weiche, Aussonderung, Tick-Schritt.
- Tests:
  - `tests/test_portal_protokoll.py`
  - `tests/test_zentrale_portal_laeufe.py`
  - `tests/test_zentrale_portal_weg.py`
  - `tests/test_zentrale_pult_portal.py`
  - `tests/test_portal_sperre.py`
  - `tests/test_portal_absenden.py`
  - `tests/test_portal_portale.py`
  - `tests/test_portal_worker.py`

**bewerbung, geändert**
- `zentrale/schema.py`
- `zentrale/freigaben.py`
- `zentrale/betrieb.py`
- `zentrale/pult.py`, `zentrale/pult_daten.py`
- `portal/felder.py`, `portal/fuellplan.py`
- `container/Dockerfile`, `container/entrypoint.sh`
- `container/compose.yml` (wird gelöscht)
- `deploy/bot/docker-compose.yml`, `deploy/bot/.env.beispiel`
- `pyproject.toml`
- `tests/test_deploy_bot.py`, `tests/test_portal_fuellplan.py`

**sales-claw, neu**
- `sales-mcp/ui_portal_fenster.py`
- `sales-mcp/tests/test_portal_fenster.py`
- `sales-mcp/tests/test_websocket_wache.py`

**sales-claw, geändert**
- `sales-mcp/ui.py`
- `sales-mcp/ui_freigabe_bewerbung.py`
- `sales-mcp/tests/test_freigabe_bewerbung.py`
- `sales-mcp/Dockerfile`, `sales-mcp/requirements.txt`
- `docker-compose.yml`, `deploy/update.sh`, `.env.example`
- `docs/05_BEDIENUNG.md`

---

### Task 1: Austauschformat Zentrale ↔ Worker

**Files:**
- Create: `src/bewerbung/portal/protokoll.py` (importiert weder Zentrale noch Playwright)
- Test: `tests/test_portal_protokoll.py`

**Interfaces:**
- Produces (pydantic v2, `frozen=True`, `extra="forbid"`):
  ```python
  Hindernis = Literal["keins", "captcha", "anmeldung", "bot_falle", "unbekannt"]
  Quelle = Literal["profil", "standardwert", "keine_angabe", "antwort", "datei", "leer"]
  FrageArt = Literal["gehalt", "eintritt", "arbeitserlaubnis", "sensibel"]
  MELDUNG_MAX = 64 * 1024; AUFTRAG_MAX = 64 * 1024; BILD_MAX = 5 * 1024 * 1024
  LAUF_ID = re.compile(r"pl-[A-Za-z0-9_-]{16,64}")

  class FeldZeileV1(BaseModel): feld: str  # ≤200
                                wert: str  # ≤2000
                                quelle: Quelle
                                hinweis: str | None = None  # ≤200
  class FrageV1(BaseModel): frage_id: str  # [a-z0-9-]{3,40}
                            feld: str; art: FrageArt; optionen: tuple[str, ...]  # ≤50 je ≤200
  class AuftragV1(BaseModel):
      schema_version: Literal["1"]; lauf_id: str; application_id: str; artifact_version: int
      firma: str; rolle: str; formular_url: str  # nur https
      werte: dict[str, str]            # Schlüssel ⊆ zuordnung.SCHLUESSEL − {lebenslauf, anschreiben, unbekannt}
      standardwerte: dict[Literal["gehalt", "eintritt", "arbeitserlaubnis"], str]
      dateien: dict[Literal["gesamt", "anschreiben", "lebenslauf"],
                    Literal["Felix_Baumann_Bewerbung.pdf", "Anschreiben.pdf", "Lebenslauf.pdf"]]
  class BefehlV1(BaseModel):
      schema_version: Literal["1"]; lauf_id: str; nr: int  # ≥1
      art: Literal["oeffnen", "beenden"]; feldtabelle_sha256: str | None; antworten: dict[str, str]
  class MeldungV1(BaseModel):
      schema_version: Literal["1"]; lauf_id: str; nr: int  # ≥1
      art: Literal["vorbereitet", "frage", "selbst_bewerben", "offline", "im_fenster",
                   "abgelehnt", "fehlgeschlagen", "abgeschickt", "sitzung_ende"]
      hindernis: Hindernis | None = None
      feldtabelle: tuple[FeldZeileV1, ...] = ()   # ≤200
      fragen: tuple[FrageV1, ...] = ()            # ≤20
      fehler: str | None = None                   # [a-z0-9_]{1,40}
      status_code: int | None = None
      rest_nach_freigabe: bool = False
      bild: bool = False
      am: datetime

  def auftrag_schreiben(wurzel: Path, auftrag: AuftragV1, dateien: Mapping[str, bytes]) -> None
  def befehl_schreiben(wurzel: Path, befehl: BefehlV1) -> None
  def not_aus_spiegeln(wurzel: Path, an: bool) -> None
  def not_aus_gesetzt(wurzel: Path) -> bool
  def auftraege_lesen(wurzel: Path) -> list[AuftragV1]
  def befehle_lesen(wurzel: Path, lauf_id: str, ab_nr: int) -> list[BefehlV1]
  def meldung_schreiben(wurzel: Path, meldung: MeldungV1, bild: bytes | None) -> None
  def meldungen_lesen(wurzel: Path, lauf_id: str, ab_nr: int) -> list[tuple[MeldungV1 | None, int, bytes | None]]
      # (Meldung oder None bei Ausschuss, Nummer, Bild); Ausschuss belegt seine Nummer
  ```
- Ablage:
  - `<auftraege>/<lauf_id>/auftrag.json`, die drei PDFs, `befehl-<nr>.json` sowie `<auftraege>/NOT_AUS`.
  - `<meldungen>/<lauf_id>/meldung-<nr>.json` und `bild-<nr>.png`.
  - Schreiben: Temp-Datei im selben Ordner, dann `os.replace`. Ordner 0755, Dateien 0644.
- Lesen (alle Prüfungen vor dem Parsen):
  - Größe prüfen.
  - Ordnernamen gegen `LAUF_ID` prüfen. Symlinks werden ignoriert.
  - `lauf_id` in der Datei muss gleich dem Ordnernamen sein.
  - Ein Bild braucht den Kopf `b"\x89PNG\r\n\x1a\n"`.
  - Ausschuss wird mit Lauf-ID und Code geloggt.

- [ ] **Step 1: Write the failing tests**
  - `test_auftrag_hin_und_zurueck`: schreiben, dann `auftraege_lesen` → gleiches Modell. Die PDFs liegen daneben.
  - `test_schreiben_ist_atomar`: Nach dem Schreiben gibt es keine `*.tmp` mehr, und es ist keine halbe Datei lesbar. Den Abbruch mitten im Schreiben simuliert ein `monkeypatch` auf `os.replace`, das wirft.
  - `test_formular_url_nur_https`: `http://…` → `ValidationError`.
  - `test_befehle_ab_nr`: Befehle 1–3, `ab_nr=2` → Nummern `[2, 3]`.
  - `test_not_aus_spiegel`: an → `not_aus_gesetzt` ist True; aus → False.
  - `test_meldungen_lesen_ueberspringt_kaputte_und_fremde` (Review Focus 2):
    - Eingaben: eine gültige Meldung 1, eine zu große Meldung 2, kein JSON in 3, eine fremde `lauf_id` in 4, ein Bild ohne PNG-Kopf bei 5, ein Symlink-Ordner und ein Ordner `..x`.
    - Ergebnis: Nummern `[1, 2, 3, 4, 5]`.
    - Nur 1 trägt eine Meldung. Bei 5 ist die Meldung gültig und `bild is None`.
    - Es gibt keine Ausnahme.
- [ ] **Step 2: Run, expect FAIL** (`ModuleNotFoundError: bewerbung.portal.protokoll`)
- [ ] **Step 3: Implement `protokoll.py` nach den Interfaces**
- [ ] **Step 4: Run, expect PASS; volle Suite grün**
- [ ] **Step 5: Commit** `feat(portal): Austauschformat zwischen Zentrale und Worker`

### Task 2: Portal-Lauf in der Zentrale (Schema 10)

**Files:**
- Create: `src/bewerbung/zentrale/portal_laeufe.py`
- Modify: `src/bewerbung/zentrale/schema.py` (`SCHEMA_VERSION = 10`, `_MIGRATION_10`, `_initialize_v10` im Muster von `_initialize_v9`)
- Test: `tests/test_zentrale_portal_laeufe.py`

**Interfaces:**
- Consumes: `FeldZeileV1`, `FrageV1`, `Hindernis` (Task 1).
- Produces:
  ```python
  Zustand = Literal["wartet_auf_worker", "frage_offen", "bereit", "selbst_bewerben", "offline",
                    "fenster_angefragt", "im_fenster", "unklar", "abgeschickt", "verworfen"]
  ENDZUSTAENDE: frozenset[Zustand] = frozenset({"abgeschickt", "verworfen"})
  UEBERGAENGE: Mapping[Zustand, frozenset[Zustand]]   # Tabelle unten, wörtlich

  @dataclass(frozen=True)
  class PortalLauf:
      lauf_id: str; application_id: str; artifact_version: int; formular_url: str
      zustand: Zustand; hindernis: Hindernis | None
      feldtabelle: tuple[FeldZeileV1, ...]; feldtabelle_sha256: str | None
      fragen: tuple[FrageV1, ...]; antworten: Mapping[str, str]
      fehler: str | None; status_code: int | None; rest_nach_freigabe: bool
      am_pc: bool; bild_version: int; letzte_meldung: int; letzter_befehl: int
      freigabe_von: str | None; erstellt: str; geaendert: str

  class PortalLaufFehler(Exception):
      grund: Literal["unbekannt", "zustand_veraltet", "nicht_erlaubt", "schon_aktiv"]

  def lauf_anlegen(repository, *, application_id: str, artifact_version: int,
                   formular_url: str, jetzt: datetime) -> PortalLauf
  def lauf_lesen(repository, lauf_id: str) -> PortalLauf | None
  def aktiver_lauf(repository, application_id: str) -> PortalLauf | None
  def laeufe_im_zustand(repository, *zustaende: Zustand) -> list[PortalLauf]
  def uebergang(repository, lauf_id: str, *, von: Zustand | Collection[Zustand], nach: Zustand,
                akteur: str, jetzt: datetime, art: str, **felder: object) -> PortalLauf
  def aktualisieren(repository, lauf_id: str, *, zustand: Zustand, akteur: str, jetzt: datetime,
                    art: str, **felder: object) -> PortalLauf   # Felder ohne Zustandswechsel, CAS auf zustand
  def befehl_nummer(repository, lauf_id: str) -> int            # erhöht letzter_befehl atomar, gibt die neue Nummer
  def feldtabelle_sha256(zeilen: Sequence[FeldZeileV1], antworten: Mapping[str, str]) -> str  # "sha256:<hex>"
  ```
- Übergänge (`UEBERGAENGE`, wörtlich):

  | von | nach |
  |---|---|
  | `wartet_auf_worker` | `frage_offen`, `bereit`, `selbst_bewerben`, `offline`, `verworfen` |
  | `frage_offen` | `bereit`, `selbst_bewerben`, `verworfen` |
  | `bereit` | `fenster_angefragt`, `selbst_bewerben`, `verworfen` |
  | `fenster_angefragt` | `im_fenster`, `bereit`, `verworfen` |
  | `im_fenster` | `abgeschickt`, `bereit`, `unklar`, `verworfen` |
  | `unklar` | `abgeschickt`, `bereit`, `verworfen` |
  | `selbst_bewerben` | `abgeschickt`, `verworfen` |
  | `offline` | `verworfen` |
  | `abgeschickt`, `verworfen` | – |

- Schema 10:
  - Tabelle `portal_laeufe` mit den Spalten von `PortalLauf`. JSON-Text für `feldtabelle`, `fragen` und `antworten`.
  - `CHECK (zustand IN (…))`.
  - Teilindex `UNIQUE (application_id) WHERE zustand NOT IN ('abgeschickt','verworfen')`.
  - Tabelle `portal_ereignisse(id INTEGER PRIMARY KEY, lauf_id, art, von, nach, akteur, am)`, ohne Feldwerte.
- `uebergang` und `aktualisieren` arbeiten mit `BEGIN IMMEDIATE`, CAS auf `zustand` und genau einem Ereignis je Aufruf.
- Akteure: `sales-ui:<von>` (Pult), `portal-worker` (Meldung), `zentrale` (Tick).
- `feldtabelle_sha256` hasht kanonisches JSON (`sort_keys`, ohne Leerraum) über Zeilen in Meldungsreihenfolge und sortierte Antworten.

- [ ] **Step 1: Write the failing tests**
  - `test_schema_10_legt_tabellen_an_und_ist_wiederholbar`: zweimal `ZentraleRepository.open`. Die Version ist 10, beide Tabellen existieren.
  - `test_uebergaenge_folgen_der_tabelle`: parametriert über alle 10×10 Paare. Erlaubte Paare gelingen, alle anderen werfen `nicht_erlaubt`.
  - `test_uebergang_mit_veraltetem_zustand`: `zustand_veraltet`. Weder Zeile noch Ereignis wurden geschrieben.
  - `test_nur_ein_aktiver_lauf_je_bewerbung`: Der zweite `lauf_anlegen` wirft `schon_aktiv`. Nach `verworfen` gelingt er.
  - `test_feldtabelle_sha256_stabil_und_antwortabhaengig`: Gleiche Eingabe ergibt gleichen Hash. Eine andere Antwort ergibt einen anderen Hash. Die Dict-Reihenfolge der Antworten spielt keine Rolle.
  - `test_ereignisse_ohne_werte`: Ein Feldwert `"Max-Wert-123"` taucht in keiner Spalte von `portal_ereignisse` auf.
  - `test_befehl_nummer_zaehlt_hoch`: 1, 2, 3.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement Schema 10 und `portal_laeufe.py`**
- [ ] **Step 4: Run, expect PASS; volle Suite grün** (vorhandene Schema-Tests erwarten jetzt 10)
- [ ] **Step 5: Commit** `feat(zentrale): Portal-Lauf mit Zuständen (Schema 10)`

### Task 3: Portal-Weg in der Zentrale

**Files:**
- Create: `src/bewerbung/zentrale/portal_weg.py`
- Modify:
  - `src/bewerbung/zentrale/freigaben.py` (`versand_ablehnen_ohne_token`)
  - `src/bewerbung/zentrale/betrieb.py`: `Betriebsumgebung`, `_versandwege`, `tick_und_zustellen` und `schleife`, `TickBericht`
- Test: `tests/test_zentrale_portal_weg.py`

**Interfaces:**
- Consumes: Task 1, Task 2; `zustellung._anschreiben`, `durchsicht.lebenslauf_rendern`, `freigaben.versand_freigeben_ohne_token`, `freigaben.pult_freigabe_akteur`, `freigaben._lebendige_freigabe` (stage `send`), `versand.MAIL_HOST`, `not_aus.not_aus_lesen`.
- Produces:
  ```python
  VERBOTENE_HOSTS = ("linkedin.com", "stepstone.de", "indeed.com", "indeed.de")  # auch Subdomains
  def portal_bindung(repository) -> Callable[[str, str, int, str], PortalBindingV1 | None]
      # nur kanal == "portal" (versandziel_lesen) und https-Anzeige (jobs.url), Host nicht verboten;
      # portal_url = Anzeige ohne Query/Fragment, portal_host = deren Host, screenshot_version = 0,
      # field_fingerprint = "sha256:" + sha256(f"{processing_binding}\n{portal_url}"), open_required_fields = ()
  def weichen_bindung(andere: Callable[..., PortalBindingV1],
                      portal: Callable[..., PortalBindingV1 | None]) -> Callable[[str, str, int, str], PortalBindingV1]
  class PortalUebergabe:   # PortalExecutionPort und SendExecutionPort
      def __init__(self, repository, *, auftraege: Path, artefakte: Path, lebenslauf_vorlage: Path,
                   profil_dir: Path, portal_email: str, clock: Callable[[], datetime]) -> None
      def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1
      def send_once(self, binding: PortalBindingV1, effect_key: str) -> ExecutionReceiptV1
  class Versandweiche:     # beide Ports; Host MAIL_HOST oder "versand-gesperrt.invalid" → andere, sonst portal
      def __init__(self, andere, portal: PortalUebergabe) -> None
  def ist_portal_bewerbung(repository, application_id: str) -> bool
  def portal_freigaben_aussondern(repository, freigaben: Sequence[ApprovalEnvelope]) -> tuple[ApprovalEnvelope, ...]
      # gibt alle Freigaben zurück außer der send-Stufe von Portal-Bewerbungen
  def abgeschickt_verbuchen(repository, lauf: PortalLauf, *, akteur: str, jetzt: datetime) -> None
      # Lauf → abgeschickt, dann versand_freigeben_ohne_token(..., actor=pult_freigabe_akteur(...),
      # approval_id=<lebendige send/approve-Freigabe>)
  @dataclass(frozen=True)
  class PortalPfade: auftraege: Path; meldungen: Path
  @dataclass(frozen=True)
  class PortalBericht: meldungen: int; uebergaenge: int; verbucht: int; verworfen: int; ausschuss: int
  def portal_schritt(repository, *, auftraege: Path, meldungen: Path, artefakte: Path,
                     not_aus: bool, jetzt: datetime) -> PortalBericht
  ```
  ```python
  # freigaben.py
  def versand_ablehnen_ohne_token(repository, application_id: str, *, artifact_version: int,
                                  binding_sha256: str, actor: str, grund: str | None) -> CommandRecord
      # wie versand_freigeben_ohne_token, aber Entscheidung reject (→ application.archive);
      # PultAblehnung nicht_offen | fassung_veraltet | schon_entschieden
  ```
- `PortalUebergabe.prepare`:
  1. `pult_freigabe_akteur(...) is None` → `blocked_before_effect` (siehe Entscheidungen).
  2. `lauf_anlegen`.
  3. Lebenslauf rendern, Anschreiben der Fassung holen, beide mit pypdf zu `Felix_Baumann_Bewerbung.pdf` zusammenlegen (Anschreiben zuerst).
  4. `werte` bauen:
     - vorname, nachname, telefon, land, letzter_arbeitgeber, letzte_rolle über die vorhandenen Lesefunktionen in `bewerbung.profil`;
     - `email` aus `portal_email`.
  5. `standardwerte` aus `profil/standardwerte.yaml` lesen (`gehaltswunsch_brutto_jahr`, `fruehester_eintritt`, `arbeitserlaubnis`) → `gehalt`, `eintritt`, `arbeitserlaubnis`.
  6. `auftrag_schreiben`, dann die Gesamt-PDF zusätzlich nach `<artefakte>/portal/<lauf_id>/Felix_Baumann_Bewerbung.pdf`.
  7. → `prepared(receipt_ref=lauf_id)`.

  Jeder Fehler → `blocked_before_effect`. Ein angelegter Lauf wird dann `verworfen`.
- `PortalUebergabe.send_once`: `sent(receipt_ref=lauf_id)` nur, wenn der Lauf dieser Fassung `abgeschickt` ist. Sonst `blocked_before_effect`.
- `portal_schritt`, in dieser Reihenfolge:
  1. `not_aus_spiegeln`.
  2. Aufräumen:
     - Läufe, deren Bewerbung nicht mehr mit derselben Fassung in `wartet_auf_absendefreigabe` steht, werden `verworfen`.
     - War der Lauf in `fenster_angefragt` oder `im_fenster`, wird vorher der Befehl `beenden` geschrieben.
  3. Je aktivem Lauf `meldungen_lesen(…, letzte_meldung + 1)`:
     - `vorbereitet`: → `bereit` ohne Fragen, sonst → `frage_offen`. Übernimmt Hindernis, Feldtabelle, Fragen, Hash und `rest_nach_freigabe`.
     - `frage`: → `frage_offen`.
     - `selbst_bewerben`, `offline`: in den gleichnamigen Zustand.
     - `abgelehnt`: `fenster_angefragt` → `bereit`, mit Fehler.
     - `im_fenster`: → `im_fenster`. Kommt es im Zustand `im_fenster`, ist es nur eine Aktualisierung (Bild, Feldtabelle).
     - `fehlgeschlagen`: bleibt `im_fenster` und setzt Fehler und `status_code`.
     - `abgeschickt`: `abgeschickt_verbuchen`.
     - `sitzung_ende`: → `bereit`, wenn ein Fehler gesetzt ist, sonst → `unklar` (§6.4).
     - Ein Bild wird nach `<artefakte>/portal/<lauf_id>/bild-<nr>.png` kopiert, mit `bild_version = nr`.
     - Passt eine Meldung nicht zum Zustand, wird sie geloggt und übersprungen. `letzte_meldung` zählt immer weiter.
- `betrieb.py`:
  - `Betriebsumgebung` bekommt `portal: bool` (`BEWERBUNG_PORTAL`), `portal_auftraege: Path | None` (`BEWERBUNG_PORTAL_AUFTRAEGE`), `portal_meldungen: Path | None` (`BEWERBUNG_PORTAL_MELDUNGEN`) und `portal_email: str | None` (`BEWERBUNG_PORTAL_EMAIL`). Mit `portal=True` sind alle drei Pflicht.
  - `_versandwege` mit `portal`: `Versandweiche(<heutiger Port>, PortalUebergabe(...))` und `weichen_bindung(<heutige Bindung>, portal_bindung(repository))`.
  - `tick_und_zustellen`:
    - neues kwarg `portal: PortalPfade | None`;
    - `portal_freigaben_aussondern` auf `freigaben` **vor** `_autonome_aussondern` und `pult_versand_freigeben`, und ebenso auf `nachzustellen`;
    - danach `portal_schritt`; eine Ausnahme darin wird mit Typname geloggt und hält den Tick nicht an;
    - `TickBericht.portal: PortalBericht | None`.

- [ ] **Step 1: Write the failing tests**

  Repository auf tmp-SQLite, Uhr als Fake. Eine Portal-Bewerbung wird über `entscheiden_ohne_token` mit Akteur `sales-ui:felix` im Pult freigegeben. Die Runtime läuft mit `Versandweiche`.
  - `test_portal_bindung_nur_fuer_portal_mit_https_anzeige`: Für E-Mail, eine `http`-Anzeige und `de.linkedin.com` gibt es `None`. Für arbeitnow ein https-Binding ohne Query.
  - `test_prepare_schreibt_auftrag_und_gesamt_pdf`:
    - Ein Tick bringt die Bewerbung nach `wartet_auf_absendefreigabe`.
    - Der Auftrag liegt vor.
    - Die Gesamt-PDF hat Seiten Anschreiben + Lebenslauf.
    - Die Kopie liegt in den Artefakten, und `receipt_ref` ist die Lauf-ID.
  - `test_prepare_ohne_pult_freigabe_blockiert`: Bei Freigabe per Mail-Link wird die Bewerbung `blockiert`, und es gibt keinen Auftrag.
  - `test_portal_freigabe_wird_weder_gemailt_noch_verbucht` (Review Focus 1):
    - Zwei Ticks samt Zustellung und Nachzustellung.
    - Der Fake-Benachrichtiger hat nichts für diese Bewerbung, und es gibt kein `send.approve`-Kommando.
    - Die Bewerbung steht weiter in `wartet_auf_absendefreigabe`.
  - `test_meldung_vorbereitet_macht_bereit_oder_frage_offen`: Eine Meldung ohne Fragen ergibt `bereit`, eine mit Frage `frage_offen`. Feldtabelle und Hash stehen im Lauf.
  - `test_abgeschickt_wird_verbucht_und_versendet`: Meldung `abgeschickt`, dann zwei Ticks. Die Bewerbung ist `versendet`, und die Quittung des Effekts ist die Lauf-ID.
  - `test_sitzung_ende_ohne_absenden_ist_unklar_nach_fehler_bereit`
  - `test_neue_fassung_verwirft_lauf_und_beendet_fenster`: Ein Lauf in `im_fenster` wird archiviert. Danach ist er `verworfen`, und `befehl-<n>.json` hat die Art `beenden`.
  - `test_not_aus_wird_gespiegelt`
  - `test_send_once_ohne_abgeschickt_blockiert`
  - `test_nicht_bewerben_auf_versandstufe_archiviert`: `versand_ablehnen_ohne_token` → Kommando `application.archive`. Ein Tick bringt die Bewerbung nach `archiviert`, und der Lauf ist `verworfen`.
  - `test_schalter_portal_pflichtpfade`: `BEWERBUNG_PORTAL=an` ohne Pfade → Fehler. Ein Wert `ja` → Fehler.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement `portal_weg.py`, `versand_ablehnen_ohne_token` und die Änderungen in `betrieb.py`**
- [ ] **Step 4: Run, expect PASS; volle Suite grün**
- [ ] **Step 5: Commit** `feat(zentrale): Portal-Weg übergibt an den Worker und verbucht das Absenden`

### Task 4: Pult-Routen und Portal-Karten

**Files:**
- Modify: `src/bewerbung/zentrale/pult_daten.py`, `src/bewerbung/zentrale/pult.py`
- Modify: `src/bewerbung/zentrale/web.py`: `create_app(..., portal_auftraege: Path | None = None)`. `None` heißt Portal aus. `zentrale-start` setzt den Wert nur bei `BEWERBUNG_PORTAL=an`, aus `BEWERBUNG_PORTAL_AUFTRAEGE`.
- Test: `tests/test_zentrale_pult_portal.py`

**Interfaces:**
- Consumes: Task 2, Task 3 (`abgeschickt_verbuchen`, `versand_ablehnen_ohne_token`); Task 1 (`befehl_schreiben`).
- Produces:
  - `PultKarte.portal: dict | None`. Bei Unterlagen-Karten ist es `None`. Schlüssel, wörtlich:
    ```
    {"lauf_id", "zustand", "hindernis", "feldtabelle": [{"feld","wert","quelle","hinweis"}],
     "feldtabelle_sha256", "fragen": [{"frage_id","feld","art","optionen"}], "antworten": {frage_id: antwort},
     "fehler", "status_code", "rest_nach_freigabe", "bild_version", "formular_url", "am_pc",
     "briefdatum_alter_tage", "fenster_belegt_von"}
    ```
  - `def portal_karten(repository, *, artifact_root: Path, jetzt: datetime) -> list[PultKarte]`:
    - Bewerbungen in `wartet_auf_absendefreigabe` mit aktivem Lauf.
    - `GET /bewerbungen?status=offen` liefert Unterlagen- und Portal-Karten zusammen, sortiert nach `seit`.
  - `briefdatum_alter_tage` zählt ganze Tage seit der Erstellung der Fassung, aus der Artefakt-Zeile zu `artifact_version`.
  - Neue Routen unter `/api/pult`, alle mit `X-Pult-Key`. Die Rümpfe haben `extra="forbid"`, `von` wird wie heute geprüft:

    | Methode, Pfad | Rumpf | Antwort | Ablehnungen |
    |---|---|---|---|
    | `POST /bewerbungen/{id}/portal/fenster` | `{lauf_id, fassung, feldtabelle_sha256, von}` | `{"status":"angefragt"}` | 409 `portal_aus`, `not_aus`, `fenster_belegt`, `feldtabelle_veraltet`, `zustand_veraltet`, `fassung_veraltet` |
    | `POST …/portal/beenden` | `{lauf_id, von}` | `{"status":"beendet"}` | 409 `zustand_veraltet` |
    | `POST …/portal/antworten` | `{lauf_id, antworten:[{frage_id, antwort≤500}] 1..20, von}` | `{"status":"erfasst","offen":n}` | 422 `frage_unbekannt`, `antwort_ungueltig`; 409 `zustand_veraltet` |
    | `POST …/portal/ausgang` | `{lauf_id, ausgang:"raus"\|"nicht_raus", von}` | `{"status":"abgeschickt"\|"bereit"}` | 409 `zustand_veraltet` |
    | `POST …/portal/selbst` | `{lauf_id, von}` | `{"status":"selbst_bewerben"}` | 409 `zustand_veraltet` |
    | `POST …/portal/am-pc` | `{lauf_id, am_pc: StrictBool, von}` | `{"status":"gesetzt"}` | 409 `zustand_veraltet` |
    | `POST …/portal/nicht-bewerben` | `{lauf_id, fassung, grund?≤500, von}` | `{"status":"abgelehnt","kommando":id}` | wie `nicht-bewerben` heute |
    | `GET …/portal/bild.png?lauf=&v=` | – | `image/png`, `Cache-Control: private, no-store` | 404 `unbekannt` |
    | `GET …/portal/bewerbung.pdf?lauf=` | – | `application/pdf`, inline, `Felix_Baumann_Bewerbung.pdf` | 404 `unbekannt` |
    | `GET /portal/fenster` | – | `{"lauf_id", "application_id", "zustand"}` (alle `null`, wenn frei) | – |

- `fenster` prüft, in dieser Reihenfolge:
  1. `portal_auftraege` gesetzt;
  2. Not-Aus aus (`not_aus_lesen(repository, umgebung=not_aus_umgebung).an` ist falsch);
  3. Fassung aktuell;
  4. Lauf in `bereit`;
  5. kein anderer Lauf in `fenster_angefragt` oder `im_fenster`;
  6. Hash gleich dem aktuellen `feldtabelle_sha256(zeilen, antworten)`.

  Dann folgen in einer Transaktion `befehl_nummer`, der Übergang `bereit` → `fenster_angefragt` mit `freigabe_von = "sales-ui:" + von` und das Ereignis `fenster_freigabe`. Danach wird der Befehl `oeffnen` mit den Antworten geschrieben. Das ist die Absendefreigabe für Fassung, Lauf und Feldtabelle (§13 Nr. 9).
- `antworten`: Sind alle Fragen beantwortet, `frage_offen` → `bereit`.
- `ausgang raus`: von `unklar` oder `selbst_bewerben` → `abgeschickt_verbuchen`.
- `ausgang nicht_raus`: von `unklar` → `bereit`.
- `zentrale-ui` schreibt Befehle selbst. Die Nummern vergibt die Datenbank (`befehl_nummer`), daher kollidiert das nicht mit dem Tick.

- [ ] **Step 1: Write the failing tests**
  - `test_portal_karte_in_der_offenen_liste`: Die Schlüssel von `portal` stimmen wörtlich. Unterlagen-Karten haben `portal is None`.
  - `test_fenster_schreibt_befehl_und_bindet_feldtabelle`: `befehl-1.json` mit `art="oeffnen"` und den Antworten. Der Lauf ist `fenster_angefragt`, `freigabe_von="sales-ui:felix"`.
  - `test_fenster_verweigert`, parametriert über `not_aus`, `fenster_belegt`, `feldtabelle_veraltet`, `zustand_veraltet`, `fassung_veraltet` und `portal_aus`: jeweils 409 mit diesem Code, und es gibt keine Befehlsdatei.
  - `test_antworten_machen_bereit_und_aendern_hash`
  - `test_ausgang_raus_verbucht_nicht_raus_zurueck_auf_bereit`
  - `test_bild_und_pdf_nur_fuer_eigenen_lauf`: Ein fremder Lauf ergibt 404. `lauf=../x` ergibt 404 oder 422, aber nie Dateiinhalt.
  - `test_fenster_status_route`
  - `test_portal_routen_ohne_schluessel_401`
  - `test_briefdatum_alter`
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS; volle Suite grün**
- [ ] **Step 5: Commit** `feat(pult): Portal-Karten und Portal-Routen`

### Task 5: Sperre und interne Ziele

**Files:**
- Create: `src/bewerbung/portal/sperre.py`
- Test: `tests/test_portal_sperre.py`

**Interfaces:**
- Produces:
  ```python
  Entscheidung = Literal["weiter", "abbrechen"]
  @dataclass(frozen=True)
  class GesperrteAnfrage: methode: str; host: str; pfad_kurz: str; am: float   # pfad_kurz ≤120, ohne Query
  class Sperre:
      def __init__(self, *, interne_namen: frozenset[str] = frozenset(),
                   uhr: Callable[[], float] = time.monotonic) -> None
      offen: bool          # Start False
      erfolg: bool         # Start False
      gesperrte: list[GesperrteAnfrage]
      def oeffnen(self) -> None        # ValueError, wenn erfolg
      def schliessen(self) -> None
      def nach_erfolg(self) -> None    # schliessen, erfolg = True
      def neuer_lauf(self) -> None     # offen = erfolg = False, gesperrte leeren
      def ist_intern(self, url: str) -> bool
      def entscheide(self, methode: str, url: str) -> Entscheidung
  def an_kontext_haengen(kontext, sperre: Sperre, *,
                         bei_sperre: Callable[[GesperrteAnfrage], None] | None = None) -> None
      # kontext.route("**/*", …) und kontext.route_web_socket("**/*", …)
      # WebSocket: intern → close(); sonst Prüfung wie GET → connect_to_server()
  ```
- Reihenfolge in `entscheide`:
  1. `ist_intern` → abbrechen.
  2. GET, HEAD, OPTIONS → weiter.
  3. Cloudflare-Pfade → weiter.
  4. `offen` → weiter.
  5. Sonst abbrechen und protokollieren.
- `ist_intern` ist wahr bei:
  - IP-Literalen, die privat, Loopback, Link-Local, reserviert, Multicast oder unspezifiziert sind (IPv4, IPv6, IPv4-mapped);
  - `localhost`;
  - Namen ohne Punkt;
  - Endungen `.internal`, `.local`, `.lan`, `.home.arpa`;
  - Namen in `interne_namen`.

  Nicht-Netz-Schemata (`data:`, `blob:`, `about:`) sind nicht intern.

- [ ] **Step 1: Write the failing tests**
  - `test_vor_freigabe_nur_lesende_anfragen`: GET, HEAD und OPTIONS gehen weiter. POST, PUT, PATCH und DELETE werden abgebrochen und protokolliert, ohne Query.
  - `test_cloudflare_pruefung_laeuft_durch`
  - `test_nach_oeffnen_geht_post_raus_nach_erfolg_nicht_mehr`
  - `test_interne_ziele_immer_gesperrt` (Review Focus 3): parametriert über
    - `http://sales-ui:8791/x`, `http://localhost/`, `ws://172.18.0.5/websockify`, `http://[::1]/`;
    - `http://10.0.0.1/`, `http://169.254.169.254/`, `http://bewerbung-portal:6080/`, `https://foo.internal/`.

    Jede mit GET und POST, jeweils vor und nach `oeffnen()`: abbrechen.
  - `test_kein_oeffnen_nach_erfolg`: `ValueError`.
  - `test_an_kontext_haengen_mit_fake`: Ein Fake-Kontext zeichnet beide Registrierungen auf.
    - Eine Fake-Route ruft je nach Entscheidung `abort()` oder `continue_()` auf.
    - Eine interne Fake-WebSocket-Route ruft `close()` auf, eine externe `connect_to_server()`.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS; volle Suite grün**
- [ ] **Step 5: Commit** `feat(portal): Sperre bis zur Freigabe, interne Ziele immer gesperrt`

### Task 6: Absende-Erkennung

**Files:**
- Create: `src/bewerbung/portal/absenden.py`
- Test: `tests/test_portal_absenden.py`, mit synthetischen Rümpfen in `tests/fixtures/portal_antworten/`

**Interfaces:**
- Produces:
  ```python
  Ausgang = Literal["abgeschickt", "fehlgeschlagen"]
  SCHARF_S = 60.0
  DIENSTE: Mapping[str, frozenset[str]] = {"arbeitnow": frozenset({"www.arbeitnow.com", "arbeitnow.com"})}
  ABSENDE_SKRIPT: str   # Init-Skript, Capture-Phase: "submit" am document und "click" auf Absende-Elemente
                        # → window.__bewerbung_absenden(); "keydown"/"pointerdown" → window.__bewerbung_eingabe()
  def bewerte_antwort(status: int | None, content_type: str, inhalt: bytes) -> tuple[Ausgang, str | None]
  class AbsendeErkennung:
      def __init__(self, *, formular_host: str, portal: str,
                   uhr: Callable[[], float] = time.monotonic) -> None
      def scharf(self) -> None
      def ist_absendeanfrage(self, methode: str, url: str) -> bool  # macht unscharf, wenn True
      def ergebnis(self, status: int | None, content_type: str, inhalt: bytes) -> tuple[Ausgang, str | None]
  ```
- Absende-Elemente im Skript:
  - `button[type=submit]` und `input[type=submit]`;
  - Buttons, deren Text `/bewerb|apply|absenden|senden|submit/i` trifft.
- `bewerte_antwort`:
  - `None` (Abbruch) → `("fehlgeschlagen", "abgebrochen")`.
  - 4xx oder 5xx → `("fehlgeschlagen", f"http_{status}")`.
  - 2xx oder 3xx mit Fehlerliste → `("fehlgeschlagen", "fehlerliste")`:
    - JSON mit nicht leerem `errors`, `error` oder `validation_errors`, oder mit `success: false`;
    - HTML mit `aria-invalid="true"` oder einem nicht leeren `role="alert"`.
  - Sonst → `("abgeschickt", None)`.
- „Unklar“ entsteht nie hier, nur beim Sitzungsende ohne erkanntes Absenden (Task 8).
- `ist_absendeanfrage` ist wahr nur, wenn alles zutrifft:
  - scharf;
  - seit höchstens `SCHARF_S` Sekunden;
  - Methode nicht GET, HEAD oder OPTIONS;
  - Host gleich `formular_host` oder in `DIENSTE[portal]`.

- [ ] **Step 1: Write the failing tests**
  - `test_2xx_und_3xx_sind_abgeschickt`
  - `test_200_mit_fehlerliste_ist_nicht_abgeschickt`: drei Rümpfe: JSON `errors`, JSON `success:false`, HTML `role="alert"`.
  - `test_4xx_5xx_und_abbruch_sind_fehlgeschlagen`
  - `test_nur_scharfe_nicht_get_an_formular_host_zaehlt`: zählt nicht bei GET, fremdem Host, ungeschärft oder nach 61 s. `POST https://www.arbeitnow.com/api/abc/send_application` zählt.
  - `test_absende_skript_loest_nichts_aus`: Das Skript enthält weder `.click(`, `.submit(`, `requestSubmit` noch `dispatchEvent`.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS; volle Suite grün**
- [ ] **Step 5: Commit** `feat(portal): Absende-Erkennung über die Absende-Anfrage`

### Task 7: Formular finden, zuordnen, planen, Hindernisse

**Files:**
- Create: `src/bewerbung/portal/portale.py`
- Modify:
  - `src/bewerbung/portal/felder.py`: `Feld` bekommt `autocomplete: str = ""`.
  - `src/bewerbung/portal/fuellplan.py`: `gesperrt_art`, `plane`, `Plan`; `fuellplan` und `ist_gesperrt` bleiben.
- Test: `tests/test_portal_portale.py`, `tests/test_portal_fuellplan.py` (ergänzt)

**Interfaces:**
- Consumes: `FeldZeileV1`, `FrageV1` (Task 1); `aufloesen._ist_formular`, `aufloesen._kandidaten`, `browser.pruefe_hindernisse`, `zuordnung.SCHLUESSEL`.
- Produces:
  ```python
  # portale.py
  Portalart = Literal["arbeitnow", "unbekannt"]
  def portalart(url: str) -> Portalart
  FELDER_SKRIPT: str   # page.evaluate → list[dict]: id, name, label, typ, pflicht, optionen, autocomplete, sichtbar
  def felder_aus_seite(eintraege: list[dict]) -> list[Feld]       # nur sichtbare; fehlende Schlüssel tolerant
  def feste_zuordnung(art: Portalart, felder: Sequence[Feld]) -> dict[str, str]
      # arbeitnow: first_name→vorname, last_name→nachname, email→email, phone→telefon, cv_or_resume→lebenslauf
  def eindeutige_zuordnung(felder: Sequence[Feld]) -> dict[str, str]
      # autocomplete given-name/family-name/email/tel/country-name, type=email;
      # Datei-Felder: Label/Name CV|Lebenslauf|Resume → lebenslauf, Anschreiben|Cover → anschreiben
  def hindernis(html: str, eintraege: list[dict]) -> Hindernis
      # captcha/anmeldung über browser.pruefe_hindernisse; bot_falle: unsichtbares Eingabefeld mit
      # Name ~ website|url|homepage|hp|honeypot|fax oder verstecktes Zeitstempel-Feld; sonst keins
  COOKIE_NEIN = re.compile(r"(nur\s+notwendige|nur\s+erforderliche|alle\s+ablehnen|ablehnen|reject\s+all|only\s+necessary|necessary\s+only|decline)", re.I)
  COOKIE_JA = re.compile(r"(alle\s+akzeptieren|accept\s+all|alle\s+zulassen|allow\s+all|akzeptieren)", re.I)
  def cookie_sparsam(seite, art: Portalart) -> bool
      # arbeitnow: „Optionen verwalten“ → nur Notwendiges → speichern; sonst genau ein Knopf, der
      # COOKIE_NEIN trifft und COOKIE_JA nicht; nichts gefunden → False (Banner bleibt für Felix)
  def finde_formular(seite, start_url: str) -> str | None
      # Formular auf der Seite (_ist_formular), sonst ein Sprung über _kandidaten, sonst None
  ```
  ```python
  # fuellplan.py
  GesperrtArt = Literal["gehalt", "eintritt", "arbeitserlaubnis", "sensibel"]
  def gesperrt_art(feld: Feld) -> GesperrtArt | None    # dieselben Nadeln wie GESPERRT, nach Art gruppiert
  KEINE_ANGABE = re.compile(r"(keine\s+angabe|möchte\s+ich\s+nicht|prefer\s+not|not\s+to\s+(say|disclose)|decline\s+to)", re.I)
  AGB = re.compile(r"(agb|allgemeine\s+geschäftsbedingungen|datenschutz|privacy|terms|nutzungsbedingungen)", re.I)
  @dataclass(frozen=True)
  class Plan:
      werte: dict[str, str]        # feld_id → Wert (fill/select)
      dateien: dict[str, str]      # feld_id → Dateiname im Auftrag
      zeilen: tuple[FeldZeileV1, ...]
      fragen: tuple[FrageV1, ...]
  def plane(felder: Sequence[Feld], zuordnung: Mapping[str, str], werte: Mapping[str, str], *,
            standardwerte: Mapping[str, str], antworten: Mapping[str, str],
            dateien: Mapping[str, str]) -> Plan
  ```
- Regeln für `plane`. `frage_id` ist `"f-" + sha256(feld_id).hexdigest()[:12]`.
  - **AGB- und Datenschutz-Häkchen:** nie in `werte`. Zeile mit leerem Wert, Quelle `leer`, Hinweis „setzt Felix“.
  - **Gehalt, Eintritt, Arbeitserlaubnis:**
    1. Standardwert → Quelle `standardwert`;
    2. sonst Antwort → Quelle `antwort`;
    3. sonst bei Pflichtfeld eine Frage;
    4. sonst leer.
  - **Sensibel:**
    1. eine Option, die `KEINE_ANGABE` trifft → Quelle `keine_angabe`;
    2. sonst Antwort;
    3. sonst bei Pflichtfeld eine Frage der Art `sensibel`;
    4. sonst leer.

    Nie aus `standardwerte`, auch wenn der Schlüssel dort steht.
  - **Datei-Felder:**
    - Genau ein Datei-Feld, zugeordnet zu `lebenslauf` → Gesamt-PDF.
    - Getrennte Felder → `Lebenslauf.pdf` bzw. `Anschreiben.pdf`.
    - Sonstige Pflicht-Uploads → leer, Hinweis „im Fenster hochladen“.
  - **Zugeordnete Felder:** Wert aus `werte`, Quelle `profil`.
  - **Nicht zugeordnete Felder:** leer, keine Frage.

- [ ] **Step 1: Write the failing tests**
  - `test_portalart`
  - `test_feste_zuordnung_arbeitnow`: Einträge mit den im Testlauf belegten Namen `first_name`, `last_name`, `email`, `cv_or_resume`.
  - `test_eindeutige_zuordnung_nur_klare_felder`: Ein Feld „Ihr Name“ ohne `autocomplete` bleibt ohne Zuordnung.
  - `test_ein_dateifeld_bekommt_gesamt_pdf_zwei_getrennte`
  - `test_hindernis_erkennt_captcha_anmeldung_bot_falle`
  - `test_cookie_sparsam_klickt_nie_alle_akzeptieren`: Eine Fake-Seite mit „Alle akzeptieren“, „Optionen verwalten“ und „Nur notwendige“. Geklickt wird nur Erlaubtes.
  - `test_plane_gesperrte_felder`:
    - Der Standardwert wird genutzt.
    - Bei „keine Angabe“ wird diese Option gewählt.
    - Ein sensibles Pflichtfeld ohne Option wird eine Frage.
    - Ein Gehalt ohne Standardwert wird eine Frage.
    - Eine Antwort füllt das Feld.
    - Ein sensibles Feld kommt nie aus den Standardwerten.
  - `test_agb_haekchen_nie_im_plan`
  - Die vorhandenen Tests von `fuellplan` bleiben grün.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS; volle Suite grün**
- [ ] **Step 5: Commit** `feat(portal): Formular finden, zuordnen und mit gesperrten Feldern planen`

### Task 8: Worker-Ablauf

**Files:**
- Create: `src/bewerbung/portal/worker.py`
- Test: `tests/test_portal_worker.py` (Fake-Kontext und Fake-Seite)

**Interfaces:**
- Consumes: Tasks 1, 5, 6, 7; `browser.fuelle_seite`.
- Produces:
  ```python
  SITZUNG_RUHE_S = 900; TAKT_S = 2.0; LADEN_MS = 90_000; ERFOLG_ZEIGEN_S = 30
  BALKEN_BOT = "Bot füllt aus, Absenden gesperrt"; BALKEN_FELIX = "Du bist dran"
  BALKEN_FERTIG = "Abgeschickt – Fenster wird geschlossen"
  BALKEN_SKRIPT: str   # schmaler Balken oben; Text aus window.__bewerbung_balken
  CHROMIUM_ARGS = ("--window-position=0,0", "--window-size=1280,900", "--no-first-run",
                   "--hide-crash-restore-bubble", "--disable-dev-shm-usage",
                   "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE *.*")
  class BrowserFabrik(Protocol):
      def kontext(self) -> object   # launch_persistent_context(<profil>, headless=False, no_viewport=True,
                                    #   locale="de-DE", args=CHROMIUM_ARGS)
  class Worker:
      def __init__(self, *, auftraege: Path, meldungen: Path, fabrik: BrowserFabrik,
                   interne_namen: frozenset[str], uhr: Callable[[], float] = time.monotonic,
                   jetzt: Callable[[], datetime] = ...) -> None
      def schritt(self) -> None
      def vorbereiten(self, auftrag: AuftragV1) -> None      # schreibt genau eine Meldung
      def oeffnen(self, auftrag: AuftragV1, befehl: BefehlV1) -> None
      def beenden(self, grund: Literal["ruhe", "beendet", "verworfen", "not_aus"]) -> None
  def main() -> None   # Pfade aus PORTAL_AUFTRAEGE, PORTAL_MELDUNGEN, PORTAL_PROFIL, PORTAL_INTERNE_NAMEN;
                       # setxkbmap -layout de -variant nodeadkeys; Schleife; Neustart nach Absturz
  ```
- Eigener Zustand je Lauf in `<meldungen>/<lauf_id>/zustand.json` mit `{vorbereitet, letzter_befehl, erfolg, naechste_meldung}`. Die Zentrale liest nur `meldung-*`.
- `schritt()`, in dieser Reihenfolge:
  1. NOT_AUS gesetzt → eine laufende Sitzung `beenden("not_aus")`. Kein Vorbereiten, kein Öffnen.
  2. Sitzung läuft:
     - Befehl `beenden` → `beenden("beendet")`.
     - Ruhe länger als `SITZUNG_RUHE_S` (seit der letzten `__bewerbung_eingabe`) → `beenden("ruhe")`.
     - Anstehende Absende-Ergebnisse melden.
  3. Keine Sitzung:
     - Der älteste offene Befehl `oeffnen` → `oeffnen`. Gehört er zu einem Lauf mit `erfolg`, geht die Meldung `abgelehnt` mit Fehler `schon_abgeschickt` raus.
     - Sonst der nächste nicht vorbereitete Auftrag → `vorbereiten`.
- `vorbereiten`:
  1. `Sperre.neuer_lauf()`, Balken BOT.
  2. Laden.
     - 404/410 oder ein DNS-Fehler → `offline`.
     - 403/429 ohne Formular → `selbst_bewerben` mit `sperre_beim_laden`.
  3. `cookie_sparsam`.
  4. `finde_formular`. `None` → `selbst_bewerben` mit `formular_nicht_gefunden`.
  5. Felder, Hindernis, Zuordnung (fest, sonst eindeutig), `plane`.
  6. Füllen, dann 5 s warten und das Formular in die Mitte scrollen.
  7. Bild vom ganzen Formular.
  8. Meldung `vorbereitet`, mit Fragen `frage`. `rest_nach_freigabe = True`, wenn ab dem ersten Füllen eine Nicht-GET-Anfrage an den Formular-Host gesperrt wurde.
  9. Seite schließen.
- `oeffnen`:
  1. `Sperre.neuer_lauf()`.
  2. Erkennung scharf machen, Bindings und Skripte registrieren.
  3. Laden, `cookie_sparsam`, Formular.
  4. **`Sperre.oeffnen()`, erst dann füllen** (mit `befehl.antworten`).
  5. Balken FELIX, Meldung `im_fenster` mit Bild.
  6. Ab jetzt rührt der Worker die Seite nicht mehr an (§13 Nr. 9).
- Absende-Ergebnis:
  - Erfolg → `Sperre.nach_erfolg()`, `erfolg` speichern, Meldung `abgeschickt` mit Statuscode und Bild nach 2 s. Dann Balken FERTIG, nach `ERFOLG_ZEIGEN_S` Seite zu, Sitzung beendet.
  - Fehlschlag → Meldung `fehlgeschlagen` mit Code und Status. Die Sitzung bleibt offen.
- `beenden`: Sperre zu, Seite zu, Meldung `sitzung_ende` mit Fehler (letzter Fehlercode oder Grund).
- Absturz: Der Kontext wird neu erstellt. War ein Lauf ohne `erfolg` im Fenster, folgt `oeffnen` erneut (§8 „Lauf neu füllen“).

- [ ] **Step 1: Write the failing tests**
  - `test_vorbereiten_meldet_feldtabelle_und_fragen_ohne_absenden`: Die Sperre ist zu, das AGB-Häkchen unberührt, und es gibt keinen Klick auf ein Absende-Element. Eine Meldung mit Bild ist geschrieben.
  - `test_vorbereiten_ohne_formular_meldet_selbst_bewerben`
  - `test_vorbereiten_404_meldet_offline`
  - `test_upload_bei_dateiauswahl_wird_gesperrt_und_gemeldet`:
    - Die Fake-Seite schickt bei `set_input_files` einen POST an den Formular-Host.
    - Er wird abgebrochen, und `rest_nach_freigabe` ist True.
    - Kein Datei-Inhalt erreicht ein `continue_()`.
  - `test_oeffnen_oeffnet_sperre_vor_dem_fuellen`: Reihenfolge der Fake-Aufrufe: `oeffnen` vor dem ersten `fill`.
  - `test_absenden_erfolg_meldet_abgeschickt_und_sperrt`
  - `test_fehlschlag_bleibt_offen_und_meldet_fehler`
  - `test_ruhe_nach_15_minuten_beendet_sitzung`: Fake-Uhr bei +901 s, Meldung `sitzung_ende` mit Fehler `ruhe`.
  - `test_nach_erfolg_bleibt_gesperrt_auch_nach_neustart` (Review Focus 5):
    - Nach `abgeschickt` mit denselben Ordnern ein neuer `Worker`, dazu ein weiterer Befehl `oeffnen`.
    - Er öffnet nicht. Es kommt die Meldung `abgelehnt` mit `schon_abgeschickt`.
  - `test_not_aus_verhindert_vorbereiten_und_beendet_sitzung`
  - `test_nur_ein_lauf_im_fenster`: Ein zweiter Befehl `oeffnen` wartet, bis die erste Sitzung endet.
  - `test_worker_klickt_nie_absenden`: Die Fake-Seite wirft bei `click` auf ein Absende-Element. Der ganze Ablauf läuft ohne Ausnahme.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS; volle Suite grün**
- [ ] **Step 5: Commit** `feat(portal): Worker bereitet vor und übergibt das Fenster`

### Task 9: Container und Compose

**Files:**
- Modify: `container/Dockerfile`, `container/entrypoint.sh`, `deploy/bot/docker-compose.yml`, `deploy/bot/.env.beispiel`
- Modify: `pyproject.toml` (Extra `portal = ["playwright==1.49.1"]`)
- Delete: `container/compose.yml`. Der Dienst steht künftig nur in `deploy/bot/docker-compose.yml`.
- Test: `tests/test_deploy_bot.py`

**Interfaces:**
- Dockerfile (§6.1, §12):
  - Basis `python:3.12-slim-bookworm`, `ENV DEBIAN_FRONTEND=noninteractive`.
  - apt: `xvfb`, `x11vnc`, `x11-xkb-utils`, `fonts-dejavu-core`, `fonts-liberation`.
  - `pip install --no-cache-dir ".[portal]" websockify==0.12.0`, dann `python -m playwright install --with-deps chromium`.
  - Nutzer `portal` mit UID 1000, `ENV DISPLAY=:99`, `EXPOSE 6080`, `CMD ["./entrypoint.sh"]`.
- `entrypoint.sh`:
  1. `Xvfb :99 -screen 0 1280x900x24 -nolisten tcp`; auf den Socket warten (10 s).
  2. `x11vnc -display :99 -localhost -rfbport 5900 -forever -shared -nopw -quiet`.
  3. `websockify 0.0.0.0:6080 localhost:5900`, ohne `--web`.
  4. `python -m bewerbung.portal.worker`.

  Alle vier laufen im Hintergrund. `wait -n`, dann `exit 1`, sodass Compose neu startet.
- Compose-Dienst `portal` mit Profil `portal`:
  - `container_name: bewerbung-portal`, `restart: unless-stopped`.
  - `init: true`, `shm_size: "1gb"`, `cap_drop: [ALL]`, `security_opt: ["no-new-privileges:true"]`.
  - Keine `ports`.
  - Umgebung: `PORTAL_AUFTRAEGE: /auftraege`, `PORTAL_MELDUNGEN: /meldungen`, `PORTAL_PROFIL: /profil`, `PORTAL_INTERNE_NAMEN: "sales-ui,bewerbung-portal,zentrale-ui"`.
  - Volumes: `portal-auftraege:/auftraege:ro`, `portal-meldungen:/meldungen`, `portal-profil:/profil`.
  - Netze: `bewerbung-portal-aus` (neu, nicht intern) und `bewerbung-fenster` (`external: true`, `name: bewerbung-fenster`).
  - Healthcheck: TCP auf `127.0.0.1:6080`.
  - Volumes mit festen Namen: `bewerbung-portal-auftraege`, `bewerbung-portal-meldungen`, `bewerbung-portal-profil`.
- `zentrale-tick`:
  - Volumes `portal-auftraege:/portal/auftraege` und `portal-meldungen:/portal/meldungen:ro`.
  - Umgebung `BEWERBUNG_PORTAL: ${BEWERBUNG_PORTAL:-aus}`, `BEWERBUNG_PORTAL_AUFTRAEGE: /portal/auftraege`, `BEWERBUNG_PORTAL_MELDUNGEN: /portal/meldungen`, `BEWERBUNG_PORTAL_EMAIL: ${BEWERBUNG_PORTAL_EMAIL:-}`.
- `zentrale-ui`:
  - Volumes `portal-auftraege:/portal/auftraege` und `portal-meldungen:/portal/meldungen:ro` (nur Dateinamen, R61/R67).
  - Umgebung `BEWERBUNG_PORTAL`, `BEWERBUNG_PORTAL_AUFTRAEGE`, `BEWERBUNG_PORTAL_MELDUNGEN`.
- `.env.beispiel`: `BEWERBUNG_PORTAL=aus` und `BEWERBUNG_PORTAL_EMAIL=`, mit Kommentar „Versandadresse, kein Geheimnis“.

- [ ] **Step 1: Write the failing tests** (YAML lesen, im Muster der vorhandenen Deploy-Tests)
  - `test_portal_dienst_hat_kein_netz_zur_zentrale`: Die Netze sind genau `{bewerbung-portal-aus, bewerbung-fenster}`. Keins der Netze von `zentrale-ui`, `zentrale-tick`, `agent`, `shim`, `versand` ist dabei.
  - `test_portal_volumes_gerichtet`: Im Worker sind die Aufträge `:ro`. Im Tick sind die Meldungen `:ro`. `zentrale-ui` hat die Meldungen genau als `portal-meldungen:/portal/meldungen:ro` und kein Profil (R61/R67).
  - `test_portal_dienst_haertung`: `init`, `shm_size` gleich `1gb`, `cap_drop` mit `ALL`, keine `ports`, Profil `portal`.
  - `test_fenster_netz_ist_extern`
  - `test_entrypoint_ohne_web_und_mit_1280x900`: Text-Prüfung von `entrypoint.sh`: kein `--web` und `1280x900x24`.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS; volle Suite grün**
- [ ] **Step 5: Commit** `feat(deploy): Container bewerbung-portal im Bot-Compose`

### Task 10: sales-ui: WebSocket nur mit Anmeldung (sales-claw)

**Files:**
- Modify: `sales-mcp/ui.py` (`HostWache`, `AnmeldeWache`)
- Test: `sales-mcp/tests/test_websocket_wache.py`

**Interfaces:**
- Bei `scope["type"] == "websocket"` schließen beide Wachen **vor** einem `accept` mit `{"type": "websocket.close", "code": 1008}`, wenn eine der Bedingungen zutrifft:
  - Der Host ist nicht erlaubt (`HostWache`, dieselbe Prüfung wie bei HTTP).
  - `UI_SESSION_SECRET` ist nicht gesetzt (ohne Anmeldung keine WebSockets).
  - Es gibt keine gültige Sitzung.
  - `_pfad_erlaubt(rolle, path)` ist falsch.
  - Die Rolle ist `lesen` oder `kalender`.
  - `Origin` ist nicht gleich `https://<Host>` oder `http://<Host>`.
- Sonst setzt die Wache `scope["benutzer_name"]` und `scope["benutzer_rolle"]` wie bei HTTP und reicht durch.
- Das HTTP-Verhalten bleibt unverändert.

- [ ] **Step 1: Write the failing tests**

  Eine Fixture hängt für den Test eine Echo-`WebSocketRoute` unter `/freigaben/bewerbung/test-ws` an `ui.app` und entfernt sie danach.
  - `test_websocket_ohne_anmeldung_wird_geschlossen` (Review Focus 4)
  - `test_websocket_mit_rolle_lesen_wird_geschlossen`
  - `test_websocket_mit_fremdem_origin_wird_geschlossen`
  - `test_websocket_mit_falschem_host_wird_geschlossen`
  - `test_websocket_ohne_sitzungsgeheimnis_wird_geschlossen`
  - `test_websocket_mit_freigeben_und_eigenem_origin_kommt_an`: Das Echo kommt zurück.
- [ ] **Step 2: Run, expect FAIL**: Heute kommt jede Verbindung durch.
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS; volle Suite ohne neu Rotes gegen den Ausgangslauf**
- [ ] **Step 5: Commit** `fix(sales-ui): WebSocket nur mit Anmeldung, Rolle und eigener Herkunft`

### Task 11: sales-ui: Fenster (noVNC und WebSocket-Weiterleitung)

**Files:**
- Create: `sales-mcp/ui_portal_fenster.py`, `sales-mcp/tests/test_portal_fenster.py`
- Modify:
  - `sales-mcp/ui.py`: Routen einhängen.
  - `sales-mcp/Dockerfile`: noVNC nach `/app/static/novnc`.
  - `sales-mcp/requirements.txt`: `websockets==13.1`.
  - `docker-compose.yml`: Bei `sales-ui` die Netze `default` und `bewerbung-fenster` (`external: true`, `name: bewerbung-fenster`), Umgebung `BEWERBUNG_FENSTER_WS=${BEWERBUNG_FENSTER_WS:-}`. Nur `sales-ui`, keine andere Laden-Oberfläche.
  - `deploy/update.sh`: vor `up` die Zeile `docker network inspect bewerbung-fenster >/dev/null 2>&1 || docker network create --internal bewerbung-fenster`.
  - `.env.example`: `BEWERBUNG_FENSTER_WS=`, leer heißt kein Fenster.

**Interfaces:**
- Produces:
  ```python
  FENSTER_WS = os.environ.get("BEWERBUNG_FENSTER_WS", "").strip().rstrip("/")   # ws://bewerbung-portal:6080
  NOVNC_DIR = Path(os.environ.get("NOVNC_DIR", "/app/static/novnc"))
  PFAD = "/freigaben/bewerbung/fenster"
  CSP_NOVNC = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
               "font-src 'self'; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
  def eingerichtet() -> bool      # FENSTER_WS gesetzt, NOVNC_DIR/vnc_lite.html da, bewerbung_pult.eingerichtet()
  def fenster_rahmen(ui) -> str   # <iframe class="fenster" title="Portal-Fenster"
                                  #   src="{PFAD}/novnc/vnc_lite.html?path=freigaben/bewerbung/fenster/ws&autoconnect=true&resize=scale">
                                  # plus Link „Groß öffnen“ auf dieselbe Adresse
  async def novnc_datei(request) -> Response   # GET {PFAD}/novnc/{pfad:path}
  async def weiterleitung(websocket) -> None   # WebSocketRoute {PFAD}/ws
  def routen(ui) -> list
  ```
- `novnc_datei`:
  - Liefert nur Dateien, die nach `resolve()` unter `NOVNC_DIR` liegen. Alles andere ist 404.
  - Header: `Content-Security-Policy: CSP_NOVNC`, `X-Frame-Options: SAMEORIGIN`, `Cache-Control: private, max-age=3600`.
  - Der Pfad liegt unter `/freigaben/bewerbung`, braucht also die Rolle `freigeben` (`_ADMIN_BASIS_PFADE`).
- `weiterleitung`:
  1. Die Zentrale fragen (`GET /portal/fenster`, Zeitlimit 3 s). Ist der Zustand nicht `fenster_angefragt` oder `im_fenster`, schließen mit 1008.
  2. `accept`, mit Subprotokoll `binary`, wenn angeboten.
  3. `websockets.connect(FENSTER_WS + "/websockify", subprotocols=["binary"], max_size=None, open_timeout=5)`.
  4. Bytes in beide Richtungen weiterreichen, bis eine Seite schließt.
  5. Eine neue Verbindung schließt eine bestehende mit 1000.
- Dockerfile:
  - `ARG NOVNC_VERSION=1.5.0` und `ARG NOVNC_SHA256=<Hash des Release-Archivs>`.
  - Den Hash ermittelt der Bauende einmal beim ersten Bau und trägt ihn fest ein.
  - Laden von `https://github.com/novnc/noVNC/archive/refs/tags/v${NOVNC_VERSION}.tar.gz`, dann `sha256sum -c`.
  - Nur `app/`, `core/`, `vendor/` und `vnc_lite.html` nach `/app/static/novnc`.

- [ ] **Step 1: Write the failing tests**

  Fakes: der vorhandene Fake für `bewerbung_pult.anfrage` und ein In-Memory-Fake für `websockets.connect`.
  - `test_fenster_ws_nur_mit_aktiver_sitzung`: Meldet die Zentrale `zustand: null`, schließt die Verbindung mit 1008. Der Fake-Upstream wird nie verbunden.
  - `test_fenster_ws_reicht_bytes_durch`: `b"abc"` kommt beim Upstream an, `b"xyz"` beim Client.
  - `test_neue_verbindung_ersetzt_alte`
  - `test_novnc_dateien_mit_eigener_csp_und_ohne_ausbruch`: `..%2Fui.py` ergibt 404. Der CSP-Header ist gleich `CSP_NOVNC`.
  - `test_novnc_nur_fuer_rolle_freigeben`: Rolle `lesen` ergibt 403.
  - `test_ohne_einrichtung_kein_rahmen`
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement** (inkl. Dockerfile, Compose, update.sh, .env.example)
- [ ] **Step 4: Run, expect PASS; volle Suite ohne neu Rotes**
- [ ] **Step 5: Commit** `feat(sales-ui): Portal-Fenster hinter der Anmeldung`

### Task 12: sales-ui: Portal-Karte im Reiter *Bewerbungen*

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py`, `sales-mcp/tests/test_freigabe_bewerbung.py`, `docs/05_BEDIENUNG.md`

**Interfaces:**
- Consumes: Pult-Routen (Task 4), `ui_portal_fenster.eingerichtet` und `fenster_rahmen` (Task 11).
- Produces:
  - `_karte(ui, k, not_aus)`: Ist `k.get("portal")` ein dict, rendert `_portal_karte(ui, k, not_aus)` statt der Unterlagen-Formulare.
  - `def _portal_karte(ui, k: dict, not_aus: bool) -> str`
  - `def _portal_kopf(ui, karten: list[dict]) -> str`:
    - Fenster-Rahmen oben, wenn eine Karte `fenster_angefragt` oder `im_fenster` ist und `eingerichtet()` gilt.
    - Danach die Liste „Am PC“ mit allen Portal-Karten, deren `am_pc` wahr ist.
  - Neue Routen in `routen(ui)`:
    - `POST {ADMIN_PFAD}/{bid}/portal/{aktion}` für `fenster`, `beenden`, `antworten`, `ausgang`, `selbst`, `am-pc` und `nicht-bewerben`. Formularfelder → JSON wie in Task 4. Mit CSRF, Rolle `freigeben`, Pflicht-Häkchen wie heute bei `nicht-bewerben`.
    - `GET {ADMIN_PFAD}/{bid}/portal/bild.png` und `…/portal/bewerbung.pdf`, als Rohbytes. Die PDF mit `ui._CSP_DATEI`.
- Texte je Zustand, wörtlich:

  | Zustand | Inhalt |
  |---|---|
  | `wartet_auf_worker` | „Bot bereitet vor …“ |
  | `frage_offen` | Feldtabelle; je Frage ein Feld (Auswahl bei Optionen); Knopf „Antworten speichern“ |
  | `bereit` | siehe unten |
  | `fenster_angefragt`, `im_fenster` | „Du bist dran – im Fenster oben“; Knopf „Sitzung beenden“ |
  | `unklar` | „Unklar, ob abgeschickt“; Knöpfe „Ist raus“ und „Ist nicht raus“ |
  | `selbst_bewerben` | Link „Bewerbung als PDF“; Link zur Originalseite (`target="_blank" rel="noopener noreferrer"`); Feldwerte als `<input readonly>`; Knöpfe „Abgeschickt“ und „Nicht bewerben“ |
  | `offline` | „Anzeige offline – archivieren?“; Knopf „Nicht bewerben“ |

  Bei `bereit`:
  - „Bereit“, Bild (`<img src="{basis}/portal/bild.png?lauf=…&v=…">`) und Feldtabelle.
  - Hindernis: keins → „kein Hindernis erkannt“, captcha → „CAPTCHA“, anmeldung → „Anmeldung nötig“, bot_falle → „Bot-Falle“, unbekannt → „unklar“.
  - Bei Bedarf „Rest wird nach der Freigabe ausgefüllt“, der Briefdatum-Hinweis bei mehr als 7 Tagen und „Letzter Versuch: <fehler>“.
  - Knöpfe:
    - `<form class="nur-pc">` mit „Am PC im Fenster erledigen“;
    - `<form class="nur-handy">` mit „Am PC erledigen“;
    - „Selbst bewerben“;
    - „Nicht bewerben“.
  - Auf schmalen Bildschirmen: `<details class="nur-handy"><summary>Fenster trotzdem hier öffnen</summary>` mit demselben Fenster-Formular (§13 Nr. 7, übersteuerbar).
- CSS: `@media (max-width: 899px) { .nur-pc { display: none } }` und `@media (min-width: 900px) { .nur-handy { display: none } }`.
- `_HINWEISE`, neu:
  - `fenster_angefragt`: „Das Fenster wird vorbereitet – gleich oben im Reiter.“
  - `fenster_belegt`: „Im Fenster läuft schon eine Bewerbung. Erst dort fertig machen oder die Sitzung beenden.“
  - `feldtabelle_veraltet`: „Die Angaben haben sich geändert – bitte die Karte neu ansehen.“
  - `not_aus`: „Not-Aus ist an – nichts wird abgeschickt.“
  - `portal_erfasst`: „Gespeichert.“
  - `abgeschickt`: „Als abgeschickt vermerkt.“
  - `portal_aus`: „Die Portal-Abgabe ist ausgeschaltet.“
- `_ABLEHNUNGEN` bekommt `fenster_belegt`, `feldtabelle_veraltet`, `zustand_veraltet`, `not_aus` und `portal_aus`.
- `05_BEDIENUNG.md`: Zeile „Portal-Bewerbung abgeben“, wie es abläuft, in zwei bis drei Sätzen.

- [ ] **Step 1: Write the failing tests**

  `karte(portal={…})`; die Klasse `Falsch` kennt die neuen Pfade.
  - `test_portal_karte_bereit_zeigt_tabelle_bild_und_knoepfe`
  - `test_fenster_knopf_nur_pc_und_ueberschreibbar`
  - `test_portal_aktionen_senden_richtiges_json`: parametriert je Aktion: Pfad und JSON-Schlüssel stimmen.
  - `test_portal_ablehnungen_werden_hinweise`
  - `test_unklar_zeigt_ist_raus_und_ist_nicht_raus`
  - `test_selbst_bewerben_zeigt_pdf_link_und_feldwerte`
  - `test_am_pc_liste_steht_oben`
  - `test_briefdatum_hinweis_ab_8_tagen`: 7 Tage ergeben keinen Hinweis, 8 Tage „Datum im Anschreiben ist 8 Tage alt“.
  - `test_rolle_lesen_darf_keine_portal_aktion`: 403.
  - `test_bild_und_pdf_werden_durchgereicht`
  - `test_fenster_rahmen_nur_bei_aktiver_sitzung`
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS; volle Suite ohne neu Rotes gegen den Ausgangslauf**
- [ ] **Step 5: Commit** `feat(sales-ui): Portal-Karte mit Fenster, Fragen und Ausgang`

### Task 13: Ausrollen und Abnahme (nur mit Felix' OK)

**Files:**
- Test (nach der Abnahme): `tests/fixtures/portal_antworten/arbeitnow_ok.json` (aufgezeichnet, ohne persönliche Daten) und der Test `test_arbeitnow_echte_antwort_ist_abgeschickt` in `tests/test_portal_absenden.py`

**Vorbedingungen aus der Ausführung (Endreviews 11.11.2026, Entscheidung R55):** Der Merge schaltet nichts ein (`BEWERBUNG_PORTAL` steht auf `aus`, der Dienst `portal` nur im Profil `portal`). Vor Step 3 Nr. 5 (`BEWERBUNG_PORTAL=an`) läuft eine eigene kleine Fixrunde mit Felix' Go:
- V1: Eine Absende-Gruppe mit einem 2xx/3xx-Mitglied oder einem abgebrochenen letzten Mitglied hält die Marke; die Meldung bleibt `fehlgeschlagen`, die Sitzung endet `absenden_unklar` statt `bereit` (sonst Doppelbewerbung nach Doppelklick oder Autosave-404).
- V2: Ein Nachzügler-POST an den Formular-Host nach einem Fehlschlag kippt nicht mehr auf `abgeschickt` (Felix' Eingabe nach der ersten Antwort schließt die Gruppe; Beacons/Pings zählen nicht; Endpunkt-Listen je Portal wie bei arbeitnow, zuerst Ashby-artiges GraphQL).
- V3: `type=submit`-Nebenknöpfe („Hinzufügen“, „Entfernen“, „Löschen“, „Speichern“, „Entwurf“) schärfen nicht.
- V4: Die Zentrale hat für `im_fenster` eine Zeitgrenze, falls der Worker dauerhaft tot ist.
- V5: `fenster` wird verweigert, solange für den Lauf unverarbeitete Meldungen liegen (Marken-Rennen).
- V6: Der DNS-Check blockiert den Dispatcher-Thread nicht; nur neue Dokument-Navigationen schließen die Gruppe.
- V7: Ein unerkannter Absende-Knopf (Beschriftung trifft kein Muster) lässt den POST nur Kandidat sein → die Sitzung endet `bereit`. Für arbeitnow geschlossen (R72); für andere Portale nach der Live-Beobachtung in T13 entscheiden (z. B. 2xx-Kandidat an den Formular-Host gefolgt von neuem Dokument → `unklar`). — erledigt (R74, 1e93643): unbekannte Knöpfe starten den Nachlauf.
- V8: Restpunkte aus dem Nachreview der V-Runde (R73): (a) Beschriftungen mit „später/later“, die sonst nur TEXT treffen (z. B. „Jetzt bewerben, Unterlagen später nachreichen“), schärfen nicht und starten keinen Nachlauf → echtes Absenden endet `bereit`; Fix: `nur_nachlauf` = NIE und (ECHT oder TEXT). (b) `_bei_nachlauf` prüft Anfragen aus der Füllzeit (`vor_uebergabe`) nicht (R48-Gleichstand, ~50 ms). (c) Der `_bei_dokument`-Zweig des Nachlaufs ist ungetestet. (d) NIE trifft „Entwürfe“ nicht (`entw(u|ü|ue)rf`). (e) Bestätigungsdialog/Captcha nach dem Klick: R24-Entschärfen bei Eingabe startet keinen Nachlauf → gehört zu V7. (f) Nachlauf-Klicks zählen nicht für `nachgeklickt`; Tastatur-/Zeiger-Listener ohne `isTrusted`. — erledigt (R74, dfc56bf, 1e93643, 3a4d8c1, e5bdfd6, d96f8b4, e25cb71). R76: Unterrahmen- und Skript-Ereignisse schärfen nie (Fixrunden 1 und 2, R76a–g, R77).
- V7-Restlücke (offen, in T13 beobachten): Absenden über Elemente, die nicht knopf-artig sind (`<a>`/`<div>` mit Skript), ohne Seitenwechsel startet weder Schärfen noch Nachlauf; die Sitzung endet dann `bereit` (bei arbeitnow fängt der Endpunkt das ab, R72).
- T13-Beobachtung (R76): Captcha-Klicks (Unterrahmen) und Skript-Submits der Seite enden `unklar` (Nachlauf statt Schärfen); Bildknöpfe (`input[type=image]`) schärfen nur über ihre Beschriftung (value/alt/aria-label), nicht als Formular-Submit.
- T13-Beobachtung (R77): (a) Popups per `window.open` auf die gleiche Herkunft melden seit R77d (Listener am window) wieder, live gemessen; blind bleibt eine Seite nach `document.open`/`write` (löscht die Listener). (b) Shadow-DOM-Formulare sind blind. (c) Überschreibt eine Seite `Array.prototype.toJSON` oder `JSON.stringify` (etwa altes Prototype.js), brechen die Playwright-Bindings still, und das Ende ist `bereit`. (d) Der V7-Rest (`<div>` + `form.submit()`) bleibt offen. (e) Ein Skript-Klick der Seite im Hauptrahmen setzt einen Captcha-Nachlauf (R77c) auf SCHARF_S zurück; Captcha-Callback + POST nach mehr als SCHARF_S → `bereit`. (f) Popups überleben das Sitzungsende und zählen in der nächsten Sitzung als `fremd` → mögliches unnötiges `unklar`. (g) R77a: wird ein Fehlschlag erst nach dem Schließen der Gruppe sichtbar (neues Dokument vor der 4xx), greift die Marke erst ab dem Takt (≤ TAKT_S).
- Grenze (R77f): Bindings sind von einer gezielt feindlichen Seite über Playwrights eigene Globals erreichbar (`__playwright__binding__controller__`). Das Gesten-Tor schützt gegen gutartige Portal-Skripte, nicht gegen eine Seite, die diesen Bot angreift. Das Verstecken der globalen Namen bringt dagegen nichts und unterbleibt.
- sales-claw: `03_RUNBOOK.md:3467/3477/3514/3626` und `:133` auf `deploy/sales-ui-neu.sh` umstellen; `trennen()` nur bei passendem Benutzer; SC-M9-Test schärfen.

**Notizen für die Ausführung:**
1. Der erste Deploy läuft mit dem alten `update.sh` im Speicher: die Basis-sales-ui kommt ohne Fenster-Netz hoch, und der ALT==NEU-Frühausstieg repariert das nicht. Nach dem Update einmal `bash deploy/sales-ui-neu.sh` (mit Felix' OK).
2. `NOVNC_SHA256` beim ersten Bau ermitteln und im Dockerfile eintragen.
3. `BEWERBUNG_FENSTER_SCHLUESSEL` / `PORTAL_FENSTER_SCHLUESSEL` verdeckt per Skript erzeugen und ablegen; nie anzeigen.
4. Real prüfen: rfb.js-Optionen, Basic-Auth gegen websockify, close vor accept unter uvicorn (403), Compose-Merge mit `docker-compose.fenster.yml`.
5. Netzseitige Sperre für `bewerbung-portal-aus` (festes Subnetz + DOCKER-USER/nftables gegen RFC1918, CGNAT, Link-Local, ULA): ändert die Firewall der VM, nur mit Felix' OK (R46; DNS-Rebinding bleibt bis dahin offen). Skript und Unit: `deploy/bot/portal-sperre.sh`, `deploy/bot/bewerbung-portal-sperre.service` (R75); Einrichten beim Ausrollen nach dem ersten `up` des Netzes.
6. Beobachten: WebSocket-Frames vor der Freigabe, Verhalten beim Schließen des letzten Tabs, Schärf-Skript im echten Browser (bisher nur gegen eine Fake-Seite geprüft).
7. Vorhandene Portal-Volumes, die root gehören, brauchen einmal `chown` auf `BOT_UID:BOT_GID`; das Portal-Image mit denselben Build-Args neu bauen.

- [ ] **Step 1: Claim auf dem Board.**
  - Zeile `cc-portal-abgabe` in `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md` eintragen und sofort committen.
  - Hat jemand anderes einen aktiven Claim auf `~/bewerbung-bot` oder `~/sales-claw`: nicht anfassen, Felix fragen.
- [ ] **Step 2: Merge nach OK.**
  - bewerbung: `feat/portal-abgabe` → `master` (Merge-Commit), Push.
  - sales-claw: PR gegen `feat/stufe-1-fundament`, Merge nach OK.
  - Kein Force.
- [ ] **Step 3: VM, bewerbung-bot.**
  1. DB-Sicherung mit `deploy/bot/sichere_db.sh`.
  2. Probe-Migration auf einer Kopie, dann echt.
  3. `docker network inspect bewerbung-fenster || docker network create --internal bewerbung-fenster`.
  4. Repo aktualisieren, Images `zentrale` und `portal` bauen.
  5. `bot.env`: `BEWERBUNG_PORTAL=an` und `BEWERBUNG_PORTAL_EMAIL=<Versandadresse>`. Die Adresse bestätigt Felix; sie ist kein Geheimnis. Vorher `bot.env.vor-portal-<datum>` sichern.
  6. `docker compose up -d zentrale-ui zentrale-tick`, dann `docker compose --profile portal up -d portal`.

  Nie `--remove-orphans`, nie `prune`.
- [ ] **Step 4: VM, sales-claw.**
  1. `.env`: `BEWERBUNG_FENSTER_WS=ws://bewerbung-portal:6080` (Sicherung `.env.vor-portal-<datum>`).
  2. `bash ~/sales-claw/deploy/update.sh`. Erwartet: „ALLE PRUEFUNGEN GRUEN“.
  3. Danach `bash ~/sales-claw/deploy/smoke.sh` voll.
- [ ] **Step 5: Container prüfen (§10).**
  - Der Bau aus sauberem Stand gelingt.
  - `docker exec bewerbung-portal pkill -f chrome`: Danach kommt eine neue Meldung `im_fenster` bzw. der Worker bereitet weiter vor, und die Karte bleibt unverändert.
  - Nach einer Stunde: `docker exec bewerbung-portal ps -eo stat | grep -c '^Z'` gibt `0`.
  - Aus einer Seite im Container-Browser liefert `http://sales-ui:8791/` keinen UI-Inhalt: kurzes Prüfskript per `docker exec`, mit denselben `CHROMIUM_ARGS`. Docker-DNS löst den Dienst-Alias im Netz `bewerbung-fenster` auf, `ERR_NAME_NOT_RESOLVED` ist also nicht zu erwarten. Erwartet: Abbruch durch die Sperre (intern), schlimmstenfalls 421 oder Weiterleitung auf `/login`, nie eine UI-Seite.
  - Kein `docker-compose.override.yml` im sales-claw-Verzeichnis (ein explizites `-f` lädt es nicht mehr). `docker network inspect bewerbung-fenster -f '{{.Internal}}'` gibt `true`. `docker inspect sales-ui` zeigt beide Netze.
  - Ein WebSocket ohne Sitzungs-Cookie auf `/freigaben/bewerbung/fenster/ws` wird geschlossen: Python-`websockets`-Client von der VM.
- [ ] **Step 6: Abnahme mit Felix** („Felix im Fenster“, arbeitnow, §10).
  1. Felix wählt eine Stelle, dann „Neuer Lauf“, dann Unterlagen freigeben (Portal).
  2. Prüfen auf der Karte:
     - Sie zeigt „Bereit“ mit Feldtabelle und Bild.
     - Das AGB-Häkchen ist leer.
     - Das Worker-Log zeigt bis zur Freigabe nur `gesperrt:`-Zeilen und keine durchgelassene Nicht-GET-Anfrage an den Formular-Host.
  3. Felix klickt am PC „Am PC im Fenster erledigen“. Das Fenster erscheint oben im Reiter.
     - Umlaute kommen an.
     - Felix setzt das Häkchen und schickt ab.
  4. Die Karte steht auf „abgeschickt“, und die Bewerbung ist nach dem nächsten Tick `versendet`.
- [ ] **Step 7: Echte Antwort als Testfall.**
  - Status, Content-Type und Rumpf der `send_application`-Antwort aus dem Worker-Log bzw. der Meldung übernehmen.
  - Persönliche Daten entfernen und als Fixture ablegen.
  - Test `test_arbeitnow_echte_antwort_ist_abgeschickt` ergänzen, laufen lassen und committen: `test(portal): echte arbeitnow-Antwort als Testfall`.
- [ ] **Step 8: Claim schließen.** Ergebnis, Rückweg und Sicherungen vermerken, committen, Felix berichten.
