# A2.1 Prüflücken und Hinweis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Felix liest die Briefe nicht mehr, deshalb schließt A2.1 vor dem Start der Autonomie (A6) zwei Lücken:
- Der Autonomie-Hinweis nennt Felix' Beitrag vollständig.
- Die Pflichtprüfung lässt keine unbelegte Zahl mehr durch, auch keine ausgeschriebene, und Hermes muss jedes „Bitte sichten“-Wort selbst abhaken.

**Architecture:**
- **Hinweis:** `hinweis.py` bekommt einen fünften Beitrag und eine einfachere Regel für die Freigabe.
- **Zahlen:** Die gemeinsame Behauptungs-Erkennung in `verify.py` übersetzt Zahlwörter in Ziffern und erkennt Jahreszahlen ohne Jahreskontext als Anzahl. Weil Profil-Seite und Entwurfs-Seite dieselben Funktionen nutzen, gilt die Regel auf beiden Seiten gleich.
- **Sichten:** Die Sichten-Wörter gehen an Hermes zurück. `entwurf_vorlegen` nimmt den Entwurf nur an, wenn jedes davon in der Prüfnotiz unter `geprueft` steht.

**Tech Stack:** Python 3.11, uv, SQLite, pytest.

**Spec:** `docs/superpowers/specs/2026-10-28-hermes-autonomie-lernen-design.md` (§3 Anti-Ziele „Etwas geht raus, das die Pflichtprüfung nicht bestanden hat“ und „Der Autonomie-Hinweis ist unwahr“; §5.1 Autonomie-Hinweis). Felix' Entscheidung vom 03.11.2026 im Gespräch: beide Hinweis-Sätze ändern; Zahlen als Ziffern; alle drei Prüflücken schließen. Weil fast jedes deutsche Hauptwort zum Sichten markiert wird, halten Sichten-Wörter den Versand nicht pauschal an. Hermes hakt sie ab (Felix informiert).

## Global Constraints

**Repo und Branch**
- Repo `C:\Users\User\Documents\Code\bewerbung`.
- Branch `feat/a2-1-pruefung` von `master` 7bf175d, nie direkt auf `master`.

**Tests**
- Befehl: `uv run --all-extras pytest <dateien> -q -p no:cacheprovider`.
- Die volle Suite läuft einmal vor jedem Commit.
- Der Wackel-Test `tests/test_zentrale_versand.py::test_port_dienst_ohne_schluessel_blockiert_statt_unklar` gilt als bestanden, wenn er allein grün ist.

**Commits**
- Conventional Commits auf Deutsch, Trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Nie stagen: `scripts/lebenslauf_korrektur_2026_09_30.py`, `profil/`.

**Regeln für den Inhalt**
- Skills und Aufträge im Repo bleiben allgemein, ohne persönliche Angaben.
- Logs und Meldungen enthalten keine Werte aus Profil oder Brief, nur Codes und die betroffenen Wörter des Entwurfs (wie heute).
- Prüfung und Hinweis lesen nur; nichts davon schreibt in die Datenbank.
- Im Zweifel nennt der Hinweis mehr Beitrag, nie weniger.

## Review Focus

1. **Artikel bleiben Artikel:** „ein Projekt“ und „eine Stelle“ werden nie zu Zahlen. Nur Zahlwörter ab „zwei“ zählen. Test: Task 2 `test_artikel_sind_keine_zahl`.
2. **Gewöhnliche Lebenslauf-Sätze bleiben Jahresangaben:** „seit 2021“, „von 2019 bis 2023“, „2021–2023“, „2019 bei BMW“, „im Jahr 2024“. „2025 Tests“ ist eine Anzahl. Test: Task 2 `test_jahreszahl_im_kontext`.
3. **Profil und Entwurf zählen gleich:** „zwölf Jahre“ im Profil belegt „12 Jahre“ im Brief und umgekehrt. Test: Task 2 `test_zahlwort_beidseitig`.
4. **Sichten-Abgleich:** ohne Groß-/Kleinschreibung, mit Umlauten und über mehrere `geprueft`-Einträge verteilt. Test: Task 3 `test_sichten_abgleich`.
5. **Bindung und Versand bleiben stabil:** Der neue Wortlaut ist zwischen Bindung und Versand derselbe, sonst blockiert der Versand. Test: Task 1 `test_hinweis_stabil_zwischen_bindung_und_versand`.

