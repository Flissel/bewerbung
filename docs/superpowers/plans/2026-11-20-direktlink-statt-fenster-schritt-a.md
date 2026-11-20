# Direktlink statt Fenster, Schritt A – Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Felix bewirbt sich bei Portal-Bewerbungen selbst, mit einem Klick direkt im echten Bewerbungsformular. Die Karte zeigt Direktlink, PDF und Feldtabelle, oder den Grund, warum es keine gibt. Kein Fenster, kein Warten ohne Grund.

**Architecture:** Der Portal-Worker liest nur noch. Er lädt die Anzeige und sucht das Formular wie bisher unter der geschlossenen Sperre. Dabei merkt er sich die Formular-Adresse samt Art (`formular`/`system`/`link`) und meldet Feldtabelle, Fragen, Hindernis und Adresse. Er füllt nichts, macht kein Bild und liest auch bei Not-Aus weiter. Die Zentrale prüft die Adresse und speichert sie (Schema 13). Sie führt alte Fenster-Läufe im Tick zurück und lässt bei Not-Aus ein `send.approve` an den Portal-Weg durch. Der Karte liefert sie Adresse, Grund, Lebenszeichen und „Deine Angaben“. Die Fenster-Routen antworten 410, und die sales-claw-Karte zeigt den Direktlink statt der Fenster-Knöpfe. Der übrige Fenster-Code bleibt unerreichbar stehen und geht in Schritt B.

**Tech Stack:** Python 3.12, pydantic v2, SQLite (Schema 13), FastAPI (Pult), Playwright sync (Worker), pytest. Container: Debian slim mit Xvfb und Chromium. sales-claw: Starlette-UI in `sales-mcp`, pytest mit Postgres-Fixtures.

**Spec:** `docs/superpowers/specs/2026-11-19-direktlink-statt-fenster-design.md` (Felix-OK 20.11.2026). Umfang: §4–§8, §10–§12. §9 (Schritt B) bekommt einen eigenen Plan. Nichts hier darf Schritt B verbauen: Was Schritt B löscht, bleibt hier unerreichbar stehen, statt umgebaut zu werden.

**Orte:**
- bewerbung: Worktree `C:/Users/User/Documents/Code/bewerbung/.worktrees/direktlink`, Zweig `feat/direktlink-statt-fenster` (Basis master 6789a3f).
- sales-claw: eigener Worktree (Task 10).
- Zeilenangaben beziehen sich auf eb7450b.

## Global Constraints

**Bot und Sperre**
- Der Bot liest nur. Im Vorbereiten gibt es kein `_fuellen`, kein `fuelle_seite`, kein `fill`/`set_input_files`/`select_option`, keinen Klick auf Formularelemente und kein Bild.
- Er klickt nie Absenden und setzt nie das AGB-Häkchen. Er umgeht kein CAPTCHA, keine Anmeldung und keine Bot-Falle. Cookie-Banner lehnt er nur ab (`cookie_sparsam`, unverändert).
- Die Sperre bleibt im Vorbereiten zu (nur GET/HEAD/OPTIONS) und wird nie mehr geöffnet.
- Kein LinkedIn, StepStone, Indeed: Eine Formular-Adresse auf `VERBOTENE_HOSTS` wird verworfen.

**Logs und Inhalte**
- Logs nennen Lauf-IDs, Codes und Hosts. Nie Feldwerte, Antworten oder Query-Strings; eine Formular-Adresse erscheint im Log nur als Host.
- Nichts über Felix erfinden. Fixtures nutzen nur Werte, die die Tests schon nutzen (`Felix`, `felix@example.org`, `STANDARDWERTE` der Fixture, Beispiel-Firmen).
- BJAK wird nur nachgebaut (eigene kleine Seite mit derselben Link-Form), nie kopiert.

**Not-Aus**
- Not-Aus stoppt alles, was etwas abschickt (Mail-Versand). Er stoppt nicht das Lesen und nicht das Verbuchen von „Habe ich selbst abgeschickt“.
- Ist das Ziel eines `send.approve` unklar, gilt es als Mail und bleibt stehen.

**Was bis Schritt B stehen bleibt**
- Fenster-Routen antworten 410 mit `{"detail": "fenster_entfernt"}`.
- Neue Meldungen mit Fenster-Arten schreibt der Worker nicht mehr. Die Literal-Werte, `bild` und `rest_nach_freigabe` bleiben in `MeldungV1` lesbar.
- `PORTAL_FENSTER_SCHLUESSEL` wird nicht mehr gelesen. Die Variable, das Netz `bewerbung-fenster`, `fenster-netz-anlegen.sh` und `fenster_auth.py` bleiben bis Schritt B.
- Schreibzugriffe der Zentrale laufen wie bisher unter `BEGIN IMMEDIATE`, Zustandswechsel über `uebergang` mit erwartetem Zustand. Ein Lauf hält die anderen nie auf.

**Feste Texte (wörtlich)**
- „Zum Bewerbungsformular ↗“, „Bewerbungslink der Anzeige ↗ (host)“, „Anzeige ↗“, „Bewerbung als PDF“
- „Bot liest das Formular …“, „Bot läuft nicht (seit …)“, „Der Bot schickt hier nichts ab.“
- „Habe ich selbst abgeschickt“, „Nicht bewerben“, „Deine Angaben“
- „Gibst du jetzt frei, gilt Fassung N. Hermes' neue Fassung wird dann verworfen.“, „Hermes überarbeitet Fassung N …“

**Git**
- `profil/` nie committen, `scripts/lebenslauf_korrektur_2026_09_30.py` nie stagen, `.superpowers/` nie mit `-f` adden. Keine Geheimnisse in Dateien, Configs oder Commits. Nie `--no-verify`.
- Commits sind conventional. Jede Nachricht endet mit dem Absatz `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (eigenes `-m`).
- Nur die Dateien des Tasks stagen (`git add <pfade>`, nie `-A`).

**Tests**
- Unter Windows `py -3 -m pytest`.
- Die ganze Suite läuft einmal vor Task 11.

**Entscheidungen beim Planen** (wo die Spec dem Bauenden etwas überlässt, §13, oder schweigt):
1. **Suche der Adresse:** Die Formular-Adresse wird im Bot-Browser unter der Sperre gesucht (§13, Empfehlung). Der Sprung geht per `seite.goto(kandidat, wait_until="commit")`. Die Adresse ist `seite.url` nach allen Weiterleitungen, auch wenn die Seite danach nicht rendert. Scheitert der Sprung vor dem Commit (Netzfehler), gibt es keine Adresse.
2. **Bewerbungslinks** (§13): Zusätzlich zählen der Ankertitel (`title`), ein Ankertext, der genau „Apply“ oder „Bewerben“ ist, und Pfade auf `/apply`. Bekannte Systeme gelten nur per exaktem Host oder Subdomain, nicht mehr per Teilstring. `jobs.ashbyhq.com` kommt neu dazu.
3. **Zweite Spalte für die Art:** Die Art wird als `formular_adresse_art` mitgespeichert, denn §6 nennt nur eine Spalte, §4 braucht aber die Art. Die Zentrale stuft `system` ohne bekanntes System auf `link` herab. Ein `link` auf dem Host der Anzeige wird verworfen.
4. **Query und Fragment:** Der Query bleibt in der gespeicherten Adresse, das Fragment fällt weg. Geloggt wird nur der Host. Die Prüfung ist strenger als `_nur_https` von `formular_url` (§5): Sie verlangt einen Host und verbietet Nutzer, Passwort und Leerraum.
5. **Standardwerte aus dem Auftrag:** Die Standardwerte für „Deine Angaben“ kommen aus dem `auftrag.json` des Laufs (`AuftragV1.standardwerte`), denn `zentrale-ui` hat kein Profil. Fehlt der Auftrag, fehlen nur die Standardwerte.
6. **„Deine Angaben“:** Sie stehen nur in `selbst_bewerben` (§4). Die Quellen sind `standardwert`, `antwort` und `pruefnotiz`. Von den Prüfnotiz-Antworten gilt je Fragetext nur die neueste.
7. **Lebenszeichen:** `wartet_auf_worker` bekommt kein eigenes „liest gerade“, das Lebenszeichen reicht (§13). Die Grenze sind 10 min wie `WORKER_WEG_GRENZE`. Die Konstante steht in `pult_daten` ein zweites Mal, und ein Test hält beide gleich: `pult_daten` darf `portal_weg` nicht importieren (Kreis `portal_weg → versand → betrieb → autonomie → pult_daten`).
8. **Grund-Texte** (§13): Die Zentrale liefert einen Code (`grund`), den Wortlaut legt sales-claw fest (Tabelle in Task 10).
9. **Alte Befehle:** `oeffnen` und `selbst_oeffnen` werden zu `abgelehnt` mit `fenster_entfernt`. `fuellen` wird wie heute zu `sitzung_ende` mit `keine_sitzung` (§5, „bzw.“).
10. **Neustart:** Nach einem Neustart öffnet der Worker kein Fenster neu (`_nach_dem_start`). Statt „neu füllen“ meldet er `sitzung_ende` mit `browser_absturz`.
11. **Altläufe:** Ein neuer Schritt `_fenster_altlaeufe` läuft in jedem Tick vor den Meldungen.
    - `fenster_angefragt` geht auf `bereit`, wenn eine Feldtabelle da ist, sonst auf `selbst_bewerben`.
    - `im_fenster` geht immer auf `unklar`, auch im Selbst-Fenster vor dem Ausfüllen (§14).
    - Die Ereignisart ist `fenster_entfernt`, ein `fehler` wird nicht gesetzt.
    - `_fenster_zeitgrenze` und `_fenster_ohne_worker` bleiben unverändert; sie finden nichts mehr (Schritt B).
12. **Frühe Ablehnung:** Kommt `abgelehnt` mit `fenster_entfernt`, solange der Lauf noch `fenster_angefragt` ist, gilt dieselbe Zielregel wie in 11.
13. **Not-Aus-Tor:** Ein `send.approve` geht nur durch, wenn der Tick mit `portal` läuft und `portal_weg.versand_ans_portal` wahr ist. Das sind dieselben Bedingungen, unter denen `portal_bindung` eine Bindung liefert. Jede Ausnahme gilt als Mail.
14. **Fenster-Routen ohne Eingaben:** Die Pult-Routen `fenster`, `fenster-selbst`, `fuellen`, `GET /portal/fenster` und `bild.png` nehmen keinen Rumpf und keine Abfrage mehr an, sonst käme 422 statt 410. Der Schlüssel wird weiter vorher geprüft.
15. **Ausgang:** „Habe ich selbst abgeschickt“ geht aus `bereit`, `selbst_bewerben` und `unklar`. „Ist nicht raus“ geht wie heute nur aus `unklar`.
16. **Karten-Vertrag:** Er wächst nur. Neue Schlüssel sind `formular_adresse`, `formular_adresse_art`, `selbst_grund`, `grund`, `worker` und `angaben`. Die alten Fenster-Schlüssel bleiben bis Schritt B.
17. **sales-claw:**
    - Die Relay-Routen antworten 410; der WebSocket wird vor dem Annehmen geschlossen.
    - `bild.png` der sales-ui antwortet 410, ohne die Zentrale zu fragen.
    - „Originalseite ↗“ entfällt, weil es doppelt zur Anzeige ist.
    - Der Not-Aus-Hinweis der Portal-Karte entfällt, er galt dem Fenster.
    - „Am PC erledigen“ und die Liste „Am PC“ bleiben.
18. **Entrypoint:** Er startet nur noch Xvfb und den Worker. Er entfernt `PORTAL_FENSTER_SCHLUESSEL` aus der Umgebung (`unset`) und bricht ohne ihn nicht mehr ab.
19. **Healthcheck:** Er läuft über ein kleines Modul, `python -m bewerbung.portal.gesund`. Das Lebenszeichen darf höchstens 5 min alt sein (Ruling R11), Uhrenversatz zählt wie in `_worker_lebt` in beide Richtungen.
20. **Fenster-Tests:** Tests, deren Code ab Schritt A unerreichbar ist, werden gelöscht, nicht übersprungen. Das sind Fenster-Sitzungen im Worker, die fünf Pult-Routen, das Relay und die Fenster-Knöpfe. Tests später Meldungen alter Sitzungen bleiben und werden über `altzustand` aufgesetzt (Task 5).

## Review Focus

1. **Der Bewerbungslink leitet auf einen verbotenen Host (etwa einen LinkedIn-Login) oder auf http weiter.** Erwartet: Es wird keine Adresse gespeichert, die Karte zeigt nur „Anzeige ↗“, und der Log nennt nur Host und Code. → Tests in Task 1 und Task 6.
2. **Die Adresse trägt einen Query-String (utm, Sitzungskennung).** Erwartet: Sie wird mit Query gespeichert und maskiert verlinkt. Kein Logeintrag in Worker oder Zentrale enthält den Query. → Tests in Task 3 und Task 6.
3. **Not-Aus bei gemischter Schlange.** Steht ein Portal-`send.approve` vorn und ein Mail-`send.approve` dahinter, geht das Portal-Kommando durch, dann hält die Schlange am Mail-Kommando. Steht die Mail vorn, geht nichts. → Test in Task 7.
4. **Das Lebenszeichen fehlt, ist unlesbar oder liegt mehr als 10 min in der Zukunft (Uhrenversatz).** Erwartet: `worker.laeuft` ist False, die Karte sagt „Bot läuft nicht“, und sie bricht nie. → Tests in Task 8 und Task 10.
5. **Der Auftragsordner ist beim Ausrollen nicht beschreibbar.** Erwartet: Ein Altlauf bleibt in `fenster_angefragt`/`im_fenster`, bis `beenden` geschrieben ist; ohne Befehl gibt es keinen Übergang. Der Tick endet ohne Ausnahme, und der nächste holt nach. → Test in Task 6.

---

### Task 1: Protokoll und Bewerbungslinks – Formular-Adresse, Art, Auftrag lesen

**Repo:** bewerbung

**Files:**
- Modify: `src/bewerbung/portal/protokoll.py`:
  - `MeldungV1` (Z.121-147);
  - neue Funktionen nach `lebenszeichen_lesen` (Z.388).
- Modify: `src/bewerbung/portal/aufloesen.py`:
  - `_BEKANNTE_HOSTS` (Z.52-62);
  - `_kandidaten` (Z.114-125).
- Test: `tests/test_portal_protokoll.py`, `tests/test_portal_aufloesen.py`

**Interfaces:**
- Produces (protokoll):
  - `FundArt = Literal["formular", "system", "link"]`
  - `formular_adresse_pruefen(url: object) -> str | None` gibt die Adresse ohne Fragment zurück, der Query bleibt. Bedingungen: `str`, Schema `https`, mit Host, ohne Nutzer und Passwort, ohne Leer- und Steuerzeichen, höchstens 2000 Zeichen. Sonst None.
  - `MeldungV1` bekommt `formular_adresse: str | None = None` und `formular_adresse_art: FundArt | None = None`. Die Modellprüfung verlangt:
    - beide Felder oder keins;
    - nur bei `art in ("vorbereitet", "selbst_bewerben")`;
    - `formular_adresse == formular_adresse_pruefen(formular_adresse)`.
  - `auftrag_lesen(wurzel: Path, lauf_id: str) -> AuftragV1 | None` liest genau `<wurzel>/<lauf_id>/auftrag.json` (über `_lauf_ordner`, `_lies(…, AUFTRAG_MAX)`, `_parse`). Fehlt die Datei, ist sie ein Symlink, zu groß, ungültig oder trägt einen fremden `lauf_id`, gibt es None. Wirft nie.
- Produces (aufloesen):
  - `bekanntes_system(url: str) -> bool` ist wahr, wenn der Host ein Eintrag aus `_BEKANNTE_HOSTS` ist oder eine Subdomain davon (`host == h or host.endswith("." + h)`). Groß- und Kleinschreibung zählen nicht.
  - `_BEKANNTE_HOSTS` bekommt `"jobs.ashbyhq.com"` dazu.
  - `_kandidaten(html, url)` ordnet so:
    1. Text oder `title` passt auf `_BEWERBUNGSTEXT`;
    2. der Text ist genau „apply“ oder „bewerben“ (Leerraum und Schreibung egal), oder der Pfad endet auf `/apply` bzw. `/apply/`;
    3. `bekanntes_system(ziel)`.
    
    Ohne Doppelte, nur http(s).

- [ ] **Step 1: Failing tests**

```python
# tests/test_portal_protokoll.py
ADRESSE = "https://jobs.ashbyhq.com/beispiel/1234/application?utm_source=jobs.beispiel.de"
AM = datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)

