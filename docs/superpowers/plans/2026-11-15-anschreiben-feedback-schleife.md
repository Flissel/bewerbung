# Feedback-Schleife für das Anschreiben – Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Felix gibt im Pult Feedback zu einer Fassung (Kommentar und/oder eigener Text), Hermes holt es als eigene Aufgabe ab und legt in Minuten eine neue Fassung vor – vor der Freigabe und bei Portal-Bewerbungen auch danach.

**Architecture:** Ein neues Modul `zentrale/ueberarbeitung.py` bündelt, wann Feedback angenommen wird, wann es offen ist und wie eine Überarbeitung (auch das Zurückholen nach der Freigabe) in einer Transaktion eingereicht wird. `laeufe.aufgabe_holen` bietet die neue Aufgabe `ueberarbeiten` vor allem anderen an; Hermes bekommt zwei neue Werkzeuge; die Runtime baut die Fassung unverändert über `documents.revise`. Die Pult-Karte in sales-claw zeigt Formular und Stand.

**Tech Stack:** Python 3.12, SQLite (Schema 12), FastAPI/FastMCP (agent_dienst, pult), pytest; sales-claw: Starlette-UI in `sales-mcp`, pytest.

**Spec:** `docs/superpowers/specs/2026-11-15-anschreiben-feedback-schleife-design.md` (Felix-OK 15.11.2026)

## Global Constraints

- Hermes versendet nie und entscheidet nie über Freigaben. Werkzeugnamen dürfen nicht auf `freigeb|versend|approve|send|token` passen (Test `test_agent_dienst.py:142`).
- Pflichtprüfung unverändert: nichts erfinden, nie einen Abschluss behaupten oder nahelegen, keine SPS/Steuerungstechnik als Ziel. Rangfolge: Profil-Fakten → Skill `bewerbung-durchsicht` → Stil-Regeln.
- Schreibzugriffe unter `BEGIN IMMEDIATE` (`schreibtransaktion`), Zustandswechsel mit Vergleich auf den erwarteten Zustand. Jede Ausnahme rollt alles zurück.
- Neue Ereignisse tragen keinen Brieftext. Nur `feedback.erfasst` trägt Kommentar und Text, wie heute. Hermes' Begründung in `feedback.abgelehnt` ist höchstens 500 Zeichen lang.
- Grenzen: Kommentar ≤ 2000, Text ≤ 15000 Zeichen (bestehend). `MAX_FEHLVERSUCHE` = 2 je Feedback, `MAX_PRUEFRUNDEN` = 4 je Schritt.
- Eine Fassung einer Bewerbung, zu der Felix je Feedback gab, geht nie autonom raus und verfällt nicht automatisch (Spec §7.6).
- Not-Aus stoppt den Versand, nicht das Überarbeiten.
- `profil/` nie committen, `scripts/lebenslauf_korrektur_2026_09_30.py` nie stagen. Keine Geheimnisse in Dateien.
- Commits: conventional, Trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Nie `--no-verify`.
- Texte in Pult und Skill: Deutsch, kurz, wie die bestehenden. Feste Texte aus der Spec gelten wörtlich: „Hermes überarbeitet Fassung N …“, „wartet auf Hermes“, „Hermes pausiert (Kontingent)“, „Überarbeitung gescheitert“, „Hermes kann das so nicht umsetzen: <Begründung>“, „Nach deinem Feedback – bitte selbst freigeben“, „Freigeben beendet die Überarbeitung“, „Abweichungen von deinem Text“.
- Tests unter Windows mit `py -3 -m pytest` statt `python -m pytest`, falls der pyenv-Shim nichts ausgibt.