---

### Task 1: Hinweis nennt Felix' Beitrag vollständig

**Files:**
- Modify: `src/bewerbung/zentrale/hinweis.py` (Modulkopf, `Beitrag`, `BEITRAG_TEXT`, Erkennung in `beitraege`)
- Test: `tests/test_zentrale_hinweis.py`

**Interfaces:**
- Produces:
  ```python
  Beitrag = Literal["angaben", "hinweise", "text", "empfaenger", "freigabe"]
  BEITRAG_TEXT = {"angaben": "Angaben ergänzt", "hinweise": "Hinweise zum Text gegeben",
                  "text": "den Text selbst überarbeitet",
                  "empfaenger": "den Empfänger bestätigt", "freigabe": "den Versand freigegeben"}
  ```

- [ ] **Step 1: Tests schreiben.** Bestehende Erwartungen werden angepasst, wo die neue Regel sie ändert.
  - **Mit eigenem Text:**
    - `test_eigener_text`: `feedback.erfasst` mit nicht leerem `text` und ohne `kommentar` → „Erstellt und versendet von meinem Agentensystem; ich habe nur den Text selbst überarbeitet.“
    - `test_kommentar_und_text`: ein Ereignis mit beidem → „…; ich habe nur Hinweise zum Text gegeben und den Text selbst überarbeitet.“
    - `test_kommentar_allein`: nur `kommentar` → „…; ich habe nur Hinweise zum Text gegeben.“ (wie bisher)
    - `test_unlesbares_feedback_zaehlt_als_text`: unlesbare Nutzlast eines `feedback.erfasst` von `sales-ui:…` → enthält „den Text selbst überarbeitet“.
  - **Freigabe im Pult:**
    - `test_pult_freigabe_nennt_beides`: Felix gibt im Pult mit `versand_an` frei → „…; ich habe nur den Empfänger bestätigt und den Versand freigegeben.“ (bisher nur „den Empfänger bestätigt“)
    - `test_freigabe_ohne_bestaetigung`: Freigabe per Mail-Link → „…; ich habe nur den Versand freigegeben.“ (wie bisher)
    - `test_fuenf_teile_reihenfolge`: alle fünf Beiträge → „…; ich habe nur Angaben ergänzt, Hinweise zum Text gegeben, den Text selbst überarbeitet, den Empfänger bestätigt und den Versand freigegeben.“
  - **Unverändert:**
    - `test_voll_ohne_beitrag_autonom` bleibt `VOLL`.
  - **Stabilität (Review Focus 5):**
    - `test_hinweis_stabil_zwischen_bindung_und_versand`: Pult-Freigabe, Runtime verarbeitet `documents.approve`, dann `send.approve`. Der Fake-Dienst bekommt genau einen Auftrag, und dessen Text enthält „den Empfänger bestätigt und den Versand freigegeben“. Es gibt kein `bindung_veraltet`.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
  Run: `uv run --all-extras pytest tests/test_zentrale_hinweis.py -q -p no:cacheprovider`
- [ ] **Step 3: Regeln umsetzen.**
  - `text`: irgendein `feedback.erfasst` der Bewerbung, dessen Nutzlast einen nicht leeren `text` (nach `strip`) trägt. Bei unlesbarer Nutzlast zählt das Ereignis als `hinweise` und als `text`.
  - `hinweise`: ein `feedback.erfasst` mit nicht leerem `kommentar`. Ein Ereignis nur mit `text` ist kein `hinweise`.
  - `freigabe`: Die Unterlagen der aktuellen Fassung gab ein Akteur ≠ `AKTEUR_AUTONOM` frei. Die bisherige Bedingung „kein `ziel_bestaetigt` dieses Akteurs“ entfällt.
  - Der Modulkopf beschreibt die neue Liste.
- [ ] **Step 4: Tests laufen lassen, sie bestehen**, dazu `tests/test_zentrale_versand.py`, `tests/test_zentrale_betrieb.py` und die volle Suite.
- [ ] **Step 5: Commit** `fix(hinweis): eigener Text und Pult-Freigabe vollständig nennen`