@pytest.mark.parametrize(("roh", "erwartet"), [
    (ADRESSE + "#oben", ADRESSE),
    (ADRESSE, ADRESSE),
    ("http://jobs.example/apply", None),
    ("https://nutzer:pw@jobs.example/apply", None),
    ("https:///ohne-host", None),
    ("https://jobs.example/a b", None),
    ("https://jobs.example/" + "x" * 2000, None),
    (None, None),
    (42, None),
])
def test_formular_adresse_pruefen(roh, erwartet):
    assert formular_adresse_pruefen(roh) == erwartet

def test_meldung_formular_adresse_nur_mit_art_und_nur_beim_lesen():
    basis = dict(schema_version="1", lauf_id=LAUF, nr=1, am=AM)
    MeldungV1(**basis, art="vorbereitet", formular_adresse=ADRESSE, formular_adresse_art="system")
    MeldungV1(**basis, art="selbst_bewerben", formular_adresse=ADRESSE, formular_adresse_art="link")
    for falsch in (
        dict(art="vorbereitet", formular_adresse=ADRESSE),
        dict(art="vorbereitet", formular_adresse_art="formular"),
        dict(art="offline", formular_adresse=ADRESSE, formular_adresse_art="link"),
        dict(art="vorbereitet", formular_adresse="http://x.example/a", formular_adresse_art="link"),
        dict(art="vorbereitet", formular_adresse=ADRESSE + "#f", formular_adresse_art="link"),
        dict(art="vorbereitet", formular_adresse=ADRESSE, formular_adresse_art="fenster"),
    ):
        with pytest.raises(ValidationError):
            MeldungV1(**basis, **falsch)

def test_auftrag_lesen_genau_ein_lauf(tmp_path): ...
    # auftrag_schreiben -> auftrag_lesen gleich; anderer lauf_id -> None; Ordner fehlt -> None

def test_auftrag_lesen_kaputt_symlink_fremd_ist_none(tmp_path): ...
    # auftrag.json als Symlink / kein JSON / lauf_id im Inhalt != Ordner -> None, nie eine Ausnahme
```

```python
# tests/test_portal_aufloesen.py
@pytest.mark.parametrize(("url", "erwartet"), [
    ("https://jobs.ashbyhq.com/beispiel/1/application", True),
    ("https://firma.softgarden.io/job/1", True),
    ("https://JOBS.LEVER.CO/x", True),
    ("https://andere.example/?weiter=jobs.lever.co", False),
    ("https://jobs.lever.co.andere.example/", False),
    ("https://jobs.example/apply", False),
])
def test_bekanntes_system(url, erwartet):
    assert bekanntes_system(url) is erwartet

def test_kandidat_ueber_den_titel_des_links():
    html = '<a href="/stelle/42/apply" title="Apply for Data Engineer"><button>›</button></a>'
    assert _kandidaten(html, "https://jobs.beispiel.de/stelle/42") == ["https://jobs.beispiel.de/stelle/42/apply"]

def test_kandidat_apply_als_text_und_als_pfad(): ...
    # <a href="/x">Apply</a> und <a href="/stelle/7/apply">Mehr</a> -> beide, nach den Text-Treffern

def test_kandidaten_reihenfolge_ohne_doppelte(): ...
    # Text-Treffer vor Apply/Pfad vor bekanntem Host; derselbe Link zweimal -> einmal

def test_bekannter_host_nur_als_host_nicht_im_query():
    html = '<a href="https://x.example/?r=jobs.lever.co">Mehr</a>'
    assert _kandidaten(html, "https://x.example/") == []
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_portal_protokoll.py tests/test_portal_aufloesen.py -q`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.**
  - Den Titel liefert `sources/_html.extract_links` nicht. Dafür kommt ein privater `_LinkMitTitel(HTMLParser)` in `aufloesen.py`; `sources/_html.py` (auch von `careers.py` genutzt) bleibt unverändert.
  - Die httpx-`finde_formular` in `aufloesen.py` nutzt dieselben `_kandidaten`.
- [ ] **Step 4:** `py -3 -m pytest tests/test_portal_protokoll.py tests/test_portal_aufloesen.py tests/test_portal_portale.py -q`. Erwartet: PASS, auch die bestehenden Tests.
- [ ] **Step 5: Commit** `feat(portal): Formular-Adresse im Protokoll, Bewerbungslinks mit Titel und /apply`

---

### Task 2: `portale.formular_finden` – Formular-Adresse im Bot-Browser

**Repo:** bewerbung

**Files:**
- Modify: `src/bewerbung/portal/portale.py` (`finde_formular` Z.204-218)
- Create: `tests/chromium_hilfen.py` (`_browser_pfade` aus `tests/test_portal_absenden_chromium.py` Z.58-79 zieht hierher als `browser_pfade()`; die alte Datei importiert es)
- Create: `tests/test_portal_formular_adresse_chromium.py`
- Test: `tests/test_portal_portale.py` (Fake `_Seite` Z.164)

**Interfaces:**
- Consumes: `_ist_formular`, `_kandidaten`, `bekanntes_system` (aufloesen); `FundArt`, `formular_adresse_pruefen` (protokoll, Task 1).
- Produces:
  - `@dataclass(frozen=True) class Fundstelle` mit drei Feldern:
    - `formular: str | None = None` ist die Seite mit erkanntem Formular; dort werden die Felder gelesen.
    - `adresse: str | None = None` und `art: FundArt | None = None` sind, was Felix bekommt.
  - `formular_finden(seite: Any, start_url: str, *, laden_ms: int = 90_000) -> Fundstelle`
  - `finde_formular(seite, start_url) -> str | None` bleibt als `formular_finden(seite, start_url).formular`. Nur der Fenster-Code nutzt es noch (Schritt B).

Den Ablauf legen die Tests nicht ganz fest:

```
vorher = seite.url or start_url
wenn _ist_formular(seite.content()):
    a = formular_adresse_pruefen(vorher)
    -> Fundstelle(vorher, a, "formular" wenn a sonst None)
