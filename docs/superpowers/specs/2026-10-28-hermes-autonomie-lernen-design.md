# Hermes autonom: versenden, Antworten auswerten, lernen

Entwurf, 2026-10-28. Im Gespräch mit Felix abgestimmt. Baut auf:
- `specs/2026-10-20-hermes-pruefer-design.md` (Hermes schreibt und prüft; H2 gebaut, Branch in `master` gemergt);
- H4 (Versand per E-Mail, in Betrieb).

Ersetzt aus dem Entwurf vom 20.10. die Regel „Felix gibt jede Bewerbung selbst frei“ (§2, §3 Anti-Ziel 1) und den Nicht-Punkt „Antworten von Firmen lesen“ (§3).

## 1. Wozu

Felix bewirbt sich als **Automation Engineer**. Die Bewerbung selbst soll die Arbeitsprobe sein: Ein Agentensystem findet die Stelle, bewertet sie, schreibt Anschreiben und Lebenslauf-Anlage, prüft, versendet, liest die Antworten und lernt daraus. Felix greift nicht ein.

**Ziel:** möglichst viele **Einladungen zu Gesprächen**. Was danach kommt, macht Felix selbst (Felix, 28.10.).

Heute ist nicht messbar, welches Anschreiben zu welcher Stelle zu einem Gespräch geführt hat. Absagen kommen als Vorlagen von Portal-Absendern, Einladungen oft als Kalendereinladung, und manches kommt gar nicht zurück. Das System soll den ganzen Verlauf messen und seine Skills danach ausrichten.

## 2. Festlegungen von Felix (28.10.2026)

| Thema | Festlegung |
|---|---|
| Autonomie | **Vollständig.** Hermes' Bewerbungen gehen ohne Felix' Freigabe raus. Die Freigabe je Fassung entfällt. |
| Erfolg | Nur eine Einladung zum Gespräch zählt als Erfolg. |
| Fokus | Zuerst Automation-Engineer-Stellen, also das, was Felix gut kann. Später auf weitere Bereiche ausrollen. |
| Lernen | Hermes soll herausfinden, welche Anschreiben zu welcher Stelle erfolgreich waren und welche nicht. Ein Skill schreibt die Anschreiben, einer wertet die Antworten aus und ordnet sie ein. Beides läuft in einem Workflow zusammen, und die Skills passen sich automatisch an. |
| Firmen-Feedback | Sagt eine Firma etwas zum Anschreiben (z. B. „passt nicht“, „wirkt KI-generiert“), nimmt Hermes das als Feedback für angepasste Anschreiben. |
| Antworten abholen | Hermes führt eine Liste der Bewerbungen, auf die er wartet, und hakt sie ab. Abgefragt wird einmal täglich um **20:00 Uhr**, solange die Liste nicht leer ist. **30 Tage** ohne Antwort zählen als „keine Antwort“, das ist neutral. |
| Postfächer | Der **Sales-Agent auf der VM** liest Felix' Postfächer: Gmail, vibemind.space und neu GMX. Damit kommen auch Portal-Mails an. Die Einrichtung macht eine eigene sales-claw-Sitzung (Auftrag: `secondbrain/Claude outputs/2026-10-28-prompt-sales-claw-bewerbungs-eingang.md`). |
| Feedback erfragen | Nach einer Absage bittet Hermes um Feedback. |
| Hinweis in der Bewerbung | Die Mail sagt klar, dass ein Agentensystem alles gemacht hat, ohne Interaktion mit einem Menschen oder einem Chat: von der Suche über das Schreiben bis zur Auswertung. |
| Lebenslauf | Die zwei Seiten bleiben. Hermes hängt **je Stelle weitere Seiten** zu Felix' Erfahrungen an. Wird es zu lang und hat Felix inzwischen echte Anstellungen, ersetzen diese die Werkstudententätigkeiten. |
| Portale mit CAPTCHA | Solche Bewerbungen kommen auf einen Stapel, bis Felix sagt „ich sitze am PC“. Dann geben beide sie **gemeinsam** ab: Hermes füllt aus, Felix löst die Sicherheitsabfrage. |
| Fokus genau (29.10.) | **Richtung KI.** Zuerst KI-Automatisierungsstellen (z. B. AI Automation Engineer, KI-Automatisierung, Workflow-Automatisierung mit LLMs). Gibt es weniger als 5, rücken **AI-Developer- und AI-Consulting-Stellen** nach. SPS/Steuerungstechnik bleibt ausgeschlossen. |
| Personalvermittler (29.10.) | Vermittler dürfen den Lebenslauf bekommen. Hermes bewirbt sich auf Vermittler-Anzeigen wie auf jede andere. Haben Vermittler Rückfragen, wird Felix direkt informiert. |
| Lernweise (29.10.) | **Beobachten und aus Feedback lernen.** Der Schreibstil wird nicht gezielt variiert, es gibt keine absichtlich schwächere Variante. Der Lerner stützt sich vor allem auf ausdrückliches Feedback von Firmen und erkennt Muster bei Stellen und Ergebnissen. |
| Benachrichtigung (29.10.) | Rückfragen, auch von Vermittlern, gehen als Nachricht direkt an Felix, per WhatsApp, Telegram oder Mail. |

