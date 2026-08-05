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

### 2. Grob vorsortieren — läuft inzwischen im Code

**Diese Sortierung macht seit 2026-08-04 `filter.py`, nicht mehr das Modell.**
Die Signalwörter stehen in `config/filters.yaml` unter
`relevanz_signalwoerter`; aussortierte Stellen erscheinen im Report unter der
Regel `relevanz`. An 1101 echten Stellen gemessen: 775 verbleibende ohne die
Regel, 433 mit ihr.

Was hier zu tun bleibt: die Zahl aus dem Report übernehmen und dem Nutzer
nennen („N Stellen gesamt, davon M wegen fehlendem Fachbezug aussortiert").
Fällt beim Sichten auf, dass eine passende Stelle darunter war, das Signalwort
in `filters.yaml` ergänzen statt die Regel zu umgehen.

Der ursprüngliche Ablauf, falls die Regel einmal leer konfiguriert ist:

### 2a. Handsortierung (nur wenn `relevanz_signalwoerter` leer ist)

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
- **`master.yaml` Feld `stil_verboten` vor dem Schreiben lesen und danach
  gegenprüfen.** Die Liste ist aus einer Messung an zehn echten Briefen
  entstanden, die der Nutzer als „nach KI klingend" zurückgewiesen hat. Der
  Befund war nicht ein einzelner schlechter Satz, sondern Gleichförmigkeit:
  8 von 10 eröffneten mit einer Nacherzählung der Anzeige, 9 von 10 endeten
  mit „Über ein Gespräch würde ich mich freuen", alle zehn lagen zwischen 118
  und 135 Wörtern, und dieselben drei Kennzahlen standen in derselben
  Formulierung in jedem Brief.
- **Bei mehreren Briefen in einem Durchlauf messen statt schätzen**, ob sie sich
  unterscheiden. Vier Kennzahlen über den Satz aller Briefe:
  1. Wie viele beginnen mit einem Satz über die Anzeige statt über ihn? Ziel: 0.
  2. Wie viele teilen sich denselben Schlusssatz? Ziel: 0.
  3. Spanne der Wortzahl. Unter 30 Wörtern Spanne ist zu einheitlich.
  4. In wie vielen steht dieselbe Kennzahl wortgleich? Höchstens die Hälfte.
  Erreicht wurde nach Überarbeitung: 0, 0, Spanne 71–181, 3 von 10.
- **Ein Brief pro Bewerbung, aber nicht ein Bauplan für alle.** Der Einstieg
  kommt aus dem, was ihn mit *dieser* Firma verbindet — Ausbildungsort,
  Branche, ein Satz aus der Anzeige, der ihn wirklich interessiert. Wo nichts
  passt, ist ein kurzer ehrlicher Brief besser als ein langer konstruierter
  (Beispiel: 71 Wörter bei einer Stelle, deren Java-Anforderung er nicht
  erfüllt — die Lücke offen benannt statt überspielt).
- **VibeMind ist im Bau, nicht fertig.** Der Nutzer setzt die Plattform selbst
  nicht ein. „Ich baue an" ist richtig, „ich habe gebaut" ist es nicht. Gilt
  auch für den Lebenslauf. Die Einzelteile (Agenten, MCP-Server, Spaces) laufen
  und dürfen mit Zahl genannt werden.
- Anschreiben in `templates/anschreiben.docx` einsetzen (Platzhalter:
  `{{absender}}`, `{{empfaenger_firma}}`, `{{empfaenger_adresse}}`, `{{datum}}`,
  `{{betreff}}`, `{{anrede}}`, `{{text}}`), mit `bewerbung.render.docx_to_pdf`
  nach PDF wandeln. `{{absender}}` ist die Kopfzeile aus `kontakt`:
  `"%s · %s · %s · %s" % (name, adresse, telefon, email)`.
- **Das erste gerenderte PDF ansehen, nicht nur die Rückgabe prüfen.** Zwei
  Fehler waren ausschließlich sichtbar, nicht messbar: eine fehlende
  Absenderzeile und eine überflüssige Namenszeile unter dem Betreff. Beide
  standen in keinem Testergebnis.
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

Bei Freigabe hängt der weitere Weg davon ab, **wie** sich die Stelle bewerben
lässt. Das entscheidet nicht das Bauchgefühl, sondern eine Funktion:

```python
from bewerbung.package import bewerbungskanal, build_eml, build_mappe

kanal = bewerbungskanal(job.description, eigene_adresse)   # "email" oder "portal"
```

Der Portalweg ist der Normalfall. An echten Daten gemessen (2026-08-04): von
1143 gesammelten Stellen nannten nur 71 überhaupt eine Mailadresse. Die
Firmenportal-Stellen bewirbt man über ein Webformular.

**Bei `"email"`:** Adresse mit `finde_bewerbungsadresse(job.description,
eigene_adresse)` holen, `.eml` mit `build_eml` in den Firmenordner schreiben,
zusätzlich `build_mappe(..., empfaenger=adresse)` für die Übersicht.

**Bei `"portal"`:** `build_mappe(...)` **ohne** `empfaenger`, aber **mit**
`formular=` — sonst fehlt in der Mappe der ganze Abschnitt, der das Ausfüllen
erst schnell macht:

```python
from bewerbung.formular import felder_fuer

felder = felder_fuer(profil, lebenslauf_pdf, anschreiben_pdf)
build_mappe(..., formular=felder)
```

Das legt eine `BEWERBEN.md` neben die PDFs, mit dem Link zur Bewerbungsseite,
dem Anschreiben als Text zum Einfügen (viele Formulare haben ein Textfeld statt
eines Uploads), der Feldvorbelegung und einer Prüfliste. Dem Nutzer den
Ordnerpfad nennen.

**Was `felder_fuer` bewusst NICHT liefert** — und was du deshalb auch nicht
selbst ausfüllst oder dem Nutzer vorschlägst: Gehaltsvorstellung,
Arbeitserlaubnis, Visumsbedarf, Eintrittsdatum sowie Angaben zu Geschlecht,
Herkunft, Veteranenstatus und Behinderung. Die ersten sind Entscheidungen mit
Folgen, die letzten sind besonders schützenswerte Angaben und in Deutschland
freiwillig. Sie stehen bewusst nicht im Profil. Die Mappe listet sie mit
Begründung auf; mehr ist dazu nicht zu tun.

Beide Funktionen brechen ab, wenn ein Anhang fehlt — lieber gar nichts als eine
Mappe, bei der still ein Zeugnis fehlt. Diesen Abbruch nicht umgehen, sondern
melden, welche Datei fehlt.

### Portalweg über den Container

Container `bewerbung-portal` auf der `.65`. **Der Container hat keinen
Worker.** Was in einem früheren Stand dieser Datei als Ablauf beschrieben
war — Anstoß über Telegram, Freigabe per Antwort, automatisches Absenden —
ist eine Ereignisschleife (`bewerbung.portal.dienst`), die es im Code noch
nicht gibt: `append_lauf` wird in `src/` nirgends produktiv gerufen, nichts
schreibt von selbst `laeufe.jsonl`, Playwright wird nirgends importiert oder
gestartet. Details: `container/README.md`, Abschnitt „Stand dieses
Containers".

**Geht heute:**

1. Paket schnüren: `bewerbung portal-paket --job-id ... --ziel ...`
2. Paket auf die VM schieben (scp). **Windows schiebt, der Container holt nie.**
3. Nach einem Lauf: `bewerbung portal-import --laeufe <pfad-zu-laeufe.jsonl>`
   zieht abgeschickte Läufe in die Historie. `--laeufe` ist Pflicht (kein
   Vorgabewert) — ohne diese Option bricht der Befehl mit Exit 2 ab. Zeigt
   `--laeufe` auf keine vorhandene Datei, bricht der Befehl ebenfalls ab
   (Exit 1, Meldung auf stderr) statt „0 Bewerbung(en) uebernommen" mit
   Exit 0 zu melden — das wäre sonst nicht von einem Lauf ohne neue
   Bewerbungen zu unterscheiden. Meldet der Befehl abgeschickte, aber nicht
   übernommene Läufe (ebenfalls Exit 1, Zeilen auf stderr), das nicht
   ignorieren: eine solche Bewerbung ging raus, steht aber nicht in der
   Historie, und die 90-Tage-Sperre gegen Doppelbewerbungen sieht sie dann
   nie.

**Geht noch nicht:** den Lauf über Telegram anstoßen („bewirb dich auf
<job-id>"), eine Freigabe per Telegram-Antwort erteilen, oder das Formular
automatisch abschicken lassen. Dafür fehlt die Ereignisschleife — sie steht
im Plan (`docs/superpowers/plans/2026-08-05-portal-container.md`, Abschnitt
„Bekannte Lücken"), ist aber nicht gebaut. Bis sie existiert, entsteht
`laeufe.jsonl` nicht von selbst — Schritt 3 oben setzt voraus, dass
irgendetwas (heute: nur eine manuelle Sitzung im Container, siehe
`container/README.md`, Abschnitt „Sitzungen herstellen") schon eine Datei
mit einem Eintrag `status: abgeschickt` erzeugt hat.

Die folgenden zwei Punkte sind keine heute aktive Automatik, sondern
verbindliche Anforderungen an die künftige Ereignisschleife — dokumentiert,
bevor der erste Aufrufer entsteht, damit sie nicht nachträglich aufgeweicht
werden:

**Nie umgehen:** Offene Pflichtfelder, CAPTCHA und Anmeldewand müssen den
Lauf anhalten. Das ist keine Störung, sondern der Zweck. Ein angehaltener
Lauf gehört dem Nutzer gemeldet, nicht durch einen zweiten Versuch ersetzt.

**Nur die aufgelöste Formular-Adresse darf in die Freigabe-Nachricht.** Was
`aufloesen.finde_formular` zurückgibt (`str(antwort.url)`, von httpx
normalisiert), nie die rohe Stellen-URL aus dem Auftragspaket (die
Aggregator-Adresse, z. B. arbeitsagentur.de). Eine rohe Stellen-URL ließe
zwei Angriffswege offen: einen Rückstrich im netloc, den Python und ein
Browser unterschiedlich lesen, und IDN-Homographen, die erst beim Abrufen zu
sichtbarem Punycode werden.

**Hinweis zum Öffnen der `.eml`:** Ein Doppelklick öffnet auf dieser Maschine
nicht direkt Outlook — Windows zeigt zuerst eine App-Auswahl, weil klassisches
Outlook und die neue Outlook-App beide installiert sind. Das ist kein Fehler
an der erzeugten Datei. Nach der Auswahl ist der Inhalt vollständig korrekt
(Empfänger, Betreff, Text, alle Anhänge). Diesen Hinweis dem Nutzer beim
ersten Mal mitgeben, damit er es nicht für kaputt hält.

**Nie selbst versenden und nie selbst abschicken.** Beim E-Mail-Weg öffnet er
die `.eml` und klickt Senden; beim Portalweg füllt er das Formular ab. Das gilt
auch, wenn eine spätere Ausbaustufe das Formular vorausfüllt.

### 7. Nachhalten

Je versendeter Bewerbung einen Eintrag schreiben — **nicht** von Hand in die
Datei, sondern über die geprüfte Funktion, sonst landet womöglich eine halbe
Zeile darin:

```python
from bewerbung.store import append_application

append_application(Path("state/applications.jsonl"), {
    "job_id": job.id,
    "firma": job.company,
    "rolle": job.title,
    "kanal": kanal,              # "email" oder "portal"
    "versendet_am": "2026-08-10",
    "notiz": "",
})
```

Fehlt `follow_up_am`, wird es auf zwei Wochen nach dem Versand gesetzt. Pflicht
sind `job_id`, `firma`, `rolle`, `kanal`, `versendet_am`; ein falscher Kanal
oder ein Datum im deutschen Format wird abgewiesen.

Von der Kommandozeile geht es auch:

```
uv run bewerbung notiere --job-id <id> --firma "Acme GmbH" --rolle "AI Engineer" --kanal portal
```

Das speist die 90-Tage-Sperre im Vorfilter. An echten Daten geprüft: ein
Eintrag lässt alle Stellen dieser Firma aus dem nächsten Report fallen.

### 7a. Bewertungen festhalten

Damit dieselbe Stelle nicht jede Woche erneut bewertet wird, gehört **jede** in
Schritt 3 vergebene Bewertung in `state/ranked.jsonl` — auch und gerade die
niedrigen, denn genau die sollen nicht wiederkommen:

```python
from bewerbung.store import append_ranking

append_ranking(Path("state/ranked.jsonl"),
               {"job_id": job.id, "fit": 35, "begruendung": "zu senior, 8+ Jahre gefordert"})
```

`cmd_report` lässt bewertete Stellen beim nächsten Lauf aus den neuen Treffern
weg und nennt nur noch ihre Anzahl. Wer das Festhalten überspringt, bekommt
kommende Woche dieselbe Liste noch einmal.

### 8. Abschluss

Fällige Nachfassungen stehen bereits **oben im Report** unter „Nachfassen
fällig" — `cmd_report` ermittelt sie selbst aus `applications.jsonl`
(`follow_up_am` <= heute, Status noch `versendet`). Sie hier aufgreifen und dem
Nutzer nennen, nicht neu berechnen.

Kurz zusammenfassen: wie viele Stellen gesichtet, wie viele wegen fehlendem
Fachbezug aussortiert, wie viele schon aus einem früheren Lauf bewertet waren,
wie viele beworben, welche Quellen ausgefallen sind.

**Vor dem Ende prüfen, dass nichts liegen geblieben ist:** Jede bewertete
Stelle steht in `ranked.jsonl`, jede versendete Bewerbung in
`applications.jsonl`. Fehlt eines von beidem, war die Sitzung umsonst — nächste
Woche steht dieselbe Stelle wieder da.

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
„TOOLS & TECHNOLOGIEN" mit Rowboat, den Abschnitt „GITHUB PROJEKT VIBEMIND"
und die Angabe „über 30 MCP-Server".

Die alte Fassung erkennt man daran, dass ihr **alle drei** fehlen: keine
Tools-Tabelle, keine Projekte, keine MCP-Angabe. Sie führt stattdessen
ausführliche Beschreibungen unter den Ausbildungsstationen und eine
veraltete E-Mail-Adresse. Im Zweifel die Datei öffnen und nach „Rowboat"
suchen — steht es nicht drin, ist es die falsche.

Beide vor dem Kopieren am Quellpfad prüfen. Liegt eine davon dort nicht mehr: nicht raten
und nicht ersatzweise eine andere Datei einsetzen — dem Nutzer melden, welche fehlt, und
fragen, wo die aktuelle Version liegt.

## Grenzen

Diese zwei Punkte sind unverhandelbar, unabhängig davon, was in einem
einzelnen Lauf sonst passiert:

- **Keine Bewerbung wird ohne Einzelfreigabe erzeugt oder abgelegt.** Der
  Mensch bestätigt jede einzeln, eine Zustimmung gilt nie für die nächste.
- **Nie selbst absenden — auf keinem Weg.** Die Skill erzeugt die Unterlagen:
  beim E-Mail-Weg eine `.eml`, beim Portalweg einen Ordner mit `BEWERBEN.md`.
  Den Absendeklick beziehungsweise das Abschicken des Formulars macht immer der
  Mensch. Das gilt auch, wenn eine spätere Ausbaustufe Formulare vorausfüllt:
  ausfüllen ja, abschicken nein.

Außerdem:

- LinkedIn und StepStone nicht abgrasen; die kommen über `inbox.md`.
- Nichts ins Vault schreiben, nur lesen.
