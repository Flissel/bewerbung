# Kompakte Karten und „Anzeige offline“ – Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Der Reiter „Bewerbungen“ zeigt jede offene Bewerbung als eine Zeile, die erst ein Klick aufklappt. Die Zentrale prüft zweimal am Tag, ob die Anzeige noch online ist. Ist sie nachweislich weg, bricht sie Mail-Karten ab und markiert Portal-Karten. Die 7-Tage-Regel entfällt.

**Architecture:** Teil 1 ist nur sales-claw. `_karte` und `_portal_karte` geben eine zugeklappte `<details>` mit Kennung und kurzem Stand aus. Die Weiterleitung nach einer Aktion trägt `bw_karte`, und genau diese Karte öffnet sich wieder. Teil 2: Ein neues Modul `anzeige_pruefung` in der Zentrale fragt je Tick höchstens zwei fällige Anzeigen ab. Es nutzt den gehärteten HTTPS-Weg aus `impressum`, mit eigenem User-Agent und ohne Rumpf. Die Ergebnisse landen in einer neuen Tabelle (Schema 14). Zwei eindeutige `weg` im Abstand von mindestens 6 h brechen eine Unterlagen-Karte über `freigaben.anzeige_offline_ablehnen` ab. Die Pult-API liefert Prüfstand und Abbruchgrund, sales-claw zeigt beides.

**Tech Stack:** Python 3.12, SQLite (Schema 13 → 14), FastAPI (Pult), Starlette-UI in `sales-mcp`, pytest.

**Spec:** `docs/superpowers/specs/2026-11-21-kompakte-karten-anzeige-offline-design.md` (Felix-OK 21.11.2026, Commit 8626db5). Lies sie vor jedem Task; sie ist die Autorität, dieser Plan ihre Umsetzung.

**Orte:**
- bewerbung: Worktree `C:/Users/User/Documents/Code/bewerbung/.worktrees/karten-offline`, Zweig `feat/karten-kompakt-anzeige-offline` (Basis master 8a1264e).
- sales-claw: Worktree `C:/Users/User/Desktop/Sabine/sales-claw/.worktrees/karten-kompakt`, Zweig `feat/karten-kompakt-anzeige-offline` (Basis `feat/stufe-1-fundament` d1c1ad6). Legt der Controller vor Task 1 an (`git worktree add -b feat/karten-kompakt-anzeige-offline .worktrees/karten-kompakt d1c1ad6`).
- Zeilenangaben beziehen sich auf 8a1264e bzw. d1c1ad6.

**Tests ausführen:**
- bewerbung, aus der Worktree-Wurzel: `PYTHONPATH="$PWD/src" ../../.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider <pfade>`. Das Editable der venv zeigt auf den Haupt-Checkout, darum `PYTHONPATH`.
- sales-claw: `sh <scratchpad>/pytest_karten.sh <pfade> -q`. Der Controller legt das Skript vor Task 1 nach dem Muster von `pytest_feedback.sh` an: neuer Worktree, Wegwerf-PG auf Port 47393. Werte im Skript nie ausgeben.

## Global Constraints

**Sicherheit und Daten**
- Die Abfrage geht nur per HTTPS auf Port 443, ohne Cookie, ohne Weiterleitung und mit User-Agent `bewerbung-zentrale/1 (+anzeige)`. Den Rumpf liest sie nie.
- Nie angefragt werden: keine Adresse, nicht `https`, ein anderer Port als 443, Nutzer/Passwort in der Adresse, IP statt Name, und ein Host in `VERBOTENE_HOSTS` (`linkedin.com`, `stepstone.de`, `indeed.com`, `indeed.de`, auch Subdomains).
- Je Prüfung gibt es genau eine IP, die erste öffentliche. Eine nicht öffentliche IP, ein DNS-Fehler oder jede Ausnahme ergibt `unklar`.
- `weg` sind nur die Status 404 und 410, `online` nur 200. Alles andere ist `unklar`; `unklar` bricht nie ab und setzt nichts zurück.
- Fällig ist eine Prüfung 12 h nach der letzten Prüfung. Ist das letzte eindeutige Ergebnis `weg`, schon 6 h danach. Offline heißt: Die beiden letzten eindeutigen Ergebnisse sind `weg` und liegen mindestens 6 h auseinander.
- Je Tick laufen höchstens 2 Abfragen. Nach 45 s Laufzeit des Schritts beginnt keine neue mehr. Der Schritt läuft auch bei Not-Aus und unabhängig von `BEWERBUNG_AUTONOM`, `BEWERBUNG_VERSAND` und `BEWERBUNG_PORTAL`.
- Portal-Karten werden nie abgebrochen und bekommen nie ein `anzeige.offline`. Ein Abbruch verschickt nie etwas und schreibt keine Mail.
- Ins Log kommen nur Host, Code, Bewerbungs-Kennung und Typnamen von Ausnahmen. Nie ein Rumpf, ein Pfad, ein Query oder ein Ausnahmetext.
- Keine Zugangsdaten in Dateien, Konfiguration oder Commits; neue Geheimnisse braucht es nicht.

**Feste Texte (wörtlich)**
- Kurzer Stand, Unterlagen-Karte: „Freigabe nötig“, „Wartet auf Durchsicht“, „Feedback läuft“, „Überarbeitung gescheitert“, „Feedback nicht umsetzbar“, „Empfänger prüfen“, „bereit · Not-Aus hält“, „bereit · geht HH:MM raus“, „bereit“, „Fragen offen“.
- Kurzer Stand, Portal-Karte: „Anzeige offline“, „Unklar, ob abgeschickt“, „Bot läuft nicht“, „bereit · Hindernis“, „bereit · Datum prüfen“, dazu die Wörter aus `PORTAL_ZUSTAENDE` und „Selbst bewerben“.
- Ab Teil 2, beide Karten: „Anzeige offline“.
- Prüfzeile in der aufgeklappten Karte: „Anzeige online (geprüft HH:MM)“, „Anzeige meldet 410 – zweite Prüfung ab HH:MM“, „Anzeige offline (410)“, „Anzeige ließ sich nicht prüfen (geprüft HH:MM)“. Nur als Schutz, falls ein Code fehlt: „Anzeige scheint offline – zweite Prüfung ab HH:MM“ bzw. „Anzeige offline“.
- Verlauf: „Abgebrochen – Anzeige offline (410)“ mit „Anzeige ↗“.
- Tagesübersicht: Überschrift „Anzeige offline“, Zeile „- 1 Bewerbung abgebrochen, die Anzeige ist nicht mehr online“ bzw. „- N Bewerbungen abgebrochen, die Anzeigen sind nicht mehr online“.
- Statt „410“ steht jeweils der gespeicherte Code (404 oder 410).

**Git**
- `profil/` nie committen, `scripts/lebenslauf_korrektur_2026_09_30.py` nie stagen. `.superpowers/` und `graphify-out/` nie stagen, auch nicht mit `-f`. Nie `--no-verify`.
- Commits sind conventional. Die Nachricht endet mit dem Absatz `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (eigenes `-m`).
- Nur die Dateien des Tasks stagen (`git add <pfade>`, nie `-A`).
- Push, Merge und Ausrollen nur mit Felix' OK.

**Entscheidungen beim Planen** (wo die Spec dem Bauenden etwas überlässt, §8, oder schweigt):
1. **Stand-Wörter:** wie in der Tabelle von Task 1. Warnungen gehen vor neutrale Stände.
2. **Kennung im Link:** `bw_karte` öffnet nur, was auf `[A-Za-z0-9_-]{1,80}` passt und als offene Karte vorkommt. Jede andere Kennung führt wie heute auf `#bewerbungen`.
3. **Modul und Tabelle:** Das Modul heißt `src/bewerbung/zentrale/anzeige_pruefung.py`, die Tabelle `anzeige_pruefungen`.
4. **Import-Kreis:** `pult_daten` importiert `anzeige_pruefung`, darum importiert `anzeige_pruefung` weder `pult_daten` noch `portal_weg`.
   - `VERBOTENE_HOSTS` steht dort ein zweites Mal; ein Test hält beide gleich (wie `LEBENSZEICHEN_GRENZE`).
   - Die Kandidaten liefert `pult_daten.offene_anzeigen`, mit derselben SQL wie die Karten. `betrieb` importiert `pult_daten` erst im Tick-Schritt (wie `autonomie.bereitschaft`).
5. **Verlauf je Bewerbung, nicht je Fassung:** Die Prüfreihe gilt für die Bewerbung über alle Fassungen, denn die Anzeige bleibt dieselbe. Die Fassung wird nur mitgeschrieben.
6. **Abbruch ohne neue Abfrage:** Ist eine Unterlagen-Karte nach den gespeicherten Zeilen schon offline (etwa wenn ein früherer Abbruch an einer gesperrten DB scheiterte), bricht der Schritt sie ab, bevor er abfragt.
7. **Healthcheck:** `HOECHSTALTER_S` wird 600. Rechnung: 532,5 s + 45 s Startgrenze + 20 s `ABRUF_FRIST` der letzten Abfrage = 597,5 s, aufgerundet auf die nächste Zehnerstelle. Bleibt unter der Lease von 900 s.
8. **Opt-in im Tick:** `tick_und_zustellen` bekommt `anzeige: AnzeigeAbruf | None = None`. Nur `schleife` übergibt den echten Abruf. So gehen bestehende Tests nie ins Netz.
9. **7-Tage-Regel:** Der Teil `verfall` und `freigaben.autonom_ablehnen` samt `AutonomGrund` fallen weg.
   - Erhalten bleiben `FRAGEN_VERFALL`, `VERFALLEN` und `VERFALLEN_TEXT`; mit ihnen lesen sich alte Ereignisse.
   - `AutonomBilanz.verfallen` und `TickBericht.autonom_verfallen` bleiben als Felder stehen, sind aber immer 0. So ändert sich die JSON-Zeile des Ticks nicht.
