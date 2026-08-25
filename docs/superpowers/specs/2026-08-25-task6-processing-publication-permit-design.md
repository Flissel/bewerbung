# Task 6 Redesign — Expliziter Processing-Publication-Permit

## Ausgangslage

Die Phase-3-Runtime verarbeitet pro Tick höchstens ein geclaimtes Kommando. Die bisherige Task-6-Implementierung hat zwar lokale Leases, Input-Fingerprints, Publikationsreceipts und atomare Approval-Ausstellung ergänzt, am Fünf-Runden-Review-Limit blieben jedoch vier lasttragende Fehler:

1. Das Receipt prüft beim Artifact-Commit die inzwischen möglicherweise abgelaufene Lease nicht erneut.
2. Die repository-weite Processing-Capability kann zwischen parallelen Async-Tasks überspringen.
3. Der weiterhin öffentliche Ready-Pfad von `finish_processing_control` kann Status und Binding getrennt von der Approval-Transaktion committen.
4. Eine zweite gültige Bewerbung wird während eines aktiven Processing-Aufrufs fälschlich terminal blockiert.

Task 7 und Task 8 dürfen erst auf einer unabhängig freigegebenen Korrektur dieser Grenzen aufbauen.

## Ziel

Ein expliziter, task-lokaler Publication-Permit verbindet genau einen live geclaimten Runtime-Aufruf mit genau einer Processing-Publikation. Nur dieser Permit darf beim Commit der Artifact-/Evidence-Zeilen ein Control-Receipt erzeugen. Dokumentstatus, Binding, Freigaben, Tokenprojektion und Command-Abschluss entstehen anschließend in genau einer SQLite-Transaktion.

Das Redesign erhält die bestehenden Grenzen:

- OpenFang ruft nur den deterministischen Tick auf.
- AutoGen und Processing entscheiden weder Status noch Freigaben.
- Portal und Versand bleiben injizierte Ports und werden nie ohne verbrauchte, bindungsgenaue Freigabe ausgeführt.
- Phase-2-Publikationen ohne Control-Permit behalten ihr bestehendes Verhalten.
- Es gibt keine externe Exactly-once- oder manipulationssichere Ledger-Behauptung.

## Gewählte Architektur

### 1. Expliziter Permit statt Ambient-State

Ein neuer eingefrorener Datenträger `ProcessingPublicationPermit` enthält nur undurchsichtige lokale Identität:

- `permit_id`
- `command_id`
- `application_id`
- `run_id`
- `artifact_version`
- `input_sha256`

Der Permit enthält keine API-Schlüssel, Prompts, Profilinhalte oder Approval-Tokens und wird aus `repr` ausgeschlossen. Er ist nicht serialisierbare Geschäftsautorität und wird nie in Events, Logs oder Tick-Zusammenfassungen geschrieben.

`ZentraleRepository.start_processing_call_control(...)`:

1. besitzt `BEGIN IMMEDIATE`;
2. prüft vollständigen Claim, Lease, ursprünglichen Command-Owner, Status, Version und Input-Binding;
3. schreibt first-write-wins `control.processing_call_started`;
4. registriert nach erfolgreichem Commit einen lokalen Permit in einer Map, die nach `permit_id` und dem aktuellen `asyncio.Task` getrennt ist;
5. gibt den Permit genau einmal an `ControlRuntime` zurück.

Mehrere Bewerbungen dürfen auf derselben Repository-Instanz gleichzeitig je einen eigenen Permit besitzen. Ein aktiver Permit darf einen anderen Command weder blockieren noch konsumieren.

`end_processing_call_control(permit)` entfernt ausschließlich den passenden Permit in `finally`. Ein Permit ist danach unbrauchbar.

### 2. Permit wird durch alle Processing-Schichten gereicht

Die Signatur wird explizit erweitert:

```python
ProcessingService.process(
    request: ProcessingRequestV1,
    profile_path: Path,
    *,
    publication_permit: ProcessingPublicationPermit | None = None,
) -> ProcessingResultV1
```

Der Service reicht den Permit ohne Auswertung an `publish_processing_result` beziehungsweise `publish_blocked_processing_result` weiter. Diese Funktionen reichen ihn wiederum an `replace_artifact_evidence` weiter.

Ein Permit ist optional, damit reine Phase-2-Läufe unverändert bleiben. Ohne Permit darf eine Publikation Artifact und Evidence wie bisher speichern, aber niemals ein Control-Publication-Receipt erzeugen.

### 3. Receipt entsteht nur im Artifact-Commit

