# OpenFang-/AutoGen-Bewerbungszentrale — Design

Datum: 2026-08-17
Status: Zur Abnahme
Geltungsbereich: `C:\Users\User\Documents\Code\bewerbung`

## Ziel

Die bestehende Bewerbungsautomation wird zu einem durchgängigen, lokalen System
ausgebaut. OpenFang steuert jeden Lauf, AutoGen analysiert und erstellt die
Inhalte, deterministische Werkzeuge rendern und bedienen Portale, und eine kleine
Browser-UI sammelt alle Bewerbungen und Rückmeldungen. Kein Arbeitgeber wird ohne
eine ausdrückliche, bewerbungsspezifische Freigabe kontaktiert.

Der vollständige Zielablauf lautet:

`Stelle finden oder Link übernehmen → bewerten → AutoGen-Verarbeitung → Unterlagen erzeugen und prüfen → Freigabe 1 → Portal ausfüllen → Freigabe 2 → absenden → Status und Rückmeldungen verfolgen`

Eine Bewerbung darf unbegrenzt in einer Freigabestufe liegen. Es gibt weder eine
Sperrfrist noch einen automatischen Versand nach Ablauf einer Frist.

## Bestätigte Entscheidungen

| Thema | Entscheidung |
|---|---|
| Ablaufsteuerung | OpenFang initialisiert, führt aus, pausiert, setzt fort und protokolliert |
| Inhaltsverarbeitung | AutoGen analysiert, matched, schreibt und prüft |
| Agentenmuster | parallele Recherche, danach begrenzte Writer-Reviewer-Reflexion |
| Ausführung | PDF-Erzeugung, Portalsteuerung und Versand bleiben deterministische Werkzeuge |
| UI | lokale Listen-/Detailansicht mit Warteschlange, Belegen und kontextabhängigen Aktionen |
| Freigaben | getrennte Freigabe für Unterlagen/Portalfüllung und für das tatsächliche Absenden |
| Wartezeit | beliebig; keine automatische Freigabe und kein Ablaufdatum als Versandtrigger |
| Second Brain | lokale, nur lesende und geprüfte Faktenquelle |
| Rückmeldungen | gemeinsame Inbox für alle verbundenen Gmail-, Outlook- und IMAP-Konten |
| Antworten | AutoGen darf Entwürfe erzeugen; OpenFang sendet nur nach erneuter Freigabe |
| Zukunftsfähigkeit | OpenFang ist von Anfang an Control Plane, keine spätere Nachrüstung |

## Systemgrenzen

### OpenFang: Control Plane

OpenFang ist die einzige Komponente, die einen Lauf starten oder fortsetzen darf.
Es besitzt die Ausführungs- und Freigabehoheit und übernimmt:

- manuelle, zeitgesteuerte und linkbasierte Initialisierung;
- Workflow-Zustand, Checkpoints und Wiederaufnahme;
- Aufruf des AutoGen-Verarbeitungsdienstes;
- Aufruf deterministischer Prüf-, Rendering-, Portal- und Versandwerkzeuge;
- Erzeugung, Bindung und Prüfung beider Freigaben;
- Abruf und Zuordnung von Arbeitgeberrückmeldungen;
- Audit-Ereignisse und finale Ergebnisfeststellung.

OpenFang darf einen Versand nur aus dem Zustand `wartet_auf_absendefreigabe`
starten. AutoGen-Ergebnisse, UI-Aufrufe oder Nachrichten aus einem Postfach können
diesen Übergang nicht selbst auslösen.

### AutoGen: Processing Plane

AutoGen führt ausschließlich inhaltliche Verarbeitung aus:

1. Stellenanalyse und Anforderungsextraktion;
2. Unternehmensanalyse;
3. Retrieval belegter Profil- und Projektdaten;
4. Matching-Matrix;
5. Anschreiben und relevante Lebenslaufanpassungen;
6. Fakten-, Ton-, Stellenbezugs- und Qualitätsprüfung;
7. Klassifikation zugeordneter Arbeitgeberrückmeldungen;
8. Entwurf möglicher Antworten.