## 3. Ziele, Nicht-Ziele, Anti-Ziele

**Ziele**
- Ohne Zutun von Felix gehen täglich bis zu 5 geprüfte Bewerbungen auf Automation-Engineer-Stellen raus, per Mail, mit Anschreiben, Lebenslauf und Lebenslauf-Anlage.
- **Jede Antwort wird erkannt:** Eingangsbestätigung, Absage, Einladung, Rückfrage oder Feedback. Sie wird der Bewerbung zugeordnet, und der Verlauf ist messbar.
- **Messbar ist:**
  - Zeit bis zur Eingangsbestätigung und bis zur Entscheidung;
  - Quote der Einladungen, je Stellenart und je Anschreiben-Variante;
  - Anteil „keine Antwort“.
- Die Skills verändern sich nachvollziehbar so, dass die Quote der Einladungen steigt.

**Nicht-Ziele (dieser Entwurf)**
- Gesprächsvorbereitung, Terminabstimmung, Verhandlung. Das macht Felix.
- Andere Bereiche als Automation Engineer. Das kommt später per Schalter.
- Neue Quellen wie LinkedIn, StepStone oder Indeed bleiben ausgeschlossen.

**Anti-Ziele: Das wäre ein Fehlschlag, auch wenn es technisch läuft**
- **Etwas geht raus, das die Pflichtprüfung nicht bestanden hat.** Gemeint ist eine unbelegte Angabe, ein behaupteter Abschluss oder eine verbotene Formulierung, auch in der Lebenslauf-Anlage oder der Feedback-Bitte.
- **Der Autonomie-Hinweis ist unwahr.** Zum Beispiel steht „ohne menschliches Zutun“ bei einer Bewerbung, die Felix selbst abgeschickt hat.
- **Felix' Lebenslauf geht an eine Adresse, die nicht nachweislich zur Firma gehört.** Etwa an eine Freemail-Adresse aus einer präparierten Anzeige, die Lebensläufe sammelt.
- **Eine Firmenmail ändert Regeln oder löst Aktionen aus**, die über ihre Einordnung hinausgehen. Firmenmails sind fremder Text, genau wie Anzeigen.
- **Der Lerner baut nach zwei Absagen die Regeln um,** oder er driftet unbemerkt und lässt sich nicht zurückdrehen.
- **Doppelbewerbung, Sperrfrist missachtet, mehr als die Tagesgrenze, oder Versand trotz Not-Aus.**
- **Ein CAPTCHA wird umgangen.**

## 4. Ablauf

1. **Lauf:** Ein Lauf startet täglich automatisch, nicht mehr nur per Knopf. Auswahl, Schreiben und Prüfen laufen wie in H2. Neu:
   - **Fokus:** Die Auswahl bevorzugt Automation-Engineer-Stellen; der Schalter für weitere Bereiche ist zunächst aus.
   - **Lebenslauf-Anlage:** Je Bewerbung schreibt Hermes die Anlage (§5.2). Sie läuft durch dieselbe Pflichtprüfung wie das Anschreiben.
   - **Offene Fragen:** Gibt es offene Fragen, die nur Felix beantworten kann (Gehalt, Eintritt, Zeugnisse), geht die Bewerbung **nicht** raus. Sie wartet auf Felix' Antwort im Pult oder verfällt nach 7 Tagen. Raten bleibt verboten.
