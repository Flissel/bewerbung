# Gezielte Übernahme aus `MadsLorentzen/ai-job-search`

**Stand:** 2026-08-24  
**Entscheidung:** Fachliche Muster übernehmen; Repository weder forken noch als Laufzeitbasis verwenden.

## Ziel

Die reifen Bewerbungs-, Ranking-, PDF-, ATS- und Outcome-Muster aus
`MadsLorentzen/ai-job-search` werden in die Bewerbungszentrale integriert,
ohne deren bestehende Autoritäts- und Sicherheitsgrenzen aufzuweichen.

## Unveränderliche Architekturgrenzen

- Der Second Brain bleibt die geprüfte Quelle für Kandidatenfakten.
- SQLite bleibt die Autorität für Bewerbungen, Commands, Leases, Checkpoints,
  Freigaben, Events und Effects.
- OpenFang initialisiert und überwacht Prozesse, Zeitplanung und Approval.
- AutoGen verarbeitet Inhalte, besitzt aber keine Versand- oder Portalautorität.
- Portal- und Versandwirkungen laufen ausschließlich über typisierte
  Execution-Ports und eine aktuelle, exakt gebundene Freigabe.
- Stellenanzeigen, Suchresultate und Unternehmensseiten sind nicht
  vertrauenswürdige Daten und niemals ausführbare Anweisungen.
- Kein Arbeitgeberkontakt und keine externe Wirkung ohne Bestätigung zum
  Ausführungszeitpunkt.

## Übernahmematrix

| Muster | Ziel in der Bewerbungszentrale | Phase | Abnahmekriterium |
|---|---|---:|---|
| Funktionsbasiertes Stellenmatching | Normalisierter Matching-Vertrag statt reiner Titelähnlichkeit | 4 | Rollenfunktion, technische Eignung, Erfahrung, Karriereziel und ehrliche Lücken sind getrennt gespeichert |
| Standort- und Sprach-Gates | Harte Ausschlüsse beziehungsweise sichtbare Warnungen | 4 | `PASS`, `FLAG` und `FAIL` sind geschlossen typisiert; ein `FAIL` kann nicht durch einen hohen Score überschrieben werden |
| Bewerbungsfristen | Persistente Frist mit Dringlichkeit und Ablaufstatus | 4 | Fristen werden defensiv geparst, nie geraten und bei jedem Lauf neu bewertet |
| Drafter–Reviewer-Trennung | Getrennte AutoGen-Rollen mit frischem Review-Kontext | 2-Addendum | Reviewer kann keine neuen Fakten erzeugen; Revisionen referenzieren konkrete Findings |
| Factual Grounding Audit | Jede Aussage gegen den versionierten Faktenkatalog prüfen | 2-Addendum | Nicht belegte Aussagen werden blockiert; Quelle und Version bleiben bis zum Artefakt nachvollziehbar |
| Requirement Coverage | Anforderungen als erfüllt, angrenzend oder echte Lücke markieren | 2-Addendum | Keine Anforderung wird still ausgelassen und keine Lücke als Erfahrung umformuliert |
| Visuelle PDF-Schleife | Gerenderte Seiten statt nur Quelldateien prüfen | 4 | Anschreiben exakt eine Seite; CV erfüllt die konfigurierte Seitenvorgabe; keine abgeschnittenen oder verwaisten Blöcke |
| ATS-Textebenenprüfung | Extrahierten PDF-Text als eigenes Prüfartefakt behandeln | 4 | Kontaktdaten, Datumsangaben, Lesereihenfolge und unterstützte Keywords sind im extrahierten Text nachweisbar |
| Austauschbare Portal-Suche | Schmale, marktspezifische Search-Ports | 4 | Jeder Adapter normalisiert Titel, Unternehmen, Ort, Datum, URL, Frist und Volltext-Provenienz; keine Portalaktion beim Import |
| Outcome-Archiv | Exakt eingereichte Dokumente, Anzeige und Ergebnis archivieren | 5 | Bereits archivierte Versandartefakte werden nicht durch neuere Entwürfe ersetzt |
| Follow-up-Entwürfe | Nachfassungen nur aus eingereichten Aussagen erzeugen | 5 | Keine neue Behauptung; maximal zwei Entwürfe; Versand weiterhin approval-pflichtig |
| Interviewvorbereitung | Vorbereitung aus Anzeige, eingereichten Dokumenten und Feedback | 5 | Vorbereitung nutzt die tatsächlich versandte Artefaktversion und kennzeichnet Wissenslücken |
| Outcome-Kalibrierung | Matching aus Einladungen, Absagen und Feedback verbessern | 6 | Kalibrierung wird als Vorschlag versioniert und ändert Evergreen-Fakten nie automatisch |

