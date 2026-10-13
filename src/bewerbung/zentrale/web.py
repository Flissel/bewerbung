import sqlite3
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from .abfragen import ApplicationDetail, get_detail, list_queue
from .datenbank import ControlPreconditionError, ZentraleRepository
from .entwuerfe import neuer_entwurf_liegt_vor
from .freigaben import (
    ApprovalBinding,
    ApprovalError,
    approval_binding_by_id,
    approval_token_matches,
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

# Der Freigabe-Token steht in der URL. Kein Cache, kein Referer, keine
# Indizierung; die Seite selbst laedt nichts von aussen.
_FREIGABE_KOPFZEILEN = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
}
_ENTSCHEIDUNG_TEXT = {"approve": "Freigeben", "revise": "Überarbeiten", "reject": "Ablehnen"}
_STUFE_TEXT = {"documents": "Unterlagen", "send": "Versand"}
_LINK_UNGUELTIG = "Dieser Link ist ungültig, abgelaufen oder bereits verwendet."
_MAX_FORMULAR_BYTES = 2_048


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
        request: Request,
        error: RequestValidationError,
    ) -> JSONResponse:
        safe_errors = [
            {key: item[key] for key in ("type", "loc", "msg") if key in item}
            for item in error.errors()
        ]
        # Auch ein verstuemmelter Freigabe-Link (Token zu kurz/lang) traegt
        # den Token in der URL: dieselben Kopfzeilen wie die Freigabe-Seite.
        freigabe = request.url.path.startswith("/freigabe/")
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": safe_errors},
            headers=dict(_FREIGABE_KOPFZEILEN) if freigabe else None,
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

    def freigabe_seite(request: Request, status_code: int, **werte: object) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "freigabe.html",
            werte,
            status_code=status_code,
            headers=dict(_FREIGABE_KOPFZEILEN),
        )

    def freigabe_kontext(
        repository: ZentraleRepository, approval_id: str, binding: ApprovalBinding
    ) -> dict[str, object]:
        bewerbung = repository.get_application(binding.application_id)
        return {
            "firma": bewerbung.company if bewerbung is not None else "",
            "rolle": bewerbung.role if bewerbung is not None else "",
            "stufe": _STUFE_TEXT[binding.stage],
            "fassung": binding.artifact_version,
            "entscheidung": _ENTSCHEIDUNG_TEXT[binding.decision],
            "approval_id": approval_id,
            "mit_pdf": False,
        }

    @app.get("/freigabe/{approval_id}", response_class=HTMLResponse)
    def freigabe_ansehen(
        approval_id: str,
        request: Request,
        repository: Repository,
        t: Annotated[str, Query(min_length=20, max_length=300)],
    ) -> HTMLResponse:
        """Zeigt die Entscheidung an, ohne sie zu verbrauchen."""
        binding = approval_binding_by_id(repository, approval_id)
        if binding is None or not approval_token_matches(repository, approval_id, t):
            return freigabe_seite(request, status.HTTP_404_NOT_FOUND, fehler=_LINK_UNGUELTIG)
        return freigabe_seite(
            request,
            status.HTTP_200_OK,
            token=t,
            **freigabe_kontext(repository, approval_id, binding),
        )

    @app.post("/freigabe/{approval_id}", response_class=HTMLResponse)
    async def freigabe_bestaetigen(
        approval_id: str,
        request: Request,
        repository: Repository,
    ) -> HTMLResponse:
        """Verbraucht die Freigabe genau einmal und reiht das Kommando ein."""
        roh = await request.body()
        token = ""
        if len(roh) <= _MAX_FORMULAR_BYTES:
            try:
                felder = parse_qs(roh.decode("utf-8"), max_num_fields=4)
            except (UnicodeDecodeError, ValueError):
                felder = {}
            token = (felder.get("token") or [""])[0]
        binding = approval_binding_by_id(repository, approval_id)
        if binding is None or not approval_token_matches(repository, approval_id, token):
            return freigabe_seite(request, status.HTTP_409_CONFLICT, fehler=_LINK_UNGUELTIG)
        if binding.decision == "revise" and not neuer_entwurf_liegt_vor(
            repository, binding.application_id
        ):
            return freigabe_seite(
                request,
                status.HTTP_409_CONFLICT,
                fehler=(
                    "„Überarbeiten“ braucht zuerst einen neuen Entwurf. "
                    "Der Link bleibt gültig."
                ),
            )
        kontext = freigabe_kontext(repository, approval_id, binding)
        try:
            consume_approval(repository, approval_id, token, binding, binding.decision)
        except ApprovalError:
            return freigabe_seite(request, status.HTTP_409_CONFLICT, fehler=_LINK_UNGUELTIG)
        return freigabe_seite(request, status.HTTP_200_OK, erledigt=True, **kontext)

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