---

### Task 2: Zahlwörter und Jahreszahlen in der Pflichtprüfung

**Files:**
- Modify: `src/bewerbung/verify.py` (`extract_claims`, `_zahl_treffer`, `zahlen_mit_folgewort` und neue Helfer)
- Modify: `src/bewerbung/pruefung.py` (Modulkopf „Bekannte Grenzen“)
- Modify: `skills/bewerbung-lauf/SKILL.md` (Schreibregeln: Zahlen)
- Test: `tests/test_verify.py` (oder die Datei mit den `extract_claims`-Tests), `tests/test_pruefung.py` (oder die Datei mit den `pruefe_entwurf`-Tests)

**Interfaces:**
- Produces in `verify.py`:
  ```python
  ZAHLWOERTER: dict[str, str]   # casefold -> Ziffern
  def zahlwoerter_als_ziffern(text: str) -> str
  ```
  Die Ausnahmen für Jahreszahlen sind interne Helfer.
- `ZAHLWOERTER` enthält genau diese Wörter, jeweils als ganzes Wort und ohne Groß-/Kleinschreibung:

  | Wörter | Ziffern |
  |---|---|
  | zwei, drei, vier, fünf/fuenf, sechs, sieben | 2 bis 7 |
  | acht, neun, zehn, elf, zwölf/zwoelf | 8 bis 12 |
  | zwanzig, dreißig/dreissig, vierzig, fünfzig/fuenfzig | 20 bis 50 |
  | sechzig, siebzig, achtzig, neunzig | 60 bis 90 |
  | hundert, tausend | 100, 1000 |
  | dutzend | 12 |

  Nicht dazu gehören `ein`, `eine`, `eins` und Ordnungszahlen.

- [ ] **Step 1: Tests schreiben.**
  - **Zahlwörter:**
    - `test_zahlwort_wird_geprueft`: Profil ohne 12 Jahre, Brief „zwölf Jahre Erfahrung“ → `muss` enthält eine Zahl-Behauptung `12`. Mit „Zwölf“ am Satzanfang ebenso.
    - `test_zahlwort_beidseitig`: Profilwert „12 Jahre Praxis“ belegt „zwölf Jahre“. Profilwert „zwölf Jahre Praxis“ belegt „12 Jahre“. Beides gilt über `fakten.zahl_kontexte_aus_werten` und `pruefe_entwurf`.
    - `test_artikel_sind_keine_zahl`: „ein Projekt“, „eine Stelle“, „einen Monat“, „im zweiten Jahr“ → keine Zahl-Behauptung.
    - `test_dutzend`: „ein Dutzend Projekte“ → Behauptung `12` mit Folgewort „Projekte“.
  - **Jahreszahlen (Review Focus 2):**
    - `test_jahreszahl_im_kontext`: „seit 2021“, „im Jahr 2024“, „von 2019 bis 2023“, „2021–2023“, „2021-2023“, „2019 bei BMW“, „Abschluss 2020.“ (kein Folgewort) bleiben Behauptungen der Art `jahr`, nicht `zahl`.
    - `test_jahreszahl_als_anzahl`: „2025 Tests“ und „über 2025 Zeilen“ werden Behauptungen der Art `zahl`. Sie fallen durch, auch wenn „2025“ als Jahr im Profil steht, solange das Profil nicht (2025, „tests“) führt.
    - `test_jahreszahl_am_satzanfang_mit_verb`: „2019 begann ich“ wird eine Behauptung der Art `zahl` (Hermes schreibt „Im Jahr 2019 …“). Das hält fest, dass die Regel nicht rät.
  - **Bestehendes:** Alle bisherigen Tests zu Datum, ISO-Datum, Monat/Jahr und Uhrzeit bleiben grün.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
- [ ] **Step 3: Zahlwörter umsetzen.**
  - `zahlwoerter_als_ziffern` ersetzt jedes ganze Zahlwort durch seine Ziffern und lässt den übrigen Text unverändert.
  - `extract_claims` und `zahlen_mit_folgewort` rufen die Funktion zuerst auf. Damit gilt sie für Entwurf und Profil gleich.
  - Prüfe, ob `profil.korpus_aus_werten` über `extract_claims` läuft. Wenn nicht, wird dort dieselbe Übersetzung angewendet, damit „zwölf“ im Profil auch den Korpus belegt.
