# H1: Pult-API der Zentrale und Freigabeseite „Bewerbungen“ — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Felix sieht die Bewerbungen, die auf seine Entscheidung warten, in der sales-ui seines Ladens `sales` und kann sie dort freigeben, ablehnen oder mit Feedback zurückgeben. Die Zentrale verbucht das an genau die Fassung gebunden.

**Architecture:**
- **Zentrale:** bekommt eine Pult-API unter `/api/pult` (FastAPI-Router, Schlüssel im Kopf `X-Pult-Key`), nach dem Vertrag des Marketing-Pults.
- **Entscheidungen** laufen ohne Einmal-Token über einen neuen Operator-Weg in `freigaben.py`. Der verbraucht die passende lebendige Freigabe (approve/reject) über denselben Kern `_verbrauchen` wie der Link, sodass Runtime und Zustandsautomat unverändert bleiben.
- **sales-ui:** bekommt einen Abschnitt „Bewerbungen“ auf `/freigaben`, gebaut wie `ui_freigabe_newsletter.py`. Sie zeigt nur an und reicht weiter.
- **Feedback** wird in H1 nur als Ereignis erfasst. Umgesetzt wird es in der Übergangszeit von der Durchsicht-Sitzung (`feedback-offen`), ab H3 von Hermes.

**Tech Stack:**
- Zentrale: Python 3.11, FastAPI (Extra `ui`), SQLite, pytest (`uv run --extra ui pytest`).
- sales-claw: Python, Starlette, Postgres; Tests im Container mit `python -m pytest`.

**Spec:** `docs/superpowers/specs/2026-10-20-hermes-pruefer-design.md` (§4 Schritt 5/6, §5.3, §5.4, §9 Nachweis 1). Fahrplan: `docs/superpowers/plans/2026-10-20-hermes-pruefer-fahrplan.md`.

**Zwei Repos:**
- `C:\Users\User\Documents\Code\bewerbung`, Branch `feat/bot-hermes-pruefer`: Tasks 1–3.
- `C:\Users\User\Desktop\Vibemind_V1\vibemind-os\spaces\sales-claw`, Submodul, neuer Branch `feat/bewerbungen-freigabe` von `feat/stufe-1-fundament`: Tasks 4–5.

## Global Constraints

**Fehler und Schlüssel**
- Fehlerantworten der Pult-API sind JSON `{"detail": "<text>"}` mit diesen Codes, weil der Client des Marketing-Pults danach abbildet:
  - 401 `unauthorized`
  - 503 `misconfigured: BEWERBUNG_PULT_KEY`
  - 404 `unbekannt`
  - 409 `fassung_veraltet` | `schon_entschieden` | `wartet_auf_durchsicht` | `nicht_offen`
  - 422 Eingabefehler
- Schlüsselvergleich mit `hmac.compare_digest`. Ein leerer Schlüssel in der Zentrale bedeutet: alle Pult-Routen 503, also geschlossen.

**Daten und Protokoll**
- Die Pult-API gibt nie Freigabe-Tokens, Token-Hashes, Passwörter oder Ausnahmetexte heraus. `bindung` ist der vorhandene `binding_sha256` (`sha256:<hex>`), kein Geheimnis.
- Akteur einer Pult-Entscheidung: `sales-ui:<von>`. `<von>` muss auf `^[A-Za-z0-9_.@-]{1,60}$` passen.
- Grenzen:

  | Feld | Grenze |
  |---|---|
  | `kommentar` | 2000 Zeichen |
  | `text` (geändertes Anschreiben) | 15000 Zeichen |
  | `grund` | 500 Zeichen |
  | Liste „entschieden“ | höchstens 10 Einträge |

- Neue Ereignistypen: `feedback.erfasst`, `entscheidung.grund`.

**Zentrale**
- Keine neuen Abhängigkeiten, kein neuer `ApplicationStatus`, keine Schema-Migration in H1.

**sales-claw**
- Kein JavaScript; Seiten-CSP unverändert.
- CSRF-Token in jedem POST-Formular.
- Pfad `/freigaben/bewerbung` in `_ADMIN_BASIS_PFADE`.
- Flash-Parameter mit Präfix `bw_`.
- PDFs nur verlinkt, nie gerahmt, ausgeliefert mit `_CSP_DATEI`.
- Nie auf der VM editieren.