`replace_artifact_evidence(..., publication_permit=None)` besitzt weiterhin die Transaktion für Artifact und Evidence. Bei vorhandenem Permit muss dieselbe `BEGIN IMMEDIATE`-Transaktion zusätzlich:

- den Permit in der Repository-Registry finden;
- die aktuelle Async-Task-Identität abgleichen;
- Command, Application, Run, Version und Input-Digest exakt abgleichen;
- die vollständige Live-Lease erneut aus der Datenbank prüfen;
- das durable `processing_call_started` und das ursprüngliche Input-Binding prüfen;
- ein first-write-wins `control.processing_publication` mit Artifact-Pfad, Byte-Digest und Evidence-Digest schreiben.

Erst danach committen Artifact, Evidence und Receipt gemeinsam. Lease-Verlust oder ein abweichender Permit rollt alles zurück. Ein direkter Publisher-/Repository-Aufruf ohne den passenden Permit kann kein Receipt erzeugen.

### 4. Crash- und Restart-Regeln

- **Crash vor `processing_call_started`:** Das geclaimte Kommando kann nach Lease-Ablauf normal übernommen werden.
- **`processing_call_started`, aber kein Receipt:** Der Aufruf ist unklar. Ein Reclaim ruft Processing nicht erneut auf, erzeugt keine Approvals und terminalisiert fail-closed als `blockiert` mit geschlossenem Reason-Code.
- **Exaktes Receipt vorhanden:** Reclaim prüft Input, Receipt, Artifact-Zeile, Evidence und aktuelle Dateibytes und finalisiert ohne zweiten Processing-Aufruf.
- **Receipt oder Daten widersprechen sich:** Fail-closed `blockiert`; keine Approvals oder Effects.
- **Lease läuft während Processing ab:** Der Publisher-Commit scheitert an der Lease-Prüfung. Der stale Worker kann kein Receipt oder Approval erzeugen. Reclaim sieht Started-ohne-Receipt und blockiert ohne Retry.

Processing darf dadurch pro durablem Call-Intent höchstens einmal aufgerufen werden. Dieses Versprechen betrifft die lokale Runtime; eine externe Provider-Exactly-once-Garantie wird nicht behauptet.

### 5. Eine einzige Ready→Approval-Transaktion

Der ready-fähige Pfad von `finish_processing_control` wird entfernt oder so eingeschränkt, dass `ready=True` immer fail-closed abgewiesen wird. Für blockierte Verarbeitung bleibt eine eindeutig benannte, rein terminale Repository-Operation erhalten.

Nur `complete_processing_with_document_approvals(...)` darf einen erfolgreichen Processing-Lauf finalisieren. In einer `BEGIN IMMEDIATE`-Transaktion prüft sie:

- vollständigen Live-Claim und ursprünglichen Command-Owner;
- Input-Binding und Publication-Receipt;
- Artifact-/Evidence-Zeilen;
- aktuelle Dateibytes gegen den unveränderlichen Receipt-Digest;
- Application-Status und Artifact-Version.

Danach schreibt dieselbe Transaktion:

- `processing_published` und `awaiting_documents_approval`;
- das aktuelle `approval-binding`;
- den Status `wartet_auf_unterlagenfreigabe`;
- genau die Entscheidungen `approve`, `revise`, `reject`;
- Token-Hashes und einmalige Tokenprojektion;
- `command.completed` und geschlossene Audit-Events.

Bei jedem Fehler rollt alles zurück. Der alte getrennte Ready-Pfad darf von keinem öffentlichen Repository-Aufrufer mehr verwendet werden.

### 6. Dateisystemgrenze

SQLite und NTFS bilden keine gemeinsame physische Transaktion. Die lokale Autorität ist deshalb der first-write-wins Receipt-Digest in SQLite. Die finale Approval-Transaktion liest und hasht die Datei unmittelbar vor ihren Writes erneut. Der frühere kontrollierbare Zwischenraum zwischen Status- und Approval-Transaktion entfällt.

Eine Mutation nach dem letzten Read oder nach dem Commit kann physisch nicht ausgeschlossen werden. Jeder spätere Dokument-/Portalverbrauch muss die Datei erneut gegen das bindungsgenaue Receipt prüfen und bei Abweichung blockieren. Es wird keine manipulationssichere Dateisystem- oder externe Ledger-Garantie behauptet.

### 7. Event- und Command-Ownership

Die Control-Eventtypen

- `control.checkpoint`
- `control.processing_input_bound`
- `control.processing_call_started`
- `control.processing_publication`