kandidaten = _kandidaten(html, vorher); keine -> Fundstelle()
seite.goto(kandidaten[0], wait_until="commit", timeout=laden_ms)
    Ausnahme: Browser tot -> weiterwerfen, sonst -> Fundstelle()
seite.wait_for_load_state("load", timeout=laden_ms)
    Ausnahme: Browser tot -> weiterwerfen, sonst egal
ziel = seite.url; formular = _ist_formular(seite.content())
art = "formular" wenn formular, "system" wenn bekanntes_system(ziel),
      "link" wenn Host(ziel) != Host(vorher), sonst None
a = formular_adresse_pruefen(ziel)
-> Fundstelle(ziel wenn formular sonst None, a wenn art und a, art wenn a)
```

„Browser tot“ heißt: In der `__cause__`-Kette steckt eine Ausnahme der Klasse `TargetClosedError`, wie bei `Worker._browser_weg`, nur ohne die Absturz-Marke.

- [ ] **Step 1: Failing tests.** Der Fake `_Seite` bekommt drei Erweiterungen:
  - `weiterleitungen: dict[str, str] = {}`: `goto` setzt `url` aufs Ziel.
  - `goto(url, **optionen)` hängt die Adresse an `besucht` und die Optionen an `optionen`.
  - `wait_for_load_state(*a, **k)` tut nichts; `fehler_beim_goto: Exception | None` wird bei `goto` geworfen.

```python
ANZEIGE = "https://jobs.beispiel.de/stelle/42"
APPLY = ANZEIGE + "/apply"
ASHBY = "https://jobs.ashbyhq.com/beispiel/1234/application?utm_source=jobs.beispiel.de"
APPLY_LINK = '<a href="/stelle/42/apply" title="Apply for Data Engineer"><button>›</button></a>'

def test_formular_auf_der_anzeige(): ...
    # Fundstelle(ANZEIGE, ANZEIGE, "formular"), besucht == []

def test_weiterleitung_auf_bekanntes_system_ohne_formular():          # BJAK-Form, §12
    seite = _Seite({ANZEIGE: APPLY_LINK, ASHBY: '<div id="root"></div>'}, ANZEIGE,
                   weiterleitungen={APPLY: ASHBY})
    assert formular_finden(seite, ANZEIGE) == Fundstelle(formular=None, adresse=ASHBY, art="system")
    assert seite.besucht == [APPLY]
    assert seite.optionen == [{"wait_until": "commit", "timeout": 90_000}]

def test_weiterleitung_auf_formular_ist_art_formular(): ...
    # Ziel traegt _FORMULAR -> Fundstelle(ZIEL, ZIEL, "formular")
def test_fremder_host_ohne_formular_ist_link(): ...
    # Ziel https://karriere.firma.example/jobs/9 -> art "link", formular None
def test_gleicher_host_ohne_formular_ohne_adresse(): ...
    # Ziel auf jobs.beispiel.de ohne Formular -> Fundstelle()
def test_http_ziel_ohne_adresse(): ...
    # http-Ziel auf bekanntem System -> adresse None, art None
def test_sprung_scheitert_ohne_adresse_browser_tot_wirft(): ...
    # RuntimeError -> Fundstelle(); TargetClosedError -> pytest.raises
```

```python
# tests/test_portal_formular_adresse_chromium.py: echtes Chromium, Seiten nur ueber page.route,
# alles andere abort. Ohne Playwright/Chromium uebersprungen, mit Grund (browser_pfade).
def test_anzeige_mit_apply_302_auf_ashby(seite):                      # Abnahme §12
    # Routen: ANZEIGE -> 200, kleine eigene Seite mit APPLY_LINK;
    #         APPLY -> route.fulfill(status=302, headers={"location": ASHBY});
    #         https://jobs.ashbyhq.com/** -> 200 '<div id="root"></div>' (rendert nichts)
    seite.goto(ANZEIGE)
    assert formular_finden(seite, ANZEIGE, laden_ms=5_000) == Fundstelle(None, ASHBY, "system")
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_portal_portale.py tests/test_portal_formular_adresse_chromium.py -q`. Erwartet: FAIL.
- [ ] **Step 3:** Implementieren wie oben. Die bestehenden drei `finde_formular`-Tests bleiben unverändert grün.
- [ ] **Step 4:** `py -3 -m pytest tests/test_portal_portale.py tests/test_portal_formular_adresse_chromium.py tests/test_portal_absenden_chromium.py -q`. Erwartet: PASS; die Chromium-Tests laufen oder werden mit Grund übersprungen.
- [ ] **Step 5: Commit** `feat(portal): formular_finden merkt sich die Formular-Adresse nach Weiterleitungen`

---

### Task 3: Worker liest nur – auch bei Not-Aus, alte Fensterbefehle abgelehnt

**Repo:** bewerbung

**Files:**
- Modify: `src/bewerbung/portal/worker.py`:
  - `schritt` (Z.455-466);
  - `_ohne_sitzung` (Z.550-608);
  - `_nach_dem_start` (Z.610-665);
  - `vorbereiten` (Z.671-695);
  - `_vorbereiten_auf` (Z.697-725);
  - `_zum_formular` (Z.1617-1625);
  - `_fuellen` (Z.1632-1669; der Planteil zieht heraus);
  - Modul-Docstring (Not-Aus, Vorbereiten).
- Test: `tests/test_portal_worker.py`

**Interfaces:**
- Consumes: `formular_finden`, `Fundstelle` (Task 2); `MeldungV1.formular_adresse`/`formular_adresse_art` (Task 1).
- Produces:
  - `Worker._formular_suchen(seite, auftrag) -> tuple[Fundstelle, dict[str, Any]]` lädt die Seite (`_zur_seite`) und ruft dann `formular_finden(seite, auftrag.formular_url, laden_ms=LADEN_MS)`. Bei einem Ladefehler gibt es `(Fundstelle(), fehler)`.
  - `Worker._zum_formular` bleibt mit der Rückgabe `(adresse | None, fehler)`, gebaut auf `_formular_suchen` (Fenster-Code, Schritt B).
  - `Worker._plan(seite, auftrag, art, *, antworten) -> tuple[Plan, Hindernis, list[Feld]]` ist der heutige erste Teil von `_fuellen`: Felder lesen, zuordnen, `plane(...)`. `_fuellen` ruft ihn auf.
  - `Worker._vorbereiten_auf(seite, auftrag) -> tuple[str, dict[str, Any]]` hat kein Bild mehr. Die Meldungen:
    - Ladefehler aus `_OFFLINE`: `offline`, ohne Adresse.
    - anderer Ladefehler: `selbst_bewerben` mit `fehler`, ohne Adresse.
    - kein Formular: `selbst_bewerben` mit `fehler="formular_nicht_gefunden"` und `hindernis` aus `_felder`, dazu die Adresse, falls `Fundstelle.adresse` gesetzt ist.
    - Formular: `vorbereitet` mit `hindernis`, `feldtabelle` (höchstens 200), `fragen` (höchstens 20) und der Adresse.
  - Der Worker loggt je Lauf `"Worker: Lauf %s, Formular-Adresse auf %s (%s)"` mit Host und Art, nie die Adresse.

- [ ] **Step 1: Failing tests.** Die Fakes bekommen zwei Erweiterungen:
  - `Welt.weiterleitungen: dict[str, str]` und `Welt.seiten: dict[str, str]` (HTML je Adresse, sonst `html`).
  - `FakeSeite.goto` geht jede Station als GET durch die Sperre (`kontext.anfrage`) und setzt `url` aufs Ziel. `content()` liefert `seiten.get(self.url, html)`.

```python
def test_vorbereiten_liest_nur(u):        # ersetzt test_vorbereiten_meldet_feldtabelle_und_fragen_ohne_absenden, §12
    u.auftrag()
    w = u.worker()
    w.schritt()
    [(meldung, nr, bild)] = u.meldungen_von()
    assert (meldung.art, nr, meldung.bild, bild) == ("vorbereitet", 1, False, None)
    assert (meldung.formular_adresse, meldung.formular_adresse_art) == (URL, "formular")
    zeilen = {z.feld: (z.wert, z.quelle) for z in meldung.feldtabelle}
    assert zeilen["Vorname"] == ("Felix", "profil")
    assert zeilen["Lebenslauf"] == ("Felix_Baumann_Bewerbung.pdf", "datei")
    assert [(f.frage_id, f.art) for f in meldung.fragen] == [(GEHALT_FRAGE, "gehalt")]
    aufrufe = u.welt.aufrufe
    assert not any(a[0] in ("fill", "dateien", "auswahl", "seitenklick", "bild", "mitte") for a in aufrufe)
    assert [a for a in aufrufe if a[0] == "klick"] == [("klick", "Alle ablehnen")]
    assert ("warten", 5000) not in aufrufe
    assert w.sperre.offen is False and len(u.kontext.routen) == 1
    assert all(s.geschlossen for s in u.kontext.seiten)

def test_vorbereiten_bjak_form_meldet_ashby_ohne_formular(u, caplog):   # §12, Review Focus 2
    u.welt.html = APPLY_LINK                    # wie in Task 2: href "/stelle/42/apply"
                                                # URL_APPLY = f"https://{HOST}/stelle/42/apply"
    u.welt.eintraege = []
    u.welt.weiterleitungen = {URL_APPLY: ASHBY}
    u.welt.seiten = {ASHBY: '<div id="root"></div>'}
    u.auftrag()
    u.worker().schritt()
    [(m, _, _)] = u.meldungen_von()
    assert (m.art, m.fehler) == ("selbst_bewerben", "formular_nicht_gefunden")
    assert (m.formular_adresse, m.formular_adresse_art) == (ASHBY, "system")
    assert not any(a[0] in ("fill", "dateien", "auswahl", "seitenklick") for a in u.welt.aufrufe)
    assert "jobs.ashbyhq.com" in caplog.text
    assert "utm_source" not in caplog.text and "/application" not in caplog.text

def test_vorbereiten_ladefehler_ohne_adresse(u): ...
    # 404 -> offline ohne Adresse
    # laden_fehler (kein DNS) -> selbst_bewerben laden_fehlgeschlagen ohne Adresse

def test_not_aus_haelt_das_lesen_nicht_an(u):                            # §12
    not_aus_spiegeln(u.auftraege, True)
    u.auftrag()
    u.worker().schritt()
    assert u.arten() == ["vorbereitet"]

