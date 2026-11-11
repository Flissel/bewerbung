import sqlite3
from collections.abc import Iterator
from dataclasses import asdict
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from .abfragen import ApplicationDetail, get_detail, list_queue
from .datenbank import ControlPreconditionError, ZentraleRepository
from .eingang_api import eingang_router
from .entwuerfe import neuer_entwurf_liegt_vor
from .freigaben import (
    ApprovalBinding,
    ApprovalError,
    NeuerEntwurfFehlt,
    approval_binding_by_id,
    approval_token_matches,
    consume_approval,
    current_binding_exists_sql,
)
from .pult import pult_router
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
    "documents.approve": ("documents", "approve", "Unterlagen freigeben"),
    "documents.revise": ("documents", "revise", "Unterlagen überarbeiten"),
    "send.approve": ("send", "approve", "Jetzt absenden"),
    "application.archive": (None, "reject", "Bewerbung archivieren"),
}

# Der Freigabe-Token steht in der URL. Kein Cache, kein Referer, keine
# Indizierung, keine Einbettung in fremde Seiten; das Formular sendet nur an
# die eigene Herkunft. Die Seite selbst laedt nichts von aussen.
_FREIGABE_KOPFZEILEN = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'; form-action 'self'",
}
_ENTSCHEIDUNG_TEXT = {"approve": "Freigeben", "revise": "Überarbeiten", "reject": "Ablehnen"}
_STUFE_TEXT = {"documents": "Unterlagen", "send": "Versand"}
_LINK_UNGUELTIG = "Dieser Link ist ungültig, abgelaufen oder bereits verwendet."
_ZU_GROSS = "Die Anfrage ist zu groß."
_MAX_FORMULAR_BYTES = 2_048
# Fester Name — nie aus Datenbank- oder Nutzerdaten abgeleitet.
_PDF_ANZEIGE = 'inline; filename="Anschreiben.pdf"'


_SICHERE_METHODEN = frozenset({"GET", "HEAD", "OPTIONS"})
_EIGENE_FETCH_SITES = frozenset({"same-origin", "none"})
_KEIN_ENTWURF = "Ohne eingereichten Entwurf startet keine Verarbeitung."
_ENTWURF_FEHLT = "„Überarbeiten“ braucht zuerst einen neuen Entwurf."


def _fremde_herkunft(headers: Headers) -> bool:
    """Ob eine Anfrage erkennbar nicht von dieser Seite kommt.

    Schickt der Browser Sec-Fetch-Site, entscheidet sie allein: same-origin
    und none duerfen, alles andere nicht. Der Origin zaehlt dann nicht — die
    Link-Seite sendet Referrer-Policy no-referrer, und ihr Formular-POST kommt
    darum mit `Origin: null` (und Sec-Fetch-Site same-origin) an.

    Nur ohne Sec-Fetch-Site (aeltere Browser) vergleicht der Origin Host samt
    Port mit dem Host der Anfrage; `null` ist dann fremd. Das Schema zaehlt
    nicht: `tailscale serve` beendet TLS und reicht http mit dem Host des
    Tailnet-Namens weiter, der Browser schickt https als Origin. Fehlen beide
    Kopfzeilen (curl, Tests), entscheidet nichts hiervon."""
    site = headers.getlist("sec-fetch-site")
    if site:
        return len(site) > 1 or site[0].strip().lower() not in _EIGENE_FETCH_SITES
    origin = headers.getlist("origin")
    if not origin:
        return False
    if len(origin) > 1:
        return True
    teile = urlsplit(origin[0].strip())
    host = headers.get("host", "").strip().lower()
    return (
        teile.scheme not in {"http", "https"}
        or not teile.netloc
        or teile.path not in {"", "/"}
        or not host
        or teile.netloc.lower() != host
    )


