# Meilenstein 4, Teil 1: Zentrale für die Durchsicht — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Die Zentrale trägt die Durchsicht durch die Prüferin selbst. Dazu gehören:
- Überarbeiten ohne Archivieren
- Freigabe-Mail erst nach dem GO der Prüferin
- Fassung im Betreff der Freigabe-Mail
- „Was ist neu“ in der Durchsicht-Mail
- Antworten der Prüferin per IMAP als Daten
- Vorprüfung auch für Betreff, Anrede und Gruß

**Architecture:**
- **Kein neuer `ApplicationStatus`.** „Wartet auf Durchsicht“ ist ein aus Ereignissen abgeleiteter Zustand innerhalb von `wartet_auf_unterlagenfreigabe`.
  - Die Freigaben werden wie heute ausgestellt, die Mail aber zurückgehalten (`benachrichtigung.zurueckgehalten`).
  - Nach `durchsicht.go` stellt die bestehende Nachzustellung frische Tokens aus und schickt die Mail.
  - So bleiben Zustandsautomat, Runtime und Überarbeiten-Freigabe unberührt.
- **Überarbeiten** verbraucht die lebendige `documents/revise`-Freigabe als Operator, ohne Token. Danach läuft der bestehende `documents.revise`-Weg.
- **Der IMAP-Leser** schreibt nur in eine neue Tabelle `durchsicht_eingang` (Schema 6). Er löst nie Kommandos oder Freigaben aus.

**Tech Stack:** Python 3.11, SQLite, argparse-CLI (`src/bewerbung/cli.py`), pytest; Standardbibliothek `imaplib` und `email`. Keine neuen Abhängigkeiten.

**Spec:**
- `docs/superpowers/plans/2026-10-19-was-fehlt.md`, Abschnitte B2, B3, C1.
- `docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md` §16, „Aus dem ersten Betrieb“.
- Der Posteingang stand dort unter §14 „Nicht im Umfang“. Er ist mit dem Plan vom 19.10. in den Umfang genommen (Felix: „ok“).

## Global Constraints

- **Keine neuen Abhängigkeiten.** `pyproject.toml` und `uv.lock` bleiben unverändert.
- **Ereignistypen** heißen `<bereich>.<zustand>` auf Deutsch; Actors sind `operator`, `control-plane`, `agent`.
- **Nie ein Token, Passwort oder Ausnahmetext in Ereignissen, Ausgaben oder Logs.** Fehler werden als feste Codes oder Typnamen gemeldet.
- **Der Stolperdraht `_FREIGABE_LINK`** bleibt für alles, was an die Prüfadresse geht; neue Mailinhalte laufen durch `durchsicht_senden`.
- **Ein Fehler in einem Tick-Schritt bricht den Tick nicht ab.** Der neue Schritt fängt alles und meldet Anzahlen und Code (Muster `durchsicht._eine_zustellen`).
- **Neue Umgebungsvariablen** kommen an vier Stellen gleichzeitig hinzu: `Betriebsumgebung.aus_umgebung`, `deploy/bot/docker-compose.yml` (`zentrale-tick.environment`), `deploy/bot/.env.beispiel`, `tests/bot_hilfen.py:umgebungsvariablen`.
- **`SCHEMA_VERSION` 5 → 6** zieht mit: `zentrale/web.py:233-236`, `control/cli.py:254-256`, `tests/test_zentrale_schema.py` (Zeilen 24, 87-88, 179, 246, 363), `tests/test_zentrale_web.py` (653, 699-728).
- **Neue Felder in `TickBericht` und `Zustellbilanz`** kommen hinten an und haben einen Default (`tests/test_zentrale_betrieb.py` baut `TickBericht` positionell).
- **Tests:** `uv run pytest <datei>::<test> -q`; vor jedem Commit die berührten Testdateien; am Ende die ganze Suite `uv run pytest -q`.

## Review Focus

1. **Zweimal Überarbeiten in Folge**, bevor der Tick lief: Der zweite Aufruf nimmt den Entwurf an, findet aber keine lebendige Überarbeiten-Freigabe mehr. Er meldet das klar und legt kein zweites Kommando an. → Task 4
2. **GO für eine ältere Fassung** (GO für N−1, wenn N schon da ist): wird abgelehnt; die Freigabe-Mail für N bleibt zurückgehalten. → Task 5
3. **Anhang mit Pfad im Namen** (`../../x.sh`) oder über der Größengrenze: wird unter bereinigtem Namen innerhalb der Eingangswurzel abgelegt bzw. ausgelassen und vermerkt. Nie außerhalb der Wurzel. → Task 6
4. **Antwort von einer anderen Adresse als der Prüfadresse:** wird nicht gespeichert, nur gezählt. → Task 6
5. **IMAP nicht erreichbar oder zu langsam:** Der Tick läuft weiter; Freigabe- und Durchsicht-Mails gehen trotzdem raus; der Bericht nennt den Code. → Task 6

---

### Task 1: Vorprüfung liest `brief.json` (Betreff, Anrede, Gruß)

**Files:**
- Modify: `src/bewerbung/pruefung.py` (`main`, ab Zeile 212; Docstring)
- Test: `tests/test_pruefung.py`