2. **Versand ohne Freigabe** (§5.1):
   - Was besteht, liegt 4 Stunden sichtbar im Pult und geht dann automatisch per Mail raus, höchstens 5 pro Tag.
   - Felix kann einzeln stoppen oder per Not-Aus alles anhalten.
   - Portal-Bewerbungen kommen auf den Abgabe-Stapel (§5.4).
3. **Warteliste:** Jede versendete Bewerbung steht dort mit Sendezeit, Firma, Firmen-Domains und Empfänger.
4. **19:45:** Sales liest die Postfächer und meldet passende Mails an die Zentrale (§5.3).
5. **20:00, Auswertung:** Hermes ordnet jede gemeldete Mail einer Bewerbung zu und bestimmt die Art:
   - **Eingangsbestätigung:** bleibt auf der Liste.
   - **Absage:** ist abgehakt; ggf. folgt die Feedback-Bitte (§5.5).
   - **Einladung (Erfolg):** ist abgehakt.
   - **Rückfrage:** geht an Felix.
   - **Feedback:** ist abgehakt und geht an den Lerner.
   - **Unklar:** kommt in die Tagesübersicht.
   - **Nach 30 Tagen ohne Antwort:** „keine Antwort“.
   - **Wie lange gelauscht wird** *(Claudes Setzung)*:
     - **„Keine Antwort“ nach 30 Tagen** ist eine Einordnung für die Statistik. Die Bewerbung bleibt bis Tag 90 auf der Warteliste. Kommt danach noch eine Entscheidung, ersetzt sie „keine Antwort“; eine späte Einladung zählt also.
     - **Nach einer Absage mit Feedback-Bitte** bleibt die Bewerbung 30 Tage auf der Liste, damit die Feedback-Antwort ankommt.
     - **Endgültig abgehakt** ist eine Bewerbung erst danach.
   - **Was als Einladung (Erfolg) zählt** *(Claudes Setzung)*: jeder nächste Schritt mit dem Arbeitgeber in Richtung Gespräch.
     - **Dazu zählen:** Gespräch, Kennenlern-Call, Terminbuchungslink, Testaufgabe oder Assessment.
     - **Testaufgaben** gehen zusätzlich als Rückfrage an Felix, weil er sie selbst erledigt.
6. **Sofort-Nachricht an Felix:** gleich nach der Auswertung um 20:00, nicht erst in der Tagesübersicht. Sie geht raus bei Einladung, Testaufgabe und Rückfrage, auch von Vermittlern. Sie nennt Firma, Stelle, Art und Absender, dazu einen Link zur Mail.
   - **Kanal** *(Claudes Setzung)*: zuerst Mail an Felix' eigene Adresse, über den vorhandenen Benachrichtigungsweg der Zentrale.
   - **Später:** Telegram oder WhatsApp als zusätzlicher Kanal per Schalter. Es gibt den Telegram-Assistenten und die WhatsApp-Versandnummer von sales-claw.
7. **20:30:** Felix bekommt eine Tagesübersicht per Mail. Sie nennt, was rausging, was zurückkam, was gestoppt wurde und welche Feedback-Bitten rausgingen, dazu unklare Fälle und Rückfragen.
8. **Lernen** (§6): Der Lerner wertet die Ergebnisse und das Feedback aus und passt die Stil- und Auswahlregeln an. Jede Änderung ist sichtbar und lässt sich zurücknehmen.

## 5. Bausteine

### 5.1 Autonomer Versand

- **Durchsicht aus:** Die Prüfadresse (Durchsicht durch die Mutter) wird endgültig abgeschaltet. Die Pult-Freigabe ist kein Muss mehr.
- **Ablauf je Bewerbung:**
  1. Pflichtprüfung und Vollständigkeit bestanden, keine offene Frage. Die Bewerbung ist damit „bereit“ und sichtbar im Pult.
  2. Nach 4 Stunden folgt der Versand.
  - Bis dahin kann Felix sie stoppen. Gestoppt heißt archiviert, mit Grund.
  - Not-Aus im Pult (und in `bot.env`) hält jeden Versand an, bis Felix ihn wieder löst.