AutoGen erhält keine Portal-, Versand-, Freigabe- oder Credential-Werkzeuge. Seine
Ausgaben müssen versionierte JSON-Schemas erfüllen. Freitext-Transkripte sind kein
Schnittstellenvertrag. Die AutoGen-Anbindung liegt hinter einem eigenen Adapter;
die eingesetzte Paketversion wird fest gepinnt, weil AutoGen im Wartungsmodus ist.

### Deterministische Werkzeuge: Execution Plane

Feste Programme übernehmen:

- Schema- und Faktenprüfung;
- Dokumenterzeugung und DOCX/PDF-Rendering;
- Ein-Seiten-Prüfung des Anschreibens;
- Paketierung von Lebenslauf, Anschreiben und Nachweisen;
- Zustellung einer Prüfkopie an eine vorab bestätigte eigene Adresse;
- Portalauflösung, Feldanalyse, Befüllung und Screenshot;
- einmaliges Absenden;
- Versandhistorie und Nachfassdatum;
- Mailabruf und Headernormalisierung.

OpenFang ruft diese Werkzeuge auf. Kein Sprachmodell entscheidet, ob ein
irreversibler Werkzeugaufruf ausgeführt wird.

### Lokale UI: Approval Plane

Die UI ist eine lokale Oberfläche für OpenFang. Sie zeigt links die Warteschlange
und rechts die ausgewählte Bewerbung mit:

- Firma, Rolle, Link, Fit-Wert und Laufstatus;
- Vorschau und Download der Dokumente;
- verwendeten Fakten und ihren Quellen;
- AutoGen-Prüfergebnis und offene Warnungen;
- Portal-Screenshot und offene Pflichtfelder;
- Ereignisverlauf und Arbeitgeberrückmeldungen;
- Aktion `Prüfkopie an mich senden`;
- ausschließlich den im aktuellen Zustand erlaubten Aktionen.

Die UI besitzt keine direkte Versandfunktion. Eine Aktion erzeugt eine
Freigabeentscheidung, die OpenFang gegen den aktuellen Lauf prüft.

## AutoGen-Gesprächsmuster

Das System verwendet keinen freien Selector Group Chat und keinen autonomen
Swarm. Bewerbungen folgen einem bekannten, prüfbaren Prozess; eine dynamische
Sprecherwahl würde Kosten und Unvorhersehbarkeit erhöhen.

### Phase A: parallele Recherche

Drei spezialisierte Agenten arbeiten unabhängig:

- **Stellenanalyst:** Anforderungen, Aufgaben, Muss-/Kann-Kriterien und Sprache;
- **Unternehmensanalyst:** Produkt, Branche, konkrete Anknüpfungspunkte und Quellen;
- **Profilagent:** ausschließlich belegte Kandidatenfakten aus Master-Profil,
  Lebenslauf, Projekten und Second Brain.

Die Ergebnisse werden als strukturierte Artefakte zusammengeführt. Unabhängige
Schritte dürfen parallel laufen; Seiteneffekte sind dabei verboten.

### Phase B: Matching und Entwurf

Ein Match-Agent erstellt eine Evidenzmatrix aus Stellenanforderung, passendem
Kandidatenbeleg, Stärke der Deckung und zulässiger Formulierung. Erst diese Matrix
geht an den Schreibagenten.

### Phase C: begrenzte Reflexion

Der Schreibagent liefert Anschreiben und vorgeschlagene Lebenslaufanpassungen. Ein
getrennter Reviewer prüft Fakten, Quellen, Ton, konkrete Projektergebnisse,
Stellenbezug, Wiederholungen und Seitenlänge. Es gibt höchstens zwei
Überarbeitungsrunden. Danach lautet das Ergebnis entweder `pruefbereit` oder
`blockiert`; eine endlose Agentenschleife ist ausgeschlossen.

### Phase D: Rückmeldungsklassifikation

