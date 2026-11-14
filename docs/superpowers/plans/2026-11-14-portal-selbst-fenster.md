# Portal-Abgabe: Selbst-Fenster mit „Jetzt ausfüllen“ — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Aus „Selbst bewerben“ (Formular nicht gefunden) kann Felix ein Fenster öffnen, dort CAPTCHA oder Anmeldung lösen, per „Jetzt ausfüllen“ den Bot einmal füllen lassen und selbst abschicken; der Selbst-Meldeknopf heißt „Habe ich selbst abgeschickt“.

**Architecture:**
- Kein neuer Zustand. Der Portal-Lauf bekommt einen Modus (`formular`/`selbst`) und eine Fenster-Phase (`seite`/`fuellt`/`gefuellt`). Fenster-Zustände bleiben `fenster_angefragt`/`im_fenster`, damit WebSocket-Tor, Rahmen und `fenster_belegt` unverändert gelten. Jeder Rückfall liest den Modus: `selbst` → `selbst_bewerben`, sonst `bereit`.
- Zwei neue Befehle (`selbst_oeffnen`, `fuellen`) und zwei neue Meldungen (`gefuellt`, `nicht_gefuellt`) im gemeinsamen Protokoll. Zentrale und Worker deployen zusammen.
- Im Worker läuft die Selbst-Phase ohne Absende-Erkennung (`erkennung=None`), mit offener Sperre. „Jetzt ausfüllen“ ist eine eigene Bot-Phase nach dem Muster von `_oeffnen_auf` (Erkennung neu mit echtem Formular-Host, `uebergeben=False`, danach Übergabe).

**Tech Stack:** bewerbung: Python ≥3.11, uv, SQLite, pydantic 2, FastAPI, Playwright-Fakes. sales-claw: Starlette, Postgres-Tests.

**Spec:** `docs/superpowers/specs/2026-11-14-portal-selbst-fenster-design.md` (Nachtrag) auf Basis von `docs/superpowers/specs/2026-11-09-portal-abgabe-design.md`.

**Code-Karten (Lesehilfe, Stand master 1048ac4 / sales-claw ecb842e):** Worker, Sperre, Erkennung, Tests: Abschnitt „Kontext“ unten; die Executor-Briefs verweisen je Task auf die Stellen.

## Global Constraints

**Repos, Branches**
- bewerbung: Branch `feat/portal-selbst-fenster` von `master` (1048ac4), Worktree `.worktrees/portal-selbst-fenster` (enthält Nachtrag und Plan). Nie direkt auf `master`.
- sales-claw: Branch `feat/portal-selbst-fenster` von `origin/feat/stufe-1-fundament` (04cf745), Worktree `.worktrees/portal-selbst-fenster`. Haupt-Arbeitskopie nie benutzen.
- Reihenfolge: Tasks 1–5 bewerbung, Task 6 sales-claw, Task 7 Ausrollen. Push, Merge, Ausrollen nur nach Felix' OK.

**Tests**
- bewerbung: `uv run --all-extras pytest <dateien> -q -p no:cacheprovider`; volle Suite vor jedem Commit. Kein echter Browser. Wackel-Test `tests/test_zentrale_versand.py::test_port_dienst_ohne_schluessel_blockiert_statt_unklar` gilt als bestanden, wenn er allein grün ist.
- sales-claw: Postgres-Wegwerf-Container wie in Teil 1 (CI `.github/workflows/tests.yml` maßgeblich); Vergleich gegen Ausgangslauf, kein Test neu rot; Container am Ende entfernen.

**Commits:** Conventional Commits auf Deutsch, Trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Nie stagen: `scripts/lebenslauf_korrektur_2026_09_30.py`, `profil/`.

**Sicherheit (Spec §2, §3, §6.3, Nachtrag §2, bindend)**
- Keine CAPTCHA-Lösung durch den Bot, keine Tarnung. Der Bot klickt nie einen Absenden-Knopf und setzt nie das AGB-Häkchen; er tippt keine Passwörter.
- `worker.py` enthält nirgends (auch nicht in Kommentaren) `sende_ab`, `.click(`, `requestSubmit`, `.submit(`, `dispatchEvent`, `.check(` (Wächtertest `test_worker_quelltext_klickt_und_sendet_nie`).
- Sperre beim Laden (`sperre_beim_laden`) bekommt nie ein Fenster; ein erneutes 403/429 ohne Formular beim Öffnen heißt `abgelehnt`, kein zweiter Versuch.
- Logs nennen Lauf-IDs, Codes, Hosts, nie Feldwerte, Namen, Adressen.

