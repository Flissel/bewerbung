# OpenFang-/AutoGen-Bewerbungszentrale — Implementierungsroadmap

**Spec:** `docs/superpowers/specs/2026-08-17-openfang-autogen-bewerbungszentrale-design.md`

## Warum mehrere Pläne

Die Spezifikation umfasst sechs unabhängig prüfbare Subsysteme. Jedes bekommt
einen eigenen TDD-Plan und einen eigenen Review-Gate. Damit bleibt nach jeder
Phase lauffähige Software zurück und Änderungen an OpenFang, AutoGen oder einem
Mailanbieter erzwingen keine gemeinsame Großänderung.

## Reihenfolge

| Phase | Subsystem | Eigenständig abnehmbares Ergebnis |
|---|---|---|
| 1 | Lokales Fundament und UI | SQLite-Zustand, Audit-Log, Command-Outbox und bestätigte Listen-/Detail-UI ohne externe Seiteneffekte |
| 2 | AutoGen Processing Plane | Parallele Recherche, Evidenzmatrix und Writer-Reviewer-Schleife hinter versionierten Schemas |
| 3 | OpenFang Control Plane | OpenFang startet und pausiert Läufe, konsumiert UI-Kommandos und besitzt beide Freigaben |
| 4 | Dokumente und Portal | Prüfkopie, Produktions-Worker, Portalfüllung, Beleg und einmaliger Versandversuch |
| 5 | Gemeinsame Inbox | Gmail-, Graph- und IMAP-Adapter, sichere Zuordnung und isolierte AutoGen-Klassifikation |
| 6 | Ende-zu-Ende-Härtung | Neustart-/Replay-Tests, Prompt-Injection-Fixtures und vollständiger simulierter Lauf |

## Planartefakte

Der erste ausführbare Plan ist:

- `docs/superpowers/plans/2026-08-17-bewerbungszentrale-phase-1-fundament-ui.md`

Die Folgepläne werden jeweils unmittelbar vor ihrer Phase aus dem dann
verifizierten Stand erzeugt. Ihre festen Dateinamen sind:

- `2026-08-17-bewerbungszentrale-phase-2-autogen.md`
- `2026-08-17-bewerbungszentrale-phase-3-openfang.md`
- `2026-08-17-bewerbungszentrale-phase-4-portal.md`
- `2026-08-17-bewerbungszentrale-phase-5-postfaecher.md`
- `2026-08-17-bewerbungszentrale-phase-6-e2e.md`

## Unveränderliche Schnittstellen zwischen den Phasen

- Jede Bewerbung besitzt `application_id`, `run_id`, `artifact_version` und
  einen Status aus `ApplicationStatus`.
- UI-Aktionen schreiben ausschließlich typisierte Kommandos in die Outbox.
- Nur die OpenFang-Phase konsumiert diese Kommandos und verändert dadurch den
  Laufzustand.
- AutoGen liefert versionierte JSON-Artefakte, aber keine Ausführungsbefehle.
- Portal- und Mailadapter hängen hinter Protokollen und erhalten keine
  AutoGen-Konversation.
- Jede Zustandsänderung und externe Aktion erzeugt ein Audit-Ereignis.
- `versand_unklar` ist für die Automation terminal.

## Gate zwischen den Phasen

Eine Phase beginnt erst, wenn der vollständige Testlauf der vorherigen Phase
grün ist, der Worktree sauber ist und die produzierten Schnittstellen gegen die
Design-Spezifikation geprüft wurden.

## Abdeckung der Definition of Done

| Anforderung aus der Spec | Liefernde Phase |
|---|---|
| Stellen finden, filtern, bewerten und Links übernehmen | bestehender Code, in Phase 1 nach SQLite migriert; OpenFang-Start in Phase 3 |
| Second-Brain-, Lebenslauf- und Projektdaten belegt verwenden | Phase 2 |
| Vollständige Mappe und einseitiges Anschreiben | Phase 2 und Phase 4 |
| Prüfkopie an bestätigte eigene Adresse | Phase 4 |
| Entwürfe, Quellen und Status in lokaler UI | Phase 1, erweitert in Phasen 2–5 |
| Portal nach Freigabe 1 ausfüllen | Phase 3 und Phase 4 |
| Genau ein Versand nach Freigabe 2 | Phase 3 und Phase 4 |
| Unklaren Versand ohne Retry anhalten | Phase 3, Phase 4 und Phase 6 |
| Status und Nachfassungen zentral speichern | Phase 1 und Phase 5 |
| Gmail-, Outlook- und IMAP-Rückmeldungen zuordnen | Phase 5 |
| Antwortentwürfe nur nach Freigabe senden | Phase 2, Phase 3 und Phase 5 |
| Vollständiges Audit-Protokoll | Phase 1, ergänzt und geprüft in allen Folgephasen |