**Commits und Tests**
- Commits enden mit Leerzeile und `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Nie `git add -A`. In `bewerbung` nie `scripts/lebenslauf_korrektur_2026_09_30.py` stagen und `profil/` nicht anfassen.
- Zentrale: `uv run --extra ui pytest <dateien> -q`.
- sales-claw: Suite im Container mit `SALES_DB_SCHEMA=sales_test` und `python -m pytest`; nie zwei Suiten gleichzeitig (gemeinsames Testschema).

## Review Focus

1. **Veraltete Fassung:** Felix klickt Freigeben auf einer Karte, während inzwischen Fassung N+1 aktuell ist. Erwartet: 409 `fassung_veraltet`, nichts verbraucht; die Karte meldet „veraltet, Seite neu laden“. Tests in Task 1 und Task 5.
2. **Doppelklick:** Zweimal Freigeben, oder zwei Tabs mit Freigeben und Nicht bewerben. Erwartet: genau ein Kommando, der zweite Versuch 409 `schon_entschieden`. Test in Task 1.
3. **Mamas GO fehlt noch** (Übergangszeit, Freigabe-Mail zurückgehalten). Erwartet: 409 `wartet_auf_durchsicht`; die Karte zeigt den Hinweis statt des Freigeben-Formulars. Tests in Task 1 und Task 5.
4. **Zentrale nicht erreichbar oder Schlüssel falsch:** Der Abschnitt zeigt einen Hinweis, der Rest von `/freigaben` lädt. Nach einem POST mit Zeitüberschreitung kommt 504 „Ergebnis unklar – Seite neu laden“, nie eine Erfolgsmeldung. Test in Task 5.
5. **Feindlicher Text aus der Anzeige** (`<script>`, `"><img onerror>`) in Firma, Rolle, Lücke, Was-ist-neu oder Anschreiben. Erwartet: maskiert in jeder Ausgabe; PDF mit Sandbox-CSP. Test in Task 5.

---

### Task 1: Entscheidung ohne Token (Zentrale)

**Files:**
- Modify: `src/bewerbung/zentrale/freigaben.py`: gemeinsamen Wächter aus `_ueberarbeitbare_freigabe` (269–320) herauslösen, neue Funktion.
- Test: `tests/test_zentrale_freigaben.py`

**Interfaces:**
- Consumes:
  - `_verbrauchen(repository, row, decision, actor) -> CommandRecord`
  - `_lebendig_und_aktuell_sql()`
  - `control.approvals.revoke_live_approval`
  - `durchsicht.go_liegt_vor`
  - `zustellung._zuletzt_zurueckgehalten`, oder die Funktion, mit der `durchsicht.zurueckgehaltene_fassungen` das Zurückhalten feststellt
- Produces:
  - `class PultAblehnung(ApprovalError)` mit Attribut `grund: Literal["fassung_veraltet", "schon_entschieden", "wartet_auf_durchsicht", "nicht_offen"]`
  - `entscheiden_ohne_token(repository, application_id: str, *, entscheidung: Literal["approve", "reject"], artifact_version: int, binding_sha256: str, actor: str) -> CommandRecord`

**Verhalten:** eine Transaktion (`BEGIN IMMEDIATE`), Prüfreihenfolge:
1. Bewerbung fehlt → `KeyError`.
2. Status nicht `wartet_auf_unterlagenfreigabe` → `nicht_offen`.
3. `artifact_version` ≠ aktuelle Fassung, oder `binding_sha256` ≠ aktuelle Bindung → `fassung_veraltet`.
4. Für diese Fassung ist schon eine documents-Freigabe verbraucht, oder ein Kommando ist offen → `schon_entschieden`.
5. Die Freigabe-Mail dieser Fassung ist zurückgehalten, und es gibt kein GO → `wartet_auf_durchsicht`.
6. Lebendige Freigabe mit `approved_decision = entscheidung` holen, `_verbrauchen(..., actor)`.
7. Die übrigen lebendigen Geschwister mit Grund `entschieden_im_pult` widerrufen.

`ueberarbeitung_ausloesen` nutzt danach denselben Wächter; ihr Verhalten und ihre Tests bleiben unverändert.

- [ ] **Step 1: Failing tests.** Aufbau mit `bot_hilfen.bis_zur_unterlagenfreigabe`.