**Feste Werte**
- Modus: `formular` | `selbst`. Phase: `seite` | `fuellt` | `gefuellt` | NULL. Selbst-Grund `felix` für Felix' eigenes „Selbst bewerben“, `unbekannt` wenn nicht nachlesbar.
- Fenster-Gate: `zustand == "selbst_bewerben"` und `selbst_grund == "formular_nicht_gefunden"`.
- Grund-Codes, die das Gate schließen (bei `abgelehnt` im Selbst-Modus): `sperre_beim_laden`, `http_404`, `http_410` (Bot-Sperre, Anzeige weg). `dns_fehler` schließt es nicht (Nachtrag §4 Schritt 2: nur Sperre oder Anzeige weg).
- Befehls-Arten: `oeffnen`, `beenden`, `selbst_oeffnen`, `fuellen`. Meldungs-Arten neu: `gefuellt`, `nicht_gefuellt`.
- Fehlercodes neu (Muster `^[a-z0-9_]{1,40}$`): `keine_sitzung`, `keine_selbst_sitzung`, `schon_gefuellt`, `absenden_offen`, `fuellen_fehlgeschlagen`, `kein_selbst_fenster`, `fuellen_laeuft`.
- Balken neu: `BALKEN_SELBST = "Du bist dran: Hindernis lösen, dann in der Karte auf Jetzt ausfüllen"`.
- Pult-Routen neu: `POST /bewerbungen/{id}/portal/fenster-selbst` → `{"status": "angefragt"}`; `POST /bewerbungen/{id}/portal/fuellen` → `{"status": "angefragt"}`.
- Kartentexte (wörtlich): siehe Nachtrag §5 und Task 6.

## Review Focus

1. **Bot-Block oder eigenes „Selbst bewerben“ bekommt doch ein Fenster.** `selbst_grund` `sperre_beim_laden`, `felix`, `unbekannt` oder NULL → Route 409 `kein_selbst_fenster`, Karte ohne Knopf. Test: Task 3 `test_fenster_selbst_nur_bei_formular_nicht_gefunden`.
2. **Klicks beim Lösen von CAPTCHA/Anmeldung gelten als Absenden.** In Phase `seite` klickt Felix „Verify“ und „Anmelden“, eine POST-Anfrage geht an den Seiten-Host → keine Marke, kein `abgeschickt`; Ende mit `beendet` meldet `sitzung_ende` `beendet` (nicht `absenden_unklar`). Test: Task 4 `test_selbst_phase_wertet_klicks_nicht_als_absenden`.
3. **Das Füllen nach der Übergabe wird als Felix' Absenden gewertet.** Felix klickte in Phase `seite` einen Knopf „Bewerbung senden“; danach „Jetzt ausfüllen“ mit Upload-POST an den Formular-Host → kein `abgeschickt`, keine Marke. Test: Task 5 `test_fuellen_nach_klick_in_selbst_phase_ist_kein_absenden`.
4. **Neustart öffnet oder füllt selbst neu.** Absturz in einer Selbst-Sitzung (vor und nach dem Füllen) → `sitzung_ende` `browser_absturz` (oder `absturz_beim_absenden` bei offener Marke), nie `_oeffnen(wieder=True)`; ein spätes `fuellen` ohne Sitzung öffnet keine Seite. Tests: Task 4 `test_absturz_in_selbst_sitzung_oeffnet_nie_neu`, Task 5 `test_fuellen_ohne_sitzung_oeffnet_nichts`.
5. **Fehlklick „Habe ich selbst abgeschickt“.** Ohne Haken geht nichts an die Zentrale. Test: Task 6 `test_selbst_abgeschickt_braucht_haken`.

## Entscheidungen in diesem Plan (zum Gegenlesen)

- **Modus-Spalte statt neuer Zustände** — WebSocket-Tor (`ui_portal_fenster.ZUSTAENDE`), Rahmen, `fenster_belegt_von`, Zeitgrenzen bleiben gleich; nur die Rückfall-Stellen lesen den Modus.
- **Gate auch für `formular_nicht_gefunden` mit Hindernis `keins`/`bot_falle`** — auch dort hilft das Fenster (Felix klickt bis zum Formular). Bot-Block (`sperre_beim_laden`) bleibt draußen.
- **Ende vor dem Ausfüllen → „Selbst bewerben“, nicht „unklar“** — der Bot hat nichts beobachtet; Felix meldet ein eigenes Absenden dort selbst.
- **Spätes `abgeschickt` nach Rückfall auf `selbst_bewerben` wird verbucht**, ein spätes `sitzung_ende` mit unklarem Absenden macht den Lauf `unklar` (wie R45 für `bereit`).
- **Bestätigungshaken für „Habe ich selbst abgeschickt“** — Antwort auf den BJAK-Fehlklick; Muster wie „Nicht bewerben“.
- **Schema 11 nur mit `ADD COLUMN`** — kein Tabellenumbau.

---

### Task 1: Protokoll, Schema 11, Lauf-Modell

**Files:**
- Modify: `src/bewerbung/portal/protokoll.py` (BefehlV1 :110-118, MeldungV1 :121-145)
- Modify: `src/bewerbung/zentrale/schema.py` (`SCHEMA_VERSION`, neues `_initialize_v11`, Aufruf in `initialize_schema`)
- Modify: `src/bewerbung/zentrale/portal_laeufe.py` (UEBERGAENGE :41-58, `_SPALTEN`, `_SETZBAR`, `PortalLauf`, `_aus_zeile`, `_schreiben`)
- Test: `tests/test_portal_protokoll.py`, `tests/test_zentrale_schema.py`, `tests/test_zentrale_portal_laeufe.py`