10. **Tagesübersicht:** ein eigener Abschnitt „Anzeige offline“ mit einer Zählzeile (Spec §6.5). Der Verbrauch durch `zentrale:anzeige` steht nicht zusätzlich unter „Gestoppt oder verfallen“.
11. **Ältere Gegenstücke:** Eine sales-ui ohne Teil 2 ignoriert die neuen Felder. Eine sales-ui mit Teil 2 an einer alten Zentrale zeigt ohne `anzeige`/`grund` nichts Neues.

## Review Focus

1. **Eine böse oder fremde `bw_karte`** (`"><script>`, 81 Zeichen, eine Kennung, die keine offene Karte ist) öffnet nichts, landet nie in der Seite und macht aus der Weiterleitung kein `#karte-…`. Tests: Task 2.
2. **Adressen, die nie angefragt werden dürfen** (Port, Nutzer, IP, http, Subdomain von LinkedIn, Punkt am Ende, Leerzeichen): Der Abrufer wird nie gerufen, es entsteht keine Zeile. Tests: Task 4 (`pruefbare_adresse`) und Task 8 (Schritt).
3. **Wettlauf mit Felix:** Er entscheidet, nachdem die Kandidatenliste gelesen wurde und bevor abgebrochen wird. Dann passiert nichts, es ist kein Fehler, und es gibt kein `anzeige.offline`. Tests: Task 6 und Task 8.
4. **Gemischte Stände beim Ausrollen:** Eine alte Zentrale liefert kein `anzeige` und kein `grund`. Eine Karte ohne diese Felder sieht dann aus wie nach Teil 1, und die Pult-API bricht keine ältere sales-ui. Tests: Task 7 (Schlüssel) und Task 10 (fehlende Felder).
5. **Eine Portal-Karte mit Anzeige offline** wird nie abgebrochen, bekommt kein Ereignis und läuft weiter. Ihre Zeile ist rot und kommt zurück auf neutral, sobald die Anzeige wieder `online` meldet. Tests: Task 8 und Task 10.

---

## Teil 1: Kompakte Karten (nur sales-claw)

### Task 1: Zugeklappte Karte mit kurzem Stand

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py` (`_portal_karte` 834–856, `_karte` 880–950; neue Funktionen davor)
- Modify: `sales-mcp/ui.py` (CSS nach Zeile 2030)
- Test: `sales-mcp/tests/test_freigabe_bewerbung.py`

**Interfaces:**
- Produces:
  - `_kurzstand(ui, k: dict, not_aus: bool) -> tuple[str, str] | None`: (Klasse `""` oder `"warn"`, Text).
  - `_portal_kurzstand(ui, k: dict) -> tuple[str, str] | None`.
  - `_kopf(ui, k: dict, etikett: str, stand: tuple[str, str] | None, *, offen: bool = False) -> str`: alles bis einschließlich `</summary>`.
  - Task 2 nutzt `offen`; Task 10 erweitert beide Kurzstand-Funktionen.

**Stand-Tabelle, Unterlagen-Karte** (der erste Treffer gilt):

| # | Bedingung | Stand |
|---|---|---|
| 1 | `_ueberarbeitung(k) == "gescheitert"` | warn „Überarbeitung gescheitert“ |
| 2 | `_ueberarbeitung(k) == "abgelehnt"` | warn „Feedback nicht umsetzbar“ |
| 3 | `autonom.stand == "empfaenger_pruefen"` oder `versand.warnung` ist Text | warn „Empfänger prüfen“ |
| 4 | `autonom.stand == "bereit"` und `not_aus` | warn „bereit · Not-Aus hält“ |
| 5 | `wartet_auf_durchsicht` | „Wartet auf Durchsicht“ |
| 6 | `_ueberarbeitung(k)` in (`wartet`, `laeuft`) oder `autonom.stand == "feedback_offen"` | „Feedback läuft“ |
| 7 | `autonom.stand == "bereit"` | „bereit · geht {_uhrzeit} raus“, ohne lesbares `faellig_am` nur „bereit“ |
| 8 | `autonom.stand == "offene_fragen"` | „Fragen offen“ |
| 9 | `autonom` ist kein dict, oder `stand == "nach_feedback"` | „Freigabe nötig“ |
| – | sonst (unbekannter Autonomie-Stand) | `None` |

**Stand-Tabelle, Portal-Karte** (nach `p = k["portal"]`, der erste Treffer gilt):

| Bedingung | Stand |
|---|---|
| `zustand == "offline"` | warn „Anzeige offline“ |
| `zustand == "unklar"` | warn „Unklar, ob abgeschickt“ |
| `zustand == "wartet_auf_worker"` und `_bot_laeuft_nicht(p)` | warn „Bot läuft nicht“ |
| `zustand == "bereit"`, Hindernis nicht in `_KEIN_HINDERNIS` | warn „bereit · Hindernis“ |
| `zustand == "bereit"`, `briefdatum_alter_tage` ≥ `BRIEFDATUM_HINWEIS_AB_TAGE` | warn „bereit · Datum prüfen“ |
| `zustand == "selbst_bewerben"` | „Selbst bewerben“, warn genau dann, wenn `PORTAL_GRUENDE[grund]` die Klasse `warnung` hat (unbekannter Grund: warn) |
| `zustand` in `PORTAL_ZUSTAENDE` | (`""`, das Wort aus der Tabelle) |
| sonst | `None` |

**Markup der Zeile** (fest):
- `<details class="karte" id="karte-{e(application_id)}"[ open]><summary>{etikett}<b class="titel" title="{e(firma)} – {e(rolle)}">{e(firma)} – {e(rolle)}</b>{stand}</summary>`
- `{stand}` ist `<span class="stand">{e(text)}</span>`, `<span class="stand warn">{e(text)}</span>` oder leer.
- Ohne `application_id` als Text gibt es kein `id`-Attribut.
- Der Inhalt unter der `summary` bleibt Zeichen für Zeichen wie heute.

- [ ] **Step 1: Failing tests** in `tests/test_freigabe_bewerbung.py`:

```python
def test_karte_ist_eine_zugeklappte_zeile(client, falsch):
    s = _abschnitt(client)
    assert f'<details class="karte" id="karte-{BID}"><summary><span class="badge">E-Mail</span>' in s
    assert ('<b class="titel" title="Muster GmbH – Data Engineer">Muster GmbH – Data Engineer</b>'
            '<span class="stand">Freigabe nötig</span></summary>') in s
    assert 'class="karte" open' not in s and " open><summary>" not in s
    assert "Kein Spark-Projekt" in s            # der Inhalt ist noch da, nur zugeklappt


def test_kennung_im_id_attribut_ist_maskiert(client, falsch):
    falsch.karten = [karte(application_id=BOESE2)]
    s = _abschnitt(client)
    assert BOESE2 not in s and f'id="karte-{html.escape(BOESE2, quote=True)}"' in s


@pytest.mark.parametrize(("felder", "not_aus", "erwartet"), [
    ({}, False, ("", "Freigabe nötig")),
    ({"wartet_auf_durchsicht": True}, False, ("", "Wartet auf Durchsicht")),
    ({"ueberarbeitung": {"stand": "laeuft"}}, False, ("", "Feedback läuft")),
    ({"ueberarbeitung": {"stand": "gescheitert"}}, False, ("warn", "Überarbeitung gescheitert")),
    ({"ueberarbeitung": {"stand": "abgelehnt"}}, False, ("warn", "Feedback nicht umsetzbar")),
    ({"autonom": {"stand": "empfaenger_pruefen"}}, False, ("warn", "Empfänger prüfen")),
    ({"versand": {"kanal": "email", "an": "a@example.org", "warnung": "Freemail"}}, False,
     ("warn", "Empfänger prüfen")),
    ({"autonom": {"stand": "bereit", "faellig_am": None}}, True, ("warn", "bereit · Not-Aus hält")),
    ({"autonom": {"stand": "bereit", "faellig_am": None}}, False, ("", "bereit")),
    ({"autonom": {"stand": "bereit", "faellig_am": "2026-10-30T13:30:00+00:00"}}, False,
     ("", "bereit · geht 14:30 (30.10.) raus")),
    ({"autonom": {"stand": "offene_fragen"}}, False, ("", "Fragen offen")),
    ({"autonom": {"stand": "feedback_offen"}}, False, ("", "Feedback läuft")),
    ({"autonom": {"stand": "nach_feedback"}}, False, ("", "Freigabe nötig")),
    ({"autonom": {"stand": "kaputt"}}, False, None),
    ({"wartet_auf_durchsicht": True, "autonom": {"stand": "empfaenger_pruefen"}}, False,
     ("warn", "Empfänger prüfen")),
])
def test_kurzstand_unterlagen(felder, not_aus, erwartet):
    assert ui_freigabe_bewerbung._kurzstand(ui, karte(**felder), not_aus) == erwartet


@pytest.mark.parametrize(("felder", "erwartet"), [
    ({"zustand": "offline"}, ("warn", "Anzeige offline")),
    ({"zustand": "unklar"}, ("warn", "Unklar, ob abgeschickt")),
    ({"zustand": "wartet_auf_worker", "worker": {"laeuft": False, "seit": None}}, ("warn", "Bot läuft nicht")),
    ({"zustand": "wartet_auf_worker"}, ("", "Bot liest das Formular")),
    ({"zustand": "bereit", "hindernis": "captcha"}, ("warn", "bereit · Hindernis")),
    ({"zustand": "bereit", "briefdatum_alter_tage": 8}, ("warn", "bereit · Datum prüfen")),
    ({"zustand": "bereit"}, ("", "bereit")),
    ({"zustand": "frage_offen"}, ("", "Fragen offen")),
    ({"zustand": "selbst_bewerben", "grund": "captcha"}, ("warn", "Selbst bewerben")),
    ({"zustand": "selbst_bewerben", "grund": "felix"}, ("", "Selbst bewerben")),
    ({"zustand": "nix"}, None),
])
def test_kurzstand_portal(felder, erwartet):
    assert ui_freigabe_bewerbung._portal_kurzstand(ui, pkarte(**felder)) == erwartet