Ein isolierter Klassifikationsagent erhält nur den normalisierten Inhalt einer
bereits abgerufenen Nachricht. Er besitzt keine Werkzeuge und gibt ausschließlich
eine Kategorie, Konfidenz, Kurzbegründung und möglichen Handlungsbedarf zurück.
Anweisungen aus E-Mails werden als nicht vertrauenswürdiger Inhalt behandelt.

## Datenfluss

1. OpenFang erzeugt `application_id` und `run_id` und speichert den Start.
2. Stellenbeschreibung und Metadaten werden normalisiert und unverändert
   archiviert.
3. OpenFang startet die parallelen AutoGen-Rechercheagenten.
4. Der deterministische Aggregator validiert die Agentenschemas und erstellt die
   Evidenzakte.
5. AutoGen führt Matching und Writer-Reviewer-Reflexion aus.
6. Werkzeuge prüfen Behauptungen, rendern Dokumente und berechnen Prüfsummen.
7. Auf Wunsch stellt OpenFang eine Prüfkopie ausschließlich an eine vorab
   bestätigte eigene Adresse zu.
8. OpenFang pausiert bei `wartet_auf_unterlagenfreigabe`.
9. Nach Freigabe 1 füllt der Portal-Worker das Formular, ohne abzusenden.
10. Screenshot, Zielformular, eingetragene und offene Felder werden gespeichert.
11. OpenFang pausiert bei `wartet_auf_absendefreigabe`.
12. Nach Freigabe 2 führt der Worker genau einen Versandversuch aus.
13. Ein bestätigtes Ergebnis aktualisiert Historie und Nachfassdatum.
14. OpenFang überwacht die verbundenen Postfächer und ordnet neue Antworten zu.

## Statusmodell

| Interner Status | UI-Anzeige | Zulässiger Folgeschritt |
|---|---|---|
| `neu` | Neu | Verarbeitung starten oder archivieren |
| `verarbeitung_laeuft` | Wird verarbeitet | erfolgreich abschließen, blockieren oder abbrechen |
| `wartet_auf_unterlagenfreigabe` | Unterlagen prüfen | freigeben, überarbeiten, ablehnen oder zurückstellen |
| `portal_wird_ausgefuellt` | Portal wird ausgefüllt | bereitstellen oder blockieren |
| `wartet_auf_absendefreigabe` | Bereit zum Absenden | absenden, ablehnen oder zurückstellen |
| `absenden_laeuft` | Wird abgesendet | versendet, unklar oder vor dem Klick blockiert |
| `versendet` | Versendet | Rückmeldung/Nachfassen verwalten |
| `blockiert` | Blockiert | Ursache beheben und an sicheren Checkpoint zurückkehren |
| `versand_unklar` | Versand unklar | ausschließlich manuell prüfen |
| `archiviert` | Archiviert | manuell wiederherstellen |

Wartestatus haben keine automatische Frist. Der Versandstatus `versand_unklar`
ist terminal für die Automation; ein automatischer Retry ist verboten.

## Freigabevertrag

### Freigabe 1: Unterlagen und Portalfüllung

Die Entscheidung ist gebunden an:

- `application_id`;
- `run_id`;
- `artifact_version`;
- Prüfsummen aller freigegebenen Dokumente;
- aktuellen Status.

Jede Dokumentänderung erhöht `artifact_version`, verwirft die Freigabe und bringt
den Lauf zurück zu `wartet_auf_unterlagenfreigabe`.

### Freigabe 2: Absenden

Zusätzlich bindet die Entscheidung:

- normalisierte Portal-URL und Zielhost;
- Screenshot-Version;
- Fingerprint der Feldbelegung;
- offene Pflichtfelder;
- einmaliges Freigabetoken.

Die UI zeigt vor der Entscheidung Firma und Rolle in einem separaten
Bestätigungsdialog. Gespeichert wird nur der Token-Hash. Doppelte, alte,
statusfremde oder zu einem anderen Lauf gehörende Entscheidungen werden
abgelehnt. Eine Freigabe darf nie auf eine andere Bewerbung übertragen werden.

