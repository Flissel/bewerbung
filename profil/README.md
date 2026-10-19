# profil/ — die einzige Datenquelle über Felix

Alles hier ist personenbezogen und von Git ausgeschlossen — außer dieser Datei.

| Pfad | Inhalt | Wer schreibt |
|---|---|---|
| `master.yaml` | Kontakt, Kurzprofil, Stationen, Ausbildung, Kenntnisse, Sprachen, Kennzahlen | Felix (bzw. auf seine Anweisung) |
| `portfolio/<slug>.md` | ein Projekt je Datei, Format siehe `vorlagen/profil/projekt.md` | Import legt Entwürfe an, Felix bestätigt |
| `stationen/<firma>.md` | was Felix bei einem Arbeitgeber konkret getan hat | Interview |
| `stil/regeln.md` | Stilregeln für Anschreiben | Felix |
| `stil/muster-anschreiben.txt` | ein von Felix freigegebenes Anschreiben | Felix |
| `stil/verbotene_formulierungen.txt` | eine Formulierung je Zeile, `#` = Kommentar | Felix |
| `stil/durchsicht.md` | Felix-spezifische Korrekturen aus der Durchsicht (Begriffe, Kennzahlen, Stationen); gehört zum Skill `skills/bewerbung-durchsicht/` | aus der Durchsicht, Felix bestätigt |
| `standardwerte.yaml` | Formular-Standardwerte (Gehaltswunsch, Eintritt, Arbeitserlaubnis) | nur Felix |
| `offene-fragen.md` | Fragen an Felix aus dem Abgleich | wird beantwortet, dann eingearbeitet |

## Regeln

- In Anschreiben, Faktencheck und `cv.md` fließt ein Projekt nur mit
  `bestaetigt: true` UND `darf_ins_anschreiben: true`.
- `bestaetigt: true` verlangt `rolle` und `status` ohne `offen` und die
  Abschnitte `## Problem` und `## Was gebaut wurde`.
- `cv.md` in career-ops wird mit `bewerbung cv-export` erzeugt, nie von Hand
  geändert.
