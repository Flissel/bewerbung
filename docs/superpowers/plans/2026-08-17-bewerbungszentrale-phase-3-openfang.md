# Bewerbungszentrale Phase 3 — OpenFang Control Plane Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** OpenFang v0.6.9 initialisiert den lokalen, wiederaufnehmbaren Kontrolllauf; ein strikt typisierter Python-Controller konsumiert UI-Kommandos, startet AutoGen-Verarbeitung, stellt bindungsgenaue Freigaben aus und führt ohne explizite Freigabe niemals Portal- oder Versandaktionen aus.

**Architecture:** OpenFang ist Prozess-, Zeitplan- und Lebenszyklus-Host, aber nicht die fachliche Entscheidungslogik. Seine nativen Workflow-Bedingungen und Schleifen vergleichen Freitext; außerdem ist die interne Approval-Verwaltung nicht als stabile externe API verfügbar. Deshalb ruft ein minimal berechtigter OpenFang-Agent ausschließlich den deterministischen Befehl `bewerbung-control tick` auf; SQLite-CAS, versionierte Verträge und einmalige Freigaben bleiben die einzige Autorität. AutoGen bleibt eine werkzeuglose Processing Plane; Portal und Versand hängen an injizierten Ports, deren Produktionsimplementierung erst Phase 4 bereitstellt.

**Tech Stack:** Python 3.11+, SQLite/WAL, Pydantic 2.13.4, AutoGen 0.7.5, httpx, FastAPI, OpenFang v0.6.9 / Commit `acf2587`, pytest.

**Spec:** `docs/superpowers/specs/2026-08-17-openfang-autogen-bewerbungszentrale-design.md`

## Global Constraints

- OpenFang ist auf Release `v0.6.9`, Commit `acf2587` gepinnt; andere Versionen blockieren den Produktionsstart.
- OpenFang bindet ausschließlich an `127.0.0.1`; die Bewerbungskonfiguration enthält keine API-Schlüssel oder Tokens.
- OpenFang erhält genau einen Shell-Aufruf: `bewerbung-control tick --database ... --artifacts ... --profile ...`; keine Wildcard-Shell, Datei-, Browser-, Portal-, Mail- oder Credential-Werkzeuge.
- OpenFang-Workflow-Freitext, Agentenantworten und Scheduler-Ereignisse dürfen keinen Statuswechsel und keine Freigabeentscheidung autorisieren.
- Nur atomar geclaimte SQLite-Kommandos dürfen einen Kontrollschritt auslösen; Claim, Abschluss und Fehler sind wiederaufnehmbar und auditierbar.
- Dokumentfreigabe bindet `application_id`, `run_id`, `artifact_version`, Status und kanonischen Dokument-/Manifest-Hash.
- Versandfreigabe bindet zusätzlich Portalhost, normalisierte URL, Screenshot-Version, Feld-Fingerprint und offene Pflichtfelder.
- Eine Freigabe hat kein zeitgesteuertes Auto-Approve; alte, fremde, doppelte und verbrauchte Freigaben werden fail-closed abgewiesen.
- `versand_unklar` ist terminal; nach einem möglicherweise ausgeführten Klick gibt es keinen automatischen Retry.
- Tests verwenden Replay-Agents und Fake-Execution-Ports. Kein Test startet einen Provider, ein Portal, E-Mail oder Arbeitgeberkontakt.
- Phase 2 hat `747 passed in 39.98s`; ihr unabhängiger Fixdiff-Re-Review ist wegen des agentlokalen Runner-Ausfalls noch nicht bestätigt. Das ist vor Merge erneut zu prüfen, erweitert aber nicht die Phase-3-Autorität.

---

## File Structure

| Pfad | Verantwortung |
|---|---|
| `src/bewerbung/control/contracts.py` | Strikte Control-Plane-Requests, Checkpoints und Ports. |
| `src/bewerbung/control/store.py` | Atomare Command-Leases, Checkpoints und Effects in SQLite. |
| `src/bewerbung/control/approvals.py` | Einmalige aktuelle Freigabeausstellung und Bindungsartefakte. |
| `src/bewerbung/control/runtime.py` | Deterministische Statusmaschine und Wiederaufnahme. |
| `src/bewerbung/control/composition.py` | Produktionsverkabelung von Provider, AutoGen und ProcessingService. |
| `src/bewerbung/control/openfang.py` | Gepinnte OpenFang-Version, lokale Health-/Bootstrap-Grenze. |
| `src/bewerbung/control/cli.py` | `tick`, `doctor` und `bootstrap`; kein direkter Versandbefehl. |
| `openfang/bewerbungszentrale/agent.toml` | Minimaler OpenFang-Dispatcher ohne allgemeine Werkzeuge. |
| `openfang/bewerbungszentrale/SKILL.md` | Fester Tick-Ablauf und verbotene Autoritätsentscheidungen. |
| `tests/test_control_*.py` | Verträge, Store, Freigaben, Runtime, OpenFang und Offline-E2E. |