sind über generische öffentliche und gewöhnliche interne Insert-Pfade verboten. Nur benannte Repository-Transitionen mit vollständiger Claim-Prüfung dürfen sie schreiben.

Ownership wird aus dem first-write-wins Reservation-/Started-Datensatz des ursprünglichen Commands abgeleitet, niemals aus dem neuesten frei einfügbaren Event. Ein zweiter Command kann eine vorhandene Reservation nicht übernehmen.

## Komponenten und Dateien

Der Redesign-Korridor umfasst:

- `src/bewerbung/control/contracts.py` — eingefrorener, repr-sicherer Permitvertrag.
- `src/bewerbung/control/runtime.py` — Permit-Lebenszyklus, Started-ohne-Receipt-Regel und alleiniger atomarer Ready-Pfad.
- `src/bewerbung/processing/service.py` — optionale Permit-Weitergabe ohne Autoritätsentscheidung.
- `src/bewerbung/processing/publish.py` — optionale Permit-Weitergabe an die Repository-Publikation.
- `src/bewerbung/zentrale/datenbank.py` — per-Task-Permit-Registry, Lease-Prüfung im Publication-Commit und atomare Finalisierung.
- `tests/test_control_runtime.py` — Crash-, Lease-, Parallelitäts- und Finalisierungstests.
- `tests/test_processing_publish.py` — Permit- und Phase-2-Kompatibilität.
- `tests/test_processing_e2e.py` — unveränderte werkzeuglose Processing-Semantik.

Keine Schema-, UI-, CLI-, OpenFang-, Portal- oder Senderdatei wird in diesem Redesign geändert.

## Fehlerbehandlung

Alle neuen Fehler bleiben geschlossen und frei von Payload-, Prompt-, Profil-, Token- oder Exception-Text:

- ungültiger/fremder/verbrauchter Permit → Publikation ohne Control-Receipt oder atomarer Rollback;
- abgelaufene Lease beim Publication-Commit → stale/lease-lost, kein Receipt;
- Started-ohne-Receipt → terminal `blockiert`, kein Processing-Retry;
- konkurrierender gültiger anderer Command → eigener Permit oder pending; niemals fremdes `blockiert`;
- inkonsistentes Receipt/Artifact/Evidence/File → terminal `blockiert`, keine Approvals/Effects;
- Fehler in der kombinierten Approval-Transaktion → vollständiger Rollback, kein verlorener Klartexttoken.

## Teststrategie und Abnahmekriterien

TDD beginnt mit den vier bestätigten Restfehlern:

1. Lease läuft während Processing ab: kein Receipt, keine Approvals, kein zweiter Processing-Aufruf.
2. Zwei parallele Bewerbungen auf derselben Repository-Instanz: beide dürfen unabhängig Processing erreichen; kein Capability-Übersprung und kein falsches `blockiert`.
3. Direkter Publisher-/Repository-Aufruf ohne passenden Permit: kein Control-Receipt und keine spätere Approval-Autorität.
4. Alter Split-Finalizer: `ready=True` ist nicht mehr öffentlich erfolgreich; File-Swap im früheren Zwischenraum erzeugt keine Approvals.

Zusätzlich:

- Permit kann nicht in einem anderen Async-Task, Repository oder nach `finally` wiederverwendet werden.
- Lease wird innerhalb der Artifact-/Evidence-/Receipt-Transaktion geprüft.
- Started-ohne-Receipt wird nach Neustart ohne Processing-Retry blockiert.
- Exaktes Receipt wird nach Neustart ohne Processing-Retry finalisiert.
- Approval-Ausstellung rollt bei Lease-/Datei-/Binding-Fehler vollständig zurück; Token erscheint nur einmal.
- Phase-2-Publisher ohne Permit bleibt idempotent, kompensiert Rename-Fehler und erholt Orphan-Staging wie zuvor.
- Portal-/Send-At-most-once-, Leakage- und Command-Ownership-Regressionen bleiben grün.
- Vollsuite, Ruff, Format, Compileall und `git diff --check` müssen grün sein.

## Nichtziele und Nichtbehauptungen

- Keine reale Provider-, OpenFang-, Browser-, Portal-, Mail- oder Arbeitgeberaktion.
- Kein externer Exactly-once-Nachweis.
- Kein Schutz gegen direkte Datenbank- oder Dateisystemmanipulation außerhalb des lokalen Autoritätsmodells.
- Keine Task-7-/Task-8-Implementierung vor unabhängiger Spec- und Quality-Freigabe dieses Redesigns.
- Kein Push oder Merge.