**Rulings beim Planen** (Spec-Lücken, im Ledger übernehmen):
- **Abweichungen werden nicht gespeichert.** Die Karte berechnet sie beim Lesen aus `feedback.erfasst.text` und dem Brieftext der neuen Fassung. Grund: Die Spec verbietet Brieftext in neuen Ereignissen.
- **`blockiert` nach dem Zurückholen** bekommt keine eigene Karte. Er zeigt sich wie heute im Verlauf „Zuletzt entschieden“ als `handarbeit`. Grund: Blockierte Bewerbungen haben im Pult keine Karte, eine neue wäre ein eigenes Vorhaben.
- **Lehnt die Zentrale den Entwurf beim Einreichen in der Feedback-Transaktion ab** (sollte nach Hermes' eigener Prüfung nicht vorkommen), wird alles zurückgerollt, auch der Ablehnungszähler. Hermes bekommt die Meldungen zurück.

## Review Focus

1. **Felix gibt Fassung N über den Mail-Link frei, während Hermes überarbeitet.** Erwartet: Das Feedback ist erledigt, `ueberarbeitung_vorlegen` endet mit `nicht_mehr_offen`, nichts wird zurückgeholt, der Schritt endet `ok`. → Test in Task 5.
2. **Der Portal-Worker meldet sich für den Lauf, der beim Zurückholen `verworfen` wurde.** Erwartet: Die Meldung scheitert mit `zustand_veraltet`, und für die alte Fassung entsteht keine Karte. → Test in Task 5.
3. **Zweites Feedback, während das erste offen ist.** Erwartet: 409 `ueberarbeitung_laeuft`. Nach `feedback.gescheitert` wird wieder angenommen. → Test in Task 2.
4. **Treiber oder Hermes sind aus (kein Puls).** Erwartet: Die Karte zeigt „wartet“, nicht „läuft“. Das Feedback verschwindet nicht, und die Autonomie hält an. → Test in Task 8.
5. **Felix' Text unterscheidet sich nur in Leerraum/CRLF vom Brieftext.** Erwartet: Die Abweichungen sind leer, kein zeilenweiser Volltext-Diff. → Test in Task 8.

---

### Task 1: Schema 12 – `lauf_schritte` kennt `ueberarbeiten`

**Files:**
- Modify: `src/bewerbung/zentrale/schema.py` (`SCHEMA_VERSION` Z.6, Dispatcher Z.441-444, neues `_MIGRATION_12_LAUF_SCHRITTE`, `_initialize_v12`)
- Test: `tests/test_zentrale_schema.py`

**Interfaces:**
- Produces: Tabelle `lauf_schritte` mit `art IN ('auswahl','schreiben','auswerten','ueberarbeiten')`, neuer Spalte `feedback_event_id INTEGER REFERENCES events(event_id)` und den CHECKs unten. `SCHEMA_VERSION == 12`.

- [ ] **Step 1: Failing tests** (Muster: `test_migration_7_nach_8_verlustfrei` Z.1303, `test_auswerten_schritt_ohne_lauf_und_lauf_schritt_mit_lauf` Z.1268, Helper `_schritt_einfuegen`)

```python
def test_schema_version_ist_12():
    assert schema.SCHEMA_VERSION == 12

def test_ueberarbeiten_schritt_ohne_lauf_mit_bewerbung_und_feedback(connection):
    # ok: art ueberarbeiten, lauf_id NULL, application_id und feedback_event_id gesetzt
    _schritt_einfuegen(connection, art="ueberarbeiten", lauf_id=None, application_id=BID, feedback_event_id=EID)
    for falsch in (dict(lauf_id=LAUF), dict(application_id=None), dict(feedback_event_id=None)):
        with pytest.raises(sqlite3.IntegrityError):
            _schritt_einfuegen(connection, **{**GUELTIG_UEBERARBEITEN, **falsch})
    with pytest.raises(sqlite3.IntegrityError):   # feedback_event_id nur bei ueberarbeiten
        _schritt_einfuegen(connection, art="schreiben", lauf_id=LAUF, application_id=BID, feedback_event_id=EID)

def test_migration_11_nach_12_verlustfrei(tmp_path):
    # aktuelle DB auf 11 zurueckbauen (lauf_schritte aus _MIGRATION_8_LAUF_SCHRITTE, version 12 loeschen),
    # je ein auswahl-, schreiben-, auswerten-Schritt samt schritt_id und sqlite_sequence einfuegen,
    # initialize_schema zweimal: alle Zeilen gleich, feedback_event_id NULL, naechste schritt_id fortlaufend,
    # MAX(version) == 12, integrity_check ok, foreign_key_check leer
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_schema.py -q -k "12 or ueberarbeiten"`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.** Umbau wie `_lauf_schritte_umbauen` (Z.659): neue Tabelle anlegen, Zeilen samt `schritt_id` kopieren, `sqlite_sequence` übernehmen, DROP, RENAME. Das Merkmal, ob umgebaut werden muss: Spalte `feedback_event_id` fehlt. Die CHECKs der neuen Tabelle:

```sql
art TEXT NOT NULL CHECK (art IN ('auswahl','schreiben','auswerten','ueberarbeiten')),
...
CHECK ((art IN ('auswerten','ueberarbeiten')) = (lauf_id IS NULL)),
CHECK ((art = 'ueberarbeiten') = (feedback_event_id IS NOT NULL)),
CHECK (art != 'ueberarbeiten' OR application_id IS NOT NULL)
```

  Die Helper `_v7_herstellen` und `_v8_herstellen` löschen zusätzlich Version 12.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_schema.py tests/test_zentrale_laeufe.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(schema): Schema 12 – Schritt ueberarbeiten in lauf_schritte`

---

### Task 2: `ueberarbeitung.py` – wann Feedback angenommen wird und offen ist

**Files:**
- Create: `src/bewerbung/zentrale/ueberarbeitung.py`
- Modify:
  - `src/bewerbung/zentrale/freigaben.py:75` (`PultGrund` + `"ueberarbeitung_laeuft"`, `"nicht_mehr_offen"`)
  - `src/bewerbung/zentrale/pult_daten.py`: `feedback_erfassen` Z.743 nimmt die Annahme-Prüfung aus dem neuen Modul; `offenes_feedback` Z.862 baut auf dem neuen Modul auf, Signatur und Schlüssel bleiben gleich.
- Test: `tests/test_zentrale_ueberarbeitung.py` (neu); bestehende Feedback-Tests in `tests/test_zentrale_pult_daten.py` und `tests/test_zentrale_pult_api.py` bleiben grün.

**Interfaces:**
- Produces (in `ueberarbeitung.py`):
  - Konstanten: `FEEDBACK_UMGESETZT = "feedback.umgesetzt"`, `FEEDBACK_ABGELEHNT = "feedback.abgelehnt"`, `FEEDBACK_GESCHEITERT = "feedback.gescheitert"`, `ABSCHLUSS = (FEEDBACK_UMGESETZT, FEEDBACK_ABGELEHNT, FEEDBACK_GESCHEITERT)`, `PORTAL_UEBERARBEITBAR = frozenset({"wartet_auf_worker", "frage_offen", "bereit", "selbst_bewerben", "offline"})`, `MAX_BEGRUENDUNG = 500`.
  - `Lage = Literal["vor_freigabe", "nach_freigabe"]`
  - `@dataclass(frozen=True) class Feedback: event_id: int; application_id: str; fassung: int; kommentar: str | None; text: str | None; von: str; am: str`
  - `feedback_lesen(repository: ZentraleRepository, feedback_event_id: int) -> Feedback | None`. Das `feedback.erfasst`-Ereignis, egal ob noch offen.
  - Importe nur aus `freigaben`, `portal_laeufe`, `entwuerfe`, `aenderungen`, `datenbank`, `control.approvals` – **nie** aus `laeufe`, `autonomie` oder `pult_daten`, die dieses Modul importieren.
  - `lage(repository: ZentraleRepository, application_id: str) -> Lage | None`. Nur lesend. Ergibt `vor_freigabe`, wenn die Bewerbung in `wartet_auf_unterlagenfreigabe` ist. Ergibt `nach_freigabe`, wenn sie in `wartet_auf_absendefreigabe` ist, `channel == "portal"`, ihr aktiver Portal-Lauf (`portal_laeufe.aktiver_lauf`) zur aktuellen Fassung gehört und in `PORTAL_UEBERARBEITBAR` steht. Sonst `None`.
  - `offenes_feedback_lesen(repository: ZentraleRepository, application_id: str) -> Feedback | None`. Das neueste `feedback.erfasst` der Bewerbung zur aktuellen Fassung, aber nur, wenn alle drei Bedingungen gelten:
    - kein `ABSCHLUSS`-Ereignis mit `payload.feedback_event_id == event_id` liegt vor;
    - `lage(...)` ist nicht `None`;
    - keine documents- oder send-Freigabe derselben `run_id` und Fassung wurde nach `am` verbraucht (`consumed_at > am`).
  - `annahme_pruefen(repository: ZentraleRepository, application_id: str, fassung: int) -> None`. Läuft in der Transaktion des Aufrufers und wirft `PultAblehnung`, in dieser Reihenfolge:
    - unbekannte Bewerbung: `KeyError`;
    - `lage is None`: `nicht_offen`;
    - Fassung ist nicht die aktuelle: `fassung_veraltet`;
    - `_schon_entschieden(repository, id, stage="documents" if vor_freigabe else "send")` ist nicht `None`: `schon_entschieden`;
    - `offenes_feedback_lesen` ist nicht `None`: `ueberarbeitung_laeuft`.
  - `abschliessen(repository: ZentraleRepository, feedback: Feedback, art: str, *, akteur: str, grund: str | None = None) -> None`. Schreibt das `ABSCHLUSS`-Ereignis mit Nutzlast `{feedback_event_id, fassung, grund}`, ohne eigene Transaktion. Liegt für das Feedback schon ein `ABSCHLUSS`-Ereignis vor, schreibt es nichts.
  - `naechstes_feedback(repository: ZentraleRepository) -> Feedback | None`. Das älteste offene Feedback über alle Bewerbungen. Nur lesend.
  - `je_feedback(repository: ZentraleRepository, application_id: str) -> bool`. Ob es zu der Bewerbung irgendein `feedback.erfasst` gibt.

- [ ] **Step 1: Failing tests.** Aufbau vor der Freigabe mit `bot_hilfen.bis_zur_unterlagenfreigabe`, nach der Freigabe mit der Fixture `portal` aus `tests/test_zentrale_portal_weg.py` und `_bereit`/`_selbst_bewerben` aus `tests/test_zentrale_pult_portal.py`.

```python
def test_feedback_vor_freigabe_wird_offen(): ...          # erfassen -> offenes_feedback_lesen liefert es
def test_feedback_nach_freigabe_portal_selbst_bewerben_angenommen(portal): ...   # lage == "nach_freigabe"
@pytest.mark.parametrize("zustand", ["fenster_angefragt", "im_fenster", "unklar", "abgeschickt", "verworfen"])
def test_feedback_nach_freigabe_in_anderem_laufzustand_nicht_offen(portal, zustand): ...   # PultAblehnung nicht_offen
def test_feedback_nach_freigabe_email_nicht_offen(): ...  # Kanal email in wartet_auf_absendefreigabe -> nicht_offen
def test_zweites_feedback_ueberarbeitung_laeuft_bis_abschluss():   # Review Focus 3
    # erstes erfassen; zweites -> PultAblehnung("ueberarbeitung_laeuft");
    # abschliessen(..., FEEDBACK_GESCHEITERT) -> drittes wird angenommen
def test_freigabe_nach_feedback_beendet_es(): ...         # documents approve nach am verbraucht -> None (Spec 7.8)
def test_selbst_abgeschickt_beendet_feedback(portal): ... # Lauf -> abgeschickt -> None
def test_neue_fassung_beendet_feedback(): ...             # artifact_version steigt -> None
def test_offenes_feedback_liste_wie_bisher_und_mit_portal(): ...  # pult_daten.offenes_feedback: gleiche Schluessel
def test_naechstes_feedback_aeltestes_zuerst(): ...
def test_je_feedback(): ...
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_ueberarbeitung.py -q`. Erwartet: FAIL (Modul fehlt).
- [ ] **Step 3: Implementieren.**
  - `feedback_erfassen` prüft zuerst die Eingabe wie heute.
  - Dann ruft es unter `BEGIN IMMEDIATE` `annahme_pruefen` statt der eigenen drei Prüfungen auf.
  - Dann schreibt es `feedback.erfasst` wie heute.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_ueberarbeitung.py tests/test_zentrale_pult_daten.py tests/test_zentrale_pult_api.py tests/test_zentrale_autonomie.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(zentrale): Feedback auch nach der Freigabe (Portal), offen bis Abschluss oder Entscheidung`

---

### Task 3: Aufgabe `ueberarbeiten` in `aufgabe_holen`

**Files:**
- Modify: `src/bewerbung/zentrale/laeufe.py`. Betroffen sind `SchrittArt` (Z.80), `Aufgabe` (Z.131), `_schritt_anlegen` (Z.229), `aufgabe_holen` (Z.605), `_ziel_erreicht` (Z.~753) und `schritt_lesen`.
- Test: `tests/test_zentrale_laeufe.py`

**Interfaces:**
- Consumes: `ueberarbeitung.naechstes_feedback`, `offenes_feedback_lesen`, `abschliessen`, `FEEDBACK_GESCHEITERT` (Task 2).
- Produces:
  - `SchrittArt` und `Aufgabe.art` um `"ueberarbeiten"` erweitert.
  - `Aufgabe("ueberarbeiten", None, schritt_id, application_id)`.
  - `_schritt_anlegen(..., feedback_event_id: int | None = None)`.
  - Der von `schritt_lesen` gelieferte Schritt trägt `art` und `feedback_event_id`.
  - Neu: `offener_ueberarbeiten_schritt(repository, application_id: str) -> int | None`.
  - Neu: `GRUND_FEHLVERSUCHE = "hermes_fehlversuche"`.

- [ ] **Step 1: Failing tests** (Helper `repo`, `_beenden`, `_bis_zur_fertigen_auswahl`; das Feedback erfasst `pult_daten.feedback_erfassen` auf einer Bewerbung aus `bot_hilfen.bis_zur_unterlagenfreigabe`)

```python
def test_feedback_kommt_vor_auswerten_und_lauf(): ...   # auch mit offenem Lauf und faelliger Auswertung: art == "ueberarbeiten"
def test_ueberarbeiten_ohne_offenen_lauf(): ...          # lauf_id None, application_id gesetzt
def test_frischer_ueberarbeiten_schritt_sperrt_alles(): ...   # zweites aufgabe_holen -> "nichts"
def test_ueberarbeiten_verfaellt_nach_45_min(): ...      # SCHRITT_VERFALL wie bei anderen Arten
def test_zwei_fehlversuche_schreiben_gescheitert():
    # zweimal holen + _beenden(fehler) -> drittes holen: kein ueberarbeiten, Ereignis feedback.gescheitert
    # mit grund "hermes_fehlversuche"; das Feedback ist nicht mehr offen
def test_kontingent_zaehlt_nicht(): ...
def test_schritt_ok_wenn_feedback_abgeschlossen_oder_entschieden(): ...  # sonst "fehler"
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_laeufe.py -q -k ueberarbeiten`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.**
  - Die Verfall- und Sperrschleife in `aufgabe_holen` deckt auch offene `ueberarbeiten`-Schritte ab. Die Bedingung wird zu `art IN ('auswerten','ueberarbeiten') OR lauf_id = ?`.
  - Gleich danach, noch vor `_auswertung_faellig`, holt die Funktion `naechstes_feedback`. Für ein Feedback mit `MAX_FEHLVERSUCHE` (2) Schritten mit Ausgang `fehler` oder `zeitlimit` (gezählt über `feedback_event_id`) ruft sie `abschliessen(..., FEEDBACK_GESCHEITERT, akteur=AKTEUR_ZENTRALE, grund=GRUND_FEHLVERSUCHE)` auf und sucht das nächste. Sonst legt sie den Schritt an und gibt die Aufgabe zurück.
  - `_ziel_erreicht` für `ueberarbeiten`: Das Feedback des Schritts ist nicht mehr offen. Dafür prüft es, ob `offenes_feedback_lesen(...)` `None` ist oder ein anderes Feedback liefert.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_laeufe.py tests/test_agent_auswahl.py tests/test_agent_schreiben.py tests/test_agent_antworten.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(laeufe): Aufgabe ueberarbeiten vor allem anderen, zwei Fehlversuche je Feedback`

---

### Task 4: Bausteine ohne eigene Transaktion

Reine Umbauten, damit Task 5 alles in einer Transaktion erledigen kann. Das Verhalten bleibt gleich.

**Files:**
- Modify:
  - `src/bewerbung/zentrale/entwuerfe.py:270` (`entwurf_einreichen`)
  - `src/bewerbung/zentrale/portal_laeufe.py:285-364` (`_schreiben`, `uebergang`)
  - `src/bewerbung/zentrale/datenbank.py:2667` (`transition_status`)
  - `src/bewerbung/zentrale/status.py`
- Test: `tests/test_zentrale_entwuerfe.py` (oder die Datei mit den `entwurf_einreichen`-Tests), `tests/test_zentrale_portal_laeufe.py`, `tests/test_zentrale_status.py`

**Interfaces:**
- Produces:
  - `entwurf_in_transaktion_einreichen(repository, application_id: str, anschreiben: str, brief: Brief, *, korpus: set[str], zahl_kontexte: set[tuple[str, str]], verboten: Iterable[str], actor: str) -> EntwurfQuittung`. Läuft in der offenen Transaktion des Aufrufers, ohne BEGIN und ohne commit. `entwurf_einreichen` wird zur Hülle mit BEGIN IMMEDIATE, commit und rollback und behält sein heutiges Verhalten, auch das Speichern des Ablehnungszählers.
  - `portal_laeufe.uebergang_in_transaktion(verbindung: sqlite3.Connection, lauf_id: str, *, von: Zustand | Collection[Zustand], nach: Zustand, akteur: str, jetzt: datetime, art: str, **felder: object) -> None`. Derselbe Rumpf wie `_schreiben`; `_schreiben` ruft ihn innerhalb von `schreibtransaktion` auf.
  - `ZentraleRepository.transition_status_in_transaktion(application_id, expected, target, actor, reason) -> ApplicationRecord`. Wie `transition_status`, aber ohne `with self.connection`. `RuntimeError`, wenn keine Transaktion offen ist.
  - `status._ALLOWED[WARTET_AUF_ABSENDEFREIGABE]` um `WARTET_AUF_UNTERLAGENFREIGABE` erweitert.

- [ ] **Step 1: Failing tests**

```python
def test_entwurf_in_transaktion_rollt_mit_dem_aufrufer_zurueck(): ...   # BEGIN; einreichen; rollback -> kein entwurf.eingereicht
def test_uebergang_in_transaktion_schreibt_ereignis_ohne_commit(): ...
def test_transition_status_in_transaktion_ohne_transaktion_runtime_error(): ...
def test_absendefreigabe_darf_zurueck_auf_unterlagenfreigabe():
    assert ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE in allowed_targets(ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE)
```

- [ ] **Step 2:** die neuen Tests ausführen. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.** Die bestehenden Funktionen rufen die neuen Kerne auf.
- [ ] **Step 4:** `py -3 -m pytest tests -q -x`. Die ganze Suite muss grün bleiben, weil sich das Verhalten der Hüllen nicht ändert.
- [ ] **Step 5: Commit** `refactor(zentrale): Entwurf, Portal-Uebergang und Status auch in fremder Transaktion`

---

### Task 5: Überarbeitung aus Feedback einreichen (vor und nach der Freigabe)

**Files:**
- Modify: `src/bewerbung/zentrale/ueberarbeitung.py`
- Test: `tests/test_zentrale_ueberarbeitung.py`

**Interfaces:**
- Consumes: Task 2, Task 4. Aus `freigaben.py`: `_ueberarbeitbare_freigabe`, `_verbrauchen`, `_geschwister_widerrufen`, `_schon_entschieden`. Aus `control/approvals.py`: `issue_live_approval` und `revoke_live_approval`.
- Produces:
  - `@dataclass(frozen=True) class Einreichung: angenommen: bool; meldungen: tuple[str, ...]; command_id: str | None`
  - `class NichtMehrOffen(Exception)`, mit Code `nicht_mehr_offen`.
  - `aus_feedback_ueberarbeiten(repository, application_id: str, anschreiben: str, brief: Brief, *, feedback_event_id: int, korpus: set[str], zahl_kontexte: set[tuple[str, str]], verboten: Iterable[str], actor: str = "hermes") -> Einreichung`
  - `feedback_ablehnen(repository, application_id: str, *, feedback_event_id: int, begruendung: str, actor: str = "hermes") -> None`. Schreibt `feedback.abgelehnt` mit `grund` = Begründung. `ValueError`, wenn sie leer ist oder länger als `MAX_BEGRUENDUNG`. `NichtMehrOffen`, wenn das Feedback nicht mehr offen ist.

Ablauf von `aus_feedback_ueberarbeiten`: alles in **einer** `schreibtransaktion`.

1. **Offen prüfen:** `offenes_feedback_lesen` muss genau `feedback_event_id` liefern. Sonst: rollback, dann in einer eigenen kleinen Transaktion `abschliessen(feedback_lesen(...), FEEDBACK_GESCHEITERT, grund="entschieden")` (Spec §7.8), dann `NichtMehrOffen`.
2. **`vor_freigabe`:** `_ueberarbeitbare_freigabe` (live revise-Freigabe, nichts entschieden, kein Kommando offen). Dann `entwurf_in_transaktion_einreichen`. Wird der Entwurf nicht angenommen: rollback und `Einreichung(False, meldungen, None)`. Wird er angenommen: `_verbrauchen(row, "revise", actor)` und `_geschwister_widerrufen(entscheidungen=("approve","reject"), grund="ueberarbeitung")`.
3. **`nach_freigabe`:** Die Schritte laufen in dieser Reihenfolge:
   - `_schon_entschieden(stage="send") is None`, sonst wie in Punkt 1.
   - Lebende send-Freigaben der Fassung widerrufen (`revoke_live_approval`, Grund `ueberarbeitung`).
   - Portal-Lauf der Fassung mit `uebergang_in_transaktion` von `PORTAL_UEBERARBEITBAR` nach `verworfen`, mit `fehler="ueberarbeitet"`, Akteur `actor` und Art `ueberarbeitet`.
   - Status mit `transition_status_in_transaktion(WARTET_AUF_ABSENDEFREIGABE → WARTET_AUF_UNTERLAGENFREIGABE, actor, "ueberarbeitung_nach_feedback")`.
   - `entwurf_in_transaktion_einreichen`. Wird der Entwurf nicht angenommen: rollback des Ganzen.
   - `issue_live_approval` mit einem documents-Binding der Fassung N (`binding_sha256` aus `artifacts` `kind='approval-binding'`, Entscheidung `revise`; Aufbau des Bindings wie die Werkstatt, `datenbank.py:~1830`). `approval.issued` schreibt `issue_live_approval` selbst (`approvals.py:114`).
   - Diese Zeile lesen und mit `_verbrauchen(row, "revise", actor)` verbrauchen.
4. **Danach:** `abschliessen(FEEDBACK_UMGESETZT, akteur=actor)`, Nutzlast mit `fassung` = N.

- [ ] **Step 1: Failing tests.** Die Runtime baut die neue Fassung mit `bot_hilfen.werkstatt_runtime` bzw. `Portal.tick`.

```python
def test_vor_freigabe_neue_fassung_mit_was_ist_neu():
    # Feedback erfassen, aus_feedback_ueberarbeiten(TEXT_ANDERS) -> angenommen, command_id;
    # Tick -> artifact_version 2, wartet_auf_unterlagenfreigabe, feedback.umgesetzt da, Feedback nicht mehr offen
def test_nach_freigabe_portal_holt_zurueck(portal):
    # _selbst_bewerben(p); Feedback; einreichen -> alter Lauf verworfen (fehler "ueberarbeitet"),
    # send-Freigaben widerrufen (Grund ueberarbeitung), status.changed Grund ueberarbeitung_nach_feedback;
    # Tick -> Fassung 2 in wartet_auf_unterlagenfreigabe; runtime hat documents.revise angenommen
def test_nach_freigabe_abgelehnter_entwurf_aendert_nichts(portal): ...   # Lauf, Freigaben, Status unveraendert
def test_mail_freigabe_waehrend_ueberarbeitung_gewinnt():                # Review Focus 1
    # Feedback vor Freigabe; Freigabe per Mail-Link (umschlag(..., "approve")); einreichen -> NichtMehrOffen,
    # feedback.gescheitert grund entschieden, kein documents.revise, Fassung 1 bleibt freigegeben
def test_selbst_abgeschickt_waehrend_ueberarbeitung(portal): ...          # NichtMehrOffen, Lauf bleibt abgeschickt
def test_worker_meldung_fuer_verworfenen_lauf_scheitert(portal):         # Review Focus 2
    # nach dem Zurueckholen: portal_laeufe.uebergang(von="selbst_bewerben", nach="abgeschickt") -> PortalLaufFehler
    # "zustand_veraltet"; pult_daten.portal_karten(...) liefert fuer die Bewerbung keine Karte
def test_feedback_ablehnen_grenzen_und_abschluss(): ...                   # leer/501 Zeichen -> ValueError; sonst feedback.abgelehnt
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_ueberarbeitung.py -q`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren** wie oben.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_ueberarbeitung.py tests/test_zentrale_freigaben.py tests/test_control_runtime.py tests/test_zentrale_portal_weg.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(zentrale): Ueberarbeitung aus Feedback, nach der Freigabe mit Zurueckholen in einer Transaktion`

---

### Task 6: Hermes-Werkzeuge zum Überarbeiten

**Files:**
- Modify: `src/bewerbung/zentrale/agent_werkzeuge.py` (`bewerbung_lesen` Z.925, `entwurf_pruefen` Z.1003, neue Werkzeuge), `src/bewerbung/zentrale/agent_dienst.py` (`WERKZEUGE`, zwei `@mcp.tool`-Blöcke wie `entwurf_vorlegen` Z.461)
- Test: `tests/test_agent_ueberarbeiten.py` (neu), `tests/test_agent_dienst.py` (13 → 15 Werkzeuge)

**Interfaces:**
- Consumes: `laeufe.offener_ueberarbeiten_schritt`, `schritt_lesen` (Task 3), `ueberarbeitung.aus_feedback_ueberarbeiten`, `feedback_ablehnen`, `NichtMehrOffen`, `offenes_feedback_lesen` (Task 2/5)
- Produces:
  - `_im_ueberarbeiten(repository, application_id: object) -> tuple[ApplicationRecord, int, Feedback] | None`. Bewerbung, Schritt und Feedback des offenen `ueberarbeiten`-Schritts, sonst `None`.
  - `bewerbung_lesen` liefert im Überarbeiten-Schritt zusätzlich `"ueberarbeitung": {"fassung", "anschreiben", "brief", "brieftext", "feedback": {"kommentar", "text"}, "pruefnotiz"}`. `brief` als dict wie bei der Eingabe von `entwurf_vorlegen`, `pruefnotiz` als gespeicherte Notiz der Fassung oder `None`. Ohne diesen Schritt gilt der heutige Weg über `_in_arbeit`.
  - `entwurf_pruefen` zählt im Überarbeiten-Schritt die Runden auf diesen Schritt.
  - `ueberarbeitung_vorlegen(repository, umgebung, *, application_id: str, anschreiben: str, brief: dict[str, object], pruefnotiz: dict[str, object]) -> dict[str, object]`. Gleiche Reihenfolge wie `entwurf_vorlegen`: Runden, `_pruefen`, Prüfnotiz, Sichten, `pruefnotiz_setzen`. Dann `aus_feedback_ueberarbeiten`. Antwort `{"vorgelegt": True, "command_id"}` oder `{"vorgelegt": False, "meldungen"}`. `NichtMehrOffen` wird zu `AgentFehler("nicht_mehr_offen", "Das Feedback ist erledigt (entschieden oder abgeschickt); nichts vorgelegt")`.
  - `feedback_nicht_umsetzbar(repository, umgebung, *, application_id: str, grund: str) -> dict[str, object]`. Antwort `{"abgelehnt": True}`. Fehler: `ungueltig` (leer oder länger als 500) und `nicht_mehr_offen`.
  - Ohne offenen `ueberarbeiten`-Schritt geben beide neuen Werkzeuge `kein_schritt`.

- [ ] **Step 1: Failing tests.** Aufbau: Feedback erfassen, `laeufe.aufgabe_holen` liefert `ueberarbeiten`. Hilfen `umgebung`/`_brief` wie in `test_agent_schreiben.py`.

```python
def test_bewerbung_lesen_zeigt_fassung_und_feedback(): ...
def test_entwurf_pruefen_zaehlt_runden_im_ueberarbeiten_schritt(): ...   # 5. Runde -> runden_erschoepft
def test_ueberarbeitung_vorlegen_reiht_revise_ein(): ...                 # schritt_beenden -> "ok"
def test_ueberarbeitung_vorlegen_mit_unbelegter_angabe_durchgefallen(): ...   # vorgelegt False, nichts gespeichert
def test_ueberarbeitung_vorlegen_ohne_schritt_kein_schritt(): ...
def test_ueberarbeitung_vorlegen_nach_entscheidung_nicht_mehr_offen(): ... # Schritt endet trotzdem "ok"
def test_feedback_nicht_umsetzbar_grenzen(): ...                          # "" und 501 Zeichen -> ungueltig
def test_werkzeuge_nur_fuer_die_bewerbung_des_schritts(): ...            # andere application_id -> kein_schritt
```

  In `test_agent_dienst.py`: `len(WERKZEUGE) == 15` und `{"ueberarbeitung_vorlegen", "feedback_nicht_umsetzbar"} <= namen`.
- [ ] **Step 2:** `py -3 -m pytest tests/test_agent_ueberarbeiten.py tests/test_agent_dienst.py -q`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.** Die Beschreibungen der Werkzeuge sind deutsch und knapp. Sie nennen, wann man welches Werkzeug nimmt.
- [ ] **Step 4:** `py -3 -m pytest tests/test_agent_ueberarbeiten.py tests/test_agent_dienst.py tests/test_agent_schreiben.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(agent): Werkzeuge ueberarbeitung_vorlegen und feedback_nicht_umsetzbar`

---

### Task 7: Autonomie – nach Feedback nie von allein

**Files:**
- Modify: `src/bewerbung/zentrale/autonomie.py` (`Stand` Z.101, `bereitschaft` Z.222)
- Test: `tests/test_zentrale_autonomie.py` (Hilfen aus `tests/autonomie_hilfen.py`)

**Interfaces:**
- Consumes: `ueberarbeitung.je_feedback` (Task 2)
- Produces: `Stand` um `"nach_feedback"` erweitert. Die Prüfung steht in `bereitschaft` direkt nach `feedback_offen` (Punkt 6) und vor `offene_fragen` (Punkt 7).

- [ ] **Step 1: Failing tests**

```python
def test_nach_gescheitertem_feedback_nicht_bereit(): ...      # Fassung N, Feedback, feedback.gescheitert -> "nach_feedback"
def test_fassung_aus_feedback_nicht_bereit(): ...             # Fassung 2 nach Ueberarbeitung -> "nach_feedback"
def test_nach_feedback_mit_offener_frage_verfaellt_nicht():
    # Fassung mit unbeantworteter Frage und Feedback in der Geschichte, Zeit + 8 Tage, Autonomie-Schritt:
    # kein autonom_ablehnen, Fassung wartet weiter
def test_ohne_feedback_wie_bisher(): ...
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_autonomie.py -q -k nach_feedback`. Erwartet: FAIL.
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_autonomie.py tests/test_zentrale_pult_daten.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(autonomie): nach Feedback gibt Felix selbst frei`

---

### Task 8: Pult-Daten – Stand der Überarbeitung und Abweichungen auf der Karte

**Files:**
- Modify: `src/bewerbung/zentrale/pult_daten.py`: `PultKarte` Z.98, `offene_bewerbungen` Z.376, `portal_karten` Z.516, zwei neue Funktionen. Sie liegen hier und nicht in `ueberarbeitung.py`, weil sie `laeufe` brauchen und `laeufe` schon `ueberarbeitung` importiert (Ringimport).
- Test: `tests/test_zentrale_pult_daten.py`, `tests/test_zentrale_pult_portal.py`, `tests/test_zentrale_pult_api.py`

**Interfaces:**
- Consumes: Task 2, 3 und 5. Den Puls liest es so, wie `laeufe.lauf_uebersicht` ihn liest (`PULS_AGENT`, `PULS_VERALTET`).
- Produces:
  - `pult_daten.ueberarbeitung_stand(repository, application_id: str) -> dict[str, object] | None`. Ein Wert der Form `{"stand": ..., "fassung": int, "seit": str, "grund": str | None}`, wobei `stand` einer von vier Werten ist:
    - `"laeuft"`: offenes Feedback und offener Schritt.
    - `"wartet"`: offenes Feedback, kein offener Schritt. `grund` ist `"hermes_pausiert"` beim Puls `pausiert`, sonst `None`. Bei fehlendem oder veraltetem Puls bleibt es `"wartet"`.
    - `"gescheitert"`: Das neueste Feedback zur aktuellen Fassung endete mit `feedback.gescheitert`. `grund` ist dessen Code. Ausnahme: Grund `entschieden` (Felix hat selbst entschieden) ergibt `None`.
    - `"abgelehnt"`: Es endete mit `feedback.abgelehnt`. `grund` ist Hermes' Begründung.
    - Sonst ist das Ergebnis `None`.
  - `pult_daten.abweichungen(repository, application_id: str, fassung: int) -> tuple[str, ...] | None`. Vorgehen:
    - `feedback.umgesetzt` mit `fassung == fassung - 1` suchen. Fehlt es, ist das Ergebnis `None`.
    - Dessen `feedback.erfasst.text` lesen. Ist es leer, ist das Ergebnis `None`.
    - Den Text mit `Entwurf.brieftext()` der Fassung vergleichen. Beide werden dafür normalisiert: CRLF→LF, Leerraum am Zeilenende weg, mehrfache Leerzeilen zu einer, Rand weg.
    - Zeilen über `aenderungen._satzzeilen(alt, neu)`, höchstens 20. Sind beide gleich, ist das Ergebnis `()`.
  - `PultKarte` bekommt am Ende `ueberarbeitung: dict[str, object] | None = None` und `abweichungen: tuple[str, ...] | None = None`.
  - `portal_karten` setzt `feedback_offen_seit` wie die Unterlagen-Karten, statt fest `None`.

- [ ] **Step 1: Failing tests**

```python
def test_karte_zeigt_wartet_und_laeuft(): ...                     # vor aufgabe_holen "wartet", danach "laeuft"
def test_karte_wartet_ohne_puls():                                # Review Focus 4
    # kein Puls / veralteter Puls: stand "wartet", grund None; offenes_feedback weiter da; bereitschaft "feedback_offen"
def test_karte_hermes_pausiert(): ...                             # Puls pausiert -> grund "hermes_pausiert"
def test_karte_gescheitert_und_abgelehnt(): ...
def test_karte_nach_felix_entscheidung_kein_gescheitert(portal): ...   # gescheitert/entschieden -> ueberarbeitung None
def test_abweichungen_nur_leerraum_leer():                         # Review Focus 5
    # Felix-Text = brieftext mit CRLF, Zeilenend-Leerzeichen, doppelten Leerzeilen -> ()
def test_abweichungen_zeigt_geaenderten_satz(): ...
def test_portal_karte_traegt_feedback_offen_seit(portal): ...
def test_pult_api_feedback_409_ueberarbeitung_laeuft(): ...       # POST zweimal -> 409 {"code": "ueberarbeitung_laeuft"} (Form wie bestehende 409)
```

- [ ] **Step 2:** die neuen Tests ausführen. Erwartet: FAIL.
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_pult_daten.py tests/test_zentrale_pult_portal.py tests/test_zentrale_pult_api.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(pult): Stand der Ueberarbeitung und Abweichungen von Felix' Text auf der Karte`

---

### Task 9: Treiber, Auftrag und Skill

**Files:**
- Modify: `deploy/bot/claw/treiber.py` (`ARTEN` Z.88, `_PFLICHTFELDER` Z.92, Z.364 `lauf_id`), `skills/bewerbung-lauf/SKILL.md` (neuer Abschnitt „Überarbeiten“)
- Create: `deploy/bot/claw/auftraege/ueberarbeiten.md`
- Test: `tests/test_claw_treiber.py`

**Interfaces:**
- Consumes: Aufgabe `{"art": "ueberarbeiten", "lauf_id": None, "schritt_id", "application_id"}` (Task 3). Werkzeuge aus Task 6.
- Produces:
  - `ARTEN == ("auswahl", "schreiben", "auswerten", "ueberarbeiten")`
  - `_PFLICHTFELDER["ueberarbeiten"] == ("schritt_id", "application_id")`

- [ ] **Step 1: Failing tests** (nach `test_arten_und_pflichtfelder` Z.270, `test_auftrag_auswerten_hat_keine_platzhalter` Z.279, `test_treiber_auswerten_ohne_lauf_id` Z.442)

```python
UEBERARBEITEN = {"art": "ueberarbeiten", "lauf_id": None, "schritt_id": 11, "application_id": "bw-1", "ziel": None}

def test_arten_und_pflichtfelder():   # erweitert
    assert treiber.ARTEN == ("auswahl", "schreiben", "auswerten", "ueberarbeiten")
    assert treiber._PFLICHTFELDER["ueberarbeiten"] == ("schritt_id", "application_id")

def test_auftrag_ueberarbeiten_nennt_bewerbung():
    text = treiber.auftrag("ueberarbeiten", UEBERARBEITEN, _AUFTRAEGE)
    assert "bw-1" in text and "{" not in text
    assert "ueberarbeitung_vorlegen" in text and "feedback_nicht_umsetzbar" in text

def test_treiber_ueberarbeiten_ohne_lauf_id(): ...   # wie auswerten: Puls/Ende ohne lauf_id
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_claw_treiber.py -q`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.** `auftraege/ueberarbeiten.md` lautet wörtlich:

```text
Überarbeite die Bewerbung {application_id} nach Felix' Feedback.
Arbeite nach dem Skill bewerbung-lauf, Abschnitt „Überarbeiten“. Lade zuerst mit skill_view die Skills bewerbung-lauf und bewerbung-durchsicht (sie sind nicht vorgeladen). Sonst nutze nur die Werkzeuge des Servers bewerbung.
Schreibe auf Deutsch in der Sie-Form, auch wenn die Anzeige englisch ist. Zahlen stehen mit demselben Wort wie im Profil.
Beende mit ueberarbeitung_vorlegen. Lässt sich das Feedback nur mit einer Angabe umsetzen, die das Profil nicht belegt, und ergibt es ohne sie keine sinnvolle Fassung, beende mit feedback_nicht_umsetzbar.
```

  Der Skill-Abschnitt „Überarbeiten“ (≤ 25 Zeilen) sagt:
  - zuerst `bewerbung_lesen` und Feedback, bisherige Fassung und Prüfnotiz lesen;
  - nur ändern, was das Feedback verlangt oder die Prüfung erzwingt;
  - einen von Felix geänderten Text wortgleich übernehmen und in `anschreiben` und `brief` zerlegen (Empfängerzeilen bis zur Leerzeile, Datum, Betreff, Anrede, Text, Gruß), dabei nur das Datum anpassen;
  - unbelegte Angaben nicht übernehmen, sondern als Frage in die Prüfnotiz;
  - mit `entwurf_pruefen` prüfen und mit `ueberarbeitung_vorlegen` bzw. `feedback_nicht_umsetzbar` beenden;
  - die Rangfolge der Regeln aus dem Skill `bewerbung-durchsicht` gilt.
- [ ] **Step 4:** `py -3 -m pytest tests/test_claw_treiber.py -q`. Erwartet: PASS, auch der Test „eine Auftragsdatei je Art“ (Z.1146).
- [ ] **Step 5: Commit** `feat(claw): Treiber und Skill fuer die Aufgabe ueberarbeiten`

---

### Task 10: sales-claw – Feedback auf der Portal-Karte und Stand der Überarbeitung

**Ort:** sales-claw, neuer Worktree vom Integrationszweig.

```bash
git -C C:/Users/User/Desktop/Sabine/sales-claw fetch origin
git -C C:/Users/User/Desktop/Sabine/sales-claw worktree add -b feat/anschreiben-feedback .worktrees/anschreiben-feedback origin/feat/stufe-1-fundament
```

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py`. Betroffen sind:
  - `_HINWEISE` (Z.159);
  - `_autonom` (Z.554);
  - `_portal_inhalt`, vor allem die Zweige `selbst_bewerben`/`bereit`/`frage_offen`/`wartet_auf_worker`/`offline`;
  - `_portal_karte` (Z.788);
  - `_karte` (Z.835-922).
- Test: `sales-mcp/tests/test_freigabe_bewerbung.py`. Hilfen: `karte`, `pkarte`, `_pkarte`, `_abschnitt`, `_form`.

**Interfaces:**
- Consumes: aus den Karten-Daten der Zentrale (Task 8):
  - `ueberarbeitung: {"stand": "wartet"|"laeuft"|"gescheitert"|"abgelehnt", "fassung", "seit", "grund"} | None`;
  - `abweichungen: list[str] | None`;
  - `feedback_offen_seit`;
  - `autonom.stand == "nach_feedback"` (Task 7).
  - 409-Codes `ueberarbeitung_laeuft` und `nicht_mehr_offen`.
- Produces: HTML. Das Feedback-Formular postet wie heute auf `{basis}/feedback` mit `kommentar` und optional `text`.

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.parametrize("zustand", ["selbst_bewerben", "bereit", "frage_offen", "wartet_auf_worker", "offline"])
def test_portal_karte_hat_feedback_formular(client, falsch, zustand):
    k = _pkarte(client, falsch, zustand=zustand)
    assert '<textarea name="kommentar"' in _form(k, "feedback")
@pytest.mark.parametrize("zustand", ["unklar", "fenster_angefragt", "im_fenster"])
def test_portal_karte_ohne_feedback_wenn_vielleicht_abgeschickt(client, falsch, zustand): ...
def test_ueberarbeitung_laeuft_zeigt_text_statt_formular(client, falsch):
    falsch.karten = [karte(fassung=2, ueberarbeitung={"stand": "laeuft", "fassung": 2, "seit": AM, "grund": None})]
    s = _abschnitt(client)
    assert "Hermes überarbeitet Fassung 2 …" in s and 'action="/freigaben/bewerbung/bw-1/feedback"' not in s
    assert "Freigeben beendet die Überarbeitung" in s
def test_ueberarbeitung_wartet_und_pausiert(client, falsch): ...   # "Hermes überarbeitet Fassung N …" plus "wartet auf Hermes" bzw. "Hermes pausiert (Kontingent)"
def test_ueberarbeitung_gescheitert_formular_wieder_da(client, falsch): ...   # "Überarbeitung gescheitert" + Formular
def test_ueberarbeitung_abgelehnt_zeigt_begruendung_maskiert(client, falsch): ...  # "Hermes kann das so nicht umsetzen: " + _e(grund)
def test_abweichungen_von_deinem_text(client, falsch): ...        # Liste maskiert; [] -> "keine"; None -> nichts
def test_autonom_nach_feedback(client, falsch): ...               # "Nach deinem Feedback – bitte selbst freigeben", normales "Nicht bewerben"
@pytest.mark.parametrize("code", ["ueberarbeitung_laeuft", "nicht_mehr_offen"])
def test_neue_ablehnungscodes_haben_hinweis(client, falsch, code): ...
def test_feedback_hinweis_nennt_hermes(client, falsch): ...       # _HINWEISE["feedback"] ohne "Durchsicht"
```

- [ ] **Step 2:** `cd sales-mcp && py -3 -m pytest tests/test_freigabe_bewerbung.py -q`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.**
  - Das Feedback-Formular aus `_karte` (Z.896-913) wird eine Funktion `_feedback_formular(ui, k, basis, nr)` und von beiden Karten genutzt.
  - Die Portal-Karte zeigt es nur in den fünf Lauf-Zuständen.
  - Ist `ueberarbeitung.stand` `wartet` oder `laeuft`, steht statt des Formulars der Stand-Text.
  - `_autonom` gibt für `nach_feedback` `('<div class="hinweis">Nach deinem Feedback – bitte selbst freigeben</div>', None)` zurück. So bleibt „Nicht bewerben“ statt „Stoppen“.
  - Neue Einträge in `_HINWEISE`:
    - `"ueberarbeitung_laeuft": ("warnung", "Hermes überarbeitet diese Fassung schon – erst die neue Fassung abwarten.")`
    - `"nicht_mehr_offen": ("warnung", "Nicht mehr möglich – schon entschieden oder abgeschickt. Seite neu laden.")`
    - `"feedback": ("hinweis", "Feedback erfasst – Hermes überarbeitet die Fassung, in ein paar Minuten liegt die neue hier.")`
- [ ] **Step 4:** `cd sales-mcp && py -3 -m pytest tests/test_freigabe_bewerbung.py -q`, dann die ganze `sales-mcp`-Suite, soweit sie lokal ohne Postgres läuft. Maßgeblich ist CI.
- [ ] **Step 5: Commit** `feat(ui): Feedback auf der Portal-Karte, Stand der Ueberarbeitung, Abweichungen`

---

### Task 11: Ausrollen (nur mit Felix' OK je Schritt)

Kein Code. Jeder Punkt beginnt erst nach Felix' ausdrücklichem OK.

- [ ] **Step 1:** bewerbung: ganze Suite grün, dann Merge nach `master` (lokal, `--no-ff`) und Push. sales-claw: PR gegen `feat/stufe-1-fundament`, CI grün, Merge.
- [ ] **Step 2:** Board-Claim in `00_Meta/002_Koordination_Live.md` setzen und pathspec-begrenzt committen. `export DOCKER_HOST=unix:///run/docker.sock`.
- [ ] **Step 3:** Sicherung auf der VM: `sichere_db.sh`, `STAND`, Image-Tags `*-vor-feedback`.
- [ ] **Step 4:** Probe-Migration 11 → 12 auf einer Kopie der frischen Sicherung, im neuen Image, ohne Netz. Vorlage ist `vm_selbst_probe.sh` aus der letzten Abnahme. Prüfen: `integrity_check`, Anzahl `lauf_schritte` gleich.
- [ ] **Step 5:** Bauen und `up -d --no-build` der Dienste, die das neue Image nutzen: `zentrale-ui`, `zentrale-tick`, `agent`, `claw`. Die Skills unter `/skills` aktualisieren. sales-claw per `bash deploy/update.sh`.
- [ ] **Step 6:** Abnahme mit BJAK zusammen mit Felix: Feedback in der Portal-Karte → Fassung 2 vor der Freigabe → Felix gibt frei und bewirbt sich von Hand.
- [ ] **Step 7:** Board-Zeile und Ledger nachtragen und den Claim schließen.