### Task 1: OpenFang-Pin und fail-closed Runtime-Grenze

**Files:**
- Create: `src/bewerbung/control/__init__.py`
- Create: `src/bewerbung/control/openfang.py`
- Create: `tests/test_control_openfang.py`
- Modify: `pyproject.toml`

**Interfaces:**
- Produces: `OpenFangConfig`, `OpenFangUnavailable`, `verify_openfang(binary: Path, runner: CommandRunner) -> OpenFangRuntime`, `bootstrap_manifest(runtime, manifest: Path) -> str`.
- `CommandRunner` accepts an argv tuple and returns immutable stdout/stderr/exit-code data; no shell string is accepted.

- [ ] **Step 1: Write failing version, bind and argv tests**

```python
def test_openfang_requires_exact_pin_and_loopback() -> None:
    runner = FakeRunner(version="openfang 0.6.8")
    with pytest.raises(OpenFangUnavailable):
        verify_openfang(Path("openfang.exe"), runner)
    assert runner.calls == [("openfang.exe", "--version")]

def test_bootstrap_uses_argv_without_shell_or_secrets(tmp_path: Path) -> None:
    runtime = verified_runtime("0.6.9")
    agent_id = bootstrap_manifest(runtime, tmp_path / "agent.toml")
    assert runtime.runner.calls[-1] == (
        str(runtime.binary), "agent", "spawn", str(tmp_path / "agent.toml")
    )
    assert agent_id == "agent-1"
```

- [ ] **Step 2: Run RED**

Run: `uv run pytest -q tests/test_control_openfang.py`
Expected: FAIL because `bewerbung.control.openfang` does not exist.

- [ ] **Step 3: Implement strict config and subprocess seam**

```python
@dataclass(frozen=True)
class OpenFangConfig:
    binary: Path
    expected_version: Literal["0.6.9"] = "0.6.9"
    expected_commit: Literal["acf2587"] = "acf2587"
    api_base: str = "http://127.0.0.1:4200"

def verify_openfang(binary: Path, runner: CommandRunner) -> OpenFangRuntime:
    result = runner.run((str(binary), "--version"))
    if result.exit_code != 0 or result.stdout.strip() != "openfang 0.6.9":
        raise OpenFangUnavailable("Pinned OpenFang runtime is unavailable.")
    return OpenFangRuntime(binary.resolve(strict=True), runner)
```

Reject relative/non-file binaries, non-loopback API bases, non-UTF-8 output, timeout, surplus version text and secret-like manifest content. Add `[project.scripts] bewerbung-control = "bewerbung.control.cli:main"` only when Task 7 creates the CLI module.

- [ ] **Step 4: Run GREEN and commit**

Run: `uv run pytest -q tests/test_control_openfang.py`
Expected: PASS.

```bash
git add src/bewerbung/control tests/test_control_openfang.py
git commit -m "feat: OpenFang-Laufzeit exakt pinnen"
```

### Task 2: Schema v4 für Leases, Checkpoints und Effects

**Files:**
- Modify: `src/bewerbung/zentrale/schema.py`
- Modify: `src/bewerbung/zentrale/modelle.py`
- Create: `src/bewerbung/control/store.py`
- Create: `tests/test_control_store.py`
- Modify: `tests/test_zentrale_schema.py`

**Interfaces:**
- Consumes: bestehende `commands`, `events`, `applications` und SQLite/WAL.
- Produces: `claim_next_command(repository, worker_id, now, lease_seconds) -> ClaimedCommand | None`, `complete_command(...)`, `fail_command(...)`, `save_checkpoint(...)`, `record_effect_once(...)`.

- [ ] **Step 1: Write concurrent lease and restart RED tests**