**Interfaces:**
- Consumes: `entwuerfe.pflichtpruefung(anschreiben, brief, anzeige, *, korpus, zahl_kontexte, verboten) -> Pflichtbefund(befund, woerter, zeilen)`; `anschreiben.Brief.aus_dict(dict)`.
- Produces: keine neue API. `main([ordner])` prüft zusätzlich `<ordner>/brief.json`, falls vorhanden.

**Verhalten:**
- Liegt `brief.json` im Ordner, prüft `main` mit `pflichtpruefung`: Betreff, Anrede und Gruß auf unbelegte Zahlen, Adressblock auf verbotene Formulierungen, höchstens 450 Wörter.
- Die Ausgabe behält die Überschriften „MUSS BELEGT SEIN (n)“ und „VERBOTENE FORMULIERUNGEN (n)“; die Anleitung und der Durchsicht-Task lesen sie.
- Fehlt `brief.json` oder läuft der Zwei-Pfad-Aufruf: Verhalten wie heute.
- `entwuerfe` wird in `main` importiert, nicht oben (Importzyklus: `entwuerfe` importiert `pruefung`).

- [ ] **Step 1: Failing tests**

```python
def test_ordner_mit_brief_json_prueft_zahl_im_betreff(tmp_path, capsys, monkeypatch):
    ordner = _ordner(tmp_path, text=TEXT_GUT)            # vorhandener Helfer in test_pruefung.py
    _brief(ordner, betreff="Bewerbung als Microsoft 365 Engineer")
    assert main([str(ordner)]) == 1
    assert "365" in capsys.readouterr().out

def test_ordner_mit_brief_json_und_sauberem_betreff_besteht(tmp_path, capsys, monkeypatch):
    ordner = _ordner(tmp_path, text=TEXT_GUT)
    _brief(ordner, betreff="Bewerbung als Automation Engineer")
    assert main([str(ordner)]) == 0
    assert "MUSS BELEGT SEIN (0)" in capsys.readouterr().out

def test_kaputtes_brief_json_ist_bedienfehler(tmp_path, capsys):
    ordner = _ordner(tmp_path, text=TEXT_GUT)
    (ordner / "brief.json").write_text("{", encoding="utf-8")
    assert main([str(ordner)]) == 2
```

`_brief(ordner, **felder)` ist ein neuer Test-Helfer. Er schreibt ein gültiges brief.json (Felder wie `bot_hilfen.BRIEF`, `betreff` überschreibbar).

- [ ] **Step 2:** `uv run pytest tests/test_pruefung.py -q` → die drei neuen Tests schlagen fehl.
- [ ] **Step 3:** `main` erweitern wie oben. Ein ungültiges JSON oder ein `Brief.aus_dict`-Fehler ergibt Exit 2 mit einer Zeile auf stderr, ohne Traceback.
- [ ] **Step 4:** `uv run pytest tests/test_pruefung.py tests/test_zentrale_entwuerfe.py -q` → grün.
- [ ] **Step 5:** Commit `feat(pruefung): Vorpruefung liest brief.json wie die Zentrale`

---

### Task 2: Fassung im Betreff der Freigabe-Mail, ohne dass sie abgeschnitten wird

**Files:**
- Modify: `src/bewerbung/zentrale/benachrichtigung.py` (neue Funktion neben `BETREFF_MAXLAENGE`, Zeile 55)
- Modify: `src/bewerbung/zentrale/zustellung.py:325`, `src/bewerbung/zentrale/durchsicht.py:367`
- Test: `tests/test_zentrale_zustellung.py`, `tests/test_zentrale_durchsicht.py`

**Interfaces:**
- Produces: `benachrichtigung.betreff_mit_fassung(kopf: str, fassung: int, *, maxlaenge: int = BETREFF_MAXLAENGE) -> str`. Liefert `f"{kopf} (Fassung {fassung})"`. Ist das zu lang, wird `kopf` hinten auf `…` gekürzt, sodass das Ergebnis höchstens `maxlaenge` Zeichen hat und immer auf `(Fassung N)` endet.

- [ ] **Step 1: Failing tests**

```python
def test_freigabe_betreff_nennt_die_fassung(...):        # Aufbau wie test_zentrale_zustellung.py:474
    assert betreff == "Freigabe Unterlagen: Muster GmbH – KI-Engineer (Fassung 1)"

def test_langer_titel_behaelt_die_fassung():
    b = betreff_mit_fassung("Zur Durchsicht: " + "x" * 400, 3)
    assert b.endswith("(Fassung 3)") and len(b) <= BETREFF_MAXLAENGE and "…" in b
```

In `test_zentrale_durchsicht.py` einen bestehenden Betreff-Test um eine Rolle mit 300 Zeichen ergänzen: Der Betreff endet auf `(Fassung 1)`.

- [ ] **Step 2:** Die Tests laufen rot.
- [ ] **Step 3:** Funktion umsetzen. Beide Betreffs bauen damit; `_STUFE` und `_anzeigetext` bleiben.
- [ ] **Step 4:** `uv run pytest tests/test_zentrale_zustellung.py tests/test_zentrale_durchsicht.py tests/test_zentrale_benachrichtigung.py -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): Fassung im Betreff der Freigabe-Mail`

---