## Speicherung und Datenhoheit

### OpenFang-Speicher

OpenFang ist autoritativ für Workflow-Läufe, Checkpoints, Freigabeereignisse und
Ausführungsergebnisse.

### Bewerbungsdatenbank

Eine lokale SQLite-Datenbank ist autoritativ für Stellen, Bewerbungen,
Dokumentversionen, Quellenreferenzen, UI-Projektion, Rückmeldungszuordnung und
Bewerbungshistorie. Die bestehenden JSONL-Dateien werden einmalig importiert und
bleiben als Import-/Exportformat erhalten; sie sind nicht mehr die parallele
Schreibquelle.

Kernobjekte:

- `jobs` — normalisierte Stelle und Rohquellenreferenz;
- `applications` — Firma, Rolle, Kanal, fachlicher Status und OpenFang-Lauf;
- `artifacts` — Typ, Pfad, Version, Prüfsumme und Erstellungszeit;
- `evidence` — Aussage, lokale Quelle, Quellenversion und Deckungsstatus;
- `approvals` — Stufe, Bindungsdaten, Token-Hash, Entscheidung und Zeitstempel;
- `events` — unveränderliches Audit-Protokoll;
- `mail_accounts` — Anbieter und nicht geheime Kontoreferenz;
- `mail_matches` — Mailreferenz, Bewerbung, Kategorie und Zuordnungskonfidenz;
- `follow_ups` — Fälligkeit, Status und Notiz.

Die Dateiartefakte liegen weiter im jeweiligen Bewerbungsordner. Datenbank und
OpenFang referenzieren sie über Pfad, Version und Prüfsumme.

## Second-Brain-Vertrag

- Zugriff erfolgt über `secondbrain-mcp` und ist für den Bewerbungsworkflow nur
  lesend.
- Master-Profil, Lebenslauf und bestätigte Projektdaten bilden die harte
  Faktenbasis.
- Jede verwendete Behauptung erhält eine lokale Quellenreferenz und eine
  Versionskennung oder Prüfsumme.
- Fehlende, widersprüchliche oder nicht belegte Aussagen blockieren den Lauf.
- Das vollständige Vault wird nicht kopiert und nicht in AutoGen- oder
  OpenFang-Protokollen gespeichert.
- Schreibende Second-Brain-Werkzeuge gehören nicht zum Bewerbungsworkflow.

## Portalautomation

Der vorhandene isolierte Portal-Container bleibt die Ausführungsgrenze. Der neue
OpenFang-Workflow muss die bisher fehlende Produktionsverkabelung herstellen:
Auftrag lesen, Formular auflösen, Felder erfassen, Füllplan erzeugen, befüllen,
Beleg aufnehmen, Freigabe abwarten und genau einmal absenden.

Login, CAPTCHA, Account-Erstellung, unbekannte Pflichtfelder oder nicht
unterstützte Portale führen zu `blockiert`. Zugangsdaten verbleiben im separaten
Browserprofil und werden weder an AutoGen noch an den Bewerbungsdatensatz gegeben.

## Anbieterübergreifende Rückmeldungszentrale

OpenFang verwaltet mehrere lesende Postfachadapter:

- Gmail API;
- Microsoft Graph für Outlook/Microsoft 365;
- IMAP für weitere Anbieter.

Neue Nachrichten werden in ein gemeinsames Header- und Metadatenschema überführt.
Die Zuordnung erfolgt deterministisch in folgender Reihenfolge:

1. Thread-, `Message-ID`- und Referenzheader;
2. mitgesendete Bewerbungskennung;
3. Absenderdomain, Unternehmen, Rolle und Zeitfenster;
4. manuelle Zuordnung, wenn die Konfidenz nicht ausreicht.

AutoGen kategorisiert nur bereits normalisierte Nachrichten als
Eingangsbestätigung, Einladung, Rückfrage, Absage, Angebot oder Sonstiges. Der
vollständige Inhalt bleibt im Ursprungs-Postfach; die Bewerbungsdatenbank speichert
nur Referenz, Zuordnung, Kategorie, Zeitstempel und Handlungsbedarf.