class _NurEigeneHerkunft:
    """Jede zustandsaendernde Anfrage (alles ausser GET/HEAD/OPTIONS, also
    /api/*-Kommandos und die Link-Bestaetigung unter /freigabe/) aus fremder
    Herkunft endet mit 403 ohne Einzelheiten, bevor eine Route sie sieht."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in _SICHERE_METHODEN
            and _fremde_herkunft(Headers(scope=scope))
        ):
            kopfzeilen = (
                dict(_FREIGABE_KOPFZEILEN) if scope["path"].startswith("/freigabe/") else None
            )
            await Response(status_code=status.HTTP_403_FORBIDDEN, headers=kopfzeilen)(
                scope, receive, send
            )
            return
        await self._app(scope, receive, send)


def _laenge_zu_gross(laenge: str | None) -> bool:
    """Content-Length ueber der Grenze; eine unlesbare Angabe gilt als zu gross."""
    if laenge is None:
        return False
    try:
        return int(laenge) > _MAX_FORMULAR_BYTES
    except ValueError:
        return True


def create_app(
    database_path: Path,
    *,
    artifact_root: Path | None = None,
    pult_schluessel: str = "",
    durchsicht_aktiv: bool = False,
    eingang_schluessel: str = "",
    autonom: bool = False,
    not_aus_umgebung: bool = False,
    portal_auftraege: Path | None = None,
    portal_meldungen: Path | None = None,
) -> FastAPI:
    """`pult_schluessel` schaltet die Pult-API unter /api/pult frei (Kopf
    `X-Pult-Key`); leer heisst: jede Pult-Route antwortet 503. `durchsicht_aktiv`
    ist die Sperre der Durchsicht (BEWERBUNG_DURCHSICHT_AKTIV) fuer Karten und
    Entscheidungen im Pult. `autonom` (BEWERBUNG_AUTONOM=an) zeigt den Autonomie-Stand
    auf den Karten, `not_aus_umgebung` (BEWERBUNG_NOT_AUS in bot.env) ist der Not-Aus,
    den das Pult nicht loesen kann (A2); beide liest `zentrale-start` mit denselben
    Funktionen wie der Tick. `eingang_schluessel` schaltet die Eingangs-API unter
    /api/eingang frei (Kopf `X-Eingang-Key`, ein eigener Schluessel, nie der des
    Pults); leer heisst: jede Eingangsroute antwortet 503. `portal_auftraege`
    (BEWERBUNG_PORTAL=an, BEWERBUNG_PORTAL_AUFTRAEGE) ist das Verzeichnis, in das das Pult
    Befehle fuer den Portal-Worker schreibt; None heisst Portal aus. `portal_meldungen`
    (BEWERBUNG_PORTAL_MELDUNGEN, nur lesend) braucht es dann auch: Das Pult gibt kein Fenster
    frei, solange der Tick eine Meldung des Laufs noch nicht verarbeitet hat (R61)."""
    module_directory = Path(__file__).resolve().parent
    templates = Jinja2Templates(directory=str(module_directory / "templates"))
    app = FastAPI(title="Bewerbungszentrale")
    app.add_middleware(_NurEigeneHerkunft)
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

    @app.exception_handler(StarletteHTTPException)
    async def freigabe_http_fehler(
        request: Request,
        error: StarletteHTTPException,
    ) -> Response:
        # 404/405 unter /freigabe/ (falscher Token, HEAD eines Link-Pruefers)
        # tragen den Token ebenfalls in der URL: dieselben Kopfzeilen.
        antwort = await http_exception_handler(request, error)
        if request.url.path.startswith("/freigabe/"):
            antwort.headers.update(_FREIGABE_KOPFZEILEN)
        return antwort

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
        if repository.get_application(application_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        # Ohne Entwurf fuer die naechste Fassung endete die Verarbeitung in
        # `blockiert` (entwurf_fehlt), aus dem nur der Betreiber herausfuehrt.
        if not neuer_entwurf_liegt_vor(repository, application_id):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_KEIN_ENTWURF)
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
                detail="Verarbeitung kann nicht eingereiht werden.",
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
        except NeuerEntwurfFehlt as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=_ENTWURF_FEHLT
            ) from error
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
            "mit_pdf": binding.stage == "documents"
            and repository.document_artifact(
                binding.application_id, "anschreiben-pdf", binding.artifact_version
            )
            is not None,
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
        # Groessengrenze vor dem Lesen (Content-Length) und waehrend des
        # Lesens (chunked): nie mehr als _MAX_FORMULAR_BYTES im Speicher.
        if _laenge_zu_gross(request.headers.get("content-length")):
            return freigabe_seite(request, status.HTTP_413_CONTENT_TOO_LARGE, fehler=_ZU_GROSS)
        roh = bytearray()
        async for teil in request.stream():
            roh += teil
            if len(roh) > _MAX_FORMULAR_BYTES:
                return freigabe_seite(
                    request, status.HTTP_413_CONTENT_TOO_LARGE, fehler=_ZU_GROSS
                )
        try:
            felder = parse_qs(roh.decode("utf-8"), max_num_fields=4)
        except (UnicodeDecodeError, ValueError):
            felder = {}
        token = (felder.get("token") or [""])[0]
        binding = approval_binding_by_id(repository, approval_id)
        if binding is None or not approval_token_matches(repository, approval_id, token):
            return freigabe_seite(request, status.HTTP_409_CONFLICT, fehler=_LINK_UNGUELTIG)
        kontext = freigabe_kontext(repository, approval_id, binding)
        try:
            consume_approval(repository, approval_id, token, binding, binding.decision)
        except NeuerEntwurfFehlt:
            # Die Pruefung sitzt in consume_approval (fuer alle Wege); der Link bleibt gueltig.
            return freigabe_seite(
                request,
                status.HTTP_409_CONFLICT,
                fehler=f"{_ENTWURF_FEHLT} Der Link bleibt gültig.",
            )
        except ApprovalError:
            return freigabe_seite(request, status.HTTP_409_CONFLICT, fehler=_LINK_UNGUELTIG)
        return freigabe_seite(request, status.HTTP_200_OK, erledigt=True, **kontext)

    @app.get("/freigabe/{approval_id}/anschreiben.pdf")
    def freigabe_anschreiben(
        approval_id: str,
        repository: Repository,
        t: Annotated[str, Query(min_length=20, max_length=300)],
    ) -> Response:
        """Das Anschreiben-PDF dieser Fassung — nur mit gueltigem Link-Token und
        nur, wenn die Bytes dem Beleg in der Datenbank entsprechen. Jeder
        Fehlschlag ist ein 404 ohne Einzelheiten."""
        binding = approval_binding_by_id(repository, approval_id)
        if (
            binding is None
            or binding.stage != "documents"
            or artifact_root is None
            or not approval_token_matches(repository, approval_id, t)
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        beleg = repository.document_artifact(
            binding.application_id, "anschreiben-pdf", binding.artifact_version
        )
        if beleg is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        try:
            wurzel = Path(artifact_root).resolve(strict=True)
            pfad = Path(beleg[0]).resolve(strict=True)
            pfad.relative_to(wurzel)
            inhalt = pfad.read_bytes()
        except (OSError, ValueError):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from None
        # Ausgeliefert werden genau die Bytes, deren Hash geprueft wurde. Der
        # Vergleich laeuft auf Bytes: ein beschaedigter Beleg ist ein 404, kein 500.
        if not compare_digest(
            sha256(inhalt).hexdigest().encode("ascii"), beleg[1].encode("utf-8")
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return Response(
            content=inhalt,
            media_type="application/pdf",
            headers={**_FREIGABE_KOPFZEILEN, "Content-Disposition": _PDF_ANZEIGE},
        )

    app.include_router(
        pult_router(
            open_repository,
            artifact_root=artifact_root,
            schluessel=pult_schluessel,
            durchsicht_aktiv=durchsicht_aktiv,
            pdf_kopfzeilen={**_FREIGABE_KOPFZEILEN, "Content-Disposition": _PDF_ANZEIGE},
            autonom=autonom,
            not_aus_umgebung=not_aus_umgebung,
            portal_auftraege=portal_auftraege,
            portal_meldungen=portal_meldungen,
        ),
        prefix="/api/pult",
    )
    app.include_router(
        eingang_router(open_repository, schluessel=eingang_schluessel),
        prefix="/api/eingang",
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
            }
        )
    return controls