### Task 3: „Was ist neu“ und Kennung in der Durchsicht-Mail

**Files:**
- Create: `src/bewerbung/zentrale/aenderungen.py`
- Modify: `src/bewerbung/zentrale/durchsicht.py` (`durchsicht_bauen` 371-451, `_mailtext` 342-368)
- Test: `tests/test_zentrale_aenderungen.py` (neu), `tests/test_zentrale_durchsicht.py`

**Interfaces:**
- Consumes: `entwuerfe.entwurf_fuer_version(repository, application_id, artifact_version) -> Entwurf | None`; `Entwurf.anschreiben`, `Entwurf.brief` (`empfaenger`, `betreff`, `anrede`, `gruss`).
- Produces: `aenderungen.was_ist_neu(alt: Entwurf, neu: Entwurf, *, hoechstens: int = 12) -> list[str]`.
  - Erst die Briefangaben, je geändertem Feld eine Zeile: `Betreff: „alt“ → „neu“`, ebenso Anrede, Gruß, Empfänger (Zeilen mit „ / “ verbunden). Das Datum zählt nicht.
  - Dann der Text satzweise per `difflib.SequenceMatcher` über die Sätze: `– gestrichen: <Satz>` und `+ neu: <Satz>`.
  - Höchstens `hoechstens` Zeilen; sonst als letzte Zeile `… und N weitere Änderungen`.
  - Keine Änderung ergibt `["Kein Unterschied zum Text der Vorfassung."]`.
- `_mailtext(...)` bekommt `was_neu: list[str] | None` und `application_id: str`.
  - Der Rumpf bekommt nach den Kopfzeilen eine Zeile `Kennung: <application_id>`. Task 6 ordnet Antworten darüber zu.
  - Ab Fassung 2 folgt der Block `Was ist neu gegenüber Fassung N−1:` mit den Zeilen.
  - Fehlt der Entwurf der Vorfassung, steht dort `(Vergleich mit Fassung N−1 nicht verfügbar)`.
  - Bei Fassung 1 entfällt der Block.

- [ ] **Step 1: Failing tests** (`test_zentrale_aenderungen.py`, `Entwurf` direkt bauen)

```python
def test_geaenderter_betreff_und_neuer_satz():
    zeilen = was_ist_neu(_entwurf(TEXT_GUT, betreff="A"), _entwurf(TEXT_GUT + " Neuer Satz.", betreff="B"))
    assert zeilen[0] == "Betreff: „A“ → „B“"
    assert "+ neu: Neuer Satz." in zeilen

def test_gleicher_text_meldet_keinen_unterschied():
    assert was_ist_neu(_entwurf(TEXT_GUT), _entwurf(TEXT_GUT)) == ["Kein Unterschied zum Text der Vorfassung."]

def test_viele_aenderungen_werden_gekappt():
    zeilen = was_ist_neu(_entwurf(TEXT_GUT), _entwurf(TEXT_ZWEI), hoechstens=3)
    assert len(zeilen) == 3 and zeilen[-1].startswith("… und ")
```

In `test_zentrale_durchsicht.py`, nach dem Muster von `test_neuere_fassung_beendet_die_wiederholung_der_alten` (Zeile 445), aber mit `TEXT_ZWEI` als zweitem Entwurf:
- Die Durchsicht-Mail der Fassung 2 enthält `Was ist neu gegenüber Fassung 1:` und `Kennung: <id>`.
- Die Mail der Fassung 1 enthält `Kennung:`, aber nicht `Was ist neu`.

- [ ] **Step 2:** Die Tests laufen rot.
- [ ] **Step 3:** Umsetzen. `durchsicht_bauen` lädt `entwurf_fuer_version(..., artifact_version - 1)` nur für `artifact_version >= 2`. Die Sätze werden an `.`, `!`, `?` gefolgt von einem Leerzeichen getrennt. Die ZIP-Member bleiben unverändert (`DATEIEN`).
- [ ] **Step 4:** `uv run pytest tests/test_zentrale_aenderungen.py tests/test_zentrale_durchsicht.py -q` → grün.
- [ ] **Step 5:** Commit `feat(durchsicht): Was ist neu und Kennung in der Durchsicht-Mail`

---

### Task 4: `entwurf-ueberarbeiten` ohne Archivieren und Reaktivieren

**Files:**
- Modify: `src/bewerbung/zentrale/freigaben.py` (gemeinsamer Verbrauchskern aus `consume_approval`, Zeilen 151-263)
- Modify: `src/bewerbung/zentrale/bedienung.py`, `src/bewerbung/cli.py` (Parser wie `entwurf-einreichen`, Zeilen 685-701; Handler wie `cmd_entwurf_einreichen`, Zeile 347)
- Test: `tests/test_zentrale_bedienung.py`, `tests/test_zentrale_freigaben.py`