**Interfaces:**
- Produces:
  - `BefehlV1.art: Literal["oeffnen", "beenden", "selbst_oeffnen", "fuellen"]`
  - `MeldungV1.art` zusätzlich `"gefuellt"`, `"nicht_gefuellt"`
  - `PortalLauf.modus: Literal["formular", "selbst"]`, `.fenster_phase: Literal["seite", "fuellt", "gefuellt"] | None`, `.selbst_grund: str | None`, `.fuell_fehler: str | None` (alle vier in `_SETZBAR`)
  - `rueckfall(lauf: PortalLauf) -> Zustand` — `"selbst_bewerben"` bei Modus `selbst`, sonst `"bereit"`
  - `vor_dem_ausfuellen(lauf: PortalLauf) -> bool` — Modus `selbst` und Phase ≠ `gefuellt`
  - `selbst_fenster_erlaubt(lauf: PortalLauf) -> bool` — Gate aus Global Constraints
  - UEBERGAENGE zusätzlich: `selbst_bewerben → fenster_angefragt, unklar`; `fenster_angefragt → selbst_bewerben`; `im_fenster → selbst_bewerben`; `unklar → selbst_bewerben`

- [ ] **Step 1: Failing tests**
  - `test_portal_protokoll.py::test_neue_befehle_und_meldungen` — `BefehlV1(art="fuellen", …)` und `MeldungV1(art="gefuellt", feldtabelle=…)` validieren; `art="weiter"` wirft `ValidationError`.
  - `test_zentrale_schema.py::test_migration_11_fuegt_portal_spalten_hinzu` — v10-DB mit einem Lauf → `initialize_schema` → `MAX(version) == 11`, Lauf hat `modus == "formular"`, `fenster_phase`, `selbst_grund`, `fuell_fehler` NULL; `UPDATE … SET modus='x'` scheitert am CHECK; zweimal migrieren ist idempotent. Bestehende Versionsprüfungen auf 11 heben: `tests/test_zentrale_schema.py:24`, `:95`, `tests/test_zentrale_portal_laeufe.py:87`.
  - `test_zentrale_portal_laeufe.py::test_verlassen_des_fensters_leert_phase_und_fuellfehler` — Lauf `im_fenster` mit `modus="selbst"`, `fenster_phase="seite"`, `fuell_fehler="formular_nicht_gefunden"` → `uebergang(…, nach="selbst_bewerben")` → beide NULL, `modus` bleibt `selbst`.
  - `test_rueckfall_und_gate` — `rueckfall` je Modus; `selbst_fenster_erlaubt` nur für (`selbst_bewerben`, `formular_nicht_gefunden`), falsch für `sperre_beim_laden`, `felix`, `unbekannt`, NULL und für andere Zustände.
  - `_WEGE`/parametrierter Übergangstest um die neuen Paare ergänzen.
- [ ] **Step 2:** Tests rot sehen.
- [ ] **Step 3: Umsetzen.** `_initialize_v11` nach Muster v10 (BEGIN IMMEDIATE, `PRAGMA table_info` vor jedem `ALTER TABLE portal_laeufe ADD COLUMN`): `modus TEXT NOT NULL DEFAULT 'formular' CHECK (modus IN ('formular','selbst'))`, `fenster_phase TEXT CHECK (fenster_phase IS NULL OR fenster_phase IN ('seite','fuellt','gefuellt'))`, `selbst_grund TEXT`, `fuell_fehler TEXT`. `_schreiben` setzt `fenster_phase` und `fuell_fehler` auf NULL, wenn `nach` nicht in (`fenster_angefragt`, `im_fenster`) liegt.
- [ ] **Step 4:** Tests grün, volle Suite grün.
- [ ] **Step 5: Commit** `feat(portal): Modus und Fenster-Phase fuer das Selbst-Fenster (Schema 11)`

### Task 2: Zentrale wirkt die neuen Meldungen, Rückfälle nach Modus

**Files:**
- Modify: `src/bewerbung/zentrale/portal_weg.py` (`_QUELLEN` :143-155, `_wirkung` :863-917, `_fenster_zeitgrenze` :757-798, `_fenster_ohne_worker` :808-855, `portal_schritt` :1100-1150)
- Test: `tests/test_zentrale_portal_weg.py` (Fixture `portal`, `Portal.melden`)

**Interfaces:**
- Consumes: Task 1 (`rueckfall`, `vor_dem_ausfuellen`, neue Spalten/Meldungen).
- Produces: `selbst_grund_nachtragen(repository: ZentraleRepository, meldungen: Path) -> int` (Anzahl nachgetragener Läufe), aufgerufen in `portal_schritt` nach dem Aufräumen.

