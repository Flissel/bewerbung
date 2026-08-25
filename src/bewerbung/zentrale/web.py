import sqlite3
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from .abfragen import ApplicationDetail, get_detail, list_queue
from .datenbank import ControlPreconditionError, ZentraleRepository
from .freigaben import (
    ApprovalBinding,
    ApprovalError,
    consume_approval,
    current_binding_exists_sql,
)
from .schema import SCHEMA_VERSION


class ConsumeApprovalRequest(BaseModel):
    token: str = Field(min_length=20, max_length=300)
    stage: Literal["documents", "send"]
    artifact_version: int = Field(ge=0)
    binding_sha256: str = Field(min_length=3, max_length=128)
    decision: Literal["approve", "revise", "reject"]


class CommandResponse(BaseModel):
    command_id: str
    command_type: str


_ACTION_PRESENTATION = {
    "processing.start": (None, None, "Verarbeitung starten"),
    "documents.approve": ("documents", "approve", "Unterlagen freigeben"),
    "documents.revise": ("documents", "revise", "Unterlagen überarbeiten"),
    "send.approve": ("send", "approve", "Jetzt absenden"),
    "application.archive": (None, "reject", "Bewerbung archivieren"),
}


def create_app(
    database_path: Path,
    *,
    artifact_root: Path | None = None,
) -> FastAPI:
    module_directory = Path(__file__).resolve().parent
    templates = Jinja2Templates(directory=str(module_directory / "templates"))
    app = FastAPI(title="Bewerbungszentrale")
    app.mount(
        "/static",
        StaticFiles(directory=str(module_directory / "static")),
        name="static",
    )

    @app.exception_handler(RequestValidationError)
    async def sanitized_validation_error(
        _request: Request,
        error: RequestValidationError,
    ) -> JSONResponse:
        safe_errors = [
            {key: item[key] for key in ("type", "loc", "msg") if key in item}
            for item in error.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": safe_errors},
        )

    def open_repository() -> Iterator[ZentraleRepository]:
        repository = ZentraleRepository.open(database_path)
        try:
            yield repository
        finally:
            repository.connection.close()

    Repository = Annotated[ZentraleRepository, Depends(open_repository)]

    def render_dashboard(
        request: Request,
        repository: ZentraleRepository,
        selected: str | None,
    ) -> HTMLResponse:
        queue = list_queue(repository)
        selected_id = selected or (queue[0].application_id if queue else None)
        detail = (
            get_detail(repository, selected_id, artifact_root=artifact_root)
            if selected_id is not None
            else None
        )
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "queue": queue,
                "detail": detail,
                "action_controls": _action_controls(
                    detail,
                    _current_approval_ids(repository, detail),
                ),
            },
        )

    @app.get("/healthz")
    def health() -> JSONResponse:
        connection: sqlite3.Connection | None = None
        try:
            database_uri = f"{database_path.resolve().as_uri()}?mode=ro"
            connection = sqlite3.connect(database_uri, uri=True)
            version_row = connection.execute(
                "SELECT MAX(version) FROM schema_migrations"
            ).fetchone()
            if version_row is None or version_row[0] != SCHEMA_VERSION:
                raise sqlite3.DatabaseError("incompatible schema")
            connection.execute(
                "SELECT application_id, status FROM applications LIMIT 1"
            ).fetchone()
        except (OSError, sqlite3.Error):
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unavailable"},
            )
        finally:
            if connection is not None:
                connection.close()
        return JSONResponse(content={"status": "ok", "schema_version": SCHEMA_VERSION})

    @app.get("/", response_class=HTMLResponse)
    def dashboard(
        request: Request,
        repository: Repository,
        selected: Annotated[str | None, Query()] = None,
    ) -> HTMLResponse:
        return render_dashboard(request, repository, selected)

    @app.get("/applications/{application_id}", response_class=HTMLResponse)
    def application_page(
        application_id: str,
        request: Request,
        repository: Repository,
    ) -> HTMLResponse:
        if get_detail(repository, application_id, artifact_root=artifact_root) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return render_dashboard(request, repository, application_id)

    @app.get("/api/applications")
    def applications(repository: Repository) -> list[dict[str, object]]:
        return [asdict(item) for item in list_queue(repository)]

    @app.get("/api/applications/{application_id}")
    def application_detail(
        application_id: str,
        repository: Repository,
    ) -> dict[str, object]:
        detail = get_detail(repository, application_id, artifact_root=artifact_root)
        if detail is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return asdict(detail)

    @app.post(
        "/api/applications/{application_id}/commands/start",
        response_model=CommandResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def start_processing(
        application_id: str,
        repository: Repository,
    ) -> CommandResponse:
        try:
            command = repository.enqueue_processing_start(
                application_id,
                actor="local-ui",
            )
        except KeyError as error:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from error
        except ControlPreconditionError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Processing start cannot be queued",
            ) from error
        return CommandResponse(
            command_id=command.command_id,
            command_type=command.command_type,
        )

    @app.post(
        "/api/applications/{application_id}/approvals/{approval_id}/decision",
        response_model=CommandResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def decide_approval(
        application_id: str,
        approval_id: str,
        body: ConsumeApprovalRequest,
        repository: Repository,
    ) -> CommandResponse:
        detail = get_detail(repository, application_id, artifact_root=artifact_root)
        if detail is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        binding = ApprovalBinding(
            application_id=application_id,
            run_id=detail.run_id,
            stage=body.stage,
            artifact_version=body.artifact_version,
            binding_sha256=body.binding_sha256,
            decision=body.decision,
        )
        try:
            command = consume_approval(
                repository,
                approval_id,
                body.token,
                binding,
                body.decision,
            )
        except ApprovalError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval cannot be consumed",
            ) from error
        return CommandResponse(
            command_id=command.command_id,
            command_type=command.command_type,
        )

    return app


def _current_approval_ids(
    repository: ZentraleRepository,
    detail: ApplicationDetail | None,
) -> set[str]:
    if detail is None:
        return set()
    rows = repository.connection.execute(
        f"""
        SELECT approval_id
        FROM approvals AS approval
        WHERE approval.application_id = ?
          AND approval.run_id = ?
          AND approval.artifact_version = ?
          AND approval.consumed_at IS NULL
          AND {
            current_binding_exists_sql(
                "approval.application_id",
                "approval.run_id",
                "approval.artifact_version",
                "approval.binding_sha256",
            )
        }
        """,
        (detail.application_id, detail.run_id, detail.artifact_version),
    ).fetchall()
    return {row["approval_id"] for row in rows}


def _action_controls(
    detail: ApplicationDetail | None,
    current_approval_ids: set[str],
) -> list[dict[str, object]]:
    if detail is None:
        return []
    controls: list[dict[str, object]] = []
    for action in detail.allowed_actions:
        stage, decision, label = _ACTION_PRESENTATION[action]
        if action == "processing.start":
            controls.append(
                {
                    "action": action,
                    "label": label,
                    "direct": True,
                }
            )
            continue
        if action == "application.archive":
            if "send.approve" in detail.allowed_actions:
                stage = "send"
            elif "documents.approve" in detail.allowed_actions:
                stage = "documents"
        approval = next(
            (
                candidate
                for candidate in detail.approvals
                if candidate.approval_id in current_approval_ids
                and candidate.approved_decision == decision
                and (stage is None or candidate.stage == stage)
            ),
            None,
        )
        controls.append(
            {
                "action": action,
                "label": label,
                "approval": approval,
                "stage": stage or (approval.stage if approval is not None else None),
                "decision": decision,
                "direct": False,
            }
        )
    return controls