**Interfaces:**
- Consumes: `entwuerfe.entwurf_einreichen(...) -> EntwurfQuittung` (eigene Transaktion, in `wartet_auf_unterlagenfreigabe` erlaubt); `entwuerfe.neuer_entwurf_liegt_vor`; `control.approvals.revoke_live_approval(repository, approval_id, *, run_id, reason, revoked_at) -> bool` (braucht die Transaktion des Aufrufers).
- Produces:
  - `freigaben.ueberarbeitung_ausloesen(repository, application_id, *, actor: str = "operator") -> CommandRecord`. Sucht die lebendige Freigabe mit `stage='documents'`, `approved_decision='revise'` für die aktuelle `run_id`, Fassung und Bindung (dieselben Bedingungen wie in `approval_token_matches`, ohne Token). Dann in einer Transaktion:
    - verbrauchen (`decision='revise'`)
    - die lebendigen `approve`- und `reject`-Geschwister derselben Fassung widerrufen, Grund `"ueberarbeitung"`
    - `documents.revise` einreihen, Nutzlast wie in `consume_approval`
    - `approval.consumed` mit `actor` schreiben
  - Fehlerfälle:
    - keine lebendige Überarbeiten-Freigabe: `ApprovalError("Keine offene Überarbeiten-Freigabe für die aktuelle Fassung")`
    - kein neuer Entwurf: `NeuerEntwurfFehlt`
  - `consume_approval` und diese Funktion teilen sich den Kern `_verbrauchen(repository, row, decision, actor) -> CommandRecord`. Keine doppelte SQL.
  - `bedienung.ueberarbeiten(repository, application_id, anschreiben: str, brief: Brief, *, korpus, zahl_kontexte, verboten) -> Ueberarbeitung`
    - Rückgabe: `@dataclass(frozen=True) class Ueberarbeitung: angenommen: bool; grund: str; quittung: EntwurfQuittung; command_id: str | None`.
    - Reihenfolge: Status prüfen (nur `wartet_auf_unterlagenfreigabe`, sonst `BedienungsFehler` mit Hinweis auf archivieren/reaktivieren), dann `entwurf_einreichen`, dann bei Annahme `ueberarbeitung_ausloesen`.
  - CLI `bewerbung entwurf-ueberarbeiten <application_id> <anschreiben> --brief <brief.json> [--database] [--profil-verzeichnis]`.
    - Ausgabe: `angenommen, Fassung N+1 wird gebaut (Kommando <id>)` bzw. die Prüfbefunde wie bei `entwurf-einreichen`.
    - Exit-Codes: 0 angenommen, 1 Prüfung nicht bestanden, 2 Bedienfehler.

- [ ] **Step 1: Failing tests** (`test_zentrale_bedienung.py`, Aufbau mit `bot_hilfen.bis_zur_unterlagenfreigabe`)

```python
def test_ueberarbeiten_baut_die_naechste_fassung(tmp_path):
    repo, runtime, app, ergebnis = _bis_freigabe(tmp_path)   # Fassung 1, wartet_auf_unterlagenfreigabe
    alt = umschlag(ergebnis, "approve")
    u = ueberarbeiten(repo, app, TEXT_ZWEI, BRIEF, korpus=KORPUS, zahl_kontexte=ZAHL_KONTEXTE, verboten=VERBOTEN)
    assert u.angenommen and u.command_id
    assert not approval_token_matches(repo, alt.approval_id, alt.token)
    tick(runtime)                                         # documents.revise
    assert _status(repo, app) == ("wartet_auf_unterlagenfreigabe", 2)
    assert _letztes(repo, app, "approval.consumed")["actor"] == "operator"

def test_abgelehnter_entwurf_aendert_nichts(tmp_path):
    u = ueberarbeiten(repo, app, TEXT_ERFUNDEN, BRIEF, ...)
    assert not u.angenommen and u.command_id is None and _status(repo, app) == ("wartet_auf_unterlagenfreigabe", 1)

def test_zweimal_hintereinander_legt_kein_zweites_kommando_an(tmp_path):   # Review Focus 1
    ueberarbeiten(repo, app, TEXT_ZWEI, BRIEF, ...)
    with pytest.raises(ApprovalError):
        ueberarbeiten(repo, app, TEXT_ZWEI + " Noch ein Satz.", BRIEF, ...)
    assert _offene_kommandos(repo, app) == 1

def test_archivierte_bewerbung_verweist_auf_reaktivieren(tmp_path):
    with pytest.raises(BedienungsFehler, match="reaktivieren"):
        ueberarbeiten(repo, app_archiviert, TEXT_ZWEI, BRIEF, ...)
```

Neue Test-Helfer in `test_zentrale_bedienung.py`:
- `_bis_freigabe(tmp_path) -> (repo, runtime, application_id, TickResult)` umschließt `bot_hilfen.bis_zur_unterlagenfreigabe` und `werkstatt_runtime`.
- `_status(repo, app) -> (status, artifact_version)`
- `_letztes(repo, app, event_type) -> dict` (Spalten des Ereignisses, darunter `actor`)
- `_offene_kommandos(repo, app) -> int`

Dazu ein CLI-Test nach dem Muster der `_cli_einreichen`-Tests in `test_zentrale_entwuerfe.py`: Exit 0, die Ausgabe enthält `Fassung 2`.

In `test_zentrale_freigaben.py`: `consume_approval` verhält sich nach dem Umbau auf `_verbrauchen` unverändert (die vorhandenen Tests bleiben grün, keiner wird angepasst).