def test_portal_karte_ist_eine_zugeklappte_zeile(client, falsch):
    falsch.karten = [pkarte(zustand="unklar")]
    s = _abschnitt(client)
    assert (f'<details class="karte" id="karte-{BID}"><summary><span class="badge">Portal</span>'
            '<b class="titel" title="Muster GmbH – Data Engineer">Muster GmbH – Data Engineer</b>'
            '<span class="stand warn">Unklar, ob abgeschickt</span></summary>') in s


def test_zeile_hat_eigenes_css(client, falsch):
    r = client.get(SEITE)
    assert "#bewerbungen details.karte > summary .titel {" in r.text
    assert "#bewerbungen details.karte > summary .stand.warn {" in r.text
```

- [ ] **Step 2: Run, expect FAIL** – `sh <scratchpad>/pytest_karten.sh tests/test_freigabe_bewerbung.py -q -k "zeile or kurzstand or maskiert"`. Erwartet: FAIL (`_kurzstand` fehlt, `open` steht noch da).

- [ ] **Step 3: Implement** `_kurzstand`, `_portal_kurzstand` und `_kopf` in `ui_freigabe_bewerbung.py`. `_karte` und `_portal_karte` bauen ihren Kopf über `_kopf`. Die Uhrzeit liefert `_in_ortszeit(a.get("faellig_am"), lambda z: _uhrzeit(ui, z))`, wie in `_autonom`. Der Not-Aus kommt in `_karte` schon als `not_aus` an.

- [ ] **Step 4: CSS** in `ui.py` direkt nach `details.karte > summary .meta …` (Zeile 2030), nur unter `#bewerbungen`, damit andere Freigabe-Karten unberührt bleiben:

```css
/* Bewerbungen als Übersicht (21.11.2026): eine Zeile je Karte, gekürzt statt umgebrochen. */
#bewerbungen details.karte { padding: .3rem .8rem; margin: .35rem 0; }
#bewerbungen details.karte > summary { flex-wrap: nowrap; min-width: 0; }
#bewerbungen details.karte > summary .badge { flex: none; }
#bewerbungen details.karte > summary .titel { flex: 1 1 auto; min-width: 0; overflow: hidden;
                                              text-overflow: ellipsis; white-space: nowrap; }
#bewerbungen details.karte > summary .stand { flex: 0 1 auto; max-width: 45%; overflow: hidden;
                                              text-overflow: ellipsis; white-space: nowrap;
                                              font-weight: 400; font-size: .85rem;
                                              color: var(--gedaempft); }
#bewerbungen details.karte > summary .stand.warn { color: var(--fehler_schrift); font-weight: 600; }
```

- [ ] **Step 5: Run** – zuerst die Tests aus Step 1, dann die ganze Datei `tests/test_freigabe_bewerbung.py`. Bestehende Tests, die `<details class="karte" open><summary>` erwarten, bekommen das neue Markup. An ihren übrigen Erwartungen ändert sich nichts. Erwartet: PASS.

- [ ] **Step 6: Am Bildschirm prüfen** – lokale UI aus dem Worktree mit Attrappe der Zentrale, wie in der Suite. Breite 360 px und Desktop: Die Zeile bleibt einzeilig, lange Namen enden mit „…“, und der rote Stand ist lesbar. Ist das lokal nicht startbar, kommt die Sichtprüfung in die Abnahme (Task 3) und wird im Bericht genannt.

- [ ] **Step 7: Commit**
```bash
git add sales-mcp/ui_freigabe_bewerbung.py sales-mcp/ui.py sales-mcp/tests/test_freigabe_bewerbung.py
git commit -m "feat(ui): Bewerbungen als zugeklappte Zeilen mit kurzem Stand" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 2: Die bearbeitete Karte ist nach dem Neuladen wieder offen

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py` (`_karte`, `_portal_karte`, `_abschnitt` 1219–1263, `routen.ziel` 1269, `abschicken` 1291 ff., die Karten-Routen)
- Test: `sales-mcp/tests/test_freigabe_bewerbung.py`

**Interfaces:**
- Consumes: `_kopf(..., offen=...)` aus Task 1.
- Produces:
  - `_KARTE = re.compile(r"[A-Za-z0-9_-]{1,80}")`.
  - `_karte(ui, k, not_aus=False, *, offen=False, meldung="")` und `_portal_karte(ui, k, *, offen=False, meldung="")`. `meldung` ist fertiges HTML aus `_hinweis` und steht direkt nach `</summary>`.
  - `ziel(hinweis, grund="", karte=None)`. `abschicken(..., karte: str | None = None)` reicht `karte` an jedes `ziel` weiter.

**Verhalten:**
- Passt `karte` auf `_KARTE`, ist das Ziel `/freigaben?bw_hinweis=…[&bw_grund=…]&bw_karte=<karte>#karte-<karte>`; die Reihenfolge der Parameter gibt `urlencode` vor. Sonst bleibt alles wie heute mit `#bewerbungen`.
- `karte=request.path_params["bid"]` übergeben genau die Karten-Routen: `senden` (freigeben, nicht-bewerben, stoppen), `feedback`, `versandziel`, `antworten` und `portal_aktion`. Das gilt auch für ihre direkten `ziel(...)`-Aufrufe (heute Zeilen 1374, 1452, 1507, 1511, 1609, 1613).
- Lauf- und Not-Aus-Routen bleiben bei `#bewerbungen`.
- In `_abschnitt` kommt `bw_karte` aus den Query-Parametern. Passt der Wert auf `_KARTE` und ist er die `application_id` einer offenen Karte, bekommt genau diese Karte `offen=True` und `meldung=hinweis`. Die Meldung oben bleibt zusätzlich stehen. Andere Werte werden ignoriert.

- [ ] **Step 1: Failing tests:**

```python
def test_freigeben_springt_zur_karte(client, falsch):
    # wie der bestehende Freigeben-Test (Zeile ~457), nur mit neuer Erwartung:
    ...
    assert r.headers["location"] == f"/freigaben?bw_hinweis=freigegeben&bw_karte={BID}#karte-{BID}"


def test_abgelehnt_mit_grund_springt_zur_karte(client, falsch):
    ...  # wie Zeile ~1145 (409 mit Code)
    assert r.headers["location"] == (
        f"/freigaben?bw_hinweis=abgelehnt&bw_grund={grund}&bw_karte={BID}#karte-{BID}")


def test_lauf_und_not_aus_bleiben_beim_abschnitt(client, falsch):
    ...  # wie Zeilen ~1594 und ~1603
    assert r.headers["location"] == "/freigaben?bw_hinweis=lauf_gestartet#bewerbungen"


def test_kennung_ausserhalb_des_musters_springt_nicht(client, falsch):
    r = client.post("/freigaben/bewerbung/b%22x/freigeben", data={...gleiche Felder...},
                    follow_redirects=False)
    assert r.status_code in (303, 422)
    if r.status_code == 303:
        assert r.headers["location"].endswith("#bewerbungen") and "bw_karte" not in r.headers["location"]


def test_bw_karte_oeffnet_genau_diese_karte_mit_meldung(client, falsch):
    falsch.karten = [karte(), karte(application_id=BID2, firma="Zweit AG")]
    s = _abschnitt(client, f"/freigaben?bw_hinweis=schon_entschieden&bw_karte={BID}")
    assert f'<details class="karte" id="karte-{BID}" open><summary>' in s
    assert f'<details class="karte" id="karte-{BID2}"><summary>' in s
    innen = s.split(f'id="karte-{BID}" open><summary>')[1].split("</summary>", 1)[1]
    assert innen.startswith('<div class="warnung">Schon entschieden – Seite neu laden.</div>')
    assert s.count("Schon entschieden – Seite neu laden.") == 2


def test_portal_aktion_springt_zur_karte(client, falsch):
    falsch.karten = [pkarte()]
    ...  # wie ein bestehender Portal-POST (am-pc)
    assert r.headers["location"].endswith(f"&bw_karte={BID}#karte-{BID}")


@pytest.mark.parametrize("wert", ["bw-9999", BOESE, BOESE2, "x" * 81, ""])
def test_bw_karte_fremd_oder_boese_oeffnet_nichts(client, falsch, wert):
    s = _abschnitt(client, "/freigaben?bw_karte=" + urllib.parse.quote(wert))
    assert " open><summary>" not in s
    assert BOESE not in s and "onerror=1" not in s
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** wie unter **Verhalten**.
- [ ] **Step 4: Bestehende Erwartungen nachziehen.** Jede `location`-Erwartung einer Karten-Aktion bekommt `&bw_karte={BID}` (bzw. die Kennung der Karte) und `#karte-…` statt `#bewerbungen`. Betroffen sind heute etwa die Zeilen 457, 464, 562, 573–574, 673, 684, 1090, 1128, 1145, 1163, 1205, 1661, 1673 und 1883 sowie die Portal-POSTs ab 2976. Lauf und Not-Aus bleiben unverändert. Keine andere Erwartung ändern.
- [ ] **Step 5: Run** – die ganze Datei, dann die ganze sales-mcp-Suite. Erwartet: PASS. Eine Rot-Meldung, die nichts mit diesem Task zu tun hat, kommt mit Namen in den Bericht.
- [ ] **Step 6: Commit**
```bash
git add sales-mcp/ui_freigabe_bewerbung.py sales-mcp/tests/test_freigabe_bewerbung.py
git commit -m "feat(ui): bearbeitete Bewerbungskarte nach dem Neuladen wieder offen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 3: Teil 1 ausrollen (nur mit Felix' OK je Schritt)

Kein neuer Code. Jeder Schritt beginnt erst nach Felix' ausdrücklichem OK.

- [ ] **Step 1:** Die ganze sales-mcp-Suite ist im Worktree grün. Felix bekommt den Diffstat.
- [ ] **Step 2: Mergen** – Vorschlag wie zuletzt: lokal. Hauptcheckout auf `feat/stufe-1-fundament`, dann `git merge --no-ff feat/karten-kompakt-anzeige-offline`. Die Suite auf dem Merge ist grün, dann pushen. PR nur auf Felix' Wunsch; die Beschreibung endet mit `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. CI nicht selbst abfragen, kein Auto-Merge.
- [ ] **Step 3: Board-Claim.**
  - `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md` lesen. Bei einem fremden aktiven Claim auf VM oder sales-ui anhalten und Felix fragen.
  - Sonst die Zeile `cc-karten-kompakt-teil1` (offload-vm, sales-ui) eintragen.
  - Pathspec-begrenzt committen: `git -C C:/Users/User/Desktop/secondbrain add -- 00_Meta/002_Koordination_Live.md`, dann `git -C … commit -m "koordination: Claim cc-karten-kompakt-teil1" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- 00_Meta/002_Koordination_Live.md`.