```python
def test_freigabe_ohne_token_verbraucht_approve_und_reiht_ein(tmp_path):
    kommando = entscheiden_ohne_token(repo, app, entscheidung="approve", artifact_version=1, binding_sha256=bindung, actor="sales-ui:felix")
    assert kommando.command_type == "documents.approve"
    assert _letztes(repo, app, "approval.consumed")["actor"] == "sales-ui:felix"
    assert _lebendige_freigaben(repo, app) == []          # revise/reject widerrufen

def test_ablehnen_reiht_archivieren_ein(tmp_path):
    assert entscheiden_ohne_token(..., entscheidung="reject", ...).command_type == "application.archive"

def test_veraltete_fassung_wird_abgewiesen(tmp_path):              # Review Focus 1
    with pytest.raises(PultAblehnung) as f: entscheiden_ohne_token(..., artifact_version=1, binding_sha256="sha256:" + "0"*64, ...)
    assert f.value.grund == "fassung_veraltet" and _offene_kommandos(repo, app) == 0

def test_zweite_entscheidung_ist_schon_entschieden(tmp_path):       # Review Focus 2
    entscheiden_ohne_token(..., entscheidung="approve", ...)
    with pytest.raises(PultAblehnung) as f: entscheiden_ohne_token(..., entscheidung="reject", ...)
    assert f.value.grund == "schon_entschieden" and _offene_kommandos(repo, app) == 1

def test_zurueckgehalten_ohne_go_wartet_auf_durchsicht(tmp_path):   # Review Focus 3
    # Prüfadresse gesetzt, Tick hält die Mail zurück, kein durchsicht-go
    with pytest.raises(PultAblehnung) as f: entscheiden_ohne_token(...)
    assert f.value.grund == "wartet_auf_durchsicht"
    durchsicht.go_erfassen(repo, app, 1, quelle="cli")
    assert entscheiden_ohne_token(...).command_type == "documents.approve"
```

- [ ] **Step 2:** `uv run pytest tests/test_zentrale_freigaben.py -q` → neue Tests rot.
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** `uv run pytest tests/test_zentrale_freigaben.py tests/test_zentrale_bedienung.py tests/test_zentrale_durchsicht.py tests/test_zentrale_freigabe_web.py -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): Entscheidung ohne Token fuer das Pult`

---

### Task 2: Pult-Daten und `feedback-offen` (Zentrale)

**Files:**
- Create: `src/bewerbung/zentrale/pult_daten.py`
- Modify: `src/bewerbung/cli.py`: Unterbefehl `feedback-offen`.
- Test: `tests/test_zentrale_pult_daten.py` (neu)

**Interfaces:**
- Consumes:
  - `abfragen` (Queue und Detail)
  - `entwuerfe.entwurf_fuer_version`
  - `durchsicht._was_neu` bzw. `aenderungen.was_ist_neu`
  - `zustellung._pruefhinweise`
  - die Job-/Ranking-Abfrage aus `durchsicht.py:485-495`
  - `durchsicht._ohne_berichtspfad`
- Produces:
  - `@dataclass(frozen=True) class PultKarte`, Felder:
    - `application_id: str`, `firma: str`, `rolle: str`, `fassung: int`, `bindung: str`
    - `score: float | None` (fit/20, eine Nachkommastelle)
    - `luecke: str | None` (Text nach „größte Lücke:“ in `rankings.reason`)
    - `anzeige_url: str | None`, `ort: str | None`, `kanal: str`
    - `pruefhinweise: tuple[str, ...]`
    - `was_neu: tuple[str, ...] | None` (`None` bei Fassung 1)
    - `anschreiben: str` (Brieftext der aktuellen Fassung)
    - `wartet_auf_durchsicht: bool`
    - `seit: str` (ISO-Zeitpunkt der Vorlage)
    - Methode `als_dict() -> dict`
  - `offene_bewerbungen(repository, *, artifact_root: Path) -> list[PultKarte]`: alle in `wartet_auf_unterlagenfreigabe` mit lebendigen documents-Freigaben der aktuellen Fassung und Bindung, älteste zuerst.
  - `@dataclass(frozen=True) class PultVerlauf`, Felder `application_id, firma, rolle, fassung, entscheidung, von, am, status`, plus `als_dict()`.
  - `entschiedene_bewerbungen(repository, *, grenze: int = 10) -> list[PultVerlauf]`: aus `approval.consumed` mit Akteur `sales-ui:*`, neueste zuerst.
  - `feedback_erfassen(repository, application_id: str, *, fassung: int, kommentar: str | None, text: str | None, von: str) -> None`
    - Mindestens eines von `kommentar` oder `text`.
    - Längen laut Global Constraints, sonst `ValueError`.
    - Status `wartet_auf_unterlagenfreigabe` und `fassung` = aktuelle Fassung, sonst `PultAblehnung` (`nicht_offen` bzw. `fassung_veraltet`).
    - Schreibt das Ereignis `feedback.erfasst` `{fassung, kommentar, text, von}` mit Akteur `sales-ui:<von>`.
  - `offenes_feedback(repository) -> list[dict]`: `feedback.erfasst`-Ereignisse, deren Fassung noch die aktuelle ist und für die noch keine Entscheidung verbucht ist.
  - CLI `bewerbung feedback-offen [--database]`: listet je Eintrag Bewerbung, Firma, Fassung, Zeit, Kommentar und „Text geändert: ja/nein“. Den vollen Text zeigt `--text <application_id>`.