- [ ] **Step 2:** Die Tests laufen rot.
- [ ] **Step 3:** Umsetzen.
- [ ] **Step 4:** `uv run pytest tests/test_zentrale_bedienung.py tests/test_zentrale_freigaben.py tests/test_zentrale_entwuerfe.py tests/test_zentrale_freigabe_web.py -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): entwurf-ueberarbeiten ohne Archivieren und Reaktivieren`

---

### Task 5: Freigabe-Mail erst nach dem GO der Prüferin

**Files:**
- Modify: `src/bewerbung/zentrale/durchsicht.py` (neue Funktionen; `faellige_durchsichten`, Zeile 544)
- Modify: `src/bewerbung/zentrale/zustellung.py` (`zustellen_mit_bilanz` 425; `_neu_ausstellen_in_transaktion`; `Zustellbilanz` 416)
- Modify: `src/bewerbung/zentrale/betrieb.py` (`tick_und_zustellen` 210; `TickBericht` 175)
- Modify: `src/bewerbung/cli.py` (neuer Unterbefehl)
- Test: `tests/test_zentrale_durchsicht.py`, `tests/test_zentrale_zustellung.py`, `tests/test_zentrale_betrieb.py`

**Interfaces:**
- Produces:
  - Konstanten `durchsicht.GO = "durchsicht.go"` und `zustellung.ZURUECKGEHALTEN = "benachrichtigung.zurueckgehalten"`.
  - `durchsicht.go_erfassen(repository, application_id, artifact_version: int, *, quelle: str, actor: str = "operator") -> bool`.
    - Schreibt `durchsicht.go` mit Nutzlast `{"artifact_version": N, "quelle": quelle}`.
    - Verlangt `wartet_auf_unterlagenfreigabe` und `N == applications.artifact_version`; sonst `ValueError` mit Grund (Review Focus 2).
    - Ein zweites GO für dieselbe Fassung schreibt nichts und gibt `False` zurück.
  - `durchsicht.go_liegt_vor(repository, application_id, artifact_version) -> bool`.
  - `zustellen_mit_bilanz(..., zurueckhalten: Callable[[str, int], bool] | None = None)`.
    - Ein Paket der Stufe `documents`, für das `zurueckhalten(application_id, version)` wahr ist, wird nicht gesendet.
    - Stattdessen entsteht das Ereignis `ZURUECKGEHALTEN` mit `{"stage": "documents", "artifact_version": N}`.
  - `Zustellbilanz.zurueckgehalten: int = 0` und `TickBericht.zurueckgehalten: int = 0`.
  - In `tick_und_zustellen`: `zurueckhalten = lambda a, v: not go_liegt_vor(repository, a, v)` nur, wenn `benachrichtiger.durchsicht_an` gesetzt ist; sonst `None` (Verhalten wie heute).
  - Nachzustellung: Ist für die aktuelle Fassung das letzte Zustellereignis der Stufe `documents` `ZURUECKGEHALTEN`, dann gilt:
    - fällig sofort, ohne Backoff, wenn `go_liegt_vor`
    - sonst nie fällig
  - `faellige_durchsichten`: Als „angefragt“ zählt außer `benachrichtigung.zugestellt` jetzt auch `ZURUECKGEHALTEN` (Stufe `documents`).
  - CLI `bewerbung durchsicht-go <application_id> --fassung N [--database]`.
    - Ausgabe `GO für Fassung N erfasst` bzw. `GO lag schon vor`.
    - Exit 2 mit Grund bei falscher Fassung oder falschem Zustand.

- [ ] **Step 1: Failing tests** (Aufbau mit `_aufbauen` und `_ticken` aus `test_zentrale_durchsicht.py`, Prüfadresse gesetzt)

```python
def test_ohne_go_geht_nur_die_durchsicht_raus(tmp_path, monkeypatch):
    bericht = _ticken(aufbau)
    assert _mails_an(aufbau, PRUEFADRESSE) and not _mails_an(aufbau, FELIX)
    assert bericht.zurueckgehalten == 1

def test_nach_go_kommt_die_freigabe_mail_mit_frischem_link(tmp_path, monkeypatch):
    _ticken(aufbau); go_erfassen(repo, app, 1, quelle="operator")
    _ticken(aufbau)
    (mail,) = _mails_an(aufbau, FELIX)
    assert "(Fassung 1)" in mail["Subject"]
    assert approval_token_matches(repo, *_link_aus(mail))    # die Tokens der Mail gelten

def test_go_fuer_alte_fassung_wird_abgelehnt(tmp_path, monkeypatch):   # Review Focus 2
    # Fassung 2 über ueberarbeiten() aus Task 4 herstellen
    with pytest.raises(ValueError):
        go_erfassen(repo, app, 1, quelle="operator")
    _ticken(aufbau)
    assert not _mails_an(aufbau, FELIX, fassung=2)

def test_ohne_pruefadresse_wie_bisher(tmp_path, monkeypatch):
    # durchsicht_an=None → die Freigabe-Mail geht sofort, kein ZURUECKGEHALTEN-Ereignis

def test_zweites_go_schreibt_nichts(tmp_path, monkeypatch):
    assert go_erfassen(repo, app, 1, quelle="operator") is True
    assert go_erfassen(repo, app, 1, quelle="operator") is False
```

