# Task 6 Processing-Publication-Permit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Die Task-6-Runtime erhält einen expliziten, task-lokalen Publication-Permit, prüft die Live-Lease im Artifact-Commit, wiederholt unklare Processing-Aufrufe nicht und finalisiert Dokumentfreigaben ausschließlich atomar.

**Architecture:** `ControlRuntime` erstellt nach durablem Call-Intent einen einmaligen Permit und reicht ihn ausdrücklich durch `ProcessingService` und den Publisher an `ZentraleRepository.replace_artifact_evidence`. Das Repository prüft Permit, Async-Task, Claim und Lease in derselben Transaktion wie Artifact, Evidence und Receipt. Erfolgreiche Verarbeitung wird anschließend nur über eine kombinierte Publication→Approval-Transaktion finalisiert; der alte Ready-Split-Pfad wird geschlossen.

**Tech Stack:** Python 3.11+, asyncio, SQLite/WAL, Pydantic 2.13.4, AutoGen 0.7.5, pytest.

**Spec:** `docs/superpowers/specs/2026-08-25-task6-processing-publication-permit-design.md`

## Global Constraints

- Ein Permit ist explizit, task-/call-lokal, einmalig und niemals Event-, Log- oder Tick-Payload.
- Der Publication-Commit prüft die vollständige Live-Lease innerhalb derselben `BEGIN IMMEDIATE`-Transaktion wie Artifact, Evidence und Receipt.
- Ein direkter Publisher-/Repository-Aufruf ohne passenden Permit erzeugt kein Control-Receipt.
- `processing_call_started` ohne Receipt wird nach Reclaim terminal blockiert; Processing wird nicht erneut aufgerufen.
- Zwei gültige Bewerbungen auf derselben Repository-Instanz dürfen unabhängig Processing erreichen.
- Nur eine kombinierte Repository-Transaktion darf Ready-Status, Binding, Dokumentfreigaben, Tokenprojektion und Command-Abschluss erzeugen.
- `finish_processing_control(ready=True)` darf nicht erfolgreich bleiben.
- Phase-2-Publikationen ohne Permit behalten Idempotenz, Rename-Kompensation und Orphan-Recovery.
- Portal-/Send-At-most-once, bindungsgenaue Approvals und geschlossene Leakage-Grenzen bleiben unverändert.
- Kein Test startet Provider, OpenFang, Browser, Portal, Mail oder Arbeitgeberkontakt.
- Kein Push oder Merge.

---

## File Structure

| Pfad | Verantwortung |
|---|---|
| `src/bewerbung/control/contracts.py` | Eingefrorener, repr-sicherer Permitvertrag. |
| `src/bewerbung/processing/service.py` | Optionale Permit-Weitergabe durch die Processing-Pipeline. |
| `src/bewerbung/processing/publish.py` | Optionale Permit-Weitergabe zum Artifact-Commit. |
| `src/bewerbung/zentrale/datenbank.py` | Per-Task-Permit-Registry, Call-Intent, Publication-Commit und atomare Finalisierung. |
| `src/bewerbung/control/runtime.py` | Permit-Lebenszyklus, Restart-Regeln und alleiniger Ready-Pfad. |
| `tests/test_control_contracts.py` | Permit-Validierung und Leakage. |
| `tests/test_processing_publish.py` | Permit-/Lease-Commit und Phase-2-Kompatibilität. |
| `tests/test_processing_e2e.py` | Service-Publisher-Weitergabe ohne neue Autorität. |
| `tests/test_control_runtime.py` | Crash-, Parallelitäts-, Ownership- und Approval-Atomizität. |

### Task 1: Expliziten Permit durch Service, Publisher und Repository führen

**Files:**
- Modify: `src/bewerbung/control/contracts.py`
- Modify: `src/bewerbung/processing/service.py`
- Modify: `src/bewerbung/processing/publish.py`
- Modify: `src/bewerbung/zentrale/datenbank.py`
- Modify: `tests/test_control_contracts.py`
- Modify: `tests/test_processing_publish.py`
- Modify: `tests/test_processing_e2e.py`

**Interfaces:**
- Produces: `ProcessingPublicationPermit`, `ZentraleRepository.start_processing_call_control(...) -> ProcessingPublicationPermit`, `end_processing_call_control(permit) -> None`.
- Produces: `ProcessingService.process(request, profile_path, *, publication_permit=None) -> ProcessingResultV1`.
- Produces: `publish_processing_result(..., publication_permit=None)` und `publish_blocked_processing_result(..., publication_permit=None)`.
- Produces: `replace_artifact_evidence(..., publication_permit=None)` mit live Claim-/Lease-Prüfung beim Receipt-Commit.