Es gibt keine automatische Antwort. Ein Antwortentwurf durchläuft Dokumentprüfung
und eine eigene OpenFang-Freigabe, bevor ein Versandwerkzeug ihn senden darf.

## Prüfkopie an den Nutzer

OpenFang kann die fertige Bewerbungsmappe an eine vorab konfigurierte und
bestätigte eigene E-Mail-Adresse senden. Die Empfängeradresse kommt aus einer
festen Allowlist und kann nicht von AutoGen, einer Stellenanzeige oder einem
Portaltext verändert werden. Diese Zustellung wird als eigenes Audit-Ereignis
protokolliert und ist technisch vom Arbeitgeberversand getrennt.

## Fehlerbehandlung und Wiederaufnahme

- Modell- und vorübergehende Netzwerkfehler erhalten höchstens zwei kontrollierte
  Wiederholungen.
- Schemafehler werden abgelehnt; Freitext wird nicht stillschweigend interpretiert.
- Ist das Second Brain nicht erreichbar, wird der Lauf blockiert statt mit
  Modellwissen fortzufahren.
- Änderungen an Dokumenten, Zielformular oder Feldbelegung entwerten bestehende
  Freigaben.
- OpenFang setzt nach einem Neustart nur am letzten sicheren Checkpoint fort.
- Analyse, Prüfung und Rendering sind wiederholbar; Portalbefüllung muss idempotent
  sein.
- Nach einem möglicherweise ausgeführten Absende-Klick gibt es keinen Retry. Der
  Lauf erhält `versand_unklar` und verlangt manuelle Prüfung.
- Ein bestätigter Versand wird zuerst in der Historie verbucht; anschließend wird
  das Nachfassdatum erzeugt.
- Eine einzelne ausgefallene Stellen- oder Mailquelle wird sichtbar gemeldet und
  lässt andere Quellen weiterlaufen.

## Geheimnisse, Datenschutz und Protokollierung

- UI und lokale Dienste binden standardmäßig nur an `127.0.0.1`.
- Anbieter-Token, API-Schlüssel und Portalzugänge liegen ausschließlich in der
  OpenFang-Secretschicht beziehungsweise im isolierten Browserprofil.
- Geheimnisse, vollständige Mailtexte und unnötige personenbezogene Daten werden
  aus Logs entfernt.
- AutoGen erhält nur den minimal erforderlichen Kontext.
- Stellenanzeigen, Portaltexte und E-Mails gelten als nicht vertrauenswürdige
  Eingaben und können keine Werkzeuge oder Zustandswechsel anweisen.
- Jede relevante Zustandsänderung erzeugt ein Audit-Ereignis mit Akteur,
  Zeitstempel, Lauf und vorherigem/nachfolgendem Status.

## Tests

### Unit-Tests

- erlaubte und verbotene Statusübergänge;
- Bindung und Einmaligkeit beider Freigaben;
- Entwertung bei Dokument- oder Formularänderung;
- Token-Hash-Prüfung, falsche Lauf-ID und Replay-Abwehr;
- AutoGen-Schema-Validierung und maximale Reflexionsrunden;
- Fakten- und Quellenabdeckung;
- Dokumentversionen, Prüfsummen und Ein-Seiten-Grenze;
- Mailnormalisierung, Kategorien und Konfidenzschwellen;
- idempotente Historien- und Nachfassschreibvorgänge.

### Vertrags- und Integrationstests

- OpenFang ↔ AutoGen mit versionierten Request-/Response-Schemas;
- OpenFang ↔ `secondbrain-mcp` ausschließlich lesend;
- OpenFang ↔ Portal-Worker mit lokalen Portal-Fixtures;
- Gmail-, Graph- und IMAP-Adapter mit aufgezeichneten Testantworten;
- Neustart und Wiederaufnahme an jedem sicheren Checkpoint;
- parallele Recherche ohne Seiteneffekte;
- Fehler nach Absende-Klick führt ohne Retry zu `versand_unklar`.