```python
def test_two_connections_cannot_claim_the_same_command(tmp_path: Path) -> None:
    first, second = repositories_for_same_database(tmp_path)
    command = enqueue_start(first)
    claims = run_in_two_threads(
        lambda: claim_next_command(first, "worker-a", NOW, 30),
        lambda: claim_next_command(second, "worker-b", NOW, 30),
    )
    assert [claim.command_id for claim in claims if claim] == [command.command_id]

def test_expired_lease_is_reclaimed_but_completed_command_is_not(tmp_path: Path) -> None:
    repository = prepared_repository(tmp_path)
    claimed = claim_next_command(repository, "dead", NOW, 1)
    reclaimed = claim_next_command(repository, "live", NOW_PLUS_2, 30)
    complete_command(repository, reclaimed, result_code="ok")
    assert claim_next_command(repository, "other", NOW_PLUS_60, 30) is None
```

- [ ] **Step 2: Run RED**

Run: `uv run pytest -q tests/test_control_store.py tests/test_zentrale_schema.py`
Expected: FAIL for schema version 4 and missing claim functions.

- [ ] **Step 3: Implement migration and CAS operations**

Migration 4 adds to `commands`: `claimed_by`, `claimed_at`, `lease_until`, `attempt_count NOT NULL DEFAULT 0`, `result_code`, `last_error_code`; adds `workflow_checkpoints(application_id, run_id, checkpoint, artifact_version, payload_sha256, updated_at, PRIMARY KEY(application_id, run_id))`; and `effects(effect_key PRIMARY KEY, application_id, run_id, effect_type, binding_sha256, state, receipt_ref, created_at, updated_at)`.

Claim with `BEGIN IMMEDIATE`, select only `consumed_at IS NULL` and unclaimed/expired rows, then CAS-update the exact command. `complete_command` writes `consumed_at`, result code and `command.completed` atomically. `fail_command` stores only a closed error code and either releases the lease for a retry-safe command or consumes it when retry is forbidden.

- [ ] **Step 4: Run GREEN, migration idempotency and commit**

Run: `uv run pytest -q tests/test_control_store.py tests/test_zentrale_schema.py tests/test_zentrale_datenbank.py`
Expected: PASS including two real connections and repeated `initialize_schema()`.

```bash
git add src/bewerbung/zentrale src/bewerbung/control/store.py tests/test_control_store.py tests/test_zentrale_schema.py
git commit -m "feat: Kontrolllaeufe dauerhaft claimen"
```

### Task 3: Strikte Kontrollverträge und Execution-Ports

**Files:**
- Create: `src/bewerbung/control/contracts.py`
- Create: `tests/test_control_contracts.py`

**Interfaces:**
- Produces: `ControlRequestV1`, `CheckpointV1`, `PortalBindingV1`, `ExecutionReceiptV1`, `PortalExecutionPort`, `SendExecutionPort`.
- `PortalExecutionPort.prepare(binding) -> ExecutionReceiptV1`; `SendExecutionPort.send_once(binding, effect_key) -> ExecutionReceiptV1`.

- [ ] **Step 1: Write strict scalar, extra-field and binding RED tests**

```python
def test_send_binding_requires_exact_portal_evidence() -> None:
    with pytest.raises(ValidationError):
        PortalBindingV1(
            application_id="app-1", run_id="run-1", artifact_version="1",
            portal_url="https://jobs.example/apply", portal_host="evil.example",
            screenshot_version=1, field_fingerprint="sha256:" + "a" * 64,
            open_required_fields=(),
        )
```

- [ ] **Step 2: Run RED**

Run: `uv run pytest -q tests/test_control_contracts.py`
Expected: FAIL because contracts are absent.

- [ ] **Step 3: Implement frozen strict contracts**

Use `ConfigDict(extra="forbid", frozen=True)`, `StrictInt`, `StrictBool`, closed literals and a validator requiring `urlsplit(portal_url).hostname == portal_host`, HTTPS, no credentials/fragments and a normalized lower-case IDNA host. `ExecutionReceiptV1.outcome` is one of `prepared`, `sent`, `blocked_before_effect`, `effect_uncertain`; `receipt_ref` contains only an opaque local identifier.

- [ ] **Step 4: Run GREEN and commit**

Run: `uv run pytest -q tests/test_control_contracts.py`
Expected: PASS.

```bash
git add src/bewerbung/control/contracts.py tests/test_control_contracts.py
git commit -m "feat: Kontroll- und Ausfuehrungsvertraege definieren"
```

### Task 4: Genau eine aktuelle Freigabe pro Bindung