Regeln (`_wirkung`):
- `selbst_bewerben`: zusätzlich `selbst_grund = meldung.fehler or "unbekannt"`.
- `abgelehnt`: Ziel `rueckfall(lauf)`; im Modus `selbst` und `meldung.fehler` in den Gate-schließenden Codes zusätzlich `selbst_grund = meldung.fehler`.
- `im_fenster` aus `fenster_angefragt` im Modus `selbst`: zusätzlich `fenster_phase="seite"`, `fuell_fehler=None`.
- `gefuellt` (Quelle `im_fenster`, nur Modus `selbst`, sonst None): bleibt `im_fenster`, `fenster_phase="gefuellt"`, `fuell_fehler=None`, `feldtabelle` falls dabei.
- `nicht_gefuellt` (Quelle `im_fenster`, nur Modus `selbst`): bleibt `im_fenster`; bei Fehler `schon_gefuellt` → `fenster_phase="gefuellt"`, sonst `fenster_phase="seite"`, `fuell_fehler = meldung.fehler or "nicht_gefuellt"`. Nie `lauf.fehler` setzen.
- `sitzung_ende`: unklares Absenden → `unklar` (unverändert, auch aus `selbst_bewerben`); aus `fenster_angefragt` → `rueckfall(lauf)`; aus `im_fenster` mit `vor_dem_ausfuellen(lauf)` → `selbst_bewerben`; sonst `rueckfall(lauf) if lauf.fehler else "unklar"`; aus `selbst_bewerben` ohne unklares Absenden → None (nur Ereignis).
- `_QUELLEN`: `abgeschickt` und `sitzung_ende` zusätzlich aus `selbst_bewerben`; `gefuellt`/`nicht_gefuellt` aus `im_fenster`.
- `_fenster_zeitgrenze`: Ziel `rueckfall(lauf)`. `_fenster_ohne_worker`: Ziel `selbst_bewerben` bei `vor_dem_ausfuellen(lauf)`, sonst `unklar` wie bisher.
- `selbst_grund_nachtragen`: Läufe `selbst_bewerben` mit `selbst_grund IS NULL`; `protokoll.meldungen_lesen(meldungen, lauf_id, 1)`; letzte lesbare Meldung `selbst_bewerben` → deren `fehler or "unbekannt"`, keine → `"unbekannt"`; schreiben per `aktualisieren(…, art="selbst_grund_nachgetragen")`. Fehler je Lauf loggen (nur Typname), weiter.

- [ ] **Step 1: Failing tests** (je Regel einer, Namen):
  - `test_selbst_bewerben_merkt_den_grund` (`formular_nicht_gefunden`, ohne Fehler → `unbekannt`)
  - `test_selbst_fenster_im_fenster_setzt_phase_seite`, `test_gefuellt_setzt_phase_und_feldtabelle`, `test_nicht_gefuellt_setzt_fuellfehler_nie_lauf_fehler`, `test_gefuellt_im_formular_modus_wird_uebersprungen`
  - `test_sitzung_ende_vor_dem_ausfuellen_zurueck_auf_selbst_bewerben` (Gründe `beendet`, `ruhe`, `not_aus`, `browser_absturz`)
  - `test_sitzung_ende_nach_dem_ausfuellen_unklar_nach_fehlschlag_selbst_bewerben`
  - `test_abgelehnt_im_selbst_modus_zurueck_und_sperre_schliesst_gate` (parametriert: `sperre_beim_laden`, `http_404`, `http_410` → `selbst_grund` = Code; `dns_fehler`, `browser_absturz`, `oeffnen_fehlgeschlagen` → `selbst_grund` bleibt `formular_nicht_gefunden`)
  - `test_zeitgrenze_im_selbst_modus_zurueck_auf_selbst_bewerben`, `test_worker_weg_vor_dem_ausfuellen_selbst_bewerben`
  - `test_spaetes_abgeschickt_nach_rueckfall_wird_verbucht`, `test_spaetes_unklares_ende_nach_rueckfall_macht_unklar`
  - `test_selbst_grund_wird_aus_meldung_nachgetragen` (Lauf in `selbst_bewerben`, `selbst_grund` per SQL auf NULL, Meldungsdatei mit `fehler="formular_nicht_gefunden"` → nach `tick()` gesetzt; zweiter Tick schreibt nichts)
  - Bestehende Formular-Modus-Tests bleiben unverändert grün (Rückfall `bereit`).
- [ ] **Step 2:** rot sehen. **Step 3:** umsetzen. **Step 4:** grün + volle Suite.
- [ ] **Step 5: Commit** `feat(portal): Zentrale kennt das Selbst-Fenster (Meldungen, Rueckfaelle, Grund nachtragen)`

### Task 3: Pult-Routen und Kartendaten

**Files:**
- Modify: `src/bewerbung/zentrale/pult.py` (Modelle :257-292, `befehl_ablegen` :535-556, Routen `fenster` :584-665 als Vorlage, `beenden` :667-696, `ausgang` :741-764, `selbst` :766-780, Docstring :52-62)
- Modify: `src/bewerbung/zentrale/pult_daten.py` (`portal_darstellung` :478-498)
- Test: `tests/test_zentrale_pult_portal.py` (`KARTEN_SCHLUESSEL` :46-62)

**Interfaces:**
- Consumes: Task 1, Task 2.
- Produces (für Task 6):
  - `POST …/portal/fenster-selbst`, Rumpf `{lauf_id, von, fassung}` (extra forbid). Prüfreihenfolge wie `fenster`, aber Zustand `selbst_bewerben`, kein Hash, zusätzlich `selbst_fenster_erlaubt` → sonst 409 `kein_selbst_fenster`. Übergang `selbst_bewerben → fenster_angefragt`, Ereignis-art `fenster_freigabe_selbst`, `freigabe_von=akteur`, `modus="selbst"`, `fehler=None`, `status_code=None`. Nachprüfung (Fenster belegt, Meldungen) → `zurueck()` auf `selbst_bewerben`. Befehl `selbst_oeffnen` (`hash_hex=None`, `antworten_=dict(lauf.antworten)`); Ausnahme → zurück + 503 `befehl_nicht_geschrieben`.
  - `POST …/portal/fuellen`, Rumpf `{lauf_id, von}`. 409 `portal_aus`, `not_aus`; Zustand `im_fenster` und Modus `selbst`, sonst 409 `zustand_veraltet`; Phase `fuellt` → 409 `fuellen_laeuft`, `gefuellt` → 409 `schon_gefuellt`; unverarbeitete Meldung → 409 `zustand_veraltet`. `aktualisieren(…, art="fuellen_angefragt", fenster_phase="fuellt", fuell_fehler=None)`, dann Befehl `fuellen`; Ausnahme → Phase `seite`, `fuell_fehler="befehl_nicht_geschrieben"`, 503.
  - `beenden` aus `fenster_angefragt` → `rueckfall(lauf)`. `ausgang nicht_raus` → `rueckfall(lauf)`, Antwort `{"status": <ziel>}` (`bereit` oder `selbst_bewerben`). `selbst` setzt `selbst_grund="felix"`.
  - Karte: `portal_darstellung` zusätzlich `modus`, `fenster_phase`, `fuell_fehler`, `selbst_fenster` (bool aus `selbst_fenster_erlaubt`).