@pytest.mark.parametrize("art", ["oeffnen", "selbst_oeffnen"])
def test_alter_fensterbefehl_wird_abgelehnt_ohne_browser(u, art):
    u.auftrag()
    w = u.worker()
    w.schritt()
    vorher = sum(a[0] == "goto" for a in u.welt.aufrufe)
    u.befehl(LAUF_A, 1, art, antworten={GEHALT_FRAGE: "60000"})
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("abgelehnt", "fenster_entfernt")
    assert sum(a[0] == "goto" for a in u.welt.aufrufe) == vorher and w._sitzung is None
    w.schritt()
    assert u.arten() == ["vorbereitet", "abgelehnt"]                     # erledigt, nicht wiederholt

def test_alter_fuellbefehl_ist_sitzung_ende_keine_sitzung(u): ...
def test_beenden_ohne_sitzung_wie_bisher(u): ...                         # sitzung_ende beendet

def test_neustart_nach_fenster_oeffnet_nicht_neu(u): ...
    # Stand vor dem Ausrollen: befehl-1 oeffnen, Meldungen vorbereitet (1) und im_fenster (2)
    # per meldung_schreiben, zustand.json mit letzter_befehl=1, naechste_meldung=3, ohne erfolg
    # -> neuer Worker, schritt(): sitzung_ende browser_absturz, kein goto
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_portal_worker.py -q -k "liest_nur or bjak or ladefehler or not_aus or fensterbefehl or fuellbefehl or beenden_ohne or neustart_nach"`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.**
  - `schritt`: Ist der Not-Aus gesetzt und eine Sitzung offen, `beenden("not_aus")`; danach geht es normal weiter (`_ohne_sitzung`).
  - `_ohne_sitzung`: `oeffnen` und `selbst_oeffnen` werden mit `_melden(lauf, "abgelehnt", fehler="fenster_entfernt")` und `_befehl_erledigt` beantwortet; Log mit Lauf und Befehlsart. Die Liste `oeffnen` und der `_wieder`-Block entfallen.
  - `_nach_dem_start` gibt nichts mehr zurück; der Zweig „neu füllen“ meldet `sitzung_ende` mit `browser_absturz`.
  - `vorbereiten` schickt kein Bild mehr. `rest_nach_freigabe` wird nicht mehr gesetzt.
  - Fenster-Tests in `tests/test_portal_worker.py` werden gelöscht (Entscheidung 20). Das sind alle Tests, die eine Sitzung über `oeffnen`, `selbst_oeffnen` oder `fuellen` öffnen, samt den Helfern `_im_fenster`, `_zum_oeffnen`, `_felix_schickt_ab`, `_klickt_beim_fuellen` und `_beenden_ist_unklar`.
  - `test_vorbereiten_403_mit_formular_fuellt_trotzdem` heißt nun `…_liest_trotzdem`.
- [ ] **Step 4:** `py -3 -m pytest tests/test_portal_worker.py tests/test_portal_portale.py tests/test_portal_sperre.py tests/test_portal_dienst.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(portal): Worker liest das Formular nur, meldet die Formular-Adresse, liest auch bei Not-Aus`

---

### Task 4: Schema 13 – Formular-Adresse in `portal_laeufe`

**Repo:** bewerbung

**Files:**
- Modify: `src/bewerbung/zentrale/schema.py`:
  - `SCHEMA_VERSION` (Z.6);
  - Dispatcher (Z.437-445);
  - neu `_MIGRATION_13_SPALTEN` und `_initialize_v13`, nach dem Muster `_initialize_v11` (Z.617-650).
- Modify: `src/bewerbung/zentrale/portal_laeufe.py`: `_SPALTEN` (Z.64), `_SETZBAR` (Z.70), `PortalLauf` (Z.104), `_aus_zeile` (Z.165).
- Test: `tests/test_zentrale_schema.py` (Z.95-96, 1611, 1633, 1713), `tests/test_agent_dienst.py:724`, `tests/test_zentrale_portal_laeufe.py:92`

**Interfaces:**
- Produces: zwei Spalten, angehängt per `ALTER TABLE portal_laeufe ADD COLUMN`:

```sql
formular_adresse TEXT CHECK (formular_adresse IS NULL OR
    (substr(formular_adresse, 1, 8) = 'https://' AND length(formular_adresse) <= 2000))
formular_adresse_art TEXT CHECK (
    (formular_adresse_art IS NULL OR formular_adresse_art IN ('formular', 'system', 'link'))
    AND ((formular_adresse IS NULL) = (formular_adresse_art IS NULL)))
```

- Dazu `PortalLauf.formular_adresse: str | None` und `PortalLauf.formular_adresse_art: str | None`. Beide stehen in `_SETZBAR`. `SCHEMA_VERSION == 13`.

- [ ] **Step 1: Failing tests**

```python
def test_schema_version_ist_13():                     # ersetzt test_schema_version_ist_12
    assert schema.SCHEMA_VERSION == 13

def test_migration_12_fuegt_formular_adresse_hinzu(tmp_path): ...
    # Muster test_migration_11_fuegt_portal_spalten_hinzu (Z.1594): Tabelle wie nach v12
    # (_MIGRATION_10 + _MIGRATION_11_SPALTEN), Version 13 loeschen, eine Zeile einfuegen,
    # initialize_schema zweimal: Zeile unveraendert, beide Spalten NULL, MAX(version) == 13,
    # integrity_check ok

def test_formular_adresse_checks(connection): ...
    # ok: beide NULL; https + 'system'
    # IntegrityError: nur Adresse; nur Art; Art 'fenster'; 'http://…'; 2001 Zeichen

def test_portal_lauf_traegt_formular_adresse(repo): ...
    # aktualisieren(..., formular_adresse=A, formular_adresse_art="link") -> lauf_lesen gleich
```

Die Listen der Versionen in den genannten Zeilen gehen bis 13.

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_schema.py tests/test_zentrale_portal_laeufe.py -q`. Erwartet: FAIL.
- [ ] **Step 3:** Implementieren wie `_initialize_v11`: `BEGIN IMMEDIATE`, fehlende Spalten anhängen, Version 13 eintragen.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_schema.py tests/test_zentrale_portal_laeufe.py tests/test_agent_dienst.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(schema): Schema 13 – Formular-Adresse und Art in portal_laeufe`

---

### Task 5: Kein Weg mehr ins Fenster – Übergänge, Pult-Routen 410, „raus“ aus `bereit`

**Repo:** bewerbung

**Files:**
- Modify: `src/bewerbung/zentrale/portal_laeufe.py`: In `UEBERGAENGE` führen `bereit` und `selbst_bewerben` nicht mehr nach `fenster_angefragt`.
- Modify: `src/bewerbung/zentrale/pult.py`:
  - Diese Routen antworten mit `_Verweigert(410, "fenster_entfernt")`, ohne Rumpf- oder Abfrage-Modell: `portal_fenster` (Z.597), `portal_fenster_selbst` (Z.680), `portal_fuellen` (Z.757), `portal_bild` (Z.994), `portal_fenster_status` (Z.1020).
  - `portal_ausgang` (Z.895): „raus“ auch aus `bereit`.
  - Modul-Docstring (Z.17-22, 52-69).
  - Was dadurch ungenutzt wird, fällt weg: `_PortalFenster`, `_PortalFensterSelbst`, die Prüfung „Meldungen unverarbeitet“ (Z.~570-595) und die zugehörigen Importe.
- Modify: `tests/bot_hilfen.py` (neu `altzustand`)
- Test:
  - `tests/test_zentrale_pult_portal.py`;
  - `tests/test_zentrale_portal_laeufe.py` (`_WEGE` Z.66-68);
  - `tests/test_zentrale_ueberarbeitung.py` (`_lauf_in` Z.200-225);
  - `tests/test_zentrale_portal_weg.py` (`Portal.bis_im_fenster` Z.282).

**Interfaces:**
- Produces:
  - `altzustand(repository: ZentraleRepository, lauf_id: str, zustand: str, **spalten: object) -> None` in `tests/bot_hilfen.py`. Es setzt per SQL `zustand` und die genannten Spalten (`modus`, `fenster_phase` …), wie es eine Datenbank vor dem Ausrollen enthält. Es schreibt kein Ereignis.
  - Pult: Die fünf Routen antworten 410 `{"detail": "fenster_entfernt"}`. `ausgang` mit „raus“ geht aus `bereit`, `selbst_bewerben` und `unklar`; „nicht_raus“ nur aus `unklar`.

- [ ] **Step 1: Failing tests** (`tests/test_zentrale_pult_portal.py`)

```python
@pytest.mark.parametrize(("methode", "pfad"), [
    ("post", "fenster"), ("post", "fenster-selbst"), ("post", "fuellen"), ("get", "bild.png"),
])
def test_fenster_routen_antworten_410(portal, methode, pfad):
    p = portal()
    _bereit(p)
    client = _client(p)
    extra = {"json": _fenster_body(p)} if methode == "post" else {}
    r = getattr(client, methode)(_route(p, pfad), headers=K, **extra)
    assert (r.status_code, r.json()) == (410, {"detail": "fenster_entfernt"})
    assert _befehle(p) == [] and p.lauf().zustand == "bereit"

def test_fenster_status_route_410(portal): ...
    # GET /api/pult/portal/fenster mit K -> 410 fenster_entfernt

def test_fenster_routen_ohne_schluessel_bleiben_zu(portal): ...
    # ohne K -> derselbe Status wie die anderen Routen ohne Schluessel

def test_ausgang_raus_aus_bereit_verbucht(portal):
    p = portal()
    _bereit(p)
    r = _post(_client(p), _route(p, "ausgang"), {"lauf_id": p.lauf_id, "ausgang": "raus", "von": "felix"})
    assert (r.status_code, r.json()) == (200, {"status": "abgeschickt"})
    assert p.lauf().zustand == "abgeschickt" and "send.approve" in p.kommandos()

def test_ausgang_nicht_raus_aus_bereit_ist_veraltet(portal): ...
    # 409 zustand_veraltet

def test_bereit_und_selbst_bewerben_fuehren_nicht_ins_fenster():
    assert "fenster_angefragt" not in UEBERGAENGE["bereit"] | UEBERGAENGE["selbst_bewerben"]

def test_beenden_schliesst_eine_alte_sitzung(portal): ...
    # altzustand(..., "im_fenster") -> POST beenden -> Befehl beenden, Regel wie heute
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_pult_portal.py -q -k "410 or ohne_schluessel or ausgang or ins_fenster or alte_sitzung"`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.** Bestehende Tests, die einen Fenster-Zustand per Übergang erreichen, setzen ihn nun über `altzustand`; `unklar` erreichen sie über `bereit → unklar`.
  - Gelöscht werden in `tests/test_zentrale_pult_portal.py` die Tests der fünf Routen: `test_fenster_*`, `test_fenster_selbst_*` und `test_fuellen_*` (Z.189-447, 686-800, 886-1050).
  - `test_bild_und_pdf_nur_fuer_eigenen_lauf` behält nur den PDF-Teil.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_pult_portal.py tests/test_zentrale_portal_laeufe.py tests/test_zentrale_ueberarbeitung.py tests/test_zentrale_portal_weg.py tests/test_zentrale_pult_api.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(pult): Fenster-Routen antworten 410, Habe-ich-selbst-abgeschickt auch aus bereit`