- [ ] **Step 1: Failing tests**

```python
def test_offene_bewerbung_mit_allen_feldern(tmp_path):
    (karte,) = offene_bewerbungen(repo, artifact_root=artefakte)
    assert (karte.application_id, karte.fassung, karte.bindung.startswith("sha256:")) == (app, 1, True)
    assert karte.was_neu is None and karte.anschreiben and karte.wartet_auf_durchsicht is False

def test_entschiedene_erscheint_nicht_mehr_offen_aber_im_verlauf(tmp_path):
    entscheiden_ohne_token(..., actor="sales-ui:felix")
    assert offene_bewerbungen(repo, artifact_root=artefakte) == []
    assert entschiedene_bewerbungen(repo)[0].von == "felix"

def test_feedback_wird_erfasst_und_ist_offen(tmp_path):
    feedback_erfassen(repo, app, fassung=1, kommentar="weniger förmlich", text=None, von="felix")
    assert offenes_feedback(repo)[0]["kommentar"] == "weniger förmlich"

@pytest.mark.parametrize("kommentar,text", [(None, None), ("x" * 2001, None), (None, "y" * 15001)])
def test_feedback_grenzen(tmp_path, kommentar, text):
    with pytest.raises(ValueError): feedback_erfassen(repo, app, fassung=1, kommentar=kommentar, text=text, von="felix")

def test_feedback_auf_alte_fassung_ist_veraltet(tmp_path): ...   # PultAblehnung("fassung_veraltet")
```

- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren (PDF-Zugriff kommt erst in Task 3).
- [ ] **Step 4:** `uv run pytest tests/test_zentrale_pult_daten.py tests/test_zentrale_abfragen.py -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): Pult-Daten und feedback-offen`

---

### Task 3: Pult-Router, Schlüssel, Compose (Zentrale)

**Files:**
- Create: `src/bewerbung/zentrale/pult.py` (FastAPI `APIRouter`)
- Modify: `src/bewerbung/zentrale/web.py`: `create_app(database_path, *, artifact_root=None, pult_schluessel: str = "")` bindet den Router unter `/api/pult` ein.
- Modify: `src/bewerbung/cli.py`, `cmd_zentrale_start`: liest `BEWERBUNG_PULT_KEY`, entfernt die Variable danach aus `os.environ` (wie beim SMTP-Passwort) und reicht den Wert weiter.
- Modify: `deploy/bot/docker-compose.yml` (`zentrale-ui.environment` bekommt `BEWERBUNG_PULT_KEY: ${BEWERBUNG_PULT_KEY:-}`), `deploy/bot/.env.beispiel`, `tests/test_deploy_bot.py` (Erwartung für die Umgebung von zentrale-ui).
- Test: `tests/test_zentrale_pult_api.py` (neu, `TestClient`)