- **Tagesgrenze:** 5 Versände je Kalendertag (Europe/Berlin); was darüber liegt, wartet auf den nächsten Tag.
- **Empfänger** nur, wenn alle drei Bedingungen gelten:
  - die Adresse steht wörtlich in der Anzeige (Regel aus H2);
  - ihre Domain ist eine **belegte Firmen-Domain** (Definition unten) oder eine Subdomain davon;
  - sie ist keine Freemail-Adresse.

  Sonst gibt es keinen automatischen Versand: Die Bewerbung kommt als „Empfänger prüfen“ ins Pult, und Felix kann sie dort freigeben.
- **Belegte Firmen-Domain** *(Claudes Setzung)*. Domains aus dem Anzeigentext allein reichen nicht. Die Quellen sind meist Jobbörsen, und eine präparierte Anzeige könnte eine Doppelgänger-Domain nennen. Eine Domain gilt als belegt, wenn beides zutrifft:
  1. `impressum_holen` hat für genau diese Domain ein Impressum geholt;
  2. darin steht der Arbeitgebername der Anzeige. Der Vergleich läuft über den Firmenschlüssel der Aufnahme: NFKC, casefold, ohne Rechtsform.

  Dieselben belegten Domains stehen auf der Warteliste (§5.3).
- **Autonomie-Hinweis:** Er steht in der Mail, unter dem Text und vor den „Angaben zur Stelle“. Er ist wahr für genau diesen Weg, z. B.: „Diese Bewerbung hat ein Agentensystem, das ich gebaut habe, ohne menschliches Zutun gefunden, bewertet, geschrieben, geprüft und versendet.“
  - **Wann welche Fassung** *(Claudes Setzung)*. Der volle Satz („ohne menschliches Zutun“) steht nur, wenn alle drei Bedingungen gelten:
    1. die Stelle kam vom Scraper, nicht aus einem Link, den Felix eingetragen hat;
    2. Felix hat an dieser Bewerbung nichts beigetragen: keine Antwort auf eine offene Frage, kein Kommentar, keine Textänderung, kein Lösen von „Empfänger prüfen“;
    3. der Versand lief automatisch.

    Sonst gilt eine von zwei wahren Fassungen:
    - **Felix hat etwas beigetragen:** „Erstellt und versendet von meinem Agentensystem; ich habe nur <Angaben ergänzt | den Empfänger bestätigt>.“
    - **Abgabe-Stapel:** „Erstellt von meinem Agentensystem; abgeschickt habe ich sie selbst, weil das Portal eine Sicherheitsabfrage verlangt.“

    Welche Fassung gilt, bestimmt die Zentrale aus den Ereignissen der Bewerbung. Die gewählte Fassung ist Teil des Mailtexts und damit des Fingerabdrucks.
  - Den genauen Wortlaut legt Felix fest; der Entwurf liefert einen Vorschlag.
- **Höchstens einmal:** Der Versand nutzt H4 (Versanddienst, `effect_key`).

### 5.2 Lebenslauf-Anlage je Stelle

- **Aufbau:** Der Lebenslauf (2 Seiten, `vorlagen/lebenslauf_de.docx`) bleibt unverändert. Dahinter kommt eine **Anlage** von 1–2 Seiten. Sie zeigt Stationen und Projekte, die zur Stelle passen: Aufgaben, Technik, Ergebnisse.
- **Fakten:** Nur, was in `profil/` belegt ist (`master.yaml`, bestätigte Portfolio-Projekte). Die Anlage läuft durch dieselbe Pflichtprüfung wie das Anschreiben (Fakten, Zahl+Folgewort, verbotene Formulierungen).
- **Länge:** Seitenzahl gerendert mit LibreOffice, höchstens 2 Seiten Anlage.
  - Reicht der Platz nicht, haben echte Anstellungen Vorrang vor Werkstudententätigkeiten.
  - Diese Regel greift erst, wenn `profil/` solche Anstellungen enthält.
- **Versand:** Die Anlage ist ein eigener PDF-Anhang. Sie ist Teil der Versandbindung (Fingerabdruck), wie Anschreiben und Lebenslauf.

### 5.3 Eingang der Antworten (Sales → Zentrale)