Neue Test-Helfer und Anpassungen:
- `_link_aus(mail) -> (approval_id, token)` liest den „Freigeben“-Link aus dem Rumpf.
- `_mails_an(aufbau, an, *, fassung=None)` bekommt den optionalen Filter `fassung`; er filtert auf `(Fassung N)` im Betreff.
- `zurueckhalten` wird an **beide** `zustellen_mit_bilanz`-Aufrufe in `tick_und_zustellen` übergeben (neue und nachgestellte Freigaben).
- In `test_zentrale_betrieb.py` bleibt der positionelle `TickBericht("idle", 0, 0, 0, 0, 0)` gültig.

- [ ] **Step 2:** Die Tests laufen rot.
- [ ] **Step 3:** Umsetzen. Der Re-Issue-Weg (`_neu_ausstellen_in_transaktion`) widerruft wie heute die alten Tokens (`neu_zugestellt`) und stellt neue aus. Die beim Rendern ausgestellten, nie versandten Tokens verfallen damit.
- [ ] **Step 4:** `uv run pytest tests/test_zentrale_durchsicht.py tests/test_zentrale_zustellung.py tests/test_zentrale_betrieb.py tests/test_zentrale_e2e.py -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): Freigabe-Mail erst nach dem GO der Pruferin`

---

### Task 6: IMAP-Eingang für Antworten der Prüferin (Schema 6)

**Files:**
- Create: `src/bewerbung/zentrale/eingang.py`
- Modify: `src/bewerbung/zentrale/schema.py` (`SCHEMA_VERSION = 6`, `_initialize_v6` nach dem Muster von `_initialize_v5`, Zeile 244), alle gepinnten Versionsstellen (Global Constraints)
- Modify: `src/bewerbung/zentrale/betrieb.py` (`Betriebsumgebung`, `tick_und_zustellen`, `schleife`, `TickBericht.eingang: int = 0`), `src/bewerbung/zentrale/herzschlag.py` (falls das Zeitbudget es verlangt), `src/bewerbung/cli.py` (Unterbefehl), `deploy/bot/docker-compose.yml`, `deploy/bot/.env.beispiel`, `tests/bot_hilfen.py`
- Test: `tests/test_zentrale_eingang.py` (neu), `tests/test_zentrale_schema.py`, `tests/test_zentrale_betrieb.py`

**Interfaces:**
- **Tabelle `durchsicht_eingang`:**
  - `eingang_id INTEGER PRIMARY KEY AUTOINCREMENT`
  - `message_id TEXT NOT NULL UNIQUE`
  - `empfangen_am TEXT NOT NULL`, `absender TEXT NOT NULL`, `betreff TEXT NOT NULL`, `text TEXT NOT NULL` (höchstens 50 000 Zeichen)
  - `authentifiziert INTEGER NOT NULL` (1, wenn `Authentication-Results` von Gmail `dkim=pass` oder `spf=pass` meldet)
  - `application_id TEXT NULL REFERENCES applications(application_id)`, `artifact_version INTEGER NULL`
  - `zuordnung TEXT NOT NULL` (`'kennung'` oder `'keine'`)
  - `anhaenge_json TEXT NOT NULL` (Liste von `{name, sha256, bytes, pfad}` bzw. `{name, ausgelassen: "zu_gross"}`)
  - `eingelesen_am TEXT NOT NULL`, `ausgewertet_am TEXT NULL` (für den späteren Agenten)
- **Umgebung:**
  - `BEWERBUNG_EINGANG` (Pfad, z. B. `/daten/eingang`, außerhalb von `BEWERBUNG_ARTIFACTS`), optional; leer = Eingang aus.
  - `Betriebsumgebung.eingang: Path | None = None`.
  - IMAP nutzt `smtp_benutzer` und `smtp_passwort` (dasselbe Gmail-Konto, App-Passwort) und den Server `imap.gmail.com:993`.