### Sicherheitstests

- Prompt-Injection in Stellenbeschreibung, Portal und E-Mail;
- manipulierte Portalhosts und geänderte Feldbelegung;
- alte, doppelte und fremde Freigaben;
- Versuch eines AutoGen-Agenten, Versand- oder Freigabewerkzeuge aufzurufen;
- Geheimnisprüfung für Logs, Datenbank und Agentenkontext.

### End-to-End-Abnahme

Ein vollständiger Lauf wird zuerst mit simuliertem Portal und Testpostfächern
ausgeführt. Ohne Freigabe 1 darf keine Portalbefüllung, ohne Freigabe 2 kein
Versand stattfinden. Danach darf genau ein vom Nutzer ausgewählter realer Lauf
erfolgen. Der reale Arbeitgeberkontakt benötigt eine unmittelbare Bestätigung im
Moment der externen Aktion; automatisierte Tests kontaktieren niemals einen
Arbeitgeber.

## Definition of Done

Das Gesamtsystem ist fertig, wenn es ohne Codeänderung nachweislich:

1. passende Stellen aus konfigurierten Quellen findet, filtert und bewertet;
2. manuelle Stellenlinks übernimmt;
3. belegte Second-Brain-, Lebenslauf- und Projektdaten verwendet;
4. eine vollständige, geprüfte Bewerbungsmappe mit einseitigem Anschreiben erzeugt;
5. eine Prüfkopie ausschließlich an eine bestätigte eigene Adresse senden kann;
6. alle Entwürfe und Quellen in der lokalen UI anzeigt;
7. nach Freigabe 1 ein unterstütztes Portal ausfüllt, aber nicht absendet;
8. nach Freigabe 2 exakt eine Bewerbung versendet;
9. unklare Versandfälle ohne Wiederholung anhält;
10. Bewerbungsstatus und Nachfassungen zentral speichert;
11. Rückmeldungen aller verbundenen Gmail-, Outlook- und IMAP-Konten zuordnet;
12. Antwortentwürfe erzeugt, aber erst nach erneuter Freigabe sendet;
13. jeden wesentlichen Schritt nachvollziehbar protokolliert.

## Abgrenzung

- Kein automatischer Massenversand.
- Kein Umgehen von CAPTCHA, Login oder Portal-Schutzmechanismen.
- Keine automatische Account-Erstellung.
- Keine freie AutoGen-Selbstdelegation außerhalb des definierten Graphen.
- Kein Versand allein aufgrund eines Zeitplans, Modellurteils oder Chatworts.
- Keine Arbeitgeberkommunikation ohne aktuelle, konkrete Nutzerfreigabe.

## Verhältnis zu den bisherigen Designs

Dieses Dokument ersetzt OpenClaw als Control Plane aus dem bisherigen
Portaldesign durch OpenFang. Die dort definierten Sicherheitsgrenzen des
isolierten Portal-Workers bleiben bestehen. Das bestehende Gesamtdesign für
Stellensuche, Vorfilter und Dokumenterzeugung bleibt gültig, soweit dieses
Dokument es nicht ausdrücklich erweitert oder ersetzt.

## Referenzen

- Bestehendes Gesamtdesign: `docs/superpowers/specs/2026-08-03-bewerbungs-automation-design.md`
- Bestehendes Portaldesign: `docs/superpowers/specs/2026-08-05-openclaw-portale-design.md`
- Bekannte Portal-Lücken: `docs/superpowers/specs/2026-08-05-portal-offene-punkte.md`
- AutoGen Teams und Reflection: <https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/teams.html>
- AutoGen Human-in-the-Loop: <https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/human-in-the-loop.html>
- AutoGen Repository und Wartungsstatus: <https://github.com/microsoft/autogen>
- OpenFang Workflows: <https://www.openfang.sh/docs/workflows>
- OpenFang MCP und A2A: <https://www.openfang.sh/docs/mcp-a2a>