**Files:**
- Modify: `src/bewerbung/zentrale/schema.py`
- Create: `src/bewerbung/control/approvals.py`
- Modify: `src/bewerbung/zentrale/freigaben.py`
- Create: `tests/test_control_approvals.py`
- Modify: `tests/test_zentrale_freigaben.py`

**Interfaces:**
- Consumes: `ApprovalBinding`, `issue_approval`, aktuelle `approval-binding`-Artefakte.
- Produces: `ensure_current_approval(repository, binding) -> ApprovalEnvelope`; atomare Invalidierung bei Bindungsänderung; Token wird genau einmal an die lokale UI-Projektion gegeben und nie geloggt.

- [ ] **Step 1: Write duplicate, stale, replay and rotation RED tests**

```python
def test_equivalent_live_approval_is_reused_without_second_token(tmp_path: Path) -> None:
    repository, binding = prepared_binding(tmp_path)
    first = ensure_current_approval(repository, binding)
    second = ensure_current_approval(repository, binding)
    assert second.approval_id == first.approval_id
    assert second.token is None
    assert count_live_approvals(repository, binding) == 1

def test_artifact_change_invalidates_documents_and_send_approvals_atomically(...):
    rotate_binding(repository, new_version=2, new_sha="sha256-new")
    assert no_old_approval_is_consumable(repository)
```

- [ ] **Step 2: Run RED**

Run: `uv run pytest -q tests/test_control_approvals.py tests/test_zentrale_freigaben.py`
Expected: FAIL because duplicate issuance remains possible.

- [ ] **Step 3: Implement database uniqueness and safe envelope**

Add `revoked_at` and `revocation_reason` to approvals plus a partial unique index over `(application_id, run_id, stage, artifact_version, binding_sha256, approved_decision) WHERE consumed_at IS NULL AND revoked_at IS NULL`. `ensure_current_approval` runs under `BEGIN IMMEDIATE`; it returns a token only for the new insertion. Existing live approvals return metadata with `token=None` and cannot leak the stored digest.

- [ ] **Step 4: Run GREEN and commit**

Run: `uv run pytest -q tests/test_control_approvals.py tests/test_zentrale_freigaben.py tests/test_zentrale_web.py`
Expected: PASS.

```bash
git add src/bewerbung/control/approvals.py src/bewerbung/zentrale tests/test_control_approvals.py tests/test_zentrale_freigaben.py tests/test_zentrale_web.py
git commit -m "feat: aktuelle Freigaben eindeutig ausstellen"
```

### Task 5: Produktionsverkabelung der werkzeuglosen AutoGen-Plane

**Files:**
- Create: `src/bewerbung/control/composition.py`
- Modify: `src/bewerbung/processing/agents.py`
- Create: `tests/test_control_composition.py`

**Interfaces:**
- Consumes: `ProcessingAgents`, `ProcessingService`, AutoGen contracts and injected `ChatCompletionClient`.
- Produces: `ProcessingRuntimeConfig.from_env(environ)`, `build_processing_service(config, repository, second_brain, model_client_factory) -> AsyncContextManager[ProcessingService]`.

- [ ] **Step 1: Write missing-secret, no-tools and close-once RED tests**

```python
def test_config_requires_provider_allowlist_without_storing_secret(monkeypatch):
    monkeypatch.delenv("BEWERBUNG_MODEL_API_KEY", raising=False)
    with pytest.raises(RuntimeConfigurationError):
        ProcessingRuntimeConfig.from_env(os.environ)

async def test_all_six_agents_share_owned_client_but_have_zero_tools(...):
    async with build_processing_service(...) as service:
        assert all(agent.tool_count == 0 for agent in service_agents(service))
    assert fake_client.close_calls == 1
```

- [ ] **Step 2: Run RED**

Run: `uv run --extra processing pytest -q tests/test_control_composition.py`
Expected: FAIL because production composition is absent.

- [ ] **Step 3: Implement allowlisted provider composition**

Permit exact providers/models from local config, read the API key only from the configured environment variable, and construct one owned client plus six `AutoGenStructuredAgent` adapters with the Phase-2 output models. Do not serialize config secrets, environment mappings, prompts, request bodies or exception text to events.

- [ ] **Step 4: Run GREEN and commit**

Run: `uv run --extra processing pytest -q tests/test_control_composition.py tests/test_processing_agents.py tests/test_processing_e2e.py`
Expected: PASS with replay/fake client only.