- **Produces:**
  - `eingang.postfach_lesen(repository, *, benutzer: str, passwort: str, pruefadresse: str, eingang_root: Path, jetzt: datetime, verbinden: Callable[[], IMAP4_SSL] | None = None) -> EingangBericht`
    - Rückgabe: `EingangBericht(neu: int, fremd: int, doppelt: int, code: str)`; `code` ist `"ok"`, `"aus"` oder ein Fehlertyp-Name.
    - Postfach `INBOX` mit `select(readonly=True)`; Suche `FROM "<pruefadresse>" SINCE <jetzt − 14 Tage>`; Abruf mit `BODY.PEEK[]`; Parser `email.policy.default`.
    - Speichert nur Nachrichten, deren `From`-Adresse (Kleinschreibung) gleich der Prüfadresse ist (Review Focus 4). Eine bekannte `Message-ID` zählt als `doppelt`.
    - Zuordnung über `Kennung: (bw-[a-z]{2}-[0-9a-f]{16})` im Text (auch zitiert) und eine existierende Bewerbung → `'kennung'`; Fassung aus `\(Fassung (\d+)\)` im Betreff, sonst `NULL`. Alles andere ist `'keine'`.
    - Fängt jede Ausnahme und gibt den Typnamen als `code` zurück; nie Ausnahmetexte (Review Focus 5).
  - `eingang.anhang_ablegen(eingang_root: Path, eingang_id: int, name: str, daten: bytes, *, max_bytes: int = 15 * 1024 * 1024) -> dict`.
    - Ablage unter `eingang_root / str(eingang_id) / f"{sha256[:16]}_{bereinigt}"`.
    - `bereinigt` folgt dem Muster `werkstatt._SICHERE_KOMPONENTE` (Zeile 113), höchstens 80 Zeichen.
    - Prüft mit `resolve()`, dass der Pfad unter der Wurzel liegt; Dateirechte 0o600 (Review Focus 3).
  - **Aufruf und Drosselung:**
    - `@dataclass class EingangAufruf: benutzer: str; passwort: str = field(repr=False); pruefadresse: str; eingang_root: Path; letzter_abruf: datetime | None = None; verbinden: Callable[[], IMAP4_SSL] | None = None`
    - Veränderlich: `tick_und_zustellen` setzt `letzter_abruf` nach jedem Versuch.
    - `schleife` baut das Objekt einmal aus `Betriebsumgebung`, wenn `eingang` und `durchsicht_an` gesetzt sind, sonst `None`.
    - `tick_und_zustellen(..., eingang: EingangAufruf | None = None)` liest höchstens alle `EINGANG_ALLE = timedelta(minutes=5)`, nach den Durchsichten.
    - `_ticken` in den Tests bekommt den Parameter `eingang` und reicht ihn durch.
  - `IMAP_TIMEOUT_S = 20.0`. `test_herzschlag_grenze_deckt_pause_und_libreoffice` addiert ihn ins Budget; reicht `HOECHSTALTER_S` dann nicht mehr, steigt er auf die nächste Zehnerstelle über der neuen Summe.
  - CLI `bewerbung durchsicht-eingang [--neu] [--database]`: listet je Eintrag `eingang_id`, Datum, Zuordnung (Bewerbung und Fassung oder `keine`), Betreff, Anhänge, `authentifiziert`. `--neu` zeigt nur Einträge mit `ausgewertet_am IS NULL`. Der Rumpf erscheint nur mit `--text <eingang_id>`.

- [ ] **Step 1: Failing tests** (`test_zentrale_eingang.py`, mit `FakeIMAP`, das echte Mails als Bytes liefert; Muster `email.message.EmailMessage` aus `tests/test_package.py`)

```python
def test_antwort_mit_kennung_wird_zugeordnet(tmp_path):
    bericht = postfach_lesen(repo, ..., verbinden=lambda: FakeIMAP([_mail(PRUEF, "Re: Zur Durchsicht: X – Y (Fassung 2)", f"passt\n> Kennung: {app}")]))
    (zeile,) = _eingang(repo)
    assert (bericht.neu, zeile["application_id"], zeile["artifact_version"], zeile["zuordnung"]) == (1, app, 2, "kennung")

def test_fremder_absender_wird_nicht_gespeichert(tmp_path):        # Review Focus 4
    assert postfach_lesen(..., FakeIMAP([_mail("x@evil.example", "Re: …", "GO")])).fremd == 1 and _eingang(repo) == []

def test_gleiche_message_id_nur_einmal(tmp_path):
    zweimal = FakeIMAP([m, m]); assert postfach_lesen(..., zweimal).doppelt == 1

def test_anhang_mit_pfad_im_namen_bleibt_in_der_wurzel(tmp_path):  # Review Focus 3
    eintrag = anhang_ablegen(tmp_path / "eingang", 1, "../../x.sh", b"#!")
    assert Path(eintrag["pfad"]).resolve().is_relative_to((tmp_path / "eingang").resolve())

def test_zu_grosser_anhang_wird_ausgelassen(tmp_path):
    assert anhang_ablegen(root, 1, "a.pdf", b"x" * 20, max_bytes=10) == {"name": "a.pdf", "ausgelassen": "zu_gross"}

def test_imap_fehler_bricht_den_tick_nicht_ab(tmp_path, monkeypatch):  # Review Focus 5
    bericht = _ticken(aufbau, eingang=_aufruf(verbinden=_wirft(TimeoutError)))
    assert bericht.code != "fehler" and _mails_an(aufbau, PRUEFADRESSE)

def test_leser_loest_nie_ein_kommando_aus(tmp_path):
    vorher = _kommandos(repo); postfach_lesen(..., FakeIMAP([_mail(PRUEF, "GO", f"Kennung: {app}")]))
    assert _kommandos(repo) == vorher and not go_liegt_vor(repo, app, 1)
```

In `test_zentrale_schema.py`: Version 6, Tabelle `durchsicht_eingang` vorhanden, eine v5-Datenbank wird verlustfrei auf 6 gehoben.

- [ ] **Step 2:** Die Tests laufen rot.
- [ ] **Step 3:** Umsetzen, einschließlich der vier Stellen für `BEWERBUNG_EINGANG` und des Healthchecks auf Version 6.
- [ ] **Step 4:** `uv run pytest tests/test_zentrale_eingang.py tests/test_zentrale_schema.py tests/test_zentrale_betrieb.py tests/test_zentrale_web.py -q` → grün, dann die ganze Suite `uv run pytest -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): IMAP-Eingang fuer Antworten der Pruferin (Schema 6)`

---