- [ ] **Step 1: Failing tests**
  - `test_fenster_selbst_schreibt_befehl_und_setzt_modus` (Befehl `selbst_oeffnen`, Lauf `fenster_angefragt`, `modus == "selbst"`, `freigabe_von == "sales-ui:felix"`)
  - `test_fenster_selbst_nur_bei_formular_nicht_gefunden` (parametriert `sperre_beim_laden`, `felix`, `unbekannt`, NULL → 409 `kein_selbst_fenster`, kein Befehl)
  - `test_fenster_selbst_verweigert` (Not-Aus, Portal aus, Fassung alt, Fenster belegt, unverarbeitete Meldung, falscher Zustand)
  - `test_fenster_selbst_ausnahme_beim_befehl_setzt_zurueck_auf_selbst_bewerben`
  - `test_fuellen_nur_in_phase_seite` (Phasen `fuellt`/`gefuellt` → Codes; Modus `formular` → `zustand_veraltet`; Erfolg → Befehl `fuellen`, Phase `fuellt`)
  - `test_beenden_und_nicht_raus_fallen_im_selbst_modus_auf_selbst_bewerben`
  - `test_eigenes_selbst_bewerben_merkt_felix`
  - `KARTEN_SCHLUESSEL` um die vier Schlüssel erweitern.
- [ ] **Step 2:** rot. **Step 3:** umsetzen (Docstring der Portal-Routen ergänzen). **Step 4:** grün + volle Suite.
- [ ] **Step 5: Commit** `feat(pult): Routen fenster-selbst und fuellen`

### Task 4: Worker öffnet das Selbst-Fenster

**Files:**
- Modify: `src/bewerbung/portal/worker.py` (`_IM_FENSTER` :133, `_Sitzung` :289-324, `_ohne_sitzung` :529-575, `_nach_dem_start` :577-617, `_oeffnen` :684-752, `_oeffnen_auf` :754-779, `_zum_formular` :1424-1439, `_zustand` :1533-1577)
- Test: `tests/test_portal_worker.py` (Fixture `u`, `Welt`, `FakeSeite`, `FakeKontext`)

**Interfaces:**
- Consumes: Task 1 (Befehl `selbst_oeffnen`, Meldung `gefuellt`).
- Produces (für Task 5):
  - `_Sitzung.selbst: bool = False`
  - `_zur_seite(seite, auftrag) -> dict[str, Any] | None` — Laden, Status-Prüfungen (404/410, 403/429 ohne Formular, DNS), `BALKEN_BOT`, `cookie_sparsam`; `None` heißt ok, sonst Fehlerfelder. `_zum_formular` = `_zur_seite` + `finde_formular` (Verhalten unverändert).
  - `_fuellen_und_uebergeben_vorbereiten(seite, sitzung, adresse) -> tuple[bytes | None, Plan]` — der Schwanz von `_oeffnen_auf` ab der Erkennung (Erkennung mit `_host(adresse)`/`portalart(adresse)`, `letzte_eingabe`, `self._sitzung = sitzung`, `sperre.oeffnen()`, `_fuellen`, Warten, Mitte, Markieren, `festhalten(adresse)`, `BALKEN_FELIX`); `_oeffnen_auf` benutzt ihn.
  - `BALKEN_SELBST` (Global Constraints).

Verhalten:
- `_ohne_sitzung` verteilt nach Art: `oeffnen` → `oeffnen`, `selbst_oeffnen` → `_oeffnen(…, selbst=True)`, `fuellen` → Task 5, `beenden` wie bisher. `zustand.erfolg` → `abgelehnt schon_abgeschickt` für beide Öffnen-Arten.
- `_oeffnen(auftrag, befehl, *, wieder, selbst=False)`: Marken-, Grenz- und Startprüfungen unverändert; `selbst` nimmt `_selbst_oeffnen_auf`. Dort: `sitzung.selbst = True` (in beiden Fällen unten), `_zur_seite` (Fehler → Rückgabe der Fehlerfelder; `_oeffnen` meldet sie wie bisher als `abgelehnt`, Sperre zu), dann `finde_formular(seite, auftrag.formular_url)` (aus `portale.py`) **vor** `self._sitzung`. Formular gefunden → `_fuellen_und_uebergeben_vorbereiten`, nach der Übergabe Meldung `im_fenster`, dann `gefuellt` mit `feldtabelle=plan.zeilen[:200]` und Bild. Nicht gefunden → `erkennung` bleibt None, `self._sitzung = sitzung`, `sperre.oeffnen()`, `BALKEN_SELBST`, Übergabe mit `im_fenster`.
- `_IM_FENSTER` um `gefuellt`, `nicht_gefuellt` erweitern.
- `_nach_dem_start`: letzte Meldung in `_IM_FENSTER` und letzter Befehl `selbst_oeffnen` oder `fuellen` → `sitzung_ende` mit `absturz_beim_absenden` (offene Marke) sonst `browser_absturz`; nie `wieder`.
- `_zustand` (unlesbar): offenes `selbst_oeffnen` zählt wie offenes `oeffnen`.