```bash
git add src/bewerbung/control/composition.py src/bewerbung/processing/agents.py tests/test_control_composition.py
git commit -m "feat: AutoGen produktiv und werkzeuglos verkabeln"
```

### Task 6: Deterministische, wiederaufnehmbare Statusmaschine

**Files:**
- Create: `src/bewerbung/control/runtime.py`
- Create: `tests/test_control_runtime.py`
- Modify: `src/bewerbung/zentrale/datenbank.py`

**Interfaces:**
- Consumes: geclaimte Commands, `ProcessingService`, `ensure_current_approval`, `PortalExecutionPort`, `SendExecutionPort`.
- Produces: `ControlRuntime.tick(worker_id: str) -> TickResult`; genau ein sicherer Schritt pro Tick.

- [ ] **Step 1: Write start, pause, approval and uncertain-send RED tests**

```python
async def test_start_processes_then_pauses_with_documents_approval(...):
    enqueue("processing.start")
    result = await runtime.tick("openfang-1")
    assert result.code == "awaiting_documents_approval"
    assert application.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert one_live_approval(stage="documents")

async def test_send_approval_calls_effect_once_and_uncertain_is_terminal(...):
    send_port.receipt = ExecutionReceiptV1(outcome="effect_uncertain", receipt_ref="r-1")
    enqueue_consumed_send_approval()
    await runtime.tick("openfang-1")
    await runtime.tick("openfang-2")
    assert send_port.calls == 1
    assert application.status is ApplicationStatus.VERSAND_UNKLAR
```

- [ ] **Step 2: Run RED**

Run: `uv run --extra processing pytest -q tests/test_control_runtime.py`
Expected: FAIL because runtime is absent.

- [ ] **Step 3: Implement one-step dispatcher**

Command mapping:

```python
_COMMAND_HANDLERS = {
    "processing.start": handle_processing_start,
    "documents.approve": handle_documents_approve,
    "documents.revise": handle_documents_revise,
    "send.approve": handle_send_approve,
    "application.archive": handle_archive,
}
```

Every handler rechecks application/run/version/status inside the same `BEGIN IMMEDIATE` transaction that reserves its next checkpoint. Processing runs outside the transaction, then publishes through the Phase-2 CAS and advances only from `verarbeitung_laeuft`. Execution effects use `effect_key = sha256(command_id + binding_sha256)` and `record_effect_once`; `effect_uncertain` always transitions to `versand_unklar` and consumes the command without retry.

- [ ] **Step 4: Run GREEN, race tests and commit**

Run: `uv run --extra processing pytest -q tests/test_control_runtime.py tests/test_control_store.py tests/test_zentrale_status.py`
Expected: PASS for two connections, restart after each checkpoint, duplicate tick and lost lease.

```bash
git add src/bewerbung/control/runtime.py src/bewerbung/zentrale/datenbank.py tests/test_control_runtime.py
git commit -m "feat: OpenFang-Kontrolllauf wiederaufnehmbar machen"
```

### Task 7: UI-Startkommando, CLI und minimaler OpenFang-Agent

**Files:**
- Modify: `src/bewerbung/zentrale/web.py`
- Modify: `src/bewerbung/zentrale/abfragen.py`
- Modify: `src/bewerbung/zentrale/templates/index.html`
- Create: `src/bewerbung/control/cli.py`
- Create: `openfang/bewerbungszentrale/agent.toml`
- Create: `openfang/bewerbungszentrale/SKILL.md`
- Modify: `pyproject.toml`
- Create: `tests/test_control_cli.py`
- Modify: `tests/test_zentrale_web.py`

**Interfaces:**
- Consumes: `ControlRuntime.tick`, `verify_openfang`, Outbox.
- Produces: UI route `POST /api/applications/{application_id}/commands/start`; CLI `doctor`, `bootstrap`, `tick`.

- [ ] **Step 1: Write UI authority and CLI JSON RED tests**

```python
def test_ui_start_only_queues_command(client, repository):
    response = client.post("/api/applications/app-1/commands/start")
    assert response.status_code == 202
    assert repository.get_application("app-1").status is ApplicationStatus.NEU
    assert [c.command_type for c in repository.list_pending_commands()] == ["processing.start"]

def test_tick_prints_closed_summary_without_token_or_prompt(cli):
    result = cli("tick", "--database", "state/db.sqlite3", "--once")
    assert json.loads(result.stdout) == {"code": "idle", "processed": 0}
```