**Interfaces:**
- Consumes: Task 1 `entscheiden_ohne_token`, `PultAblehnung`; Task 2 `offene_bewerbungen`, `entschiedene_bewerbungen`, `feedback_erfassen`; `zustellung._anschreiben` für das PDF mit Hash-Prüfung.
- Produces (HTTP, alle mit Kopf `X-Pult-Key`):
  - `GET /api/pult/bewerbungen?status=offen|entschieden` → `{"bewerbungen": [PultKarte.als_dict() | PultVerlauf.als_dict()]}`
  - `GET /api/pult/bewerbungen/{id}/anschreiben.pdf?fassung=N` → `application/pdf`, Kopfzeilen wie `_FREIGABE_KOPFZEILEN`; 409 `fassung_veraltet`; 404.
  - `POST /api/pult/bewerbungen/{id}/freigeben` mit `{"fassung": int, "bindung": str, "von": str}` → `{"status": "freigegeben", "kommando": "<command_id>"}`
  - `POST /api/pult/bewerbungen/{id}/nicht-bewerben` mit `{"fassung", "bindung", "von", "grund"?}` → `{"status": "abgelehnt", "kommando": "<id>"}`. Mit `grund` zusätzlich das Ereignis `entscheidung.grund` `{fassung, grund, von}`.
  - `POST /api/pult/bewerbungen/{id}/feedback` mit `{"fassung", "von", "kommentar"?, "text"?}` → `{"status": "erfasst"}`
  - Abbildung der Ausnahmen:
    - `PultAblehnung.grund` → 409 `{"detail": grund}`
    - `KeyError` → 404 `unbekannt`
    - `ValueError` oder Pydantic-Fehler → 422
    - alles andere → 500 `{"detail": "fehler"}`, ohne Ausnahmetext

- [ ] **Step 1: Failing tests**

```python
def test_ohne_schluessel_konfiguriert_ist_alles_503(tmp_path):
    c = TestClient(create_app(db, artifact_root=a, pult_schluessel=""))
    r = c.get("/api/pult/bewerbungen", headers={"X-Pult-Key": "x"})
    assert r.status_code == 503 and r.json()["detail"].startswith("misconfigured")

def test_falscher_schluessel_401(tmp_path): ...

def test_liste_und_freigeben(tmp_path):
    karte = c.get("/api/pult/bewerbungen?status=offen", headers=K).json()["bewerbungen"][0]
    r = c.post(f"/api/pult/bewerbungen/{karte['application_id']}/freigeben", headers=K,
               json={"fassung": karte["fassung"], "bindung": karte["bindung"], "von": "felix"})
    assert r.status_code == 200 and r.json()["status"] == "freigegeben"

def test_doppelt_freigeben_409(tmp_path): ...                    # detail == "schon_entschieden"
def test_pdf_nur_aktuelle_fassung(tmp_path): ...                 # 200 application/pdf; fassung=0 → 409
def test_antworten_enthalten_keine_tokens(tmp_path):
    text = c.get("/api/pult/bewerbungen?status=offen", headers=K).text
    assert "token" not in text.lower() and "?t=" not in text
def test_ungueltiger_von_422(tmp_path): ...                      # von="<script>"
```

- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren. Der Herkunfts-Wächter `_NurEigeneHerkunft` lässt Server-zu-Server-Aufrufe ohne Origin passieren; das bleibt so, die Pult-Routen sichert der Schlüssel.
- [ ] **Step 4:** `uv run --extra ui pytest tests/test_zentrale_pult_api.py tests/test_zentrale_web.py tests/test_zentrale_freigabe_web.py tests/test_deploy_bot.py -q`, danach die ganze Suite `uv run --extra ui pytest -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): Pult-API unter /api/pult mit Schluessel`

---

### Task 4: Gemeinsamer Pult-Client in sales-claw

Repo `C:\Users\User\Desktop\Vibemind_V1\vibemind-os\spaces\sales-claw`. Vorher: `git switch -c feat/bewerbungen-freigabe` (von `feat/stufe-1-fundament`).

**Files:**
- Create: `sales-mcp/pult_http.py`: der HTTP-Kern aus `marketing_pult.py` (Anfrage, Kopf `X-Pult-Key` als `add_unredirected_header`, Zeitlimit, Fehlerabbildung auf `PultFehler`).
- Modify: `sales-mcp/marketing_pult.py`: ruft den Kern; Verhalten unverändert (`PultFehler` bleibt dort importierbar).
- Create: `sales-mcp/bewerbung_pult.py`: dünne Hülle mit `BEWERBUNG_PULT_URL`, `BEWERBUNG_PULT_KEY`, `ZEITLIMIT_S = 8`.
- Test: `sales-mcp/tests/test_bewerbung_pult.py` (neu). `tests/test_marketing_pult.py` bleibt unverändert grün.