---

### Task 6: Portal-Weg – Formular-Adresse speichern, alte Fenster-Läufe zurückführen

**Repo:** bewerbung

**Files:**
- Modify: `src/bewerbung/zentrale/portal_weg.py`:
  - neu `_gemeldete_adresse`, `_altlauf_ziel` und `_fenster_altlaeufe`;
  - `_wirkung` (Z.941-1024);
  - `portal_schritt` (Z.1207): `_fenster_altlaeufe` direkt nach `_aufraeumen`, vor den Meldungen;
  - Modul-Docstring (Z.33, 65).
- Test: `tests/test_zentrale_portal_weg.py`

**Interfaces:**
- Consumes: `formular_adresse_pruefen`, `FundArt`, `bekanntes_system` (Task 1); Spalten (Task 4); `altzustand` (Task 5).
- Produces:
  - `_gemeldete_adresse(lauf: PortalLauf, meldung: MeldungV1) -> tuple[str, FundArt] | None` gibt None zurück:
    - wenn eins der beiden Felder fehlt;
    - wenn der Host `_verboten` ist (Log mit Lauf, Code `verbotener_host` und Host);
    - wenn die Art `link` ist und der Host gleich dem Host von `lauf.formular_url`.
    
    `system` ohne `bekanntes_system` wird `link`.
  - `_altlauf_ziel(lauf: PortalLauf) -> Zustand`:
    - `fenster_angefragt` → `bereit`, wenn `lauf.feldtabelle` nicht leer ist, sonst `selbst_bewerben`;
    - `im_fenster` → `unklar`.
  - `_fenster_altlaeufe(repository, auftraege: Path, jetzt: datetime) -> int`: Je Lauf in `fenster_angefragt` oder `im_fenster` schreibt es zuerst den Befehl `beenden` (`befehl_nummer`) und macht dann den Übergang nach `_altlauf_ziel` (Akteur Zentrale, Ereignisart `fenster_entfernt`, ohne `fehler`). Scheitert der Befehl, bleibt der Lauf, und der nächste Lauf ist dran. Die Zahl geht in `PortalBericht.uebergaenge` ein.
  - `_wirkung`:
    - `vorbereitet` setzt `formular_adresse` und `formular_adresse_art` (beide None, wenn verworfen).
    - `selbst_bewerben` setzt beide nur bei gültiger Adresse.
    - `abgelehnt` mit `fehler == "fenster_entfernt"` geht nach `_altlauf_ziel(lauf)`, ohne Felder.

- [ ] **Step 1: Failing tests**

```python
ASHBY = "https://jobs.ashbyhq.com/beispiel/1234/application?utm_source=arbeitnow.com&token=abc"

def test_vorbereitet_speichert_formular_adresse(portal):
    p = portal()
    p.vorbereitet()
    p.melden("vorbereitet", hindernis="keins", feldtabelle=ZEILEN,
             formular_adresse=ASHBY, formular_adresse_art="system")
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.formular_adresse, lauf.formular_adresse_art) == ("bereit", ASHBY, "system")

def test_selbst_bewerben_speichert_adresse_und_grund(portal): ...

@pytest.mark.parametrize("adresse", [
    "https://www.linkedin.com/login?session=geheim", "https://de.indeed.com/apply",
])
def test_adresse_auf_verbotenem_host_wird_verworfen(portal, adresse, caplog):     # Review Focus 1
    # vorbereitet mit dieser Adresse (Art link) -> bereit, formular_adresse und _art None
    # caplog: Host ja, "geheim" und "/login" nein

def test_system_ohne_bekanntes_system_wird_link(portal): ...
def test_link_auf_dem_host_der_anzeige_wird_verworfen(portal): ...

def test_adresse_mit_query_gespeichert_nie_geloggt(portal, caplog):               # Review Focus 2
    # gespeichert == ASHBY; "utm_source", "token=abc" und "/application" nicht in caplog.text

@pytest.mark.parametrize(("mit_tabelle", "ziel"), [(True, "bereit"), (False, "selbst_bewerben")])
def test_altlauf_fenster_angefragt_bekommt_beenden(portal, mit_tabelle, ziel): ...
    # mit_tabelle: _bereit-Weg (ZEILEN), sonst nur p.vorbereitet();
    # altzustand(..., "fenster_angefragt"); tick
    # -> zustand == ziel, letzter Befehl "beenden", Ereignis "fenster_entfernt", fehler None

def test_altlauf_im_fenster_wird_unklar_auch_im_selbst_fenster(portal): ...
    # altzustand(..., "im_fenster", modus="selbst", fenster_phase="seite") -> unklar

def test_altlauf_ohne_beschreibbaren_auftragsordner_bleibt(portal, monkeypatch):  # Review Focus 5
    # portal_weg.befehl_schreiben wirft OSError -> tick ohne Ausnahme, Lauf bleibt fenster_angefragt,
    # kein Ereignis fenster_entfernt; melden("abgelehnt", fehler="fenster_entfernt"), tick -> bereit
    # (Entscheidung 12); zweiter Altlauf (im_fenster), Patch weg -> naechster tick: unklar

def test_spaetes_abgeschickt_nach_altlauf_wird_verbucht(portal): ...
    # im_fenster -> tick -> unklar; melden("abgeschickt"); tick
    # -> abgeschickt, send.approve in kommandos

def test_spaetes_sitzungsende_nach_altlauf_ist_nur_ereignis(portal): ...
    # unklar bleibt
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_portal_weg.py -q -k "adresse or altlauf"`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.** Tests in `tests/test_zentrale_portal_weg.py` werden nach Entscheidung 20 sortiert:
  - Es bleibt jeder Test, der eine Meldung des Workers in `bereit`, `selbst_bewerben`, `unklar` oder `abgeschickt` prüft (späte Meldungen alter Sitzungen).
  - Es entfällt jeder Test, der einen Lauf über Ticks in `fenster_angefragt` oder `im_fenster` hält: Zeitgrenze, Worker weg, Selbst-Fenster-Phasen (Z.972-1000, 1097-1171, 1466-1801).
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_portal_weg.py tests/test_zentrale_pult_portal.py tests/test_zentrale_ueberarbeitung.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(zentrale): Formular-Adresse pruefen und speichern, alte Fenster-Laeufe zurueckfuehren`

---

### Task 7: Not-Aus-Tor – Portal-Verbuchen läuft, Mail-Versand bleibt gestoppt

**Repo:** bewerbung

**Files:**
- Modify: `src/bewerbung/zentrale/betrieb.py`:
  - `_naechstes_kommando` (Z.765-789);
  - das Tor in `tick_und_zustellen` (Z.956-965);
  - die Docstrings zum Not-Aus (Modul Z.82-87, `tick_und_zustellen` Z.~920-925).
- Modify: `src/bewerbung/zentrale/portal_weg.py` (neu `versand_ans_portal`; Modul-Docstring: Not-Aus stoppt Mail-Versand, Lesen und Verbuchen laufen weiter)
- Modify: `src/bewerbung/zentrale/pult.py` (Docstring Z.36, Satz zum Not-Aus)
- Test: `tests/test_zentrale_betrieb.py`, `tests/test_zentrale_portal_weg.py`

**Interfaces:**
- Produces:
  - `portal_weg.versand_ans_portal(repository: ZentraleRepository, application_id: str) -> bool` ist True genau dann, wenn `ist_portal_bewerbung(...)` gilt und `_portal_adresse(_anzeige(repository, application_id))` nicht None ist. Jede Ausnahme ergibt False (Log mit Bewerbung und Ausnahmetyp).
  - `betrieb._naechste_kommandozeile(repository, jetzt) -> sqlite3.Row | None` ist der heutige Körper von `_naechstes_kommando`. `_naechstes_kommando` behält seine Signatur und gibt `command_type` dieser Zeile zurück.
  - `betrieb._not_aus_haelt(repository: ZentraleRepository, jetzt: datetime, *, portal: bool) -> bool` ist True, wenn die nächste Zeile ein `send.approve` ist und nicht (`portal` und `versand_ans_portal(repository, zeile["application_id"])`).
  - Das Tor wird zu `if not_aus and _not_aus_haelt(repository, jetzt or datetime.now(timezone.utc), portal=portal is not None):`.
  - `betrieb` ruft `_portal_weg.versand_ans_portal` nur über den Modul-Import (Kreis, Z.143-144).

- [ ] **Step 1: Failing tests**

```python
# tests/test_zentrale_betrieb.py: Schlange aus _kommando(...)-Zeilen wie
# test_naechstes_kommando_wie_claim_next_command (Z.1995)
def test_not_aus_haelt_nur_den_mail_versand(tmp_path):                  # Review Focus 3
    # Portal-Bewerbung (kanal="portal", https-Anzeige), send.approve vorn:
    #     portal=True -> False, portal=False -> True
    # Mail-Bewerbung, send.approve vorn -> True
    # Portal-Bewerbung mit Anzeige auf www.linkedin.com -> True
    # documents.approve vorn -> False
    # versand_ans_portal wirft (monkeypatch) -> True
    # Portal vorn, Mail dahinter: Portal-Zeile verbraucht -> danach True

# tests/test_zentrale_portal_weg.py
def test_not_aus_lesen_und_selbst_abgeschickt_laufen_weiter(portal):     # Abnahme §12
    p = portal()
    not_aus_setzen(p.repository, an=True, von="felix", grund="Test")
    p.vorbereitet()                     # Unterlagen-Freigabe wird trotz Not-Aus uebergeben
    p.melden("vorbereitet", hindernis="keins", feldtabelle=ZEILEN)
    p.tick()
    assert p.lauf().zustand == "bereit"                                 # gelesen trotz Not-Aus
    q = _zweite_portal_bewerbung(p)     # replace(p, application_id=…, lauf_id="", _nummern={}),
                                        # Bewerbung und Entwurf wie die Fixture, bis zur Karte
    abgeschickt_verbuchen(p.repository, p.lauf(), akteur=PULT, jetzt=p.uhr())
    q.im_pult_freigeben()               # documents.approve steht hinter dem send.approve
    p.tick()
    bericht = p.tick()
    assert bericht.not_aus is True and p.lauf().zustand == "abgeschickt"
    # send.approve von p verbraucht (consumed_at gesetzt); aktiver_lauf(q) da, sein auftrag.json liegt
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_betrieb.py tests/test_zentrale_portal_weg.py -q -k "not_aus"`. Erwartet: FAIL.
- [ ] **Step 3:** Implementieren. Der Bericht bleibt `idle`, wenn gehalten wird, wie heute.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_betrieb.py tests/test_zentrale_portal_weg.py tests/test_zentrale_autonomie.py -q`. Erwartet: PASS, auch `test_not_aus_haelt_versandkommando` (Mail).
- [ ] **Step 5: Commit** `feat(betrieb): Not-Aus haelt nur noch den Mail-Versand, Portal-Verbuchen laeuft`

---

### Task 8: Pult-Daten – Adresse, Grund, Lebenszeichen und „Deine Angaben“

**Repo:** bewerbung

