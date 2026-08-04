---
name: bewerben
description: Wöchentlicher Bewerbungs-Durchlauf — neue Stellen vorsortieren, ranken, Anschreiben schreiben, prüfen, Unterlagen bauen, einzeln freigeben. Trigger — /bewerben, "neue Stellen durchgehen", "Bewerbungen fertig machen".
---

# Wöchentlicher Bewerbungs-Durchlauf

Repo: `C:\Users\User\Documents\Code\bewerbung`. Alle Kommandos von dort aus mit `uv run`.

## Ablauf

### 1. Stand holen

`uv run bewerbung fetch` ausführen, dann `uv run bewerbung report --tage 7`.
Meldet der Report Quellen mit Fehlern, diese **zuerst** benennen — eine stille Null
ist kein Ergebnis.

Der Report listet für die Regel `max_required_years` jede aussortierte Stelle
einzeln auf (Firma und Titel, nicht nur eine Zahl) — diese Regel kann strukturell
nicht auflösen, wessen Erfahrung ein Satz wie „mit über 20 Jahren
Branchenerfahrung" meint, die Firma kann sich damit auch selbst beschreiben.
Diese Einzelaufstellung beim Ranken **mit ansehen**, nicht nur die gezählten
Regeln — dort können echte Treffer stecken, die der Vorfilter zu Unrecht
aussortiert hat.

### 2. Grob vorsortieren, bevor gerankt wird

Ein echter Wochenreport listet leicht über 200 Stellen. Ein erheblicher Teil
davon kommt vom globalen Remote-Board (RemoteOK/WWR) und hat mit der
gesuchten Rolle nichts zu tun — Hausmeister, Kinderbetreuung,
Kostenschätzer, Vertrieb, in diversen Sprachen (Deutsch/Englisch/Arabisch/
Chinesisch/...). Diese Stellen kommen durch den Vorfilter, weil `filter.py`
nur Titel-Sperrwörter, gesperrte Firmen, Jahres- und Wiederbewerbungsregeln
kennt — keine thematische Relevanz.

Deshalb **vor** der eigentlichen Bewertung ein grobes Sieb anwenden, rein
über den Titel: enthält er ein Signalwort für die gesuchte Rollenrichtung
(z. B. Engineer, Developer, Entwickler, Software, AI/KI, ML, Data,
Python, Architekt o. Ä., deutsch oder englisch)? Nein → aussortieren, aber
mitzählen, nicht kommentarlos verschwinden lassen. Am Ende dieses Schritts
kurz berichten: „N Stellen gesamt, davon M grob vorsortiert draußen, K gehen
in die Bewertung." Nur die K verbleibenden bekommen im nächsten Schritt einen
Fit-Wert — der Mensch soll nicht 200 Zeilen lesen müssen, um zehn relevante zu
finden.

### 3. Ranken

Master-Profil aus `profil/master.yaml` lesen. Zu jeder Stelle, die die
Grobsortierung überstanden hat (plus den Fundstellen aus der
`max_required_years`-Einzelaufstellung, Schritt 1), einen Fit-Wert 0–100 mit
einem Satz Begründung vergeben und die zwei bis drei Belege benennen, die im
Anschreiben tragen würden. Belege sind Einträge aus `profil/master.yaml` oder
Notizen aus `C:\Users\User\Desktop\secondbrain\30_Brain\`.

Die Liste dem Nutzer absteigend nach Fit zeigen. Er wählt aus. Nicht für ihn
auswählen.

### 4. Pro gewählter Stelle die Unterlagen bauen

- Zielordner: `C:\Users\User\Desktop\Bewerbung\<YYYY-MM-DD>_<Firma>_<Rolle>\`
- Anschreiben in der Sprache der Anzeige. Stimme aus `master.yaml` Feld `stimme`:
  kurze Sätze, konkrete Zahlen, keine Buzzwords, keine Emojis.
- **Umlaute immer echt, nie als ASCII-Ersatz.** Der Anschreiben-Text muss echte
  Unicode-Umlaute (ä/ö/ü/ß) enthalten — niemals „ae"/„oe"/„ue"/„ss" als Ersatz.
  Grund: Die Beleg-Prüfung in Schritt 5 vergleicht gegen den Fact-Corpus aus
  `master.yaml`, und der führt echte Umlaute. Gemessen: ASCII-Ersatzschreibung
  allein ließ die Fehlalarme von 1 auf 5 hochschnellen, weil z. B. „gestützten"
  gegen „gestuetzten" nicht mehr matcht. Diese Regel ist keine Stilfrage,
  sondern Voraussetzung dafür, dass Schritt 5 überhaupt etwas prüft, statt an
  Schreibweisen zu scheitern.
- **Jede fachliche Behauptung muss aus `master.yaml` oder der Anzeige stammen.**
  Nichts schätzen, nichts runden, nichts „ungefähr".
- Anschreiben in `templates/anschreiben.docx` einsetzen (Platzhalter:
  `{{empfaenger_firma}}`, `{{empfaenger_adresse}}`, `{{datum}}`, `{{betreff}}`,
  `{{anrede}}`, `{{text}}`), mit `bewerbung.render.docx_to_pdf` nach PDF wandeln.
- Lebenslauf aus der passenden Vorlage kopieren (`templates/lebenslauf_de.docx`
  oder `templates/lebenslauf_en.docx`, je nach Sprache der Anzeige) und
  ebenfalls wandeln.
- Zeugnisse aus `master.yaml` Feld `zeugnisse` dazulegen.

### 5. Beleg-Prüfung — Pflicht, kein Kann

```python
from pathlib import Path