- [ ] **Step 1: Failing tests**
  - `test_selbst_oeffnen_hinter_captcha_uebergibt_ohne_erkennung` (Welt ohne Formular mit `cf-turnstile` → Sperre offen, Balken `BALKEN_SELBST`, Meldung `im_fenster`, keine Füll-Aufrufe)
  - `test_selbst_oeffnen_mit_formular_fuellt_sofort` (Meldungen `im_fenster`, `gefuellt` mit Feldtabelle)
  - `test_selbst_oeffnen_403_lehnt_ab_sperre_bleibt_zu` (`abgelehnt sperre_beim_laden`), ebenso 404 → `http_404`
  - `test_selbst_phase_wertet_klicks_nicht_als_absenden` (Review Focus 2)
  - `test_selbst_phase_ruhe_beendet_nach_15_min_mit_ruhe`
  - `test_absturz_in_selbst_sitzung_oeffnet_nie_neu` (vor und nach `gefuellt`; Review Focus 4)
  - `test_zum_formular_unveraendert` — bestehende `_oeffnen`/`vorbereiten`-Tests bleiben grün.
- [ ] **Step 2:** rot. **Step 3:** umsetzen; neue `evaluate`-Skripte gibt es nicht (sonst `FakeSeite` erweitern). **Step 4:** grün + volle Suite, Wächtertest grün.
- [ ] **Step 5: Commit** `feat(portal-worker): Selbst-Fenster oeffnen ohne Absende-Erkennung`

### Task 5: Worker füllt in der laufenden Sitzung („Jetzt ausfüllen“)

**Files:**
- Modify: `src/bewerbung/portal/worker.py` (`_sitzung_pflegen` :497-527, `_ohne_sitzung`, neue Methode)
- Test: `tests/test_portal_worker.py`

**Interfaces:**
- Consumes: Task 4 (`_Sitzung.selbst`, `_fuellen_und_uebergeben_vorbereiten`, `BALKEN_SELBST`).
- Produces: `_selbst_fuellen(self, s: _Sitzung, befehl: BefehlV1) -> None`.

Verhalten:
- `_sitzung_pflegen`: höchster Befehl `fuellen` → `_selbst_fuellen`, dann erledigt. `oeffnen`/`selbst_oeffnen` wie bisher (doppeltes `im_fenster`).
- `_ohne_sitzung`: `fuellen` → Meldung `sitzung_ende` mit `keine_sitzung`, erledigt; nie eine Seite öffnen.
- `_selbst_fuellen`, Abbrüche ohne Seitenzugriff (Meldung `nicht_gefuellt`): nicht `s.selbst` → `keine_selbst_sitzung`; `s.erfolg` → `schon_abgeschickt`; `s.erkennung is not None` → `schon_gefuellt`; `zustand.absendung_offen` → `absenden_offen`.
- Bot-Phase: `s.befehl = befehl`, `s.uebergeben = False`, `s.kandidaten = []`, `BALKEN_BOT`; `adresse = finde_formular(s.seite, s.seite.url)`; kein Cookie-Klick.
  - `None` → `uebergeben = True`, `BALKEN_SELBST`, `nicht_gefuellt formular_nicht_gefunden`.
  - sonst `_fuellen_und_uebergeben_vorbereiten`; Übergabe wie `_oeffnen` :746-751 (`letzte_eingabe`, `uebergeben=True`, `vor_uebergabe, kandidaten = kandidaten, []`), Meldung `gefuellt` mit Feldtabelle und Bild.
  - Ausnahme: Browser weg → weiterwerfen. `s.marke` → trotzdem übergeben, Meldung `gefuellt` ohne Feldtabelle. Sonst `erkennung=None`, `uebergeben=True`, `kandidaten=[]`, `BALKEN_SELBST`, `nicht_gefuellt fuellen_fehlgeschlagen`.