**Files:**
- Modify: `src/bewerbung/zentrale/pult_daten.py`:
  - `portal_darstellung` (Z.684-708);
  - `portal_karten` (Z.722-782);
  - Docstring von `PultKarte` (Z.100-170).
- Modify: `src/bewerbung/zentrale/pult.py`: Der Aufruf von `portal_karten` (Z.419) gibt `auftraege=portal_auftraege, meldungen=portal_meldungen` mit.
- Test: `tests/test_zentrale_pult_portal.py` (`KARTEN_SCHLUESSEL` Z.44)

**Interfaces:**
- Consumes: `auftrag_lesen`, `lebenszeichen_lesen` (protokoll); `pruefnotiz.antworten`; Spalten (Task 4).
- Produces:
  - `LEBENSZEICHEN_GRENZE = timedelta(minutes=10)` und `ANGABE_LABEL = {"gehalt": "Gehalt", "eintritt": "Eintritt", "arbeitserlaubnis": "Arbeitserlaubnis"}`.
  - `portal_grund(lauf: PortalLauf) -> str | None` ist None außer in `selbst_bewerben`. Dort gilt das erste Zutreffende:
    1. `selbst_grund == "felix"` → `felix`;
    2. `hindernis` ist `captcha`, `anmeldung` oder `bot_falle` → der Hindernis-Code;
    3. `selbst_grund` ist `dns_fehler`, `laden_fehlgeschlagen`, `sperre_beim_laden`, `http_404` oder `http_410` → `seite_laedt_nicht`;
    4. `formular_nicht_gefunden` und `browser_absturz` → derselbe Code;
    5. sonst `unbekannt`.
  - `worker_stand(meldungen: Path | None, jetzt: datetime) -> dict[str, object] | None` ist None ohne Meldungsordner. Sonst `{"laeuft": um is not None and abs(jetzt - um) <= LEBENSZEICHEN_GRENZE, "seit": um.isoformat() if um else None}`.
  - `deine_angaben(repository, lauf: PortalLauf, auftraege: Path | None) -> list[dict[str, str]]` ist `[]` außer in `selbst_bewerben`. Sonst kommen Einträge `{"feld", "wert", "quelle"}` in dieser Reihenfolge:
    1. Standardwerte aus `auftrag_lesen` in der Reihenfolge gehalt, eintritt, arbeitserlaubnis; nur nicht leere; `quelle="standardwert"`.
    2. Antworten des Laufs (`lauf.antworten`): Feld ist `FrageV1.feld` der Frage mit dieser `frage_id`, eine unbekannte `frage_id` fällt weg; `quelle="antwort"`.
    3. Prüfnotiz (`pruefnotiz.antworten`): je Fragetext (Leerraum zusammengefasst, Schreibung egal) nur das neueste `am`; Feld ist der Fragetext; `quelle="pruefnotiz"`.
    
    Ein fehlender oder kaputter Auftrag führt nie zu einer Ausnahme.
  - `portal_darstellung(lauf, *, briefdatum_alter_tage, fenster_belegt_von, worker: dict[str, object] | None = None, angaben: Sequence[dict[str, str]] = ()) -> dict[str, object]` liefert zusätzlich `formular_adresse`, `formular_adresse_art`, `selbst_grund`, `grund` (aus `portal_grund`), `worker` und `angaben`.
  - `portal_karten(repository, *, artifact_root, jetzt, auftraege: Path | None = None, meldungen: Path | None = None)` ruft `worker_stand` einmal je Aufruf.

- [ ] **Step 1: Failing tests**

```python
KARTEN_SCHLUESSEL |= {"formular_adresse", "formular_adresse_art", "selbst_grund", "grund", "worker", "angaben"}

def test_lebenszeichen_grenze_wie_worker_weg():
    assert pult_daten.LEBENSZEICHEN_GRENZE == portal_weg.WORKER_WEG_GRENZE

@pytest.mark.parametrize(("lebenszeichen", "laeuft"), [
    (timedelta(minutes=-9), True), (timedelta(minutes=-11), False),
    (timedelta(minutes=11), False), (None, False), ("kaputt", False),
])
def test_worker_stand(tmp_path, lebenszeichen, laeuft): ...                  # Review Focus 4
    # None: keine Datei, seit None; "kaputt": unlesbar, seit None

def test_worker_stand_ohne_meldungsordner_ist_none(): ...

@pytest.mark.parametrize(("selbst_grund", "hindernis", "grund"), [
    ("felix", "captcha", "felix"),
    ("formular_nicht_gefunden", "anmeldung", "anmeldung"),
    ("dns_fehler", None, "seite_laedt_nicht"),
    ("sperre_beim_laden", None, "seite_laedt_nicht"),
    ("formular_nicht_gefunden", "keins", "formular_nicht_gefunden"),
    ("browser_absturz", None, "browser_absturz"),
    ("vorbereiten_fehlgeschlagen", None, "unbekannt"),
    (None, None, "unbekannt"),
])
def test_portal_grund(selbst_grund, hindernis, grund): ...                   # Lauf in selbst_bewerben

def test_portal_grund_nur_in_selbst_bewerben(): ...                         # bereit -> None

def test_karte_traegt_adresse_grund_worker_und_angaben(portal): ...
    # ueber die Route GET /bewerbungen?art=offen: Schluessel == KARTEN_SCHLUESSEL,
    # Adresse aus Task 6, worker {"laeuft": True, ...} nach lebenszeichen_schreiben

def test_deine_angaben_aus_auftrag_antworten_und_pruefnotiz(portal): ...
    # STANDARDWERTE der Fixture; eine Antwort auf FRAGE (lauf.antworten); zwei Pruefnotiz-Antworten
    # derselben Frage (Fassung 1 und 2, pruefnotiz.antworten_erfassen) -> nur die neuere;
    # Reihenfolge und Quellen wie oben

def test_deine_angaben_ohne_auftrag_nur_antworten(portal): ...
    # auftrag.json geloescht, und auftraege=None: keine Standardwerte, keine Ausnahme

def test_deine_angaben_nur_in_selbst_bewerben(portal): ...                   # bereit -> []
def test_karte_loggt_keine_angaben(portal, caplog): ...                      # kein Wert in caplog.text
```

- [ ] **Step 2:** `py -3 -m pytest tests/test_zentrale_pult_portal.py -q -k "grenze or worker_stand or grund or adresse_grund or angaben"`. Erwartet: FAIL.
- [ ] **Step 3:** Implementieren. `pult_daten` importiert aus `bewerbung.portal.protokoll`, nie aus `portal_weg`.
- [ ] **Step 4:** `py -3 -m pytest tests/test_zentrale_pult_portal.py tests/test_zentrale_pult_daten.py tests/test_zentrale_ueberarbeitung.py tests/test_zentrale_pult_api.py -q`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(pult): Karte mit Formular-Adresse, Grund, Lebenszeichen und deinen Angaben`

---

### Task 9: Container – VNC raus, Healthcheck über das Lebenszeichen

**Repo:** bewerbung

**Files:**
- Create: `src/bewerbung/portal/gesund.py`
- Modify:
  - `container/Dockerfile`: Kopfkommentar, `x11vnc` aus apt, `websockify==0.12.0` aus pip, `EXPOSE 6080` raus.
  - `container/entrypoint.sh`: Xvfb und Worker, `unset PORTAL_FENSTER_SCHLUESSEL` vor dem ersten Start, keine Schlüssel-Prüfung mehr. Die Singleton-Sperren und `wait -n` bleiben.
  - `container/README.md`: Die VNC-Absätze (Z.4, 39-51) werden zu „seit Schritt A kein VNC“; der Netz-Abschnitt bleibt bis Schritt B.
  - `deploy/bot/docker-compose.yml`: Kommentar Z.524-531 (das Fenster und der leere Schlüssel); `healthcheck` Z.561-566.
- Create: `tests/test_portal_gesund.py`
- Modify: `tests/test_deploy_bot.py` (Z.1194-1210, 1268-1470)

**Interfaces:**
- Produces:
  - `gesund.GRENZE = timedelta(minutes=5)`.
  - `gesund.ist_gesund(meldungen: Path, jetzt: datetime) -> bool` nutzt `lebenszeichen_lesen` und prüft `abs(jetzt - um) <= GRENZE`.
  - `gesund.main() -> None` liest `PORTAL_MELDUNGEN` und endet mit `sys.exit(0)` oder `sys.exit(1)`, ohne Ausgabe.
  - Compose: `portal.healthcheck.test == ["CMD", "python", "-m", "bewerbung.portal.gesund"]`, dazu interval 30s, timeout 5s, retries 3, start_period 30s.

- [ ] **Step 1: Failing tests**

```python
# tests/test_portal_gesund.py
@pytest.mark.parametrize(("alter", "erwartet"), [
    (timedelta(seconds=30), True), (timedelta(minutes=4), True), (timedelta(minutes=6), False), (-timedelta(minutes=6), False),
])
def test_ist_gesund(tmp_path, alter, erwartet): ...
def test_ohne_oder_mit_kaputtem_lebenszeichen_ungesund(tmp_path): ...
def test_main_exitcode(tmp_path, monkeypatch): ...         # SystemExit(0) bzw. (1), capsys leer

# tests/test_deploy_bot.py
def test_portal_dienst_haertung(): ...
    # wie bisher, healthcheck.test == ["CMD", "python", "-m", "bewerbung.portal.gesund"]
def test_dockerfile_portal(): ...
    # kein "x11vnc", kein "websockify", kein "EXPOSE 6080";
    # xvfb, x11-xkb-utils, Fonts, playwright, DISPLAY, USER portal bleiben
def test_entrypoint_startet_xvfb_und_worker_ohne_vnc(tmp_path): ...
    # _ATTRAPPEN = ("Xvfb", "python"): beide gestartet, sonst nichts
def test_entrypoint_ohne_schluessel_startet(tmp_path): ...
    # Schluessel leer oder fehlend -> Worker startet trotzdem
def test_entrypoint_gibt_den_schluessel_nicht_weiter(tmp_path): ...
    # mit gesetztem Schluessel: weder Xvfb noch python hat ihn in Umgebung oder argv