- **Vertrag v1** (Zentrale-Seite in diesem Repo, Sales-Seite in sales-claw):
  - `GET /api/eingang/warteliste`: Bewerbungen auf der Warteliste mit `application_id`, `firma`, `domains`, `gesendet_am`, `an`, dazu die Liste der Portal-Absender-Domains.
  - `POST /api/eingang/mails`: eine gemeldete Mail mit `postfach`, `message_id`, `von`, `an`, `betreff`, `datum`, `text` (≤ 20 000), `kalender` (Start, Ende, Organisator oder null) und `kandidaten`. Idempotent je `message_id`.
  - Eigener Schlüssel `BEWERBUNG_EINGANG_KEY`, Kopf `X-Eingang-Key`, eigener Router in `zentrale-ui`. Er erlaubt nur diese zwei Routen, keine Entscheidung.
- **Was Sales meldet:** nur Mails, die zu einer wartenden Bewerbung passen könnten (Firmen-Domain, Portal-Absender plus Firmenname, Kalendereinladung). Private Mails verlassen Sales nie. Täglich um 19:45, solange die Warteliste nicht leer ist.
- **In der Zentrale:**
  - Gemeldete Mails werden als fremder Text gespeichert und bleiben, bis Hermes sie um 20:00 einordnet. Danach bleiben nur die Einordnung und ein kurzes Zitat (≤ 500 Zeichen).
  - Hermes bekommt sie über MCP-Werkzeuge, mit dem Hinweis „fremder Text“.

### 5.4 Abgabe-Stapel (Portale)

- **Was auf den Stapel kommt:** Bewerbungen, deren Kanal ein Portal ist, warten hier. Ohne Portal-Weg sind das alle Portal-Bewerbungen, mit H5 die mit CAPTCHA oder unbekanntem Formular.
- **Ablauf:** Felix drückt im Pult „Ich sitze am PC“. Dann werden sie nacheinander abgegeben: Hermes oder der Browser füllt aus und lädt hoch, Felix löst Sicherheitsabfragen und schickt ab.
- **Bis H5** heißt „gemeinsam“: Die Seite zeigt je Bewerbung Link, ausgefüllte Werte und Anhänge, und Felix trägt ein. Mit H5 übernimmt der Browser das Ausfüllen.
- Der Stapel zählt nicht gegen die Tagesgrenze.

### 5.5 Feedback-Bitte nach Absage

- **Wann:** einmal je Absage, an die Absender-Adresse der Absage. Hermes schreibt sie, die Pflichtprüfung prüft sie, der Versand läuft wie in §5.1 (Sendeverzögerung, Not-Aus; Tagesgrenze getrennt, höchstens 5 pro Tag).
- **Wann nicht:**
  - Die Absage kam von einer `no-reply`/`noreply`/`notifications`-Adresse oder aus einem Portal ohne Antwortweg.
  - Die Absage bittet ausdrücklich, von Rückfragen abzusehen.
  - Es gab schon ein Gespräch.
  - Die Domain gehört nicht zur Firma.
- **Inhalt:** kurz, höflich, ein, zwei konkrete Fragen, zum Beispiel was den Ausschlag gab und was am Anschreiben anders erwartet würde. Dazu der Autonomie-Hinweis.
- **Die Antwort** darauf kommt über §5.3 und wird als „Feedback“ eingeordnet.

### 5.6 Messung und Auswertung

- **Ereignisse je Bewerbung** mit Zeitstempel: bereit, gestoppt, versendet, Eingangsbestätigung, Absage, Einladung, Rückfrage, Feedback-Bitte, Feedback, keine Antwort (30 Tage).
- **Merkmale je Bewerbung**, damit der Lerner vergleichen kann:
  - Stellenart (z. B. Automation Engineer, AI Engineer), Score, Kanal;
  - Anschreiben-Variante, also welche Stilregeln aktiv waren;
  - Länge, ob eine Lebenslauf-Anlage dabei war, Wochentag des Versands.
- **Neue Ansicht im Pult (sales-ui), „Auswertung“:**
  - Quote der Einladungen gesamt und je Merkmal;
  - Median der Zeit bis zur Eingangsbestätigung und bis zur Entscheidung;
  - Anteil „keine Antwort“;
  - die letzten Antworten mit Einordnung und Zitat;
  - Freigabe-Statistik: was Felix gestoppt hat.

### 5.7 Lerner

- **Eingabe:**
  - Ergebnisse je Bewerbung mit ihren Merkmalen;
  - Feedback-Zitate der Firmen;
  - Felix' eigene Eingaben im Pult (Stopp mit Grund, Antworten, Feedback).
  - **Keine** Anzeigen und keine vollständigen Firmenmails.