### Task 7: Auf der VM in Betrieb nehmen

Kein neuer Code. Ablauf mit Nachweis; vorher Claim in `00_Meta/002_Koordination_Live.md` im secondbrain-Vault (committen).

- [ ] **Step 1: Vorab prüfen.**
  - Gmail: IMAP in den Einstellungen aktiv (Felix). Gilt das vorhandene App-Passwort auch für IMAP? (Abgelehnt meldet die Tick-Zeile `eingang_code: "anmeldung"`.)
  - Erreichbarkeit aus dem Container: `ssh offload-vm "docker exec bewerbung-zentrale-tick python -c \"import socket;socket.create_connection(('imap.gmail.com',993),5);print('ok')\""` → `ok`.
  - Kein weiterer tickender Prozess ohne `BENACHRICHTIGUNG_DURCHSICHT_AN` (Final-Review M2): Das GO-Tor hängt an der Umgebung jedes Ticks. Nachweis: auf der VM tickt nur `bewerbung-zentrale-tick`; der OpenFang-Dispatcher ist aus oder hat die Variable gesetzt. Sonst gehen neue Fassungen ohne GO an Felix.
  - `tests/test_zentrale_eingang.py` unter Linux laufen lassen (im Image oder auf der VM): Die POSIX-Tests (Symlink als Ordner, Dateirechte 0o600/0o700) sind unter Windows übersprungen. Nachweis: grün, ohne `skipped`.
- [ ] **Step 2: Sichern.** `ssh offload-vm "~/bewerbung-bot/sichere_db.sh"`. Dann `bot.env` um `BEWERBUNG_EINGANG=/daten/eingang` ergänzen (Sicherung `bot.env.vor-m4-…` vorher).
- [ ] **Step 3: Bauen und starten.**
  - Image `bewerbung-bot/zentrale:m4` aus dem Branch-Stand bauen (wie `bau-zentrale.log`).
  - `docker compose -p bewerbung-bot … up -d zentrale-ui zentrale-tick`. Kein `--remove-orphans`, kein `prune`.
  - Nachweis: `/healthz` meldet Schema 6.
- [ ] **Step 4: Nachweis am laufenden System.**
  1. Für eine laufende Bewerbung `durchsicht-go APP --fassung N` → Felix bekommt die Freigabe-Mail mit `(Fassung N)` im Betreff.
  2. Eine Antwort der Prüferin erscheint in `durchsicht-eingang` mit `zuordnung=kennung`.
  3. `entwurf-ueberarbeiten` für eine Bewerbung mit Textwunsch → die Durchsicht-Mail der neuen Fassung zeigt „Was ist neu“.
  4. Die echte `Authentication-Results`-Zeile einer Antwort der Prüferin ansehen (Gmail „Original anzeigen“; oberste Zeile von `mx.google.com`, auch Gmails Escaping im `spf`-Kommentar) und bestätigen, dass `durchsicht-eingang` für diese Antwort `authentifiziert: ja` meldet (`authentifiziert=1`). Steht dort `nein`, Ausrichtung (DMARC/DKIM auf ihre Domain) klären, bevor das Flag als Echtheitssignal gilt.
  5. `bewerbung durchsicht-offen` listet die zurückgehaltenen Freigabe-Mails (Fassung, seit wann, Stand der Durchsicht-Mail); nach dem GO aus Punkt 1 fehlt diese Bewerbung dort.
- [ ] **Step 5: Ablauf umstellen.**
  - `~/.claude/scheduled-tasks/bewerbung-durchsicht-mama/SKILL.md`: GO über `durchsicht-go`, Textwünsche über `entwurf-ueberarbeiten` statt archivieren und reaktivieren, Antworten zusätzlich aus `durchsicht-eingang` (`--neu`; ausgewertete Einträge mit `--erledigt <eingang_id>` markieren, sonst liest jeder Lauf alte Textwünsche erneut).
  - `werkzeuge/einreichen.sh` und die Anleitung entsprechend nachziehen. In die Anleitung (Betriebshinweise):
    - Nur `INBOX` wird gelesen (Final-Review M3): Felix archiviert, verschiebt oder löscht Antworten der Prüferin nicht innerhalb von 5 Minuten nach Eingang (der Eingang liest höchstens alle 5 Minuten), und er sieht regelmäßig in den Spam-Ordner — was dort oder außerhalb der INBOX liegt, erscheint nie in `durchsicht-eingang`.
    - Zurückgehaltene Freigabe-Mails mit `bewerbung durchsicht-offen` prüfen. Steht dort „endgültig gescheitert (Grund)“, sieht die Prüferin die Fassung nicht: Unterlagen prüfen und `durchsicht-senden`, oder ohne Durchsicht `durchsicht-go`. Die Tick-Zeile meldet das einmal als `durchsicht_endgueltig`.
    - Runbook gescheitertes `documents.revise`: Danach hängt die Fassung — Überarbeiten-Freigabe verbraucht, Geschwister widerrufen; Nachzustellung, `entwurf-ueberarbeiten` und `durchsicht-go` verweigern. Ausweg: `bewerbung-archivieren APP --grund …`, dann `bewerbung-reaktivieren APP` und den Entwurf neu einreichen.
  - Claim schließen.