- [ ] **Step 1: Permit-Vertrag und Leakage als RED schreiben**

```python
def test_processing_publication_permit_is_frozen_and_repr_safe() -> None:
    permit = ProcessingPublicationPermit(
        permit_id="permit-1",
        command_id="cmd-1",
        application_id="app-1",
        run_id="run-1",
        artifact_version=1,
        input_sha256="sha256:" + "a" * 64,
    )
    assert "permit-1" not in repr(permit)
    with pytest.raises(FrozenInstanceError):
        permit.command_id = "cmd-2"


def test_processing_publication_permit_rejects_nonopaque_identity() -> None:
    with pytest.raises(ValueError):
        ProcessingPublicationPermit(
            permit_id="../permit",
            command_id="cmd-1",
            application_id="app-1",
            run_id="run-1",
            artifact_version=1,
            input_sha256="sha256:" + "a" * 64,
        )
```

- [ ] **Step 2: RED des fehlenden Vertrags ausführen**

Run: `uv run pytest -q tests/test_control_contracts.py -k "processing_publication_permit"`

Expected: FAIL, weil `ProcessingPublicationPermit` nicht existiert.

- [ ] **Step 3: Eingefrorenen Permit implementieren**

```python
@dataclass(frozen=True, slots=True)
class ProcessingPublicationPermit:
    permit_id: str = field(repr=False)
    command_id: str
    application_id: str
    run_id: str
    artifact_version: int
    input_sha256: str

    def __post_init__(self) -> None:
        for value in (
            self.permit_id,
            self.command_id,
            self.application_id,
            self.run_id,
        ):
            if not isinstance(value, str) or _OPAQUE_PATTERN.fullmatch(value) is None:
                raise ValueError("permit identifiers must be opaque")
        if isinstance(self.artifact_version, bool) or not isinstance(
            self.artifact_version, int
        ) or not 0 <= self.artifact_version <= 1_000_000:
            raise ValueError("artifact_version must be a strict bounded integer")
        if not isinstance(self.input_sha256, str) or _SHA256_PATTERN.fullmatch(
            self.input_sha256
        ) is None:
            raise ValueError("input_sha256 must be a SHA-256 reference")
```

Use compiled regex equivalents of the existing `_OPAQUE_ID` and `_SHA256_REF` constraints; do not serialize the permit through Pydantic or events.

- [ ] **Step 4: Publication-Weitergabe und Phase-2-Kompatibilität als RED schreiben**

```python
async def test_service_forwards_exact_permit_to_real_publisher(...):
    permit = prepared_live_processing_permit(...)
    result = await service.process(
        request,
        profile_path,
        publication_permit=permit,
    )
    assert result.status == "pruefbereit"
    assert repository.publication_receipt_for(permit) is not None


def test_plain_phase2_publish_never_creates_control_receipt(...):
    publish_processing_result(repository, output_root, request, outcome, facts)
    assert repository.list_events(event_type="control.processing_publication") == []
```

- [ ] **Step 5: RED der fehlenden Signaturen ausführen**

Run: `uv run --extra processing pytest -q tests/test_processing_publish.py tests/test_processing_e2e.py -k "permit or plain_phase2"`

Expected: FAIL wegen unbekanntem `publication_permit` beziehungsweise fehlendem Permit-Lebenszyklus.

- [ ] **Step 6: Signaturen explizit durchreichen**

```python
async def process(
    self,
    request: ProcessingRequestV1,
    profile_path: Path,
    *,
    publication_permit: ProcessingPublicationPermit | None = None,
) -> ProcessingResultV1:
    ...


def publish_processing_result(
    repository: ZentraleRepository,
    output_root: Path,
    request: ProcessingRequestV1,
    outcome: ReflectionOutcome,
    facts: Sequence[FactV1],
    validation: ValidationReport | None = None,
    max_cover_letter_words: int = 450,
    *,
    publication_permit: ProcessingPublicationPermit | None = None,
) -> PublishedBundle:
    ...
```

`ProcessingService._process_once`, beide öffentlichen Publisher und `_publish_validated_processing_result` geben exakt dasselbe optionale Objekt weiter. Ohne Permit bleibt der bisherige Pfad byte- und eventkompatibel.

- [ ] **Step 7: Live-Lease- und Task-Grenzen als RED schreiben**