**Interfaces:**
- Produces:
  - `pult_http.anfrage(basis_url: str, schluessel: str, methode: str, pfad: str, daten: dict | None = None, roh: bool = False, zeitlimit: float = 8) -> dict | tuple[bytes, str]`
  - `pult_http.PultFehler` (dieselbe Klasse, die `marketing_pult.PultFehler` re-exportiert)
  - `bewerbung_pult.eingerichtet() -> bool`
  - `bewerbung_pult.anfrage(methode, pfad, daten=None, roh=False, zeitlimit=None)`, ruft `f"{URL}/api/pult{pfad}"`

- [ ] **Step 1: Failing tests:**
  - Kopf `X-Pult-Key` gesetzt und nicht über eine Weiterleitung mitgegeben.
  - URL-Bildung mit Präfix `/api/pult`.
  - 409 `{"detail":"schon_entschieden"}` → `PultFehler("abgelehnt", "schon_entschieden")`.
  - Zeitüberschreitung → `PultFehler("nicht_erreichbar")`.
  - `eingerichtet()` ist falsch ohne URL oder ohne Schlüssel.
- [ ] **Step 2:** rot (im Container, siehe Global Constraints).
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** `python -m pytest -q tests/test_bewerbung_pult.py tests/test_marketing_pult.py tests/test_freigabe_newsletter.py` im Container → grün.
- [ ] **Step 5:** Commit `refactor(pult): gemeinsamer HTTP-Kern; feat: Bewerbungs-Pult-Client`

---

### Task 5: Abschnitt „Bewerbungen“ auf /freigaben (sales-claw)

**Files:**
- Create: `sales-mcp/ui_freigabe_bewerbung.py`
- Modify: `sales-mcp/ui.py`:
  - Import neben `ui_freigabe_newsletter` (~213).
  - Abschnitt in `inbox()` nach dem Marketing-Abschnitt (~3481).
  - Routen (~8248).
  - Menüzähler aus dem Cache (~1893).
  - `"/freigaben/bewerbung"` in `_ADMIN_BASIS_PFADE` (~557).
- Modify: `docker-compose.yml` (`sales-ui.environment`: `BEWERBUNG_PULT_URL=${BEWERBUNG_PULT_URL:-}`, `BEWERBUNG_PULT_KEY=${BEWERBUNG_PULT_KEY:-}`), `.env.example`.
- Test: `sales-mcp/tests/test_freigabe_bewerbung.py` (neu, Muster `test_freigabe_newsletter.py` mit `Falsch`-Attrappe für `bewerbung_pult.anfrage`)

**Interfaces:**
- Consumes: Task 4 `bewerbung_pult`; Pult-API aus Task 3; `ui._e`, `ui._csrf_ok`, `ui._seite`, `ui._fehlerseite` (Text vorher maskieren), `ui._ui_akteur`, `ui._gesichert_seite`, `ui.CSRF_TOKEN`, `ui._pfad_erlaubt`.
- Produces:
  - Modulvertrag wie der Newsletter: `abschnitt(ui, request) -> str` (async), `anzahl_offen(ui) -> int`, `sichtbar(ui) -> bool`, `routen(ui) -> list[Route]`.
  - Routen:
    - `POST /freigaben/bewerbung/{bid}/freigeben` (Formular: `csrf`, `fassung`, `bindung`, Häkchen `bestaetigt=ja`)
    - `POST .../nicht-bewerben` (`csrf`, `fassung`, `bindung`, `bestaetigt=ja`, `grund` optional ≤ 500)
    - `POST .../feedback` (`csrf`, `fassung`, `kommentar` ≤ 2000, `text` ≤ 15000 optional)
    - `GET /freigaben/bewerbung/{bid}/anschreiben.pdf?fassung=N` (Durchreichen mit `_CSP_DATEI`, `Content-Disposition: inline`)
    - Alle POSTs antworten mit 303 auf `/freigaben?bw_hinweis=…#bewerbungen`.
  - Zeitlimits: Lesen 3 s, Freigeben und Nicht bewerben 30 s, Feedback 8 s. Ein Lesefehler wird 60 s zwischengespeichert, wie beim Newsletter.
  - Karte, alles mit `ui._e` maskiert:
    - Firma – Rolle, „Fassung N“, Score, größte Lücke, Kanal.
    - Links: Anzeige (`rel="noopener noreferrer"`) und Anschreiben (PDF).
    - Prüfhinweise und „Was ist neu“.
    - Formulare: Freigeben; Nicht bewerben; Feedback (Kommentarfeld plus `<details>` „Anschreiben selbst ändern“ mit vorbefülltem Textfeld).
    - Bei `wartet_auf_durchsicht`: Hinweis „Wartet auf Durchsicht“ und kein Freigeben-Formular.
  - Unter den Karten: „Zuletzt entschieden“, höchstens 10 Einträge. Eine Freigabe, deren Bewerbung danach `blockiert` ist (Versand gesperrt bis H4), zeigt „Freigegeben – bitte von Hand einreichen“ mit Anzeige-Link und PDF.
  - `von` = `ui._ui_akteur(request)`, auf `^[A-Za-z0-9_.@-]{1,60}$` gebracht.
  - Fehler:
    - Pult `abgelehnt` mit `fassung_veraltet` → Hinweis „Diese Fassung ist veraltet – Seite neu laden“; mit `schon_entschieden` → „Schon entschieden“; mit `wartet_auf_durchsicht` → „Wartet auf Durchsicht“.
    - `nicht_erreichbar`/`unbekannt` nach POST → 504 `UNKLAR_TITEL`.
    - `nicht_verbunden` → 503.