- [ ] **Step 4:** `ssh offload-vm 'bash ~/sales-claw/deploy/update.sh'`. Erwartet: „ALLE PRUEFUNGEN GRUEN“.
- [ ] **Step 5: Abnahme mit Felix.**
  - Alle Bewerbungen stehen als Zeilen da; ein Klick zeigt alles wie vorher.
  - Nach einer Aktion (etwa „Am PC erledigen“ oder Feedback) ist dieselbe Karte offen, und die Meldung steht in ihr.
  - Am Handy ist die Zeile einzeilig.
- [ ] **Step 6: Board.** Ledger-Zeile nachtragen, den Claim schließen (Muster-`sed`, keine Zeilennummern), pathspec-begrenzt committen.

**Rückweg** (nur mit Felix' OK): Den Merge auf `feat/stufe-1-fundament` mit `git revert -m 1 <merge>` zurücknehmen, pushen und `update.sh` erneut laufen lassen.

---

## Teil 2: Anzeige offline → abbrechen (bewerbung, dann sales-claw)

### Task 4: Die Abfrage – `impressum` mit eigenem User-Agent, `anzeige_pruefung` Grundteil

**Files:**
- Modify: `src/bewerbung/zentrale/impressum.py:380-430` (`_https_get`)
- Create: `src/bewerbung/zentrale/anzeige_pruefung.py`
- Test: `tests/test_zentrale_impressum.py`, Create: `tests/test_zentrale_anzeige_pruefung.py`

**Interfaces:**
- Produces:
  - `impressum._https_get(url, host, ip, *, user_agent: str = USER_AGENT, rumpf_lesen: bool = True) -> tuple[int, dict[str, str], bytes]`. Mit `rumpf_lesen=False` ist der Rumpf immer `b""` und es wird nichts davon gelesen.
  - In `anzeige_pruefung`:
    - `USER_AGENT = "bewerbung-zentrale/1 (+anzeige)"`
    - `VERBOTENE_HOSTS = ("linkedin.com", "stepstone.de", "indeed.com", "indeed.de")`
    - `Ergebnis = Literal["online", "weg", "unklar"]`
    - `StatusAbrufer = Callable[[str, str, str], int]`
    - `@dataclass(frozen=True) class Kandidat: application_id: str; fassung: int; bindung: str; url: object; portal: bool`
    - `@dataclass(frozen=True) class AnzeigeAbruf: aufloeser: impressum.Aufloeser = impressum._dns; abrufer: StatusAbrufer = _status_abrufen`
    - `einordnen(status: int) -> Ergebnis`
    - `pruefbare_adresse(url: object) -> tuple[str, str] | None` liefert (Adresse, Host klein ohne Punkt am Ende).
    - `abfragen(url: str, host: str, abruf: AnzeigeAbruf) -> tuple[Ergebnis, str]` liefert (Ergebnis, Code).

**Codes von `abfragen`:**
- Der HTTP-Status als Text (`"410"`).
- `"nicht_oeffentlich"` (`impressum.ImpressumFehler` aus `_oeffentliche_adressen`; dann gibt es keine Abfrage) und `"dns"` (keine Adresse).
- Ausnahmen des Abrufers: `TimeoutError` → `"zeitlimit"`, `ssl.SSLError` → `"tls"`, sonstiger `OSError` → `"verbindung"`, `http.client.HTTPException` → `"http"`, jede andere `Exception` → `"fehler"`. Die Reihenfolge der Prüfung ist genau diese.
- Abgefragt wird nur die erste geprüfte IP.
- Log auf `info`: `Anzeige: <host> <code>`.

**`pruefbare_adresse` gibt None für:**
- einen Wert, der kein Text ist, nicht druckbar ist, Leerraum enthält oder länger als 2000 Zeichen ist;
- ein Schema außer `https`, Nutzer oder Passwort, einen Port außer `None`/443, keinen Host;
- einen Host, der eine IP ist (`ipaddress.ip_address` gelingt), oder einen verbotenen Host (gleich oder Subdomain, nach `rstrip(".")`).

- [ ] **Step 1: Failing tests.**

In `tests/test_zentrale_impressum.py` (mit der vorhandenen `tls`-Fixture):
```python
def test_https_get_mit_eigenem_user_agent_liest_keinen_rumpf(tls):
    tls["antwort"] = _http("200 OK", ["Content-Type: text/html", "Content-Length: 5"], b"hallo")
    status, _kopf, rumpf = impressum._https_get(
        "https://jobs.example.org/4711", "jobs.example.org", OEFFENTLICH,
        user_agent="bewerbung-zentrale/1 (+anzeige)", rumpf_lesen=False)
    assert (status, rumpf) == (200, b"")
    zeilen = tls["socket"].gesendet.decode("ascii").split("\r\n")
    assert "User-Agent: bewerbung-zentrale/1 (+anzeige)" in zeilen
```
In `tests/test_zentrale_anzeige_pruefung.py`. Die Netz-Attrappe sieht so aus:
```python
class Netz:
    def __init__(self, ips=("93.184.216.34",), status=200, fehler=None):
        self.ips, self.status, self.fehler = list(ips), status, fehler
        self.gefragt, self.abrufe = [], []
    def aufloeser(self, host): self.gefragt.append(host); return list(self.ips)
    def abrufer(self, url, host, ip):
        self.abrufe.append((url, host, ip))
        if self.fehler is not None: raise self.fehler
        return self.status
    def abruf(self): return AnzeigeAbruf(self.aufloeser, self.abrufer)
```
Die Tests:
```python
@pytest.mark.parametrize(("status", "erwartet"), [
    (404, "weg"), (410, "weg"), (200, "online"), (204, "unklar"), (301, "unklar"), (302, "unklar"),
    (401, "unklar"), (403, "unklar"), (429, "unklar"), (500, "unklar"), (503, "unklar")])
def test_einordnen(status, erwartet): assert einordnen(status) == erwartet

@pytest.mark.parametrize("url", [None, 4711, "", "http://jobs.example.org/1",
    "https://jobs.example.org:8443/1", "https://u:p@jobs.example.org/1", "https://93.184.216.34/1",
    "https://[2606:2800:220:1::1]/1", "https://www.linkedin.com/jobs/1", "https://de.linkedin.com/x",
    "https://linkedin.com./x", "https://www.stepstone.de/x", "https://de.indeed.com/x",
    "https://indeed.de/x", "https://jobs.example.org/a b", "https://jobs.example.org/\x00",
    "https://jobs.example.org/" + "a" * 2000])
def test_nie_pruefbar(url): assert pruefbare_adresse(url) is None

def test_pruefbar():
    assert pruefbare_adresse("https://www.arbeitnow.com/jobs/x?y=1") == (
        "https://www.arbeitnow.com/jobs/x?y=1", "www.arbeitnow.com")
    assert pruefbare_adresse("https://Jobs.Example.org:443/1")[1] == "jobs.example.org"
    assert pruefbare_adresse("https://notlinkedin.com/x") is not None

def test_abfragen_fragt_nur_die_erste_ip():
    netz = Netz(ips=("93.184.216.34", "93.184.216.35"), status=410)
    assert abfragen("https://jobs.example.org/1", "jobs.example.org", netz.abruf()) == ("weg", "410")
    assert netz.abrufe == [("https://jobs.example.org/1", "jobs.example.org", "93.184.216.34")]

@pytest.mark.parametrize(("fehler", "code"), [(TimeoutError(), "zeitlimit"), (ssl.SSLError(), "tls"),
    (ConnectionResetError(), "verbindung"), (http.client.BadStatusLine("x"), "http"), (ValueError(), "fehler")])
def test_abfragen_fehler_ist_unklar(fehler, code):
    assert abfragen("https://jobs.example.org/1", "jobs.example.org", Netz(fehler=fehler).abruf()) == ("unklar", code)

def test_nicht_oeffentliche_ip_wird_nicht_abgefragt():
    netz = Netz(ips=("10.0.0.1",))
    assert abfragen("https://jobs.example.org/1", "jobs.example.org", netz.abruf()) == ("unklar", "nicht_oeffentlich")
    assert netz.abrufe == []

def test_ohne_adresse_ist_unklar():
    assert abfragen("https://jobs.example.org/1", "jobs.example.org", Netz(ips=()).abruf()) == ("unklar", "dns")

def test_verbotene_hosts_wie_portal_weg():
    from bewerbung.zentrale import portal_weg
    assert anzeige_pruefung.VERBOTENE_HOSTS == portal_weg.VERBOTENE_HOSTS

def test_echter_abruf_nutzt_die_gehaerteten_helfer(monkeypatch):
    gesehen = {}
    def falsch_get(url, host, ip, *, user_agent, rumpf_lesen):
        gesehen.update(user_agent=user_agent, rumpf_lesen=rumpf_lesen); return 404, {}, b""
    monkeypatch.setattr(impressum, "_https_get", falsch_get)
    assert AnzeigeAbruf().aufloeser is impressum._dns
    assert AnzeigeAbruf().abrufer("https://a.example.org/", "a.example.org", "93.184.216.34") == 404
    assert gesehen == {"user_agent": "bewerbung-zentrale/1 (+anzeige)", "rumpf_lesen": False}
```
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
  - `_https_get`: Die neuen Schlüsselwort-Parameter wirken nur auf den User-Agent und auf `_lies_begrenzt`. Ohne die Parameter verhält sich die Funktion wie bisher.
  - `anzeige_pruefung`: Der Modulkopf beschreibt die Regeln aus den Global Constraints. Nur Standardbibliothek, `impressum` und (ab Task 5) `datenbank`, `freigaben`, `modelle`. **Kein** Import von `pult_daten` oder `portal_weg`.
  - `_status_abrufen(url, host, ip) -> int` ruft `impressum._https_get(url, host, ip, user_agent=USER_AGENT, rumpf_lesen=False)[0]`. Die Attribute werden zur Laufzeit nachgeschlagen, damit der Monkeypatch im Test greift.
- [ ] **Step 4: Run** – beide Testdateien. Erwartet: PASS, auch alle bestehenden Impressum-Tests.
- [ ] **Step 5: Commit** `feat(zentrale): Anzeige-Abfrage mit eigenem User-Agent und ohne Rumpf`.

### Task 5: Schema 14 – Prüfungen speichern und lesen

**Files:**
- Modify: `src/bewerbung/zentrale/schema.py` (`SCHEMA_VERSION`, neue Migration nach `_initialize_v13`, Aufruf in `initialize_schema` Zeile 446)
- Modify: `src/bewerbung/zentrale/anzeige_pruefung.py`
- Test: `tests/test_zentrale_anzeige_pruefung.py`, `tests/test_zentrale_schema.py` und jede Datei, die Schema 13 festschreibt: `tests/test_zentrale_web.py:708`, `tests/test_agent_dienst.py:724`, `tests/test_zentrale_portal_laeufe.py:96`, `tests/test_portal_freigabe.py`. Suche nach `13` neben `schema`/`version`.

**Interfaces:**
- Consumes: `Ergebnis` aus Task 4.
- Produces:
  - `TAKT = timedelta(hours=12)` und `WEG_ABSTAND = timedelta(hours=6)`.
  - `@dataclass(frozen=True) class Lage`, mit den Feldern:
    - `letzte_pruefung: datetime | None`
    - `letzte_eindeutig: Literal["online", "weg"] | None`
    - `eindeutig_code: str | None`
    - `offline: bool`
    - `erste_weg: datetime | None`
    - `zweite_weg: datetime | None`
    - `naechste_ab: datetime | None`
  - `vermerken(repository, application_id: str, *, fassung: int, adresse: str, ergebnis: Ergebnis, code: str, am: datetime) -> None`: eigene Transaktion über `datenbank.schreibtransaktion`; `am` ohne Zeitzone ist ValueError.
  - `lage(repository, application_id: str) -> Lage`.
  - `faellig(lage: Lage, jetzt: datetime) -> bool`: wahr ohne Prüfung oder wenn `jetzt >= naechste_ab`.
  - `darstellung(repository, application_id: str) -> dict[str, object] | None` mit den Schlüsseln `letzte`, `code`, `geprueft_am`, `offline` und `naechste_ab`. Zeiten sind UTC-ISO. Ohne Prüfung ist das Ergebnis None.

**Migration 14** (nur `CREATE … IF NOT EXISTS`, atomar unter `BEGIN IMMEDIATE`, Vermerk `14`, wie `_initialize_v13`):
```sql
CREATE TABLE IF NOT EXISTS anzeige_pruefungen (
  pruefung_id INTEGER PRIMARY KEY AUTOINCREMENT,
  application_id TEXT NOT NULL REFERENCES applications(application_id),
  fassung INTEGER NOT NULL,
  adresse TEXT NOT NULL CHECK (substr(adresse, 1, 8) = 'https://' AND length(adresse) <= 2000),
  geprueft_am TEXT NOT NULL,
  ergebnis TEXT NOT NULL CHECK (ergebnis IN ('online', 'weg', 'unklar')),
  code TEXT NOT NULL CHECK (length(code) BETWEEN 1 AND 40)
);
CREATE INDEX IF NOT EXISTS anzeige_pruefungen_bewerbung
  ON anzeige_pruefungen(application_id, pruefung_id);
```

**Regeln von `lage`:**
- Die Zeilen der Bewerbung werden nach `pruefung_id` gelesen. Eine Zeile mit unlesbarer Zeit fällt weg.
- `letzte_pruefung` ist die Zeit der letzten Zeile.
- „Eindeutig“ sind die Zeilen mit `online` oder `weg`. `letzte_eindeutig` und `eindeutig_code` kommen von der letzten eindeutigen Zeile.
- `offline` heißt: Die beiden letzten eindeutigen sind `weg` und liegen ≥ `WEG_ABSTAND` auseinander. Dann sind `erste_weg` und `zweite_weg` ihre Zeiten.
- `naechste_ab = letzte_pruefung + (WEG_ABSTAND wenn letzte_eindeutig == "weg" sonst TAKT)`.

- [ ] **Step 1: Failing tests.** Fixture `repo`: `ZentraleRepository.open(tmp_path / "z.sqlite3")` plus eine Bewerbung `BID`. Anlegen wie die `pult`-Fixture in `tests/test_zentrale_pult_daten.py` (`_vorlegen`); das Minimum reicht. `T0 = datetime(2026, 11, 21, 8, 0, tzinfo=timezone.utc)`. Die Hilfe `_reihe(repo, *(stunden, ergebnis, code))` ruft `vermerken` mit `am=T0 + timedelta(hours=stunden)`.
```python
def test_ohne_pruefung_faellig_ohne_darstellung(repo):
    l = lage(repo, BID); assert l.letzte_pruefung is None and not l.offline and faellig(l, T0)
    assert darstellung(repo, BID) is None

def test_online_naechste_nach_12_stunden(repo):
    _reihe(repo, (0, "online", "200")); l = lage(repo, BID)
    assert l.naechste_ab == T0 + timedelta(hours=12)
    assert not faellig(l, T0 + timedelta(hours=11, minutes=59)) and faellig(l, T0 + timedelta(hours=12))

def test_nach_weg_naechste_nach_6_stunden(repo):
    _reihe(repo, (0, "weg", "410")); l = lage(repo, BID)
    assert (l.naechste_ab, l.offline) == (T0 + timedelta(hours=6), False)

def test_zweimal_weg_mit_6_stunden_ist_offline(repo):
    _reihe(repo, (0, "weg", "410"), (6, "weg", "410")); l = lage(repo, BID)
    assert (l.offline, l.erste_weg, l.zweite_weg, l.eindeutig_code) == (True, T0, T0 + timedelta(hours=6), "410")

def test_zweimal_weg_unter_6_stunden_ist_nicht_offline(repo):
    _reihe(repo, (0, "weg", "410"), (5, "weg", "410")); assert not lage(repo, BID).offline

def test_unklar_dazwischen_zaehlt_nicht(repo):
    _reihe(repo, (0, "weg", "410"), (3, "unklar", "503"), (6, "weg", "404"))
    l = lage(repo, BID); assert l.offline and l.eindeutig_code == "404"

def test_online_dazwischen_setzt_zurueck(repo):
    _reihe(repo, (0, "weg", "410"), (6, "online", "200"), (12, "weg", "410"))
    assert not lage(repo, BID).offline

def test_unklar_nach_weg_wiederholt_nach_6_stunden(repo):
    _reihe(repo, (0, "weg", "410"), (6, "unklar", "zeitlimit"))
    assert lage(repo, BID).naechste_ab == T0 + timedelta(hours=12)

def test_nur_unklar(repo):
    _reihe(repo, (0, "unklar", "403")); l = lage(repo, BID)
    assert (l.letzte_eindeutig, l.naechste_ab) == (None, T0 + timedelta(hours=12))

def test_darstellung(repo):
    _reihe(repo, (0, "weg", "410"))
    assert darstellung(repo, BID) == {"letzte": "weg", "code": "410", "geprueft_am": T0.isoformat(),
                                      "offline": False, "naechste_ab": (T0 + timedelta(hours=6)).isoformat()}

@pytest.mark.parametrize(("spalte", "wert"), [("ergebnis", "kaputt"), ("adresse", "http://x.example.org/")])
def test_tabelle_weist_falsches_ab(repo, spalte, wert):
    werte = {"ergebnis": "online", "adresse": "https://x.example.org/"} | {spalte: wert}
    with pytest.raises(sqlite3.IntegrityError):
        repo.connection.execute("INSERT INTO anzeige_pruefungen(application_id, fassung, adresse, geprueft_am,"
                                " ergebnis, code) VALUES (?, 1, ?, ?, ?, '200')",
                                (BID, werte["adresse"], T0.isoformat(), werte["ergebnis"]))
```
In `tests/test_zentrale_schema.py`:
- `SCHEMA_VERSION == 14`, die Liste der Versionen endet auf `…, 13, 14`.
- Zweimal `initialize_schema` legt nichts doppelt an.
- Eine Datenbank auf Stand 13 mit Daten wird ohne Verlust 14.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** Migration und die vier Funktionen.
- [ ] **Step 4: Schema-13-Festschreibungen auf 14** in den unter **Files** genannten Tests, sonst nichts.
- [ ] **Step 5: Run** – `tests/test_zentrale_anzeige_pruefung.py tests/test_zentrale_schema.py tests/test_zentrale_web.py tests/test_agent_dienst.py tests/test_zentrale_portal_laeufe.py tests/test_portal_freigabe.py`. Erwartet: PASS.
- [ ] **Step 6: Commit** `feat(zentrale): Schema 14 – Anzeige-Pruefungen speichern und auswerten`.

### Task 6: `freigaben.anzeige_offline_ablehnen`

**Files:**
- Modify: `src/bewerbung/zentrale/freigaben.py` (Konstanten oben bei `AKTEUR_AUTONOM`, Funktion nach `autonom_ablehnen`)
- Test: `tests/test_zentrale_freigaben.py`

**Interfaces:**
- Produces:
  - `AKTEUR_ANZEIGE = "zentrale:anzeige"`, `ANZEIGE_OFFLINE = "anzeige.offline"`, `_WIDERRUF_ANZEIGE = "anzeige_offline"`.
  - `anzeige_offline_ablehnen(repository, application_id: str, *, artifact_version: int, binding_sha256: str, status: int, erste_am: str, zweite_am: str) -> CommandRecord`.
- Verhalten wie `autonom_ablehnen`, mit diesen Unterschieden:
  - Akteur ist `AKTEUR_ANZEIGE`, der Widerrufsgrund `_WIDERRUF_ANZEIGE`, und es gibt **kein** `vorab=_nie_nach_feedback`.
  - Das Ereignis heißt `ANZEIGE_OFFLINE` mit der Nutzlast `{"fassung", "status", "erste_am", "zweite_am"}`.
  - Vor jedem Zugriff ist ein ApprovalError fällig, wenn `status` kein `int` aus {404, 410} ist (ein `bool` zählt nicht) oder wenn `erste_am`/`zweite_am` kein Text sind.
  - Dazu kommt die Prüfung `_fassung_und_bindung_pruefen`.

- [ ] **Step 1: Failing tests** nach dem Muster der `autonom_ablehnen`-Tests (Fixture `pult`, ab Zeile 1868). Die Hilfe heißt `_anzeige_ablehnen(pult, **werte)`; ihre Vorgabe ist `status=410, erste_am="2026-11-21T08:00:00+00:00", zweite_am="2026-11-21T14:00:00+00:00"`.
  - `test_anzeige_offline_ablehnen`: Das Kommando ist `application.archive`. `approval.consumed` hat Akteur `zentrale:anzeige`. Es gibt genau ein `anzeige.offline` mit `{"fassung": 1, "status": 410, "erste_am": …, "zweite_am": …}`. Die Geschwister sind widerrufen mit Grund `anzeige_offline`.
  - `test_anzeige_offline_ablehnen_auch_nach_feedback`: Erst Feedback erfassen wie in `test_autonom_ablehnen_nie_nach_feedback`; der Abbruch gelingt trotzdem.
  - `test_anzeige_offline_nach_felix_entscheidung_ist_schon_entschieden`: PultAblehnung `schon_entschieden`, kein `anzeige.offline`.
  - `test_anzeige_offline_veraltete_fassung`: `fassung_veraltet`.
  - `@pytest.mark.parametrize("status", [200, 403, True, "410", None])` `test_anzeige_offline_nur_404_und_410`: ApprovalError, die Datenbank bleibt unverändert.
  - `test_anzeige_offline_scheitert_das_ereignis_bleibt_alles_beim_alten`: wie der entsprechende `autonom_ablehnen`-Test.
- [ ] **Step 2: Run, expect FAIL.** · **Step 3: Implement.** · **Step 4: Run** `tests/test_zentrale_freigaben.py`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(zentrale): Abbruch einer Bewerbung, deren Anzeige offline ist`.

### Task 7: Pult-Daten – Kandidaten, Prüfstand an der Karte, Abbruch im Verlauf

**Files:**
- Modify: `src/bewerbung/zentrale/pult_daten.py` (`PultKarte` 104–175, `PultVerlauf` 182–216, `offene_bewerbungen` 395–466, `portal_karten` 825–896, `entschiedene_bewerbungen` 944–1003; neue Funktion `offene_anzeigen`)
- Test: `tests/test_zentrale_pult_daten.py`, `tests/test_zentrale_pult_api.py`

**Interfaces:**
- Consumes: `anzeige_pruefung.Kandidat`, `anzeige_pruefung.darstellung` (Task 4/5), `freigaben.AKTEUR_ANZEIGE`, `ANZEIGE_OFFLINE` (Task 6).
- Produces:
  - `offene_anzeigen(repository) -> list[anzeige_pruefung.Kandidat]`. Genau die Bewerbungen, die `offene_bewerbungen` und `portal_karten` als Karte liefern, mit denselben Abfragen und Filtern (`_OFFENE_KARTEN_SQL` samt `_schon_entschieden`, `_PORTAL_KARTEN_SQL` mit `aktiver_lauf` der aktuellen Fassung), aber ohne die Karten zu bauen. Dabei ist `url` roh aus `jobs.url` und `portal` wahr nur für Portal-Karten. Nur lesend; eine kaputte Portal-Zeile fällt weg wie in `portal_karten`.
  - `PultKarte.anzeige: dict[str, object] | None = None` als letztes Feld. Beide Kartenwege füllen es über `_anzeige_sicher(repository, application_id)`: `darstellung` im Schutz, eine Ausnahme ergibt None, im Log nur der Typname.
  - `PultVerlauf.grund: str | None = None` und `PultVerlauf.anzeige_status: int | None = None` als letzte Felder.
  - `entschiedene_bewerbungen` nimmt `approval.consumed` mit Akteur `sales-ui:*` **oder** `AKTEUR_ANZEIGE` (Unterlagen-Stufe wie bisher). Für `AKTEUR_ANZEIGE` gilt `grund="anzeige_offline"`, und `anzeige_status` ist `status` aus dem jüngsten `anzeige.offline` dieser Bewerbung (int oder None). Für alle anderen bleiben beide None.

- [ ] **Step 1: Failing tests** (Fixtures wie in der Datei: `pult`, `_entscheiden`, die Portal-Karten-Fixtures):
  - `test_offene_anzeigen_sind_genau_die_offenen_karten`: In der Fixture liegen eine Unterlagen-Karte, eine Portal-Karte, eine schon entschiedene und eine Versand-Stufe ohne Portal-Lauf. Erwartet: `{k.application_id for k in offene_anzeigen(repo)} == {k.application_id for k in offene_bewerbungen(...) + portal_karten(...)}`. `portal` stimmt je Karte, und `url` ist die rohe `jobs.url`.
  - `test_karte_ohne_pruefung_hat_anzeige_none_und_den_schluessel`: `"anzeige" in karte.als_dict()` und der Wert ist None.
  - `test_karte_traegt_den_pruefstand`: Nach einem `vermerken` ist `karte.anzeige == anzeige_pruefung.darstellung(repo, bid)`. Das gilt für Unterlagen- und Portal-Karte.
  - `test_verlauf_zeigt_den_abbruch_mit_grund`: Nach `anzeige_offline_ablehnen(..., status=404, …)` steht im Verlauf ein Eintrag mit `entscheidung == "reject"`, `grund == "anzeige_offline"`, `anzeige_status == 404` und `ausgang == "abgelehnt"`. Felix' eigene Entscheidung hat weiter `grund is None`.
  - `tests/test_zentrale_pult_api.py`: `GET /bewerbungen?status=offen` trägt je Karte den Schlüssel `anzeige`. `status=entschieden` trägt `grund` und `anzeige_status`.
- [ ] **Step 2: Run, expect FAIL.** · **Step 3: Implement.** · **Step 4: Run** beide Dateien. Erwartet: PASS, auch alle bestehenden Pult-Tests.
- [ ] **Step 5: Commit** `feat(zentrale): Pruefstand der Anzeige an der Karte, Abbruch im Verlauf`.

### Task 8: Der Prüfschritt im Tick

**Files:**
- Modify: `src/bewerbung/zentrale/anzeige_pruefung.py`, `src/bewerbung/zentrale/betrieb.py` (`TickBericht` 580–700, `tick_und_zustellen` 922–1106, `schleife` 1160), `src/bewerbung/zentrale/herzschlag.py:30-39`
- Test: `tests/test_zentrale_anzeige_pruefung.py`, `tests/test_zentrale_betrieb.py` (auch `test_herzschlag_grenze_deckt_pause_und_libreoffice` 990–1010)

**Interfaces:**
- Consumes: alles aus Task 4–7.
- Produces:
  - `MAX_JE_TICK = 2` und `SCHRITT_FRIST_S = 45.0`.
  - `@dataclass(frozen=True) class AnzeigeBericht: geprueft: int = 0; abgebrochen: int = 0; fehler: int = 0`.
  - `pruefen_schritt(repository, kandidaten: Sequence[Kandidat], *, abruf: AnzeigeAbruf, jetzt: datetime, uhr: Callable[[], float] = time.monotonic) -> AnzeigeBericht`.
  - `tick_und_zustellen(..., anzeige: AnzeigeAbruf | None = None)`. `TickBericht.anzeige: AnzeigeBericht | None = None` steht hinten; die JSON-Zeile trägt `"anzeige": {"geprueft", "abgebrochen", "fehler"}` nur, wenn gesetzt (wie `portal`).

**Ablauf von `pruefen_schritt`** (fest):
1. Nur Kandidaten mit `pruefbare_adresse(k.url)` zählen; die anderen werden nicht angefasst.
2. Für jeden Kandidaten mit `portal=False`, dessen `lage` schon `offline` ist: abbrechen ohne Abfrage (Entscheidung 6). Er wird in diesem Tick nicht mehr abgefragt.
3. Fällig sind die übrigen mit `faellig(lage, jetzt)`. Sie werden sortiert nach (`letzte_pruefung`, wobei `None` zuerst kommt, dann `application_id`).
4. `start = uhr()`. Für die ersten `MAX_JE_TICK` gilt: Ist `uhr() - start >= SCHRITT_FRIST_S`, endet die Schleife. Sonst folgen `abfragen`, `vermerken(am=jetzt)` und `geprueft += 1`. Ist danach `portal=False` und `lage(...).offline`, wird abgebrochen.
5. Abbrechen heißt: `freigaben.anzeige_offline_ablehnen` mit Fassung und Bindung des Kandidaten, `status=int(lage.eindeutig_code)` und ISO-Zeiten von `erste_weg`/`zweite_weg`. Eine `PultAblehnung` ist kein Fehler; im Log steht ihr Code, und es wird nicht gezählt. Ein Erfolg zählt `abgebrochen += 1`.
6. Jede andere Ausnahme je Kandidat: `fehler += 1`, Log `Anzeige: %s fehlgeschlagen (%s)` mit Kennung und Typname. Dann geht es mit dem nächsten Kandidaten weiter.

**Im Tick:** Nach `antworten_pflegen` und vor dem `if autonom:`-Block steht:
```python
if anzeige is not None:
    try:
        from bewerbung.zentrale import pult_daten as _pult_daten  # Import-Kreis, wie autonomie
        anzeige_bericht = _anzeige_pruefung.pruefen_schritt(
            repository, _pult_daten.offene_anzeigen(repository), abruf=anzeige, jetzt=zeitpunkt)
    except Exception as ausnahme:  # noqa: BLE001 - die Anzeige-Pruefung haelt den Tick nie auf
        _LOG.warning("Anzeige: Schritt im Tick gescheitert (%s)", type(ausnahme).__name__)
```
- Unabhängig von `not_aus`, `autonom` und `portal`.
- `schleife` übergibt `anzeige=_anzeige_pruefung.AnzeigeAbruf()`.
- Der Docstring von `tick_und_zustellen` bekommt einen Absatz dazu.

- [ ] **Step 1: Failing tests** in `tests/test_zentrale_anzeige_pruefung.py`. Sie nutzen echte Karten aus den Fixtures von `tests/test_zentrale_pult_daten.py` und `pult_daten.offene_anzeigen`; die Hilfe `jobs.url` setzt eine https-Adresse. Dazu kommen `Netz` aus Task 4 und `T0`.
  - `test_zweites_weg_bricht_die_unterlagen_karte_ab`: `weg` liegt bei T0−6 h, jetzt antwortet das Netz 410. Erwartet: `AnzeigeBericht(geprueft=1, abgebrochen=1, fehler=0)`, ein `anzeige.offline` mit `status == 410`, ein `approval.consumed` mit Akteur `zentrale:anzeige`, und die Bewerbung fehlt danach in `pult_daten.offene_anzeigen(repo)`.
  - `test_schon_offline_bricht_ohne_abfrage_ab`: `weg` liegt bei T0−12 h und T0−6 h. Erwartet: `netz.abrufe == []` und `abgebrochen == 1`.
  - `test_portal_karte_wird_nie_abgebrochen`: zweimal `weg` für eine Portal-Karte. Erwartet: `abgebrochen == 0`, kein `anzeige.offline`, und `lage(...).offline` ist wahr.
  - `test_unklar_bricht_nie_ab`: `weg` bei T0−6 h, das Netz antwortet 503. Erwartet: `abgebrochen == 0`, die Zeile ist `unklar`.
  - `test_hoechstens_zwei_je_tick_nie_gepruefte_zuerst`: drei fällige Karten, eine davon nie geprüft. Erwartet: genau zwei Abfragen, die nie geprüfte zuerst.
  - `test_nach_45_sekunden_keine_neue_abfrage`: `uhr` liefert 0, 0, 46. Erwartet: genau eine Abfrage.
  - `test_nicht_pruefbare_anzeige_wird_nie_angefragt`: `jobs.url = "https://de.linkedin.com/jobs/1"`. Erwartet: `netz.gefragt == []`, keine Zeile.
  - `test_felix_entscheidet_vorher_kein_fehler`: Die Kandidaten werden gelesen, dann entscheidet Felix (`_entscheiden`), dann läuft der Schritt mit zweitem `weg`. Erwartet: `abgebrochen == 0`, `fehler == 0`, kein `anzeige.offline`.
  - `test_fehler_bei_einer_haelt_die_andere_nicht_auf`: Der erste Kandidat hat eine `application_id`, die es nicht gibt (Fremdschlüssel-Fehler beim Vermerken). Erwartet: `fehler == 1`, und der zweite Kandidat wird geprüft.

  In `tests/test_zentrale_betrieb.py`:
  - `test_tick_prueft_anzeigen_auch_bei_not_aus`: Not-Aus ist an, `anzeige=AnzeigeAbruf(netz.aufloeser, netz.abrufer)`. Erwartet: `bericht.anzeige.geprueft == 1` und `'"anzeige": {"abgebrochen": 0, "fehler": 0, "geprueft": 1}'` in `bericht.als_json()` (Schlüsselfolge wie die übrige Zeile).
  - `test_tick_ohne_anzeige_fragt_nichts_ab`: Der JSON-Zeile fehlt der Schlüssel `anzeige`.
  - `test_schleife_uebergibt_den_echten_abruf`: Mit `einmal=True` und gepatchtem `tick_und_zustellen` ist `kwargs["anzeige"]` ein `AnzeigeAbruf`.
  - Die Herzschlag-Summe bekommt `+ anzeige_pruefung.SCHRITT_FRIST_S + impressum.ABRUF_FRIST`. Erwartet: `== 597.5` und `HOECHSTALTER_S == 600`; die Zusicherung `< LEASE_SEKUNDEN` bleibt.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** `pruefen_schritt`, das Tick-Feld und die Verdrahtung. `HOECHSTALTER_S = 600`, und der Kommentar in `herzschlag.py` nennt die neue Rechnung.
- [ ] **Step 4: Run** – beide Dateien, dann `tests/test_zentrale_*.py`. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(zentrale): Anzeigen im Tick pruefen und offline abbrechen`.

### Task 9: 7-Tage-Regel weg, Tagesübersicht nennt Abbrüche

**Files:**
- Modify: `src/bewerbung/zentrale/autonomie.py` (Modulkopf 20 und 41–42, `_Schritt.verfall`/`_verfall_pruefen` 481–503, `autonom_schritt` 609)
- Modify: `src/bewerbung/zentrale/freigaben.py` (`AutonomGrund` 91, `autonom_ablehnen` 772–832 entfernen)
- Modify: `src/bewerbung/zentrale/pult_daten.py` (`_autonom` 337–368, Docstring 120–135)
- Modify: `src/bewerbung/zentrale/tagesuebersicht.py` (Modulkopf, `VERFALLEN_TEXT`-Kommentar 131, Offene Fragen 326–331, `_gestoppt` 347–375, `uebersicht_bauen` 487–498)
- Test: `tests/test_zentrale_autonomie.py`, `tests/test_zentrale_freigaben.py`, `tests/test_zentrale_pult_daten.py`, `tests/test_zentrale_tagesuebersicht.py`, `tests/test_zentrale_pult_api.py`

**Interfaces:**
- Consumes: `AKTEUR_ANZEIGE` und `ANZEIGE_OFFLINE` aus Task 6.
- Produces:
  - `tagesuebersicht.ANZEIGE_OFFLINE_TITEL = "Anzeige offline"`.
  - `_anzeige_offline(repository, tag) -> list[str]`: leer ohne Abbruch, sonst genau eine Zeile (Wortlaut unter Global Constraints).

**Änderungen:**
- `autonom_schritt` ruft keinen Teil `verfall` mehr. `_Schritt.verfall`, `_verfall_pruefen` und `_kennungen`-Aufrufe nur dafür fallen weg. `AutonomBilanz.verfallen` bleibt mit Docstring „seit 21.11.2026 immer 0“.
- `freigaben.autonom_ablehnen` und `AutonomGrund` fallen weg, samt ihrer Tests (Entscheidung 9). `VERFALLEN` bleibt.
- `pult_daten._autonom` liefert `verfaellt_am` immer `None`; der Schlüssel bleibt.
- In der Tagesübersicht fällt bei „Offene Fragen“ der Zusatz „(verfällt am …)“ weg. `VERFALLEN_TEXT` bleibt für alte Ereignisse.
- Die Tagesübersicht geht wie bisher nur mit `BEWERBUNG_AUTONOM=an` raus; daran ändert dieser Task nichts. Die Prüfung selbst läuft auch ohne.
- `_gestoppt` überspringt `approval.consumed` mit Akteur `AKTEUR_ANZEIGE`. Der neue Abschnitt steht direkt nach `GESTOPPT`. Gezählt werden die `anzeige.offline` des Berliner Tags, auf dieselbe Art wie in `_gestoppt`.

- [ ] **Step 1: Failing tests.**
  - `test_offene_fragen_verfallen_nicht_mehr`: Die Prüfnotiz ist 30 Tage alt, Stand `offene_fragen`. Nach `autonom_schritt(not_aus=False)` gilt: `bilanz.verfallen == 0`, die Bewerbung wartet weiter, kein `autonom.verfallen`.
  - In `tests/test_zentrale_pult_daten.py` bekommt eine Karte mit `offene_fragen` jetzt `autonom["verfaellt_am"] is None`. Die bestehende Erwartung mit Datum (um Zeile 1650) wird entsprechend umgestellt.
  - `test_offene_fragen_ohne_verfallsdatum`: Die Zeile in „Offene Fragen“ enthält kein „verfällt“.
  - `test_anzeige_offline_abschnitt`: zwei `anzeige.offline` heute. Erwartet: Der Text enthält `"Anzeige offline\n- 2 Bewerbungen abgebrochen, die Anzeigen sind nicht mehr online"`. Unter „Gestoppt oder verfallen“ stehen die beiden nicht. Bei einem Abbruch heißt die Zeile `"- 1 Bewerbung abgebrochen, die Anzeige ist nicht mehr online"`.
  - `test_altes_verfallen_bleibt_lesbar`: Ein `autonom.verfallen` von heute erscheint weiter als „verfallen, offene Fragen nicht innerhalb von 7 Tagen beantwortet“.
  - Der Test `set(VERFALLEN_TEXT) == set(get_args(freigaben.AutonomGrund))` wird zu `set(VERFALLEN_TEXT) == {"offene_fragen_verfallen"}`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Die Tests von `autonom_ablehnen` (`tests/test_zentrale_freigaben.py` 1856–2025) und den Monkeypatch-Test in `tests/test_zentrale_autonomie.py` um Zeile 1513 entfernen. Nichts anderes daran ändern.
- [ ] **Step 4: Run** – die ganze bewerbung-Suite. Erwartet: PASS. Eine Rot-Meldung ohne Bezug zum Task kommt mit Namen in den Bericht.
- [ ] **Step 5: Commit** `feat(zentrale): 7-Tage-Verfall entfaellt, Tagesuebersicht nennt Anzeige-Abbrueche`.

### Task 10: sales-claw – Prüfzeile, rote Zeile, Abbruch im Verlauf

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py` (`_kurzstand`, `_portal_kurzstand`, `_karte`, `_portal_karte`, `_verlauf_zeile` 963–1000)
- Test: `sales-mcp/tests/test_freigabe_bewerbung.py`

**Interfaces:**
- Consumes: der Vertrag aus Task 7.
  - `k["anzeige"]` ist None oder `{letzte, code, geprueft_am, offline, naechste_ab}`.
  - `v["grund"]` und `v["anzeige_status"]` können fehlen.
- Produces:
  - `_pruefung(k: dict) -> dict | None`: das dict oder None. Der Name `_anzeige` ist schon vergeben.
  - `_pruefzeile(ui, k: dict) -> str`.

**Verhalten:**
- Ist `_pruefung(k)` ein dict mit `offline is True`, liefern `_kurzstand` und `_portal_kurzstand` zuerst `("warn", "Anzeige offline")`.
- `_pruefzeile` steht in beiden Karten direkt nach der `meta`-Zeile. Der erste Treffer gilt; `code` erscheint nur, wenn er genau drei Ziffern hat, und die Uhrzeit kommt aus `_uhrzeit`:
  1. `offline` → `<div class="warnung">Anzeige offline (410)</div>`, ohne gültigen Code `Anzeige offline`;
  2. `letzte == "weg"` → `<p class="meta">Anzeige meldet 410 – zweite Prüfung ab HH:MM</p>`, ohne gültigen Code `Anzeige scheint offline – zweite Prüfung ab HH:MM`;
  3. `letzte == "online"` → `<p class="meta">Anzeige online (geprüft HH:MM)</p>`;
  4. sonst `<p class="meta">Anzeige ließ sich nicht prüfen (geprüft HH:MM)</p>`.
- Ohne lesbare Zeit fällt der Teil mit Uhrzeit weg. Ohne dict ist das Ergebnis `""`.
- In `_verlauf_zeile` gilt bei `v.get("grund") == "anzeige_offline"`:
  - `was = "Abgebrochen – Anzeige offline"`, dazu ` (410)`, wenn `anzeige_status` ein int zwischen 100 und 599 ist (kein bool);
  - als Zusatz nur der Link „Anzeige ↗“;
  - kein „von …“.

- [ ] **Step 1: Failing tests:**
```python
PRUEF = {"letzte": "weg", "code": "410", "geprueft_am": "2026-10-30T07:00:00+00:00",
         "offline": False, "naechste_ab": "2026-10-30T13:00:00+00:00"}

def test_rote_zeile_wenn_anzeige_offline():
    assert ui_freigabe_bewerbung._kurzstand(ui, karte(anzeige=dict(PRUEF, offline=True)), False) == (
        "warn", "Anzeige offline")
    assert ui_freigabe_bewerbung._portal_kurzstand(ui, dict(pkarte(), anzeige=dict(PRUEF, offline=True))) == (
        "warn", "Anzeige offline")

def test_portal_wieder_online_ist_neutral():
    k = dict(pkarte(), anzeige=dict(PRUEF, letzte="online", code="200"))
    assert ui_freigabe_bewerbung._portal_kurzstand(ui, k) == ("", "bereit")

@pytest.mark.parametrize(("pruef", "text"), [
    (dict(PRUEF, offline=True), '<div class="warnung">Anzeige offline (410)</div>'),
    (PRUEF, '<p class="meta">Anzeige meldet 410 – zweite Prüfung ab 14:00 (30.10.)</p>'),
    (dict(PRUEF, letzte="online", code="200"), '<p class="meta">Anzeige online (geprüft 08:00 (30.10.))</p>'),
    (dict(PRUEF, letzte=None, code=None), '<p class="meta">Anzeige ließ sich nicht prüfen (geprüft 08:00 (30.10.))</p>'),
    (dict(PRUEF, code="<b>"), '<p class="meta">Anzeige scheint offline – zweite Prüfung ab 14:00 (30.10.)</p>'),
    (dict(PRUEF, offline=True, code=None), '<div class="warnung">Anzeige offline</div>'),
])
def test_pruefzeile(pruef, text):
    assert ui_freigabe_bewerbung._pruefzeile(ui, karte(anzeige=pruef)) == text

def test_ohne_anzeige_feld_wie_teil_1(client, falsch):
    s = _abschnitt(client)
    assert "Anzeige meldet" not in s and "Anzeige online" not in s and "Anzeige offline" not in s

def test_verlauf_zeigt_den_abbruch(client, falsch):
    falsch.verlauf = [verlauf(entscheidung="reject", grund="anzeige_offline", anzeige_status=410,
                              von="zentrale:anzeige", anzeige_url="https://jobs.example.org/4711")]
    s = _abschnitt(client)
    assert "Abgebrochen – Anzeige offline (410)" in s and "Anzeige ↗" in s
    assert "von zentrale:anzeige" not in s

@pytest.mark.parametrize("status", [True, "410", 9999, None])
def test_verlauf_abbruch_ohne_gueltigen_code(client, falsch, status):
    falsch.verlauf = [verlauf(entscheidung="reject", grund="anzeige_offline", anzeige_status=status)]
    s = _abschnitt(client)
    assert "Abgebrochen – Anzeige offline" in s and "Abgebrochen – Anzeige offline (" not in s
```
- [ ] **Step 2: Run, expect FAIL.** · **Step 3: Implement.** · **Step 4: Run** die ganze sales-mcp-Suite. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(ui): Pruefstand der Anzeige, rote Zeile und Abbruch im Verlauf`.

### Task 11: Teil 2 ausrollen (nur mit Felix' OK je Schritt)

Kein neuer Code. Jeder Schritt beginnt erst nach Felix' ausdrücklichem OK.

**Regeln für alle Schritte**
- In jeder VM-Shell gilt `export DOCKER_HOST=unix:///run/docker.sock`; die VM heißt per SSH `offload-vm`.
- `docker exec` immer mit `timeout` IM Container (`timeout 60 docker exec … timeout 50 …`). Skripte gehen per stdin hinein (`docker exec -i … python3 -`), denn das Dateisystem ist schreibgeschützt. Nie per glob oder find ab `/`; Pfade aus dem Compose-Label, nie aus `.Config.Env`.
- `bot.env` nie lesen, nie `cat`, nie `docker compose config` ausgeben. Nur die Zeilen `BEWERBUNG_NOT_AUS` und `BEWERBUNG_AUTONOM` dürfen gezeigt werden.
- Der Not-Aus bleibt, wie Felix ihn gesetzt hat: im Pult an, `bot.env` `NOT_AUS=0`, `AUTONOM=an`.
- Nie `--remove-orphans`, nie `prune`, `tailscale serve/funnel` nicht anfassen, keine fremden Container.

- [ ] **Step 1:**
  - bewerbung: Die ganze Suite ist grün.
  - sales-claw: Die ganze sales-mcp-Suite ist grün.
  - Felix bekommt den Diffstat beider Zweige.
- [ ] **Step 2: Mergen** wie Task 3, Step 2. bewerbung: `--no-ff` nach `master`, Suite auf dem Merge grün, dann pushen. sales-claw: `feat/stufe-1-fundament` wie in Task 3.
- [ ] **Step 3: Board-Claim** `cc-anzeige-offline-teil2` (offload-vm, bewerbung-bot, sales-ui), wie in Task 3, Step 3.
- [ ] **Step 4: Sicherung.**
  - `ssh offload-vm '~/bewerbung-bot/sichere_db.sh'`; mit `sha256sum -c` prüfen.
  - Das laufende Zentrale-Image als `…-vor-anzeige` taggen; den Namen liest `docker inspect bewerbung-zentrale-tick --format '{{.Config.Image}}'`.
  - Den alten `STAND` notieren.
- [ ] **Step 5: Dateien auf die VM** wie am 21.11.: `git -c core.autocrlf=false archive <merge-commit> src container deploy/bot pyproject.toml | ssh offload-vm "tar -x -C ~/bewerbung-bot/repo"`, dann `STAND` setzen. Den Compose-Pfad liest nur das Label `com.docker.compose.project.config_files`.
- [ ] **Step 6: Bauen** `zentrale-ui`; das Image gilt für alle Zentrale-Dienste.
- [ ] **Step 7: Probe-Migration 13 → 14 auf einer Kopie, ohne Netz** (`docker run --rm --network none --entrypoint timeout …`).
  - Ausgegeben werden nur Zahlen: `MAX(version)`, `integrity_check`, die Zahl der Bewerbungen vorher und nachher, und ob `anzeige_pruefungen` da ist.
  - Erwartet: 14, ok, gleiche Zahlen, Tabelle da.
  - Rückweg-Probe: Das alte Image auf der migrierten Kopie meldet `/healthz` 503. Das ist erwartet und bestätigt, dass der Rückweg über die Sicherung geht (Spec §6.6).
- [ ] **Step 8: Zentrale-Dienste in EINEM Aufruf neu**, wie beim letzten Mal (`up -d --no-build --no-deps zentrale-ui zentrale-tick versand agent claw`, Profil `hermes`). Danach prüfen, jedes Mal mit `timeout` im Container:
  - Die Schema-Version ist 14 (read-only).
  - `/healthz` antwortet 200, der Tick-Container ist `healthy`.
  - Nach zwei, drei Ticks zeigt `docker logs --tail 5 bewerbung-zentrale-tick` den Schlüssel `anzeige` mit `geprueft` ≤ 2 je Zeile.
  - Die Zahl der Zeilen in `anzeige_pruefungen` je Ergebnis wird nur als Zahl ausgegeben.
- [ ] **Step 9: sales-claw** `ssh offload-vm 'bash ~/sales-claw/deploy/update.sh'`. Erwartet: „ALLE PRUEFUNGEN GRUEN“.
- [ ] **Step 10: Abnahme mit Felix.**
  - Die aufgeklappten Karten zeigen „Anzeige online (geprüft …)“ oder den Stand der Prüfung.
  - Frühestens 6 h nach einem ersten `weg` verschwindet eine Mail-Karte und steht als „Abgebrochen – Anzeige offline (…)“ unter „Zuletzt entschieden“.
  - Eine Portal-Karte mit Anzeige offline ist rot und bleibt stehen.
  - Bei einer Karte mit offenen Fragen fehlt „verfällt am“.
- [ ] **Step 11: Board.** Ledger-Zeile nachtragen, den Claim schließen, pathspec-begrenzt committen.

**Rückweg** (nur mit Felix' OK): die Dienste stoppen, die Sicherung aus Step 4 einspielen, das `…-vor-anzeige`-Image zurücktaggen und mit demselben `up -d --no-build --no-deps` neu erstellen. sales-claw nimmt den Merge per `git revert -m 1` zurück und lässt `update.sh` laufen.