```python
async def test_expired_lease_cannot_commit_control_publication(...):
    permit = repository.start_processing_call_control(claim, now=NOW, ...)
    clock.now = AFTER_LEASE
    with pytest.raises(StaleCommandClaimError):
        publish_processing_result(
            repository,
            output_root,
            request,
            outcome,
            facts,
            publication_permit=permit,
        )
    assert no_control_receipt(repository)
    assert no_processing_artifact(repository)


async def test_permit_cannot_cross_async_task(...):
    permit = repository.start_processing_call_control(claim, now=NOW, ...)
    result = await asyncio.create_task(
        publish_in_async_wrapper(..., publication_permit=permit)
    )
    assert result == "permit_rejected"
    assert no_control_receipt(repository)
```

- [ ] **Step 8: Per-Task-Registry und Publication-Commit implementieren**

Replace `_active_processing_call` with a permit registry keyed by `permit_id`. Each entry stores the exact permit, the originating `asyncio.current_task()`, and the full claim tuple. `replace_artifact_evidence` with a permit must, inside its existing `BEGIN IMMEDIATE`:

```python
registered = self._require_current_processing_permit(publication_permit)
self._require_live_control_claim(registered.claim, timestamp)
self._require_processing_call_started_event(
    registered.claim,
    publication_permit.artifact_version,
    publication_permit.input_sha256,
)
```

Then insert Artifact, Evidence and the first-write `control.processing_publication` before one commit. A `None` permit never inserts that event.

- [ ] **Step 9: Task-1-Gates ausführen**

Run:

```bash
uv run --extra processing pytest -q tests/test_control_contracts.py tests/test_processing_publish.py tests/test_processing_e2e.py
uv run ruff check src/bewerbung/control/contracts.py src/bewerbung/processing/service.py src/bewerbung/processing/publish.py src/bewerbung/zentrale/datenbank.py tests/test_control_contracts.py tests/test_processing_publish.py tests/test_processing_e2e.py
uv run python -m compileall -q src/bewerbung tests/test_control_contracts.py tests/test_processing_publish.py tests/test_processing_e2e.py
git diff --check
```

Expected: PASS; Phase-2-Publishertests bleiben unverändert grün.

- [ ] **Step 10: Commit**

```bash
git add src/bewerbung/control/contracts.py src/bewerbung/processing/service.py src/bewerbung/processing/publish.py src/bewerbung/zentrale/datenbank.py tests/test_control_contracts.py tests/test_processing_publish.py tests/test_processing_e2e.py
git commit -m "fix: Processing-Permit explizit durchreichen"
```

### Task 2: Runtime-Call-Intent, Restart und Parallelität korrigieren

**Files:**
- Modify: `src/bewerbung/control/runtime.py`
- Modify: `src/bewerbung/zentrale/datenbank.py`
- Modify: `tests/test_control_runtime.py`

**Interfaces:**
- Consumes: `ProcessingPublicationPermit` und die Task-1-Signatur von `ProcessingService.process`.
- Produces: `start_processing_call_control(...) -> ProcessingPublicationPermit`, `end_processing_call_control(permit) -> None` und Runtime-Regeln für Started/Receipt/Reclaim.

- [ ] **Step 1: Vier bestätigte Runtime-Fehler als RED schreiben**

```python
async def test_mid_call_lease_expiry_creates_no_receipt_or_approval(...):
    service.on_enter = lambda: clock.advance_beyond_lease()
    stale = await runtime.tick("worker-a")
    reclaimed = await runtime.tick("worker-b")
    assert stale.code == "lease_lost"
    assert reclaimed.code == "blocked"
    assert service.calls == 1
    assert repository.count_processing_receipts() == 0
    assert repository.count_live_approvals() == 0


async def test_two_applications_process_concurrently_on_one_repository(...):
    first, second = prepared_distinct_processing_commands(repository)
    await asyncio.gather(runtime.tick("worker-a"), runtime.tick("worker-b"))
    assert service.calls_by_application == {first.application_id: 1, second.application_id: 1}
    assert repository.get_application(first.application_id).status is not ApplicationStatus.BLOCKIERT
    assert repository.get_application(second.application_id).status is not ApplicationStatus.BLOCKIERT


async def test_started_without_receipt_blocks_without_retry(...):
    service.raise_after_enter = SimulatedCrash()
    with pytest.raises(SimulatedCrash):
        await runtime.tick("worker-a")
    clock.advance_beyond_lease()
    result = await runtime.tick("worker-b")
    assert result.code == "blocked"
    assert service.calls == 1


async def test_unrelated_task_cannot_publish_with_another_calls_permit(...):
    await service.pause_inside_processing()
    await publish_from_unrelated_task(...)
    service.resume()
    result = await running_tick
    assert result.code != "awaiting_documents_approval"
    assert repository.count_processing_receipts() == 0
```