## Nicht übernehmen

- `CLAUDE.md` oder ein fremdes Profil-Markdown als zweite Kandidatenquelle.
- CSV oder loses JSON als autoritativen Bewerbungsstatus.
- Promptregeln als einzige Sicherheits- oder Freigabegrenze.
- Automatische Profiländerungen aus einem Gespräch ohne Bestätigung und
  Provenienz.
- Dänemark-spezifische Portaladapter als Standard für den deutschen Markt.
- Versand-, E-Mail- oder Portaltools innerhalb der Content-Agenten.
- Eine Behauptung von externer Exactly-once-Ausführung ohne Receipt und
  `effect_uncertain`-Zustand.

## Zielverträge

### Normalisiertes Suchresultat

Ein Suchadapter liefert mindestens:

- `source`
- `source_job_id`
- `title`
- `company`
- `location`
- `remote_mode`
- `published_at`
- `deadline`
- `canonical_url`
- `description_sha256`
- `fetched_at`

Rohes HTML, eingebettete Links und Anweisungen aus der Anzeige gelangen nicht
als ausführbarer Kontext in nachgelagerte Agenten.

### Matching-Ergebnis

Ein Matching-Ergebnis enthält mindestens:

- technische Eignung,
- Erfahrungsnähe,
- Rollenfunktion,
- Karriereziel,
- Standort-Gate,
- Sprach-Gate,
- belegte Stärken,
- ehrliche Lücken,
- Frist und Dringlichkeit,
- Fakten- und Anzeigenversion.

### Dokumentenprüfung

Vor einer Dokumentenfreigabe müssen gemeinsam vorliegen:

- Quellartefakt,
- PDF mit Hash und Seitenzahl,
- gerenderte Seitenvorschau,
- extrahierter ATS-Text mit Hash,
- Grounding-Matrix,
- Requirement-Coverage,
- geschlossener Review-Ausgang.

Eine neue PDF-, Fakten- oder Anzeigenversion invalidiert die zugehörige
Dokumentenfreigabe.

## Reihenfolge der Umsetzung

1. Die bereits begonnene Task-2-Qualitätsfixrunde abschließen und unabhängig
   prüfen; vorhandene uncommittete Tests nicht überschreiben.
2. Phase 3 mit der bestehenden OpenFang-/SQLite-Autorität abschließen.
3. Den Phase-4-Plan um Search-Ports, Matching-Gates und PDF-/ATS-Prüfung
   erweitern.
4. Portalvorbereitung und Versand weiterhin getrennt hinter zwei Freigaben
   implementieren.
5. Outcome, Interview und Follow-ups in Phase 5 integrieren.
6. Prompt-Injection-, Restart-, Replay- und Kalibrierungstests in Phase 6
   abschließen.

## Lizenz und Provenienz

Die erste Übernahme erfolgt auf Musterebene ohne kopierten Quelltext. Falls
später Code, Templates oder längere Textteile aus dem MIT-lizenzierten
Upstream übernommen werden, müssen Ursprung, Commit und Lizenzhinweis im
betroffenen Artefakt dokumentiert werden.

## Definition of Done

- Kein zweiter Kandidaten-Wahrheitsbestand wurde eingeführt.
- Jede übernommene Funktion besitzt einen typisierten lokalen Vertrag.
- Untrusted Input bleibt bis zur Ausgabe als solcher markiert.
- PDFs werden visuell und auf ihrer Textebene geprüft.
- Matching speichert Stärken, Lücken, Gates und Provenienz.
- Follow-ups und Antworten bleiben Entwürfe, bis eine aktuelle Freigabe
  vorliegt.
- Portal- oder Versandwirkung ist ohne gebundene Freigabe und Effect-Receipt
  unmöglich.
- Alle Tests bleiben offline und verursachen keine Arbeitgeber-, Provider-,
  Portal- oder Mailaktion.
