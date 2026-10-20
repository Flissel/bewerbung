# Hermes als Prüfer: Bewerbungen schreiben, prüfen, freigeben, abgeben

Entwurf, 2026-10-20. Im Gespräch mit Felix abgestimmt. Baut auf:
- Meilenstein 4 Teil 1 (PR #3: Durchsicht-Zentrale, `entwurf-ueberarbeiten`, GO-Sperre, IMAP-Eingang)
- `plans/2026-10-19-was-fehlt.md` (Entscheidung Hermes Agent, Schreiber/Lerner getrennt)
- `specs/2026-10-09-bewerbungs-bot-design.md` (Grundentwurf; §3 Bedrohungen gelten weiter)

## 1. Wozu

Heute schreibt eine Claude-Code-Sitzung die Bewerbungen. Felix' Mutter prüft jede Fassung per Mail, und Felix gibt nach ihrem GO frei und schickt von Hand ab.

**Künftig:**
- **Ein Hermes-Agent macht alles bis zur Freigabe:**
  - Stellen auswählen, bewerten, Anschreiben schreiben.
  - Prüfen, auch auf Vollständigkeit; überarbeiten.
- **Felix gibt frei:** auf einer Seite in seinem eigenen Laden der sales-claw-Oberfläche.
- **Nach der Freigabe** reicht ein Versanddienst die Bewerbung über einen Browser mit Felix' Anmeldungen ein.
- **Mit jeder Runde Feedback** lernt das System Felix' Schreibstil, sodass immer weniger Runden bis zur Freigabe nötig sind.
- **Die Mutter fällt als Prüferin ganz weg** (Felix, 20.10.).

**Warum:** Die Durchsicht per Mail kostet je Bewerbung im Schnitt drei Fassungen und hängt an einer zweiten Person. Felix will einen Ablauf, in dem er nur noch freigibt oder kurz korrigiert und der Rest selbst läuft.

## 2. Festlegungen von Felix (20.10.2026)

| Thema | Festlegung |
|---|---|
| Prüferin | Mama fällt ganz raus; Hermes prüft |
| Umfang Hermes | Hermes macht alles: Auswahl, Bewertung, Anschreiben, Prüfung inkl. Vollständigkeit, Überarbeitung |
| Freigabe | Felix gibt jede Bewerbung selbst frei; ohne seine Freigabe geht nichts raus |
| Ort der Freigabe | sales-ui, Laden `sales` (Felix' eigener Laden), neue Freigabe „Bewerbungen“ |
| Feedback | auf der Freigabeseite; fließt in die nächste Fassung und in das Lernen des Stils |
| Stil | Ziel ist Felix' eigener Schreibstil (allgemein: der Stil des Nutzers) |
| Lauf | ein Lauf erzeugt 5 Bewerbungen; der nächste Lauf startet per Knopf auf der Freigabeseite |
| Abgabe | nach Freigabe automatisch über einen Browser mit Felix' Anmeldungen |
| Modell | Claude über Felix' Max-Abo, wie Hermes heute schon auf dem PC läuft: Hermes-Provider `custom` gegen den Claude-Code-Shim (OpenAI-kompatibel, ruft die Claude-Code-CLI im Abo). Kein API-Schlüssel, keine Extra Usage |

## 3. Ziele, Nicht-Ziele, Anti-Ziele

**Ziele**
- Felix drückt „Neuer Lauf“ und findet kurz darauf bis zu 5 fertige, geprüfte Bewerbungen auf der Freigabeseite.
- Je Bewerbung: freigeben, nicht bewerben, oder Feedback geben (Kommentar und/oder Textänderung). Nach Feedback liegt eine neue Fassung bereit.
- Nach Freigabe wird die Bewerbung ohne weiteres Zutun eingereicht, per Mail oder über das Portal. Felix sieht auf der Seite den Ausgang (eingereicht / Handarbeit nötig / gescheitert).
- Die Zahl der Fassungen bis zur Freigabe sinkt über die Zeit; heute im Schnitt drei, Ziel höchstens zwei.

**Nicht-Ziele (dieser Entwurf)**
- Mehrere Nutzer. Gebaut wird für Felix; die Stil-Daten liegen aber je Profil, damit ein zweiter Nutzer später möglich bleibt.
- Antworten von Firmen lesen, Nachfassen, Gesprächsvorbereitung.
- Zuschnitt des Lebenslaufs je Stelle (es bleibt der eine Lebenslauf).
- LinkedIn, StepStone, Indeed als Quelle oder Kanal.

**Anti-Ziele: Das wäre ein Fehlschlag, auch wenn es technisch läuft**
- Eine Bewerbung geht ohne Felix' Freigabe genau dieser Fassung raus.
- Ein Anschreiben enthält eine unbelegte Angabe (Zahl, Station, Abschluss).
- Doppelbewerbung oder Bewerbung trotz Sperrfrist.
- Eine präparierte Stellenanzeige verändert dauerhaft die Regeln oder löst einen Versand aus.
- Das Lernen driftet von Felix' Stil weg, ohne dass er es sieht und zurückdrehen kann.
- Sicherheitsabfragen (CAPTCHA) werden umgangen.

## 4. Ablauf

1. **Neuer Lauf.** Felix drückt den Knopf auf der Freigabeseite. Die Zentrale nimmt den Auftrag an, Hermes holt ihn ab.
2. **Auswahl.** Hermes nimmt die Kandidaten der Stellensuche (`job-scraper`, täglich) und filtert nach den Regeln:
   - Ausschlussgründe aus `skills/bewerbung-durchsicht` (Senior, mind. 3 Jahre, Referenzen, doppelt, Profil klar verfehlt), Sperrfrist, schon beworben.
   - Dann bewertet er nach dem career-ops-Verfahren und nimmt die 5 besten.
   - Gibt es weniger als 5 geeignete, nimmt er weniger und sagt warum.
3. **Bewerbung anlegen** in der Zentrale (Aufnahme wie heute, 180-Tage-Sperre je Firma).
4. **Schreiben und Selbstprüfung** je Stelle:
   - Bewertung (report) und Anschreiben mit Briefangaben nach den Skills.
   - **Pflichtprüfung der Zentrale** (Fakten gegen `profil/`, verbotene Formulierungen, 450 Wörter, eine Seite).
   - **Vollständigkeitsprüfung:** Was verlangt die Anzeige, und liegt es vor?
     - Unterlagen wie Lebenslauf und Zeugnisse.
     - Gehaltsvorstellung und Eintrittstermin aus `profil/standardwerte.yaml`.
     - Kennziffer im Betreff, Ansprechperson, Adresse.
     - Kanal: Mail oder Portal.
   - Was nur Felix liefern kann, wird zur Frage auf der Freigabeseite, nie geraten.
   - Höchstens 3 eigene Überarbeitungsrunden, dann legt Hermes vor, mit offenen Punkten.
5. **Vorlegen.** Die Zentrale rendert, und die Fassung erscheint auf der Freigabeseite mit:
   - Anschreiben-PDF, Lebenslauf und Anzeige.
   - Hermes' Prüfnotiz: Score, größte Lücke, was er geprüft und geändert hat, offene Fragen.
   - Ab Fassung 2 die Änderungen zur Vorfassung („Was ist neu“, vorhanden).
6. **Felix entscheidet** je Bewerbung:
   - **Freigeben:** gebunden an genau diese Fassung (binding_sha256 wie heute).
   - **Nicht bewerben:** archiviert. Ein optionaler Grund geht ins Lernen.
   - **Feedback:** Kommentar (bis 2000 Zeichen) und/oder geänderter Anschreibentext.
     - Hermes baut daraus die nächste Fassung (`entwurf-ueberarbeiten`) und prüft sie erneut.
     - Unbelegte Fakten aus dem Feedback übernimmt er nicht, sondern fragt nach.
     - Änderst du selbst den Text, wird daraus ebenfalls eine neue Fassung mit Pflichtprüfung und PDF. Freigegeben wird immer das gerenderte Ergebnis.
7. **Abgabe** durch den Versanddienst, nur für Freigegebenes:
   - **E-Mail-Weg:** Anschreiben und Lebenslauf als PDF an die Bewerbungsadresse der Anzeige, von Felix' Gmail.
   - **Portal-Weg:** Ein Browser im Container mit dauerhaftem Profil, in dem Felix sich einmal bei den Portalen angemeldet hat, füllt das Formular aus, lädt hoch und schickt ab.
   - **Kein Abschicken möglich** (CAPTCHA, unbekanntes Formular, fehlendes Feld): Die Bewerbung bekommt „Handarbeit nötig“ mit Link und ausgefüllten Werten. Felix schließt selbst ab.
   - Ausgang (eingereicht / Handarbeit / gescheitert, mit Grund) steht auf der Freigabeseite und im Tracker.
8. **Lernen.** Nach jeder Entscheidung von Felix (Freigabe, Absage, Feedback) wertet der Lerner aus und passt die Stil-Regeln an (§6).

## 5. Bausteine

| Baustein | Rolle | Sieht fremden Text? | Darf versenden? |
|---|---|---|---|
| `bewerbung-claw` (Hermes, **Schreiber und Prüfer**) | Auswahl, Bewertung, Anschreiben, Prüfung, Überarbeitung | ja (Anzeigen) | **nein** |
| `bewerbung-lerner` (Hermes, zweites Profil) | Stil-Regeln aus Felix' Entscheidungen ableiten | nein; nur Felix' Feedback, Fassungen vorher/nachher, Ergebnis | nein |
| `bewerbung-zentrale` (vorhanden) | Ablauf, Fassungen, Pflichtprüfung, Werkstatt, Freigaben, Ereignisse; neu: Bewerbungs-Pult-API | nein (strukturierte Daten) | nein |
| `sales-ui`, Laden `sales` (vorhanden) | Freigabeseite „Bewerbungen“, Knopf „Neuer Lauf“ | zeigt an, speichert nichts | nein |
| `bewerbung-dispatch` (neu, Meilenstein 5) | Abgabe per Mail oder Portal-Browser | nur die Formularfelder | **ja**, nur Freigegebenes |
| `job-scraper` (vorhanden) | Kandidaten | ja | nein |

**Trennung:** Der Teil, der Anzeigen liest, versendet nie. Der Teil, der versendet, liest keine Anzeigen und schickt nur, was Felix für genau diese Fassung freigegeben hat. Das ist dieselbe Regel wie im Grundentwurf §3. Das Lernen sieht keine Anzeigen; der Schreiber lernt nicht selbst.

### 5.1 Hermes (`bewerbung-claw`)

- Eigener Container auf der VM, gepinntes Image, Gateway nur Loopback.
- Kein Shell- oder Dateiwerkzeug außer MCP.
- **Modell:** Hermes mit `model.provider=custom` gegen eine eigene Instanz des Claude-Code-Shims (Muster: VibeMind-Shims mit Budget je Dienst, z. B. :8117 Marketing, :8143 Telegram; Hermes auf dem PC nutzt :8114). Die Shim-Instanz für den Bewerbungs-Bot bekommt ein eigenes Tagesbudget und läuft dort, wo die Claude-Code-CLI mit Felix' Abo angemeldet ist.
  - Ist das Tagesbudget erreicht oder das Abo-Kontingent erschöpft, pausiert Hermes. Die Freigabeseite zeigt „Hermes pausiert: Kontingent“.
  - Hinweis aus dem Betrieb (WORKBOARD, 20.10.): Systemprompts von openclaw-Kanälen wurden als Extra Usage abgerechnet; der Shim-Weg vermeidet das.
  - Ausweichweg (API-Schlüssel mit Ausgabengrenze) nur nach Felix' Entscheidung.
- **Werkzeuge** über `bewerbung-mcp`:
  - Lauf abholen, Kandidaten holen, Profil lesen.
  - Bewerbung aufnehmen, Bewertung einreichen, Entwurf einreichen, Entwurf überarbeiten.
  - Feedback lesen, Prüfnotiz und offene Fragen an eine Fassung hängen, vorlegen.
  - **Nicht:** freigeben, versenden, Tokens lesen, `profil/` schreiben.
- **Skills (schreibgeschützt):**
  - `bewerbung-grundregeln` (gesperrt, nur Felix ändert)
  - `bewerbung-durchsicht` (Stil/Regeln, vom Lerner gepflegt)
  - Bewertung nach career-ops
  - Anschreiben (aus der heutigen Anleitung)
  - Vollständigkeit (neu)
- Selbstlernen und Gedächtnis von Hermes sind **aus**.

### 5.2 Lerner (`bewerbung-lerner`)

- **Eingabe:** Felix' Entscheidungen samt Kommentar und Textänderung, Fassungen vorher und nachher, Ausgang. Keine Anzeigen.
- **Ausgabe:** Änderungen an `skills/bewerbung-durchsicht/`, je als Git-Commit mit der auslösenden Rückmeldung als Begründung.
  - Fakten über Felix landen nie im Skill. Sie werden Felix als Vorschlag für `profil/` gezeigt.
- **Gewichtung:** Direkte Textänderungen von Felix zählen am stärksten, dann Kommentare, dann Freigaben ohne Änderung. Absagen gehen in die Auswahlregeln.
- **Sichtbarkeit:** Die Freigabeseite zeigt „Was Hermes zuletzt gelernt hat“: die letzten Regeländerungen in einem Satz je Regel, mit „Zurücknehmen“ (Revert des Commits).
- **Wirksam:** sofort. Bisher war das offen; hier entschieden, weil Felix jede Bewerbung ohnehin selbst freigibt.

### 5.3 Zentrale: Bewerbungs-Pult-API (neu)

- Muster: Marketing-Pult. Die Daten und die Entscheidung gehören der Zentrale; die sales-ui zeigt nur an und reicht weiter.
- Nur im Tailnet bzw. Compose-Netz erreichbar, mit eigenem Dienst-Schlüssel zwischen sales-ui und Zentrale.
- **Endpunkte:**
  - Liste der vorgelegten Fassungen (je Bewerbung: Stelle, Score, Prüfnotiz, offene Fragen, PDF, Lebenslauf, Anzeige, Was-ist-neu, Ausgang der Abgabe)
  - Freigeben, nicht bewerben, Feedback (Kommentar, geänderter Text)
  - Neuer Lauf
  - Lernverlauf mit Zurücknehmen
- **Freigabe aus der sales-ui** ersetzt die Freigabe-Mail mit Einmal-Link als Hauptweg.
  - Die Bindung an genau die Fassung bleibt: Die Seite sendet Fassung und binding_sha256 mit, die Zentrale prüft beides.
  - Der Akteur wird als `felix` über `sales-ui` protokolliert.
- **Durchsicht-Weg von M4 Teil 1:** Die GO-Sperre mit Prüfadresse wird abgeschaltet (keine Prüfadresse); Felix' Freigabe ersetzt das GO. IMAP-Eingang und Durchsicht-Mail bleiben im Code, sind aber aus.

### 5.4 Freigabeseite in der sales-ui (Laden `sales`)

- Neuer Abschnitt „Bewerbungen“ auf `/freigaben`, gebaut wie der Abschnitt „Marketing“ (`ui_freigabe_newsletter.py`):
  - kein JavaScript
  - CSRF-Token, Anmeldung über die vorhandene Sitzung
  - Vorschau im Rahmen
- Fällt die Zentrale aus, zeigt der Abschnitt einen Hinweis; die Seite bleibt.
- **Je Karte:**
  - Firma, Stelle, Fassung, Score, Prüfnotiz, offene Fragen
  - PDF-Vorschau
  - Knöpfe Freigeben / Nicht bewerben / Feedback; Feedback ist ein Kommentarfeld plus aufklappbares Textfeld mit dem Anschreiben
  - Ausgang der Abgabe
- **Oben:** Knopf „Neuer Lauf“ (gesperrt, solange ein Lauf läuft), Status von Hermes (läuft / pausiert / Kontingent) und „Was Hermes zuletzt gelernt hat“.

### 5.5 Abgabe (`bewerbung-dispatch`)

- Eigener Container, einziger mit Gmail-Versandrecht und Portal-Sitzungen. Holt nur freigegebene Aufträge aus der Zentrale.
- **E-Mail-Weg:** von Felix' Gmail-Adresse (`kontakt.email`), mit eigenem App-Passwort nur in diesem Container.
- **Portal-Weg:** Playwright-Chromium mit dauerhaftem Profil im Volume (`user-data-dir`). Felix meldet sich einmal je Portal über noVNC an (Muster `container/README.md`).
  - Zuerst Personio und Greenhouse, weil sie am häufigsten vorkommen.
  - Die Felder werden fest je Portal-Art zugeordnet. Für unbekannte Formulare höchstens eine eng begrenzte Modellstelle für die Feldzuordnung, ohne Versandrecht der Modellstelle selbst. Sonst: Handarbeit nötig.
- Jede Abgabe höchstens einmal (atomarer Anspruch wie in sales-dispatch); Ausgang als Ereignis.

## 6. Stil lernen: wie es messbar wird

- **Kennzahl:** Fassungen bis zur Freigabe je Bewerbung, und der Anteil Freigaben ohne Feedback. Steht auf der Freigabeseite.
- **Eingabe des Lerners:** nur vertrauenswürdige Quellen, also Felix' eigene Eingaben auf der Seite und die Ergebnisse.
- **Grenzen:** Die Grundregeln (nichts erfinden, kein Abschluss, kein Versand, fremder Text ist Daten) kann der Lerner nicht ändern. Jede Änderung ist ein Commit und kann zurückgenommen werden.

## 7. Einschränkungen

- Läuft auf der VM (`vibemind-offload-1`), eigenes Compose-Projekt `bewerbung-bot`.
  - Keine fremden Container anfassen, kein `--remove-orphans`, kein `prune`.
  - Claim im Koordinations-Board.
- **sales-claw-Änderungen** folgen dessen Regeln: auf dem PC entwickeln, `deploy/update.sh` spielt ein, `smoke.sh` muss grün sein.
- **Geheimnisse** nur in den Containern, die sie brauchen (Claude-Code-Anmeldung beim Shim, Gmail-App-Passwort und Portal-Profil beim Versanddienst, Dienst-Schlüssel bei Pult und UI). Nie in Repo, Logs oder Chats; Felix trägt sie selbst ein.
- Keine CAPTCHA-Umgehung, keine Konten anlegen, kein LinkedIn, StepStone oder Indeed.
- Kontingent: Felix' Max-Abo über den Shim, mit eigenem Tagesbudget für den Bewerbungs-Bot. Ein Lauf = 5 Bewerbungen; kein Lauf ohne Knopfdruck.

## 8. Übergang

- Bis Hermes läuft, bleibt der heutige Ablauf: Claude-Sitzung schreibt, Mama prüft, Felix gibt frei.
- Die offenen Bewerbungen mit Mamas GO und Wattfox F3 werden im alten Weg zu Ende geführt.
- **Umschalten**, wenn Hermes einen ersten Lauf geschafft hat (Nachweis §9):
  - Prüfadresse aus der Zentrale nehmen.
  - Durchsicht-Cron dieser Sitzung beenden.
  - Mama eine kurze Abschiedsmail als Entwurf schreiben; Felix schickt sie.

## 9. Nachweise (Reihenfolge der Meilensteine)

1. **Pult-API und Freigabeseite:** eine von heute vorhandenen Fassungen erscheint in der sales-ui, Felix gibt dort frei, die Zentrale verbucht es.
2. **Hermes-Lauf:** Knopf → 5 (oder weniger, mit Grund) Bewerbungen auf der Seite, alle mit bestandener Pflichtprüfung und Prüfnotiz; Kosten des Laufs gemessen.
3. **Feedback-Runde:** Kommentar → neue Fassung mit Was-ist-neu; Textänderung → neue Fassung; Lerner-Commit sichtbar und zurücknehmbar.
4. **Abgabe per Mail** (Trockenlauf an Felix selbst, dann echt), danach **Portal** (Personio, dann Greenhouse) mit Ausgang auf der Seite.
5. **Probebetrieb** zwei Wochen; Kennzahl Fassungen-bis-Freigabe sinkt.

## 10. Setzungen nach der Bauprüfung (Claudes Entscheidungen, von Felix gegenzulesen)

1. **Webzugriff:** Hermes hat keinen allgemeinen Netzzugang. Für Postanschrift und Ansprechperson bekommt er ein enges MCP-Werkzeug `impressum_holen`.
   - Die Zentrale (ohne Modell) lädt Impressum bzw. Kontaktseite der Firmen-Domain aus der Anzeige und gibt nur den Text zurück.
   - Nur GET, nur diese Domain, keine frei wählbaren URLs.
   - So bleibt „wer Anzeigen liest, kann nichts hinausschicken“ gültig.
2. **Was nur Felix weiß:** Antworten auf offene Fragen gibt Felix in einem eigenen Antwortfeld auf der Karte. Sie werden als **Fakten dieser einen Bewerbung** gespeichert, die die Pflichtprüfung für genau diese Bewerbung als belegt akzeptiert (z. B. Eintrittstermin, Gehaltsvorstellung, Kennziffer).
   - Dasselbe gilt für Zahlen und Angaben, die Felix selbst in den Anschreibentext schreibt: Was er dort setzt, gilt für diese Bewerbung als belegt.
   - Soll es allgemein gelten, zeigt die Seite den Vorschlag „ins Profil übernehmen“. Übernommen wird am PC in `profil/`, wie bisher.
3. **Ort der gelernten Stil-Regeln:** Felix-spezifisches gehört nicht ins öffentliche Repo (`skills/README.md`).
   - Der Lerner schreibt in `profil/stil/gelernt.md`, das in einem **eigenen, lokalen Git-Repo auf der VM** liegt (`~/bewerbung-bot/stil-repo`, ohne Remote). Jeder Lernschritt ist dort ein Commit, „Zurücknehmen“ ist ein Revert.
   - `skills/bewerbung-durchsicht/` bleibt die allgemeine Regel-Basis und wird nur per PR geändert.
   - Die PC-Kopie von `profil/stil/` holt sich der Stand regelmäßig von der VM (Muster `sicherung_holen.ps1`); die VM ist für die gelernten Regeln maßgeblich.
4. **Modellzugang zuerst beweisen:** Der Plan beginnt mit einem kurzen Durchstich. Hermes im Container gegen eine Shim-Instanz mit Felix' Abo, ein Anschreiben schreiben lassen, Kosten und Fehler messen.
   - Scheitert das, entscheidet Felix den Ausweichweg (§11).
   - Der Schreiber-Teil wird so gebaut, dass er über MCP und Skills auch von einem anderen Agenten betrieben werden kann.
5. **Untergrenze:** Kandidaten unter Score 3,5 nach den Ausschlussregeln kommen nicht auf die Seite. Gibt es weniger als 5 darüber, kommen weniger, mit Grund. Die Schwelle 4,0 in `aufnahme.py` wird dafür auf 3,5 gesenkt (erste Runde: unter 3,1 keine einzige Abnahme).
6. **Reihenfolge mit M4 Teil 1:** PR #2 und #3 werden zuerst gemergt und M4 Teil 1 in Betrieb genommen. Dabei wird der Durchsicht-Ablauf dieser Sitzung auf `durchsicht-go` umgestellt (Task 7 Schritt 5), denn die GO-Sperre gilt ab dann. Die Abschaltung der Prüfadresse folgt erst beim Umschalten auf Hermes (§8).

## 11. Modellzugang (Felix, 20.10.2026)

- **Entscheidung:** Hermes läuft mit Felix' Max-Abo über den Claude-Code-Shim, so wie Hermes auf Felix' PC heute schon läuft (WORKBOARD: `%LOCALAPPDATA%\hermes\config.yaml`, Shim :8114). Kein vorab festgelegter Ausweichweg.
- **Durchstich:** Der Durchstich (§10.4) bestätigt das. Scheitert er, kommt die Frage nach dem Ausweichweg erneut zu Felix, bevor weitergebaut wird.

## 12. Dem Bauenden überlassen

- Schnittstellen und Datenformat der Pult-API; Auth-Verfahren zwischen sales-ui und Zentrale (z. B. HMAC-signierte Anfragen mit eigenem Schlüssel).
- Wie Hermes einen Lauf abholt (Polling der Zentrale oder Auftragsdatei wie sales-claw `auftraege/`).
- Format der Prüfnotiz und der Vollständigkeits-Checkliste.
- Feldzuordnung je Portal-Art.
- Ob `bewerbung-lerner` ein eigener Container oder ein zweites Hermes-Profil im selben Container mit getrennten Rechten ist. Die Trennung der Rechte muss technisch gelten.