- [ ] **Step 4: Jahreszahlen umsetzen.** Eine Jahreszahl (`_YEAR`) bleibt Art `jahr`, wenn mindestens eine dieser Bedingungen gilt:
  - Das Wort direkt davor (gleiche Zeile) ist eines von `seit, im, in, ab, bis, von, vom, jahr, jahres, anfang, ende, mitte, frühjahr, fruehjahr, sommer, herbst, winter` oder ein Monatsname.
  - Sie steht in einem Zeitraum mit einer zweiten Jahreszahl (`–`, `-` oder ` bis ` dazwischen).
  - Ihr folgt kein Wort (`_FOLGEWORT` findet keins).
  - Ihr Folgewort ist ein Stoppwort (`ist_stoppwort`).

  Sonst ist sie eine Zahl-Behauptung (Art `zahl`, mit Folgewort in `zahlen_mit_folgewort`). Datum, ISO-Datum und Monat/Jahr bleiben wie heute ausgenommen.
- [ ] **Step 5: Texte anpassen.**
  - Im Modulkopf von `pruefung.py` gelten die zwei „bewusst hingenommenen Grenzen“ nicht mehr. Dort stehen die neuen Regeln.
  - Im Skill („Schreiben“) kommt ein Absatz dazu: Zahlen immer als Ziffern. Jahreszahlen nur mit „seit“, „im Jahr“, „ab“, „bis“, „von … bis“ oder als Zeitraum. Eine ausgeschriebene oder frei stehende Zahl prüft die Zentrale wie eine Anzahl.
- [ ] **Step 6: Tests laufen lassen, sie bestehen**, dazu alle Tests zu `verify`, `pruefung`, `fakten`, `entwuerfe` und `agent_*` und die volle Suite.
- [ ] **Step 7: Commit** `fix(pruefung): Zahlwörter und Jahreszahlen ohne Jahreskontext prüfen`

---

### Task 3: Hermes hakt jedes Sichten-Wort ab

**Files:**
- Modify: `src/bewerbung/zentrale/agent_werkzeuge.py` (`_Pruefung`, `_pruefen`, `entwurf_pruefen`, `entwurf_vorlegen`)
- Modify: `src/bewerbung/zentrale/agent_dienst.py` (Werkzeugbeschreibungen von `entwurf_pruefen` und `entwurf_vorlegen`)
- Modify: `skills/bewerbung-lauf/SKILL.md` (Werkzeugtabelle, Abschnitt „Prüfnotiz“, neuer kurzer Abschnitt „Sichten“)
- Test: `tests/test_agent_schreiben.py` (oder die Datei mit den `entwurf_vorlegen`-Tests), `tests/test_agent_dienst.py`, `tests/test_claw_treiber.py` (Skill-Texttests)

**Interfaces:**
- `entwurf_pruefen` liefert zusätzlich `"sichten": list[str]`. Das sind die Texte von `befund.sichten` der Pflichtprüfung, in Textreihenfolge und ohne Doppelte. Die Liste ist leer, wenn es keine gibt oder der Brief nicht prüfbar war. Sie blockiert nicht.
- `entwurf_vorlegen`: Besteht die Pflichtprüfung und es gibt Sichten-Wörter, muss jedes davon in einem Eintrag von `pruefnotiz.geprueft` stehen (Teilzeichenkette, `casefold`). Sonst gilt Folgendes:
  - Es gibt `AgentFehler("sichten_ungeprueft", "Nicht abgehakt: <wort>, <wort>")`.
  - Nichts wird gespeichert, und es zählt keine Prüfrunde, wie bei `pruefnotiz_ungueltig`.
  - Die Meldung nennt nur Wörter aus dem Entwurf.