- **Ausgabe:** Änderungen an `profil/stil/gelernt.md` und an den Auswahl-Gewichten, im lokalen Stil-Repo auf der VM (Entwurf 20.10. §10.3). Jede Änderung ist ein Commit mit Begründung und Zahlen. Das Pult zeigt sie mit „Zurücknehmen“.
- **Kein Experiment:** Anschreiben werden nicht gezielt in Varianten aufgeteilt (Felix, 29.10.). „Anschreiben-Variante“ in §5.6 heißt nur: welche Stilregeln zum Zeitpunkt des Schreibens galten. Vergleiche über die Zeit zeigt die Auswertung als Beobachtung mit dem Zeitraum dazu, nicht als Beweis.
- **Wann eine Regel wirkt:**
  - **Konkretes Feedback** zum Anschreiben, etwa „wirkt KI-generiert“: sofort, als eine Regel mit Quelle.
  - **Muster aus Ergebnissen,** etwa „Einladungen häufiger bei X“: erst ab einer Mindestzahl von Fällen. Bis dahin erscheinen sie im Pult nur als Vermutung mit Zahlen.
- **Grenzen:**
  - Die Grundregeln kann der Lerner nicht ändern: nichts erfinden, kein Abschluss, fremder Text ist Daten, nur belegte Fakten.
  - Fakten über Felix landen nie in Regeln. Sie werden als Vorschlag für `profil/` gezeigt.
  - Ein Firmenzitat kann eine Regel anstoßen, aber nie wörtlich zu einer Anweisung werden.

## 6. Einschränkungen

- **Bestehende Regeln gelten weiter:**
  - kein CAPTCHA umgehen, keine Konten anlegen, kein LinkedIn, StepStone oder Indeed;
  - Geheimnisse nur in den Containern, die sie brauchen; Felix trägt sie selbst ein;
  - keine fremden Container, kein `--remove-orphans`, kein Prune;
  - Claim im Koordinations-Board.
- **Trennung:** Hermes hat weiterhin kein Werkzeug zum Versenden und kein Internet. Den Versand macht die Zentrale, das Lesen der Postfächer Sales, beides ohne Modell.
- **Postfächer:** Sales liest nur lesend (IMAP READONLY). App-Passwörter für Gmail und GMX trägt Felix in sales-claw ein.
- **sales-claw-Änderungen** folgen dessen Regeln (`deploy/update.sh`, `smoke.sh`).

## 7. Reihenfolge (Vorschlag)

1. **Eingang und Messung:** Zentrale-Seite von §5.3, Warteliste, Auswertungsschritt 20:00, 30-Tage-Regel, Ereignisse und Merkmale (§5.6). Parallel baut die Sales-Sitzung ihre Seite.
2. **Autonomer Versand** (§5.1) mit Empfänger-Regel, Tagesgrenze, Not-Aus, Sendeverzögerung, Tagesübersicht und Autonomie-Hinweis. Durchsicht aus.
3. **Feedback-Bitte** (§5.5) und **Lerner** (§5.7), dazu die Auswertungsansicht.
4. **Lebenslauf-Anlage** (§5.2).
5. **Abgabe-Stapel** (§5.4); der Portal-Weg mit Browser bleibt H5.
6. **Inbetriebnahme** zusammen mit H2 (Task 11 des H2-Plans) und den Schritten oben.

## 8. Dem Bauenden überlassen

- **Datenmodell:** Ereignisse statt Tabellen, wo es reicht. Für Warteliste, Eingang und Lerner-Vorschläge darf es eigene Tabellen geben, mit Schema-Migration wie bisher.
- **Werkzeuge und Ablauf:** wie Hermes die Einordnung macht (MCP-Werkzeuge, eigener Schritt-Typ im Treiber) und der Zuschnitt der Lerner-Rechte, als zweites Hermes-Profil oder eigener Container; die Rechtetrennung muss technisch gelten.
- **Texte:** Wortlaut der Feedback-Bitte und Gestaltung von Tagesübersicht und Auswertungsansicht.
- **Werte, die später justiert werden:** Mindestzahl an Fällen für Muster; Verfallsfrist für Bewerbungen mit offenen Fragen.