- [ ] **Step 1: Failing tests** (Fixture `anmeldung` mit Rolle `freigeben`, `SALES_DB_SCHEMA=sales_test`)

```python
def test_abschnitt_zeigt_karte_maskiert(client, falsch):            # Review Focus 5
    falsch.karten = [karte(firma="<script>x</script>", rolle='"><img onerror=1>')]
    html = client.get("/freigaben").text
    assert "<script>x</script>" not in html and "&lt;script&gt;" in html

def test_freigeben_reicht_fassung_bindung_von_weiter(client, falsch):
    r = client.post(f"/freigaben/bewerbung/{BID}/freigeben", data={"csrf": ui.CSRF_TOKEN, "fassung": "1", "bindung": B, "bestaetigt": "ja"}, follow_redirects=False)
    assert r.status_code == 303 and falsch.aufrufe[-1] == ("POST", f"/bewerbungen/{BID}/freigeben", {"fassung": 1, "bindung": B, "von": "mira"})

def test_ohne_csrf_403(client): ...
def test_rolle_lesen_darf_nicht_posten(client_lesen): ...
def test_wartet_auf_durchsicht_ohne_freigeben_formular(client, falsch): ...   # Review Focus 3
def test_veraltet_wird_als_hinweis_gezeigt(client, falsch): ...               # Review Focus 1, PultFehler("abgelehnt","fassung_veraltet")
def test_api_weg_seite_bleibt(client, falsch): ...                            # Review Focus 4: Hinweis, Sales-Abschnitte da
def test_zeitueberschreitung_nach_post_ist_unklar(client, falsch): ...        # 504, kein Erfolg
def test_feedback_grenzen_und_crlf(client, falsch): ...                       # 2001 Zeichen → 422 ohne API-Aufruf
def test_pdf_mit_sandbox_csp(client, falsch): ...                             # Content-Security-Policy enthält "sandbox"
def test_unsichtbar_ohne_pult_konfiguration(client, monkeypatch): ...
```

- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren; Compose und `.env.example` ergänzen.
- [ ] **Step 4:** Im Container: `python -m pytest -q tests/test_freigabe_bewerbung.py tests/test_freigabe_newsletter.py tests/test_ui.py tests/test_seitenleiste.py`, danach die ganze Suite → grün.
- [ ] **Step 5:** Commit `feat(ui): Abschnitt Bewerbungen auf /freigaben (Bewerbungs-Pult)`

---

### Task 6: Inbetriebnahme (erst nach Felix' OK, kein neuer Code)

Voraussetzung: Fahrplan V (M4 Teil 1 läuft). Vor jeder Arbeit auf der VM ein Claim im Koordinations-Board (secondbrain-Vault, `00_Meta/002_Koordination_Live.md`, sofort committen); bei einem fremden aktiven Claim nichts anfassen, Felix fragen.