- [ ] **Step 1: Failing tests**
  - `test_jetzt_ausfuellen_fuellt_und_uebergibt` (Feldtabelle, Upload aus Auftragsordner, Balken `Du bist dran`, Erkennung mit Formular-Host, danach erkennt Felix' Absenden → `abgeschickt`)
  - `test_fuellen_nach_klick_in_selbst_phase_ist_kein_absenden` (Review Focus 3)
  - `test_felix_klickt_waehrend_des_fuellens_macht_zweifel` (wie `test_absenden_waehrend_des_fuellens_macht_den_lauf_unklar`)
  - `test_fuellen_ohne_formular_meldet_nicht_gefuellt_und_bleibt_offen`, `test_zweites_fuellen_meldet_schon_gefuellt`, `test_fuellfehler_setzt_zurueck_auf_selbst_phase`
  - `test_fuellen_ohne_sitzung_oeffnet_nichts` (Review Focus 4)
  - `test_fuellen_in_formular_sitzung_meldet_keine_selbst_sitzung`
- [ ] **Step 2:** rot. **Step 3:** umsetzen. **Step 4:** grün + volle Suite, Wächtertest grün.
- [ ] **Step 5: Commit** `feat(portal-worker): Jetzt ausfuellen in der laufenden Selbst-Sitzung`

### Task 6: sales-ui-Karte und Aktionen (sales-claw)

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py` (`_HINWEISE` :159-205, `_ABLEHNUNGEN` :206-209, `PORTAL_ZEITLIMITS` :217-218, `_PORTAL_STATUS` :220-221, `_portal_inhalt` :623-717, `abschicken` :1199-1230, `portal_aktion` :1483-1554)
- Modify: `docs/05_BEDIENUNG.md` (Abschnitt Portal-Karte, falls vorhanden: Selbst-Fenster und neuer Knopfname)
- Test: `sales-mcp/tests/test_freigabe_bewerbung.py` (`Falsch.portal_antwort`, `portal()` :2836-2847, `AKTIONEN` :2941-2958)

**Interfaces:**
- Consumes: Task 3 (Routen, Kartenschlüssel `modus`, `fenster_phase`, `fuell_fehler`, `selbst_fenster`).
- Produces: Aktionen `fenster-selbst` (Zeitlimit 30, sendet `fassung`, Erfolgshinweis `fenster_angefragt`) und `fuellen` (Zeitlimit 8, Erfolgshinweis `fuellen_angefragt`); `_PORTAL_STATUS` je `angefragt`; `ausgang nicht_raus` akzeptiert Status `bereit` und `selbst_bewerben`; 503 `befehl_nicht_geschrieben` wird auch für `/portal/fenster-selbst` und `/portal/fuellen` zum Hinweis.

Texte (wörtlich):
- `_HINWEISE`: `fuellen_angefragt` (hinweis) „Der Bot füllt gleich aus – im Fenster oben zusehen.“; `schon_gefuellt` (warnung) „Schon ausgefüllt – im Fenster prüfen und selbst abschicken.“; `fuellen_laeuft` (hinweis) „Der Bot füllt gerade aus.“; `kein_selbst_fenster` (warnung) „Für diese Bewerbung gibt es kein Fenster – bitte selbst bewerben.“ Die drei Codes auch in `_ABLEHNUNGEN`.
- Füll-Hinweise je `fuell_fehler`: `formular_nicht_gefunden` „Kein Bewerbungsformular auf der Seite gefunden. Im Fenster bis zum Formular klicken, dann noch einmal „Jetzt ausfüllen“.“; `fuellen_fehlgeschlagen` „Ausfüllen hat nicht geklappt. Noch einmal versuchen oder im Fenster selbst ausfüllen.“; `befehl_nicht_geschrieben` „Der Auftrag kam nicht beim Bot an. Noch einmal versuchen.“; sonst „Ausfüllen nicht möglich (<code>).“ (Code escaped).
- `selbst_bewerben`: bisherige Teile; bei `selbst_fenster is True` und Fassung: Not-Aus-Warnung wie in `bereit`, Satz „Der Bot öffnet die Seite im Fenster. Du löst CAPTCHA oder Anmeldung, dann füllt der Bot auf Knopfdruck aus. Abschicken tust du.“, Knopf `class="primaer"` „Im Fenster selbst bewerben“ (Klasse `nur-pc`, plus `<details class="nur-handy"><summary>Fenster trotzdem hier öffnen</summary>…</details>` wie in `bereit`). Danach `<p class="meta">Der Bot schickt hier nichts ab. Nur bestätigen, wenn du dich selbst auf der Seite beworben hast.</p>` und das Formular `ausgang` mit `value="raus"`, verstecktem `selbst=ja`, Haken `bestaetigt` „Ja, ich habe mich selbst beworben“, Knopf „Habe ich selbst abgeschickt“; dann `ablehnen()`.
- Fenster-Zustände mit `modus == "selbst"`: Phase `seite` → „Du bist dran – im Fenster oben: CAPTCHA oder Anmeldung lösen, bis das Bewerbungsformular zu sehen ist.“, Füll-Hinweis, Knöpfe „Jetzt ausfüllen“ (`fuellen`) und „Sitzung beenden“; Phase `fuellt` → „Der Bot füllt aus …“ + „Sitzung beenden“; Phase `gefuellt` → „Du bist dran – im Fenster oben: prüfen, Häkchen setzen, selbst abschicken.“ + „Sitzung beenden“; Phase NULL → bisheriger Text. Modus `formular` unverändert.
- `portal_aktion`: `ausgang` mit `selbst == "ja"` ohne `bestaetigt == "ja"` → `_fehlerseite(400, "Nicht bestätigt", "Der Bestätigungshaken fehlt. Nichts wurde gesendet.")`, nichts an die Zentrale.

- [ ] **Step 1: Failing tests**
  - `test_selbst_bewerben_zeigt_fenster_knopf_nur_wenn_erlaubt` (`selbst_fenster` True/False)
  - `test_selbst_abgeschickt_braucht_haken` (Review Focus 5; ohne Haken kein Aufruf am Fake, mit Haken JSON `{"lauf_id", "von", "ausgang": "raus"}`)
  - `test_selbst_fenster_karte_je_phase` (Texte und Knöpfe für `seite`/`fuellt`/`gefuellt`, Füll-Hinweise)
  - `AKTIONEN` + `Falsch.portal_antwort` um `fenster-selbst` und `fuellen` erweitern; `test_portal_aktionen_senden_richtiges_json` deckt sie ab.
  - `test_nicht_raus_akzeptiert_selbst_bewerben`, `test_befehl_nicht_geschrieben_auch_fuer_neue_routen`, Hinweistexte wörtlich in `test_portal_hinweistexte_wortlaut`.
  - `portal()`-Fixture um die vier Kartenschlüssel; `test_selbst_bewerben_zeigt_pdf_link_und_feldwerte` auf „Habe ich selbst abgeschickt“ umstellen.
- [ ] **Step 2:** rot (Postgres-Wegwerf-Container). **Step 3:** umsetzen. **Step 4:** grün, Vergleich gegen Ausgangslauf.
- [ ] **Step 5: Commit** `feat(bewerbungen): Selbst-Fenster und eindeutiger Selbst-Meldeknopf in der Portal-Karte`

### Task 7: Ausrollen und Abnahme (nur mit Felix' OK je Schritt)

- [ ] **Step 1:** Board-Claim in `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md`, sofort committen (Pfad-begrenzt).
- [ ] **Step 2: bewerbung (VM offload-vm).** Wie Teil 1 Task 13 Step 3 und das Ausrollen vom 14.11. (Ledger `.superpowers/sdd/2026-11-09-portal-abgabe-teil-1-fenster/progress.md`): Sicherung von `zentrale.sqlite3` und STAND; Dateien per `git -c core.autocrlf=false archive <commit> <dateien> | ssh offload-vm "tar -x -C ~/bewerbung-bot/repo"`, STAND setzen; Image-Sicherungen `zentrale:m7-vor-selbst-fenster`, `portal:p1-vor-selbst-fenster`; Bau `zentrale:m7` und `portal:p1` nacheinander; Probe-Migration 10→11 auf einer Kopie; dann alle vier Dienste auf `zentrale:m7` neu erstellen — `zentrale-ui`, `zentrale-tick`, `versand`, `agent` — plus `bewerbung-portal` (Dienst `portal`). Grund: `deploy/bot/docker-compose.yml:111-113` verlangt den gemeinsamen Tag-Wechsel aller vier, und Schema 11 macht einen alten `agent` per `/healthz` 503 ungesund. Compose `-p bewerbung-bot … --profile portal`, nie `--remove-orphans`.
- [ ] **Step 3: Prüfen.** Schema 11; alle vier `zentrale:m7`-Dienste und der Portal-Container healthy; keine Fehler im Tick-Log. BJAK-Lauf `pl-SLONHM48PtBea3z3gUbpKo3v` hat nach einem Tick `selbst_grund = formular_nicht_gefunden`. Die BJAK-Bewerbung hat Status `wartet_auf_absendefreigabe` (`ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE`) und eine gültige Absende-Freigabe der aktuellen Fassung, sonst lehnt `fenster-selbst` ab (`zustand_veraltet` bzw. `fassung_veraltet`). Ist `selbst_grund` nach dem Tick nicht `formular_nicht_gefunden`: nur nach Felix' OK per einzelnem SQL-Update reparieren, vorher `zentrale.sqlite3` sichern.
- [ ] **Step 4: sales-claw.** PR nach `feat/stufe-1-fundament`, CI grün, Merge nach OK, `deploy/update.sh` (ALLE PRUEFUNGEN GRUEN).
- [ ] **Step 5: Abnahme mit Felix.** Not-Aus aus `bot.env` nimmt nur Felix heraus (oder er gibt es ausdrücklich frei). Im Reiter Bewerbungen: BJAK „Im Fenster selbst bewerben“ → Fenster oben → Felix löst das Hindernis → „Jetzt ausfüllen“ → Felix prüft und schickt selbst ab → Karte zeigt „abgeschickt“. Danach Not-Aus nach Felix' Wunsch.
- [ ] **Step 6:** Claim schließen, Ledger nachtragen.

---

## Kontext für die Executor-Briefs

- **Worker:** Detail-Karte mit Zeilennummern: Sitzung, Sperre (`sperre.py`: `oeffnen` wirft nach Erfolg, `neuer_lauf` nie mitten in der Sitzung), `AbsendeErkennung` (`absenden.py`, Host fest im Konstruktor), Handler-Wächter (`s.erkennung is None` macht alle Absende-Handler wirkungslos, `_bei_eingabe` hält trotzdem die Ruhe-Uhr), R-Regeln R24/R26/R28/R44/R48/R70/R76/R77. Testvorlagen: `test_vorbereiten_ohne_formular_meldet_selbst_bewerben`, `test_oeffnen_oeffnet_sperre_vor_dem_fuellen`, `test_absenden_waehrend_des_fuellens_macht_den_lauf_unklar`, `test_upload_des_bots_nach_blockiertem_klick_ist_kein_absenden`, `test_absturz_oeffnet_lauf_ohne_erfolg_neu`.
- **Zentrale/UI:** Rückfall-Stellen (portal_weg `_wirkung`, Zeitgrenze, Worker weg; pult `beenden`, `ausgang`), `fenster_belegt_von` in `pult_daten.py:501`, sales-ui `abschicken`-Sonderfall nur für `/portal/fenster`.