```

Die Fenster-Tests des Entrypoints werden durch die drei neuen ersetzt: `test_entrypoint_fenster_nur_per_socket_und_mit_schluessel`, `test_entrypoint_geheimnis_nie_in_der_befehlszeile_von_x11vnc_und_websockify`, `test_entrypoint_geheimnis_nur_in_der_umgebung_von_websockify` und `test_entrypoint_syntax_und_leerer_schluessel_schlaegt_zu`. Unverändert bleiben `test_portal_fensterschluessel_nur_per_umgebung_und_nie_pflicht`, `test_fenster_netz_ist_extern`, `test_env_beispiel_portal_werte` und `test_entrypoint_entfernt_alte_singleton_sperren_vor_dem_worker`.

- [ ] **Step 2:** `py -3 -m pytest tests/test_portal_gesund.py tests/test_deploy_bot.py -q`. Erwartet: FAIL.
- [ ] **Step 3:** Implementieren. Der Kommentar im Entrypoint lautet: „Endet einer der zwei, endet der Container.“
- [ ] **Step 4:** `py -3 -m pytest tests/test_portal_gesund.py tests/test_deploy_bot.py tests/test_portal_fenster_auth.py tests/test_deploy_portal_sperre.py -q`. Erwartet: PASS; die Entrypoint-Läufe brauchen bash und werden ohne bash wie heute übersprungen.
- [ ] **Step 5: Commit** `feat(container): VNC raus, Healthcheck ueber das Lebenszeichen`

---

### Task 10: sales-claw – Direktlink-Karte, Relay 410, Satz beim Überarbeiten

**Repo:** sales-claw, eigener Worktree. Lesen nur dort, nie im Hauptcheckout ändern.

```bash
git -C C:/Users/User/Desktop/Sabine/sales-claw fetch origin
git -C C:/Users/User/Desktop/Sabine/sales-claw merge-base --is-ancestor f3fe96e origin/feat/stufe-1-fundament
# Exit 0: Basis origin/feat/stufe-1-fundament. Sonst Basis ist der lokale Zweig feat/stufe-1-fundament (f3fe96e).
git -C C:/Users/User/Desktop/Sabine/sales-claw worktree add -b feat/direktlink-statt-fenster .worktrees/direktlink <basis>
```

**Lokale Tests** (Wegwerf-Postgres wie beim letzten Mal; maßgeblich ist CI):
- Datenbank: PostgreSQL 16 aus `C:\Program Files\PostgreSQL\16`, `initdb --auth=trust` im Scratchpad, Port 47391.
- pgvector fehlt: In einer lokalen Kopie von `db/provision.sql` die vector-Prüfung entfernen und `vector(1536)` durch `real[]` ersetzen.
- Danach wie in der CI `compliance-test.sql`, `kalender-verbinden.sql` (`-v schema=sales_test -v besitzer=felix`), `post-sammelstelle.sql` und `freigabe-eingang.sql`; `psql` mit den Optionen vor der URI.
- venv mit `py -3.12` und `sales-mcp/requirements.txt`; `SALES_DB_URL` zeigt auf die Wegwerf-DB.

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py`:
  - Import `ui_portal_fenster` (Z.58) raus.
  - `_HINWEISE`/`_ABLEHNUNGEN` (Z.159-222): Die Fenster-Codes fallen weg (`fenster_angefragt`, `fenster_belegt`, `feldtabelle_veraltet`, `fuellen_angefragt`, `schon_gefuellt`, `fuellen_laeuft`, `kein_selbst_fenster`, `befehl_nicht_geschrieben`).
  - `PORTAL_ZEITLIMITS`/`_PORTAL_STATUS` (Z.230-235) behalten nur `antworten`, `ausgang`, `selbst`, `am-pc` und `nicht-bewerben`.
  - `_FUELL_FEHLER`, `_SELBST_FENSTER_ZU` und `_BILD_VERSION` fallen weg.
  - `PORTAL_QUELLEN` bekommt `"pruefnotiz": "deine Antwort (Prüfnotiz)"`; `PORTAL_ZUSTAENDE["wartet_auf_worker"]` wird „Bot liest das Formular“.
  - Neu kommt `PORTAL_GRUENDE` (Tabelle unten).
  - `_PORTAL_CSS`: `iframe.fenster` und `img.portal-bild` fallen weg.
  - `_feedback_formular` (Z.585) bekommt den Parameter `*, unterlagen: bool`.
  - `_portal_inhalt` (Z.726-863) wird neu geschrieben.
  - `_portal_kopf` (Z.895-916) verliert den Rahmen.
  - `_karte` (Z.919-989) ruft `_feedback_formular(..., unterlagen=True)`; `_portal_karte` ruft es mit False.
  - In `routen`:
    - `abschicken` verliert den Sonderfall `befehl_nicht_geschrieben` (Z.1358-1361).
    - `portal_aktion` verliert die Fenster-Zweige (Z.1635-1648).
    - `portal_datei` verliert die Bildversion.
    - `portal_bild` antwortet mit `ui._fehlerseite(410, "Fenster entfernt", …)`, ohne die Zentrale.
- Modify: `sales-mcp/ui_portal_fenster.py`:
  - `routen(ui)` liefert dieselben Pfade. HTTP antwortet 410, `/ws` schließt vor dem Annehmen mit Code 1008. Nichts fragt Zentrale oder Container.
  - Der Modul-Docstring sagt, dass das Relay mit Schritt A entfernt ist und Schritt B die Datei löscht.
  - `trennen` bleibt (`ui.py` Z.9992).
- Test:
  - `sales-mcp/tests/test_freigabe_bewerbung.py`: Die Hilfe `portal()` (Z.2838) bekommt `formular_adresse=None`, `formular_adresse_art=None`, `selbst_grund=None`, `grund=None`, `worker={"laeuft": True, "seit": "2026-11-20T08:00:00+00:00"}` und `angaben=[]`.
  - `sales-mcp/tests/test_portal_fenster.py` wird ersetzt.

**Interfaces:**
- Consumes:
  - Karten-Schlüssel aus Task 8: `formular_adresse`, `formular_adresse_art`, `grund`, `worker: {"laeuft", "seit"} | None`, `angaben: list[{feld, wert, quelle}]`.
  - 410 `fenster_entfernt` (Task 5); „raus“ aus `bereit` (Task 5).
- Produces: HTML. Die Aktionen `antworten`, `ausgang`, `selbst`, `am-pc` und `nicht-bewerben` bleiben wie heute.

**`PORTAL_GRUENDE`:**

| Code | Text | Klasse |
|---|---|---|
| `captcha` | „Formular nicht gelesen: CAPTCHA.“ | warnung |
| `anmeldung` | „Formular nicht gelesen: Anmeldung nötig.“ | warnung |
| `bot_falle` | „Formular nicht gelesen: Bot-Falle.“ | warnung |
| `seite_laedt_nicht` | „Formular nicht gelesen: Seite lädt nicht.“ | warnung |
| `formular_nicht_gefunden` | „Formular nicht gelesen: kein Formular gefunden.“ | warnung |
| `browser_absturz` | „Formular nicht gelesen: Browser abgestürzt.“ | warnung |
| `felix` | „Selbst bewerben – von dir gewählt.“ | hinweis |
| `unbekannt` (auch jeder andere Code) | „Formular nicht gelesen: Grund unbekannt.“ | warnung |

**Die Karte je Zustand** (§4):
- **Links** in `wartet_auf_worker`, `frage_offen`, `bereit` und `selbst_bewerben`, gebaut von `_direktlink(ui, p) -> str`:
  - Art `formular` oder `system` und `_https(adresse)`: „Zum Bewerbungsformular ↗“.
  - Art `link`: „Bewerbungslink der Anzeige ↗ (host)“, der Host aus `urlsplit`, maskiert.
  - Sonst kein Direktlink.
  - Immer dazu „Bewerbung als PDF“. „Anzeige ↗“ bleibt im Kopf.
- **`wartet_auf_worker`:** Ist `worker.laeuft is False`, steht „Bot läuft nicht (seit {_in_ortszeit(seit, ui._zeit)})“ als Warnung, ohne lesbares `seit` nur „Bot läuft nicht“. Sonst „Bot liest das Formular …“. Dazu Links, „Selbst bewerben“ und „Nicht bewerben“.
- **`frage_offen`:** wie heute, dazu Links.
- **`bereit`:**
  - Inhalt: „Bereit“, die Hindernis-Zeile, Feldtabelle, Briefdatum-Warnung und Links. Darunter „Der Bot schickt hier nichts ab.“
  - Knöpfe: „Am PC erledigen“, „Habe ich selbst abgeschickt“ (raus, `selbst=ja`, Haken wie in `selbst_bewerben`), „Selbst bewerben“, „Nicht bewerben“.
  - Weg sind: Bild, Fenster-Knöpfe, „Rest wird nach der Freigabe ausgefüllt“, Not-Aus-Hinweis und „Originalseite ↗“.
- **`selbst_bewerben`:**
  - Der Grund-Satz aus `PORTAL_GRUENDE`, die Links und die Feldtabelle (lesbar), falls vorhanden.
  - „Deine Angaben“ nur bei nicht leeren `angaben`: `<div><b>Deine Angaben</b></div>` plus `_feldtabelle(ui, angaben, lesbar=True)`.
  - Darunter „Der Bot schickt hier nichts ab. …“ (wie heute), „Habe ich selbst abgeschickt“ und „Nicht bewerben“.
  - Weg sind Selbst-Fenster und „Jetzt ausfüllen“.
- **`fenster_angefragt` und `im_fenster`** (nur alte Läufe, kurz): `<p class="meta">Fenster entfernt – der Stand wird gleich aktualisiert. Seite neu laden.</p>`
- **`unklar` und `offline`:** wie heute.
- **Überarbeiten** (Stand `wartet`/`laeuft`):
  - Unterlagen-Karte: `<p class="meta">Gibst du jetzt frei, gilt Fassung {nr}. Hermes' neue Fassung wird dann verworfen.</p>`. `nr` ist die angezeigte Fassung der Karte, ohne gültige Nummer „?“. Der Text ist ein Literal und geht nicht durch `_e`.
  - Portal-Karte: nur „Hermes überarbeitet Fassung N …“.
  - „Freigeben beendet die Überarbeitung“ entfällt.

- [ ] **Step 1: Failing tests** (`sales-mcp/tests/test_freigabe_bewerbung.py`)