- [ ] **Step 1: Zentrale, erst ohne Schlüssel.** `bot.env` sichern, Image bauen, `zentrale-ui` neu starten (named service). `BEWERBUNG_PULT_KEY` ist noch leer. Prüfen:
  - `curl -s -o /dev/null -w "%{http_code}" -H "X-Pult-Key: x" https://…:8444/api/pult/bewerbungen` → `503` (leerer Schlüssel = Pult geschlossen).
  - `docker compose --env-file ~/bewerbung-bot/bot.env config | grep BEWERBUNG_DURCHSICHT_AKTIV` zeigt `1`, wenn `BENACHRICHTIGUNG_DURCHSICHT_AN` gesetzt ist, und einen leeren Wert, wenn nicht.
- [ ] **Step 2: Schlüssel.** Felix erzeugt einen Schlüssel und trägt ihn selbst ein: in `~/bewerbung-bot/bot.env` als `BEWERBUNG_PULT_KEY` und in `~/sales-claw/.env` als `BEWERBUNG_PULT_KEY`, zusammen mit `BEWERBUNG_PULT_URL=https://vibemind-offload-1.tail6c7d61.ts.net:8444`. Vorher erreichbar prüfen: `tailscale serve status` zeigt 8444 → 127.0.0.1:18765. Danach `zentrale-ui` neu starten. Prüfen:
  - ohne Kopf: `curl -s -o /dev/null -w "%{http_code}" https://…:8444/api/pult/bewerbungen` → `401`.
  - mit falschem Schlüssel: `curl -s -o /dev/null -w "%{http_code}" -H "X-Pult-Key: falsch" https://…:8444/api/pult/bewerbungen` → `401`.
- [ ] **Step 3: sales-claw mergen, nicht wechseln.** Der VM-Checkout steht auf `feat/stufe-1-fundament`, und dieser Zweig ist seit der Basis 4fbcba0 weitergewandert (rund 22 Commits). Darum `feat/bewerbungen-freigabe` in diesen Zweig MERGEN; den Arbeitsbaum der VM nie per switch/checkout auf einen anderen Zweig stellen.
  - Zuerst auf dem PC (oder in einem Wegwerf-Klon) `feat/bewerbungen-freigabe` in den aktuellen Stand von `feat/stufe-1-fundament` mergen.
  - Auf dem gemergten Stand im Container: `python -m pytest -q tests/test_freigabe_bewerbung.py tests/test_freigabe_newsletter.py tests/test_pult_cache.py tests/test_ui.py tests/test_seitenleiste.py` → grün.
  - Erst dann den Merge pushen und auf der VM mit `deploy/update.sh` ausrollen (es folgt dem aktuellen Branch und prüft selbst mit `smoke.sh --nur-basis`), danach `deploy/smoke.sh`. Der Smoke-Test muss grün sein.
- [ ] **Step 4: Nachweis.**
  - Felix öffnet `/freigaben` im Laden `sales`. Die heutigen offenen Bewerbungen erscheinen, mit „Wartet auf Durchsicht“, wo Mamas GO fehlt.
  - Eine Bewerbung mit GO gibt er dort frei. `bewerbung-status` zeigt den verbrauchten documents-approve mit Akteur `sales-ui:<name>`.
  - Felix öffnet das Anschreiben-PDF von der Seite aus auf seinen echten Geräten (iPhone Safari, Chrome am Desktop). Bleibt es wegen der Sandbox-CSP leer, entscheiden: `Content-Disposition: attachment` oder `sandbox` für diese eine Route weglassen.
  - Antwortzeit von `/api/pult/bewerbungen` messen, während `zentrale-tick` läuft, aus dem sales-ui-Container (der Schlüssel bleibt dort, nie in der Shell): `docker compose exec sales-ui python -c "import time, bewerbung_pult; t = time.monotonic(); bewerbung_pult.anfrage('GET', '/bewerbungen?status=offen'); print(round(time.monotonic() - t, 2))"`. Massstab: deutlich unter dem Lese-Zeitlimit der Seite von 3 s.
  - Nur Felix hat im Laden `sales` die Rolle `freigeben` (Benutzerliste der sales-ui bzw. Tabelle `benutzer` des Ladens). Wer diese Rolle hat, kann Bewerbungen freigeben.
- [ ] **Step 5:** Durchsicht-Task (`SKILL.md`) um `feedback-offen` ergänzen, mit dem Hinweis: `text` im Feedback ist der VOLLE Brief (Empfänger bis Gruß), nicht nur der Rumpf; vor `entwurf-ueberarbeiten` in Rumpf und `brief.json` trennen. Claim schließen.