- [ ] **Step 1: Tests schreiben.**
  - `test_pruefen_liefert_sichten`: Ein Entwurf mit einem gewöhnlichen, unbelegten Hauptwort, etwa „Leidenschaft“, liefert `meldungen == []` und `"Leidenschaft" in sichten`.
  - `test_vorlegen_ohne_abhaken_scheitert`: dieser Entwurf mit Prüfnotiz ohne das Wort → `sichten_ungeprueft`. Es gibt danach kein `entwurf.eingereicht` und keine Prüfnotiz, und die Prüfrunden sind unverändert.
  - `test_sichten_abgleich` (Review Focus 4): Gelingt mit `geprueft = ["Sichten: leidenschaft – keine Behauptung über den Nutzer"]`. Gelingt auch, wenn mehrere Wörter über zwei Einträge verteilt sind. Gelingt bei einem Umlaut-Wort, etwa „Größe“, in anderer Schreibung der Großbuchstaben.
  - `test_ohne_sichten_keine_pflicht`: Ein Entwurf ohne Sichten-Wörter lässt sich wie bisher vorlegen.
  - `test_werkzeugbeschreibung_nennt_sichten`: Die Beschreibung von `entwurf_vorlegen` nennt `sichten_ungeprueft`.
  - `test_skill_nennt_sichten`: Der Skill hat den Abschnitt „Sichten“ mit der Regel aus Step 3.
- [ ] **Step 2: Tests laufen lassen, sie schlagen fehl.**
- [ ] **Step 3: Umsetzen.**
  - `_Pruefung` bekommt `sichten: tuple[str, ...]`. Die Liste kommt aus dem Ergebnis von `pflichtpruefung`; prüfe dort, wie `befund.sichten` erreichbar ist.
  - **Der Abschnitt „Sichten“ im Skill sagt:**
    - Jedes Wort aus `sichten` prüfst du. Behauptet es eine Tatsache über den Nutzer (Rolle, Abschluss, Leistung, Verantwortung, Werkzeug), muss es im Profil belegt sein, sonst formulierst du um.
    - Gewöhnliche Wörter ohne Behauptung bleiben.
    - Alle geprüften Wörter stehen in `geprueft`, etwa „Sichten: Leidenschaft, Prozesse – keine Behauptung über den Nutzer“.
    - Sind es zu viele für die Einträge, schreibe den Brief schlichter.
- [ ] **Step 4: Tests laufen lassen, sie bestehen**, dazu `tests/test_agent_*.py`, `tests/test_claw_treiber.py` und die volle Suite.
- [ ] **Step 5: Commit** `feat(hermes): Sichten-Wörter abhaken, bevor ein Entwurf angenommen wird`

---

## Für A6

- **Bindung:** Der neue Hinweis-Wortlaut ändert den Mailtext bereits gebundener Fassungen. Liegt beim Einspielen eine Fassung in `wartet_auf_absendefreigabe`, wird sie `bindung_veraltet`. Prüfen wie beim `{hinweis}` in der Vorlage.
- **Strengere Prüfung:** Ein von Hermes vorgelegter Entwurf kann jetzt an einer Zahl oder an `sichten_ungeprueft` scheitern. Er schreibt dann nach. Bei den ersten Läufen auf die Zahl der Prüfrunden und auf `runden_erschoepft` achten.
- **Vor dem Einschalten der Autonomie (`BEWERBUNG_AUTONOM=an`):** Wartende Hermes-Fassungen im Pult entscheiden oder archivieren. Die Bereitschaftsprüfung (`autonomie.bereitschaft`) wiederholt die Pflichtprüfung nicht. Eine Fassung, die vor dem Einspielen von A2.1 schon in `wartet_auf_unterlagenfreigabe` liegt, wurde nach den alten Regeln geprüft und ginge nach 4 Stunden auch nach den alten Regeln hinaus. In Produktion laufen H2, A1, A2 und A2.1 erstmals zusammen mit A6, es gibt dort voraussichtlich keine solche Fassung; der Schritt ist die Absicherung.
- **Angenommene, noch nicht verarbeitete Entwürfe:** Ein Entwurf, der vor dem Einspielen angenommen wurde und den die Werkstatt noch nicht verarbeitet hat, kann jetzt dort an der strengeren Pflichtprüfung scheitern. Die Werkstatt blockiert ihn dann mit `pflichtpruefung_nicht_bestanden`. Freigeben kann ihn nur der Betreiber.