- [ ] **Step 2: Run RED**

Run: `uv run --extra ui --extra processing pytest -q tests/test_control_cli.py tests/test_zentrale_web.py`
Expected: FAIL for missing route, CLI and manifest.

- [ ] **Step 3: Implement local-only route, CLI and manifest**

The route accepts no run/status/version fields from the browser; it derives the current record and atomically enqueues `processing.start` only for `neu`. The CLI accepts absolute paths, refuses network paths, prints only closed result codes and returns non-zero for invalid pin/config.

`agent.toml` declares OpenFang v0.6.9 compatibility, loopback workspace, no memory/network/file tools, `agent_spawn = false`, and a single exact shell allowlist entry for `bewerbung-control tick`. `SKILL.md` instructs the dispatcher to invoke one tick per wakeup and never infer approval or alter arguments.

- [ ] **Step 4: Run GREEN and commit**

Run: `uv run --extra ui --extra processing pytest -q tests/test_control_cli.py tests/test_zentrale_web.py tests/test_cli.py`
Expected: PASS and OpenAPI contains no direct status, approval-issue, portal or send route.

```bash
git add src/bewerbung/control/cli.py src/bewerbung/zentrale openfang pyproject.toml tests/test_control_cli.py tests/test_zentrale_web.py
git commit -m "feat: OpenFang-Dispatcher lokal anbinden"
```

### Task 8: Offline-End-to-End, Neustart und Dokumentation

**Files:**
- Create: `tests/test_control_e2e.py`
- Modify: `ZIEL.md`
- Modify: `README.md`

**Interfaces:**
- Consumes: alle Phase-3-Schnittstellen.
- Produces: vollständig simulierter Lauf bis `versendet`/`versand_unklar`, ohne externe Aktion.

- [ ] **Step 1: Write full fake-port and crash-matrix RED tests**

```python
@pytest.mark.parametrize("crash_after", SAFE_CHECKPOINTS)
async def test_restart_resumes_without_duplicate_effect(tmp_path, crash_after):
    harness = ControlHarness(tmp_path, crash_after=crash_after)
    await harness.run_until_crash()
    await harness.restart_and_finish()
    assert harness.portal.calls <= 1
    assert harness.sender.calls <= 1
    assert harness.events_are_append_only()

async def test_no_approval_means_no_execution_even_after_many_ticks(harness):
    await harness.process_to_documents_wait()
    for _ in range(20):
        await harness.tick()
    assert harness.portal.calls == 0
    assert harness.sender.calls == 0
```

- [ ] **Step 2: Run RED**

Run: `uv run --extra ui --extra processing pytest -q tests/test_control_e2e.py`
Expected: FAIL until all wiring and harness invariants are complete.

- [ ] **Step 3: Finish harness and operational docs**

Document exact `openfang --version`, `bewerbung-control doctor`, `openfang agent spawn openfang/bewerbungszentrale/agent.toml`, loopback binding, environment-variable names, backup/restart procedure and the Phase-4 boundary. State explicitly that Phase 3 uses fake execution ports in acceptance and has not contacted a provider, portal, mailbox or employer.

- [ ] **Step 4: Verify phase and commit**

Run:

```bash
uv run --extra processing --extra ui pytest -q
uv run python -m compileall -q src tests
git diff --check
```

Expected: all tests PASS; compileall and diff check exit 0.

```bash
git add tests/test_control_e2e.py ZIEL.md README.md
git commit -m "test: OpenFang-Kontrolllauf offline abnehmen"
```

## Self-Review

- Spec coverage: OpenFang initialization/resume, productive AutoGen composition, both approval stages, command consumption, checkpoints, audit and fail-closed execution are each assigned to a task. Real rendering/portal/mail implementations remain correctly in Phases 4 and 5 behind ports.
- Placeholder scan: no implementation step relies on an undefined error-handling instruction; every task includes concrete interfaces, RED/GREEN commands and commit scope.
- Type consistency: `ApprovalBinding`, `ProcessingService`, `ControlRuntime.tick`, `PortalExecutionPort`, `SendExecutionPort`, command leases and `ExecutionReceiptV1` use the same IDs/version/hash across tasks.
- Authority check: UI only queues; OpenFang only invokes tick; AutoGen only produces content; deterministic Python CAS is the sole state/effect authority; no time or model output can approve or send.