```python
ASHBY = "https://jobs.ashbyhq.com/beispiel/1/application?utm_source=x&ref=y"

@pytest.mark.parametrize(("art", "text"), [
    ("system", "Zum Bewerbungsformular ↗"), ("formular", "Zum Bewerbungsformular ↗"),
    ("link", "Bewerbungslink der Anzeige ↗ (jobs.ashbyhq.com)"),
])
def test_direktlink_drei_stufen(client, falsch, art, text):
    k = _pkarte(client, falsch, formular_adresse=ASHBY, formular_adresse_art=art)
    assert text in k and f'href="{ui._e(ASHBY)}"' in k and "Anzeige ↗" in k

def test_ohne_adresse_nur_anzeige(client, falsch): ...
    # kein "Zum Bewerbungsformular", kein "Bewerbungslink"
def test_direktlink_nur_https_und_maskiert(client, falsch): ...
    # http:, javascript:, Anfuehrungszeichen -> kein Link bzw. maskiert

def test_wartet_auf_worker_liest_oder_laeuft_nicht(client, falsch): ...      # Review Focus 4
    # laeuft True -> "Bot liest das Formular …"; False mit seit -> "Bot läuft nicht (seit ";
    # False ohne seit -> "Bot läuft nicht"; nie "bereitet vor"

def test_bereit_ohne_fenster_mit_selbst_abgeschickt(client, falsch):        # §12
    k = _pkarte(client, falsch)
    for weg in ("Fenster", "portal-bild", "bild.png", "Jetzt ausfüllen", "Originalseite", "Rest wird"):
        assert weg not in k
    assert "Der Bot schickt hier nichts ab." in k and "Bewerbung als PDF" in k
    f = _form(k, "portal/ausgang")
    assert 'name="ausgang" value="raus"' in f and 'name="bestaetigt"' in f

@pytest.mark.parametrize(("grund", "satz"), list(ui_freigabe_bewerbung.PORTAL_GRUENDE.items()))
def test_selbst_bewerben_nennt_den_grund(client, falsch, grund, satz): ...
def test_selbst_bewerben_fremder_grund_ist_unbekannt(client, falsch): ...

def test_deine_angaben_mit_quelle(client, falsch): ...
    # angaben mit standardwert / antwort / pruefnotiz -> "Deine Angaben", Labels, readonly-Werte maskiert
def test_ohne_angaben_kein_abschnitt(client, falsch): ...

def test_satz_beim_ueberarbeiten_nur_auf_der_unterlagen_karte(client, falsch):
    falsch.karten = [karte(fassung=2, ueberarbeitung=ueberarbeitung("laeuft"))]
    k, = _karten(_abschnitt(client))
    assert "Gibst du jetzt frei, gilt Fassung 2. Hermes' neue Fassung wird dann verworfen." in k
    assert "Freigeben beendet" not in k
    falsch.karten = [karte(kanal="portal", portal=portal(), ueberarbeitung=ueberarbeitung("laeuft"))]
    k, = _karten(_abschnitt(client))
    assert "Hermes überarbeitet Fassung 2 …" in k and "Gibst du jetzt frei" not in k

@pytest.mark.parametrize("aktion", ["fenster", "fenster-selbst", "fuellen", "beenden"])
def test_fenster_aktionen_gibt_es_nicht(client, falsch, aktion): ...
    # 404 "Diese Portal-Aktion gibt es nicht", falsch.aufrufe leer
def test_bild_route_410_ohne_zentrale(client, falsch): ...
```

```python
# sales-mcp/tests/test_portal_fenster.py (ersetzt)
@pytest.mark.parametrize("pfad", ["/seite", "/fenster.js", "/novnc/core/rfb.js"])
def test_relay_http_410(anmeldung, eingerichtet, zentrale, pfad): ...
    # 410, Zentrale nicht gefragt
def test_relay_ws_schliesst_ohne_zentrale_und_container(anmeldung, eingerichtet, zentrale, upstream): ...
# bleiben: test_trennen_*, test_eingerichtet_*, test_websockets_logger_bleibt_ueber_debug
```

- [ ] **Step 2:** `cd sales-mcp && py -3 -m pytest tests/test_freigabe_bewerbung.py tests/test_portal_fenster.py -q`. Erwartet: FAIL.
- [ ] **Step 3: Implementieren.** Tests, die Fenster-Knöpfe, Bild, Rahmen, Fenster-Aktionen oder deren Hinweise prüfen, werden durch die neuen ersetzt (Entscheidung 20). Das betrifft etwa Z.2866-2967, 3031, 3065, 3118-3123, 3208 und 3371-3447. `test_portal_karte_ohne_feedback_wenn_vielleicht_abgeschickt` bleibt.
- [ ] **Step 4:** `cd sales-mcp && py -3 -m pytest tests/test_freigabe_bewerbung.py tests/test_portal_fenster.py -q`, dann die ganze `sales-mcp`-Suite gegen die Wegwerf-DB. Erwartet: PASS. Maßgeblich ist CI nach dem Push (Task 11).
- [ ] **Step 5: Commit** `feat(ui): Direktlink statt Fenster auf der Portal-Karte, Relay antwortet 410`

---

### Task 11: Ausrollen (nur mit Felix' OK je Schritt)

Kein neuer Code. Jeder Schritt beginnt erst nach Felix' ausdrücklichem OK.

**Regeln für alle Schritte**
- In jeder VM-Shell gilt `export DOCKER_HOST=unix:///run/docker.sock`; die VM heißt per SSH `offload-vm`.
- `docker exec` immer mit `timeout` IM Container (`timeout 60 docker exec … timeout 50 …`). Nie per glob oder find ab `/`; Pfade aus der Compose-Datei.
- `bot.env` nie lesen, nie `cat`, nie `docker compose config` ausgeben. Not-Aus bleibt `NOT_AUS=1`, Autonomie bleibt `AUTONOM=an`.
- Nie `--remove-orphans`, nie `prune`, `tailscale serve/funnel` nicht anfassen.

- [ ] **Step 1:**
  - bewerbung: Die ganze Suite `py -3 -m pytest -q` ist grün.
  - sales-claw: Die lokale Suite (Task 10) ist grün.
  - Felix bekommt den Diffstat beider Zweige.
- [ ] **Step 2: Mergen – Felix wählt, nichts davon ohne sein OK.**
  - Vorschlag wie bei der Feedback-Schleife (Felix-Wahl „1“ am 19.11.): lokal mergen.
    - bewerbung: `feat/direktlink-statt-fenster` per `--no-ff` nach `master`, volle Suite auf dem Merge grün, dann pushen.
    - sales-claw: Hauptcheckout auf `feat/stufe-1-fundament`, `feat/direktlink-statt-fenster` hineinmergen, Suite grün, dann pushen.
  - Alternative nur auf Felix' Wunsch: PR gegen `feat/stufe-1-fundament`; Beschreibung endet mit `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. CI nicht selbst abfragen (Pult-Werkzeuge der App nutzen), kein Auto-Merge.
- [ ] **Step 3: Board-Claim.**
  - `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md` lesen. Ein fremder aktiver Claim auf VM oder Docker-Stack heißt: anhalten und Felix fragen.
  - Sonst die Zeile `cc-direktlink-ausrollen` (offload-vm, bewerbung-bot, sales-ui) eintragen.
  - Pathspec-begrenzt committen: `git -C C:/Users/User/Desktop/secondbrain add -- 00_Meta/002_Koordination_Live.md`, dann `git -C … commit -m "koordination: Claim cc-direktlink-ausrollen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- 00_Meta/002_Koordination_Live.md`.
- [ ] **Step 4: Sicherung.**
  - `ssh offload-vm '~/bewerbung-bot/sichere_db.sh'` legt `zentrale-<Stempel>.sqlite3.gz` und `artefakte-<Stempel>.tar.gz` ab, je mit `.sha256`; mit `sha256sum -c` prüfen.
  - `docker tag bewerbung-bot/zentrale:m7 bewerbung-bot/zentrale:m7-vor-direktlink`.
  - `docker tag bewerbung-bot/portal:p1 bewerbung-bot/portal:p1-vor-direktlink`, nur wenn das Image da ist.
  - Den alten `STAND` notieren.
- [ ] **Step 5: Dateien auf die VM**, wie am 14.11.: `git -c core.autocrlf=false archive <merge-commit> src container deploy/bot pyproject.toml | ssh offload-vm "tar -x -C ~/bewerbung-bot/repo"`, dann `STAND` auf den Merge-Commit setzen.
  - Den Pfad der Compose-Datei bestätigen mit `docker inspect bewerbung-zentrale-tick --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}'`. Nur dieses Label lesen, nie `.Config.Env`.
  - Projekt `-p bewerbung-bot` und env-file wie bisher.
- [ ] **Step 6: Bauen.** Der Bau lädt Pakete aus dem Netz; das deckt Felix' OK zu diesem Schritt.
  - `docker compose -p bewerbung-bot -f <compose> --env-file ~/bewerbung-bot/bot.env build zentrale-ui` baut `zentrale:m7` für alle Zentrale-Dienste.
  - Dann `… --profile portal build portal`.
- [ ] **Step 7: Probe-Migration 12 → 13 auf einer Kopie, ohne Netz.**
  - Die frische Sicherung nach `~/bewerbung-bot/probe-direktlink/` entpacken.
  - `docker run --rm --network none --entrypoint timeout -v ~/bewerbung-bot/probe-direktlink:/probe bewerbung-bot/zentrale:m7 120 python -c "<probe>"`.
  - Die Probe ruft `initialize_schema` zweimal und gibt nur Zahlen aus: `MAX(version)`, `integrity_check`, die Zahl der `portal_laeufe` vorher und nachher, die Zahl je Zustand, und ob die zwei neuen Spalten da sind.
  - Erwartet: 13, ok, gleiche Zahlen, beide Spalten.
  - Rückweg-Probe: dasselbe mit `zentrale:m7-vor-direktlink` gegen die migrierte Kopie. Scheitert es, Felix vor Step 9 sagen, dass der Rückweg nur über die Sicherung geht.
- [ ] **Step 8: Portal-Stand.** `docker ps -a --filter name=^bewerbung-portal$ --format '{{.Status}}'` notieren: läuft, steht oder fehlt.
- [ ] **Step 9: Alle Zentrale-Dienste in EINEM Aufruf neu (R23).**
  - `docker compose -p bewerbung-bot -f <compose> --env-file ~/bewerbung-bot/bot.env --profile hermes up -d --no-build --no-deps zentrale-ui zentrale-tick versand agent claw`.
  - Prüfen, jedes Mal mit `timeout` im Container:
    - Schema-Version 13: Abfrage `SELECT MAX(version)` read-only im Tick-Container.
    - `/healthz` der UI antwortet 200.
    - Nach dem ersten Tick ist die Zahl der Läufe in `fenster_angefragt` und `im_fenster` 0 (nur Zahlen ausgeben).
- [ ] **Step 10: Portal.**
  - Lief er in Step 8: `docker compose … --profile portal up -d --no-build --no-deps portal`.
    - Binnen 5 min zeigt `docker inspect --format '{{.State.Health.Status}}' bewerbung-portal` `healthy`.
    - `docker top bewerbung-portal` zeigt Xvfb und den Worker, kein x11vnc, kein websockify.
  - Lief er nicht: nicht starten; Felix entscheidet. Ohne Worker sagt die Karte nach 10 min „Bot läuft nicht“.
- [ ] **Step 11: sales-claw.** `ssh offload-vm 'bash ~/sales-claw/deploy/update.sh'`. Erwartet: „ALLE PRUEFUNGEN GRUEN“.
- [ ] **Step 12: Abnahme mit Felix** (§12).
  - Die Karten zeigen keine Fenster-Knöpfe; `…/freigaben/bewerbung/fenster/seite` antwortet 410.
  - Alte Karten (BJAK, Denk Pharma) zeigen „Anzeige ↗“, sie werden nicht neu gelesen.
  - Eine neue echte Portal-Bewerbung zeigt Direktlink oder Grund. Felix schickt selbst ab und klickt „Habe ich selbst abgeschickt“. Der Lauf wird verbucht, obwohl der Not-Aus an ist; Mail-Versand bleibt gehalten.
- [ ] **Step 13: Board.** Ledger-Zeile nachtragen und den Claim schließen, wieder pathspec-begrenzt committen.

Schritt B kommt erst, wenn Schritt A ein paar echte Bewerbungen lang lief und Felix OK gibt (§11).

**Rückweg** (nur mit Felix' OK): die `*-vor-direktlink`-Images zurücktaggen und dieselben Dienste mit demselben `up -d --no-build --no-deps` neu erstellen. Die Datenbank nur aus der Sicherung zurückholen, wenn die Rückweg-Probe in Step 7 scheiterte.