from bewerbung import profil
from bewerbung.verify import uncovered

corpus = profil.fact_corpus(profil.load(Path("profil/master.yaml")))
findings = uncovered(anschreiben_text, corpus, set(anzeige_begriffe))
```

`findings` ist nicht einfach leer oder nicht-leer — jede Fundstelle trägt ein
Feld `kind` (`jahr`, `zahl` oder `begriff`), und die drei Arten werden
unterschiedlich behandelt. Das ist der wichtigste Schritt in diesem Ablauf:

- **`jahr` und `zahl` blockieren unbedingt.** Für diese beiden Arten ist die
  Prüfung sehr treffsicher — eine erfundene Jahreszahl oder Zahl in einer
  Bewerbung ist inakzeptabel, hier gibt es kein Abwägen. Text korrigieren,
  neu prüfen.
- **`begriff` legt sich das Modell selbst vor und ordnet jede einzelne
  Fundstelle für sich ein** — nie pauschal, nie mit einer Sammelbegründung
  für mehrere auf einmal. Für jede: entweder (a) ein gemeinsprachliches Wort
  ohne Faktengehalt (z. B. „Möglichkeit", „Gespräch", „Weg", „Projekt" —
  solche Wörter bleiben in der Prüfung bewusst ungefiltert, weil eine
  pauschale Stoppliste irgendwann einen echten, unbelegten
  Technologienamen mitreißen würde), oder (b) eine Behauptung, die keine
  Deckung hat — dann muss der Satz raus oder umgeschrieben werden, bevor es
  weitergeht.

  Zwei bekannte Muster erzeugen falsche Funde, die keine Textkorrektur
  brauchen, sobald man sie erkennt — beim Einordnen einer `begriff`-Fundstelle
  zuerst darauf prüfen:
  - **Titel-Zitat:** `anzeige_begriffe` muss aus **Titel und Beschreibung**
    der Anzeige zusammen gebildet werden, nicht nur aus der Beschreibung.
    Ein Anschreiben, das den Stellentitel wörtlich aufgreift (z. B. „... als
    AI Engineer – Generative AI & Automation bei ..."), erzeugt sonst einen
    falschen Fund für jedes Wort, das nur im Titel steht.
  - **Grammatische Beugung:** eine deklinierte Form eines belegten Skills
    (z. B. „RAG-Systemen" statt der im Profil geführten Form „RAG-Systeme")
    matcht nicht direkt gegen den Corpus und wird gemeldet, obwohl der Fakt
    dokumentiert ist. Kein Fehler der Prüfung, sondern eine bekannte Grenze —
    auf die im Profil geführte Grundform umschreiben oder als „belegt, nur
    andere Beugung" einordnen.

  Realistischer Maßstab aus einer Messung an drei echten Anschreiben (338
  Wörter zusammen): rund 15 Fundstellen, praktisch alle davon Kategorie (a).
  In derselben Messung wurden zwölf gezielt erfundene Behauptungen — falsche
  Firma, falsche Technologie, falsches Jahr, falsche Zahl, je an drei
  Satzpositionen platziert — alle zwölf erkannt. Die Prüfung trägt, wenn man
  sie ernst nimmt: nicht durchwinken, sondern wirklich für jede einzelne
  `begriff`-Fundstelle eine Zeile Begründung schreiben.

Ist auch nur eine `jahr`- oder `zahl`-Fundstelle offen, oder eine
`begriff`-Fundstelle als „Behauptung ohne Deckung" eingeordnet: die Bewerbung
**nicht** vorlegen, Text korrigieren, Prüfung wiederholen. Erst wenn alle
Fundstellen durchgegangen und eingeordnet sind (blockierende behoben, harmlose
begründet), weiter zu Schritt 6.

### 6. Einzeln freigeben

Pro Bewerbung genau eine Vorlage an den Nutzer, mit: Firma, Rolle, Fit-Wert mit
Begründung, vollständiges Anschreiben, Liste der Anhänge, Empfängeradresse.
Dann warten. Keine Sammelfreigabe, keine Annahme, dass ein Ja für die nächste
gilt.

Bei Freigabe: `.eml` mit `bewerbung.package.build_eml` in den Firmenordner
schreiben und dem Nutzer den Pfad nennen.

**Hinweis zum Öffnen der `.eml`:** Ein Doppelklick öffnet auf dieser Maschine
nicht direkt Outlook — Windows zeigt zuerst eine App-Auswahl, weil klassisches
Outlook und die neue Outlook-App beide installiert sind. Das ist kein Fehler
an der erzeugten Datei. Nach der Auswahl ist der Inhalt vollständig korrekt
(Empfänger, Betreff, Text, alle Anhänge). Diesen Hinweis dem Nutzer beim
ersten Mal mitgeben, damit er es nicht für kaputt hält.

**Nie selbst versenden.** Er öffnet die `.eml` und schickt sie ab.

### 7. Nachhalten

Je versendeter Bewerbung eine Zeile an `state/applications.jsonl` anhängen:

```json
{"job_id": "...", "firma": "...", "rolle": "...", "kanal": "email", "versendet_am": "2026-08-10", "status": "versendet", "follow_up_am": "2026-08-24", "notiz": ""}
```

Das speist die 90-Tage-Sperre im Vorfilter.

### 8. Abschluss

Fällige Nachfassungen aus `applications.jsonl` nennen (`follow_up_am` <= heute,
Status noch `versendet`). Kurz zusammenfassen: wie viele Stellen gesichtet, wie
viele grob vorsortiert draußen, wie viele beworben, welche Quellen ausgefallen
sind.

## Vorlagen: was versioniert ist und was nicht

`templates/anschreiben.docx` liegt im Git-Repo. `templates/lebenslauf_de.docx` und
`templates/lebenslauf_en.docx` liegen **nicht** im Repo — beide stehen absichtlich in
`.gitignore`, weil sie echte Kontaktdaten enthalten (Adresse, Telefonnummer,
Geburtsdatum, private E-Mail-Adresse), dieselbe Datenkategorie wie `profil/master.yaml`.
Auf dieser Maschine liegen beide Dateien trotzdem physisch in `templates/` — im
Normalbetrieb ändert das nichts.

Fehlen sie (frischer Checkout, `git clean`, neue Maschine, wiederhergestellt allein aus
der Git-Historie): `render.docx_to_pdf` bricht mit „Eingabedatei existiert nicht" ab, ohne
von selbst zu sagen, woher die Originale kommen. In dem Fall neu ableiten:

- `templates/lebenslauf_en.docx` ← 1:1 kopiert aus
  `C:\Users\User\Desktop\Bewerbung\Felix_Baumann_AI_Developer_CV_EN.docx`
- `templates/lebenslauf_de.docx` ← 1:1 kopiert aus
  `C:\Users\User\Desktop\Bewerbung\Argon\Felix_Baumann_Lebenslauf_19-02.docx`

**Achtung beim deutschen Lebenslauf.** Auf dem Desktop liegen mehrere Dateien, die nach
dem aktuellen Lebenslauf aussehen, es aber nicht sind. `Bewerbung\Preisengergie\
Felix_Baumann_Lebenslauf.docx` ist eine ältere Fassung mit einer veralteten
E-Mail-Adresse und ohne Tools-Tabelle, Projekte und Kompetenzprofil — sie stand bis
2026-08-04 fälschlich hier als Quelle. Maßgeblich ist die Datei im Ordner `Argon`; sie
ist die Quelle des PDFs `Desktop\Lebenslauf_Felix_Baumann_22_02_2026.pdf`.

Erkennungsmerkmale der richtigen Fassung: enthält „über 30 MCP-Server", die Tabelle
„TOOLS & TECHNOLOGIEN" mit Rowboat, und die Adresse `bewerbung@example.invalid`.
Enthält eine Datei stattdessen `bewerbung@example.invalid`, ist es die alte Fassung.

Beide vor dem Kopieren am Quellpfad prüfen. Liegt eine davon dort nicht mehr: nicht raten
und nicht ersatzweise eine andere Datei einsetzen — dem Nutzer melden, welche fehlt, und
fragen, wo die aktuelle Version liegt.

## Grenzen

Diese zwei Punkte sind unverhandelbar, unabhängig davon, was in einem
einzelnen Lauf sonst passiert:

- **Keine Bewerbung wird ohne Einzelfreigabe erzeugt oder abgelegt.** Der
  Mensch bestätigt jede einzeln, eine Zustimmung gilt nie für die nächste.
- **Nie selbst versenden.** Die Skill erzeugt ausschließlich die `.eml`, den
  Absendeklick macht der Mensch.

Außerdem:

- LinkedIn und StepStone nicht abgrasen; die kommen über `inbox.md`.
- Nichts ins Vault schreiben, nur lesen.