- [ ] **Step 2: RED ausführen**

Run: `uv run --extra processing pytest -q tests/test_control_runtime.py -k "mid_call_lease or two_applications_process_concurrently or started_without_receipt or unrelated_task"`

Expected: mindestens die bisherigen Lease-, globalen Capability- und False-blocking-Fehler.

- [ ] **Step 3: Runtime auf expliziten Permit umstellen**

```python
permit = self._repository.start_processing_call_control(
    claim,
    now=self._clock(),
    artifact_version=application.artifact_version,
    input_sha256=input_sha256,
)
if permit is None:
    return self._block_processing(claim, application.artifact_version)
try:
    result = await self._processing_service.process(
        request,
        profile_path,
        publication_permit=permit,
    )
finally:
    self._repository.end_processing_call_control(permit)
```

Before starting, query exact receipt/call-start state:

- exact receipt → resume without Processing;
- call-start exists and receipt missing → block without Processing;
- neither exists → start exact call once.

Do not convert another application's active permit into a stale/invalid command. Permit conflicts are scoped to the same command only.

- [ ] **Step 4: Ownership-Event-Regressions ausführen**

Run: `uv run --extra processing pytest -q tests/test_control_runtime.py -k "checkpoint_event or command_owner or duplicate_command"`

Expected: PASS; generic `control.checkpoint` und die drei Processing-Provenienztypen bleiben abgewiesen.

- [ ] **Step 5: Task-2-Gates ausführen**

Run:

```bash
uv run --extra processing pytest -q tests/test_control_runtime.py
uv run --extra processing pytest -q tests/test_control_runtime.py tests/test_control_store.py tests/test_zentrale_status.py
uv run ruff check src/bewerbung/control/runtime.py src/bewerbung/zentrale/datenbank.py tests/test_control_runtime.py
uv run python -m compileall -q src/bewerbung/control/runtime.py src/bewerbung/zentrale/datenbank.py tests/test_control_runtime.py
git diff --check
```

Expected: PASS; jede Anwendung erhält unabhängige Call-Identität und Processing wird pro durablem Intent höchstens einmal aufgerufen.

- [ ] **Step 6: Commit**

```bash
git add src/bewerbung/control/runtime.py src/bewerbung/zentrale/datenbank.py tests/test_control_runtime.py
git commit -m "fix: Processing-Restart commandgebunden machen"
```

### Task 3: Ready-Finalisierung ausschließlich atomar machen

**Files:**
- Modify: `src/bewerbung/control/runtime.py`
- Modify: `src/bewerbung/zentrale/datenbank.py`
- Modify: `tests/test_control_runtime.py`

**Interfaces:**
- Consumes: exaktes Task-2-Receipt und `ProcessingPublicationPermit`-gebundene Call-Historie.
- Produces: `complete_processing_with_document_approvals(...) -> tuple[ApprovalEnvelope, ...]` als einziger Ready-Pfad.
- Produces: `block_processing_control(...) -> None` als rein terminaler Blocked-Pfad.

- [ ] **Step 1: Split-Finalizer und Rollback als RED schreiben**

```python
def test_ready_split_finalizer_is_closed(...):
    with pytest.raises(ControlPreconditionError):
        repository.finish_processing_control(
            claim,
            now=NOW,
            artifact_version=1,
            ready=True,
            input_sha256=input_sha256,
        )
    assert application.status is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert repository.count_live_approvals() == 0


async def test_file_swap_in_former_status_approval_gap_rolls_back_everything(...):
    runtime.before_atomic_document_finalization = swap_manifest_bytes
    result = await runtime.tick("worker-a")
    assert result.code == "blocked"
    assert repository.count_live_approvals() == 0
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT


async def test_lease_loss_during_atomic_document_finalization_strands_no_token(...):
    repository.expire_claim_before_approval_insert = True
    result = await runtime.tick("worker-a")
    assert result.code == "lease_lost"
    assert repository.count_live_approvals() == 0
    assert "token" not in repr(result)
```

- [ ] **Step 2: RED ausführen**

Run: `uv run --extra processing pytest -q tests/test_control_runtime.py -k "ready_split_finalizer or former_status_approval_gap or atomic_document_finalization"`

Expected: FAIL, solange der öffentliche Ready-Split-Pfad erfolgreich bleibt oder die Runtime noch zwei Transaktionen nutzt.

- [ ] **Step 3: Atomare Repository-Operation implementieren**

```python
def complete_processing_with_document_approvals(
    self,
    claim: ClaimedCommand,
    *,
    now: datetime,
    artifact_version: int,
    input_sha256: str,
    binding_sha256: str,
) -> tuple[dict[str, object], ...]:
    self.connection.execute("BEGIN IMMEDIATE")
    try:
        self._require_live_control_claim(claim, _control_timestamp(now))
        publication = self._require_processing_publication(
            claim, artifact_version, _control_sha256(input_sha256)
        )
        self._require_current_publication_file(publication)
        # status, checkpoints, binding, three approvals, token hashes,
        # command completion and audit are written here before one commit.
        self.connection.commit()
        return tuple(envelopes)
    except BaseException:
        self.connection.rollback()
        raise
```

Move the existing document-stage branch from `complete_control_with_approvals` into this named operation or delegate to one private transaction body. `finish_processing_control` must accept only `ready=False`, or be replaced by `block_processing_control`; `ready=True` must fail before writes.

- [ ] **Step 4: Runtime ausschließlich auf die kombinierte Operation umstellen**

For `pruefbereit`, call only `complete_processing_with_document_approvals`. Construct `ApprovalEnvelope` from returned closed rows after commit. Do not call `finish_processing_control(ready=True)` and do not call a second approval method.

- [ ] **Step 5: Crash-/Token-/Effect-Regressions ausführen**

Run:

```bash
uv run --extra processing pytest -q tests/test_control_runtime.py -k "approval or publication or restart or lease or token or effect"
uv run --extra processing pytest -q tests/test_control_approvals.py tests/test_zentrale_freigaben.py
```

Expected: PASS; ein Fehler erzeugt entweder den vollständigen Status samt Approvals oder keinerlei Teilzustand.

- [ ] **Step 6: Phase-2- und Vollabnahme ausführen**

Run:

```bash
uv run --extra processing pytest -q tests/test_processing_publish.py tests/test_processing_e2e.py tests/test_control_approvals.py
uv run --extra processing --extra ui pytest -q
uv run ruff format --check src/bewerbung/control/contracts.py src/bewerbung/control/runtime.py src/bewerbung/processing/service.py src/bewerbung/processing/publish.py src/bewerbung/zentrale/datenbank.py tests/test_control_contracts.py tests/test_control_runtime.py tests/test_processing_publish.py tests/test_processing_e2e.py
uv run ruff check src/bewerbung/control/contracts.py src/bewerbung/control/runtime.py src/bewerbung/processing/service.py src/bewerbung/processing/publish.py src/bewerbung/zentrale/datenbank.py tests/test_control_contracts.py tests/test_control_runtime.py tests/test_processing_publish.py tests/test_processing_e2e.py
uv run python -m compileall -q src/bewerbung tests
git diff --check
```

Expected: alle Tests PASS; keine Provider-, OpenFang-, Portal-, Mail- oder Arbeitgeberaktion.

- [ ] **Step 7: Commit**

```bash
git add src/bewerbung/control/runtime.py src/bewerbung/zentrale/datenbank.py tests/test_control_runtime.py
git commit -m "fix: Dokumentfreigaben atomar finalisieren"
```

## Self-Review

- Spec coverage: Permitvertrag, explizite Weitergabe, Publication-Lease, Task-Isolation, Started-ohne-Receipt, parallele Bewerbungen, geschlossener Split-Finalizer, atomare Approvals, Phase-2-Kompatibilität und Nichtbehauptungen sind jeweils einer Task zugeordnet.
- Offenheitsscan: keine `TBD`, `TODO`, „implement later“ oder unbestimmte Fehlerbehandlung; `...` erscheint ausschließlich in verkürzten Test-/Fixture-Skizzen, die beim jeweiligen TDD-Schritt gegen die vorhandenen Fixtures konkretisiert werden.
- Type consistency: `ProcessingPublicationPermit`, `publication_permit`, `start_processing_call_control`, `end_processing_call_control` und `complete_processing_with_document_approvals` werden in allen Tasks identisch benannt.
- Authority check: Nur Runtime erzeugt einen Permit; Service und Publisher reichen ihn weiter; Repository prüft ihn mit Live-Lease; kein Agenten-/Schedulertext kann Status oder Approval autorisieren.
