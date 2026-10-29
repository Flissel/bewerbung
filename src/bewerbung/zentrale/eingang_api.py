"""Eingangs-API der Zentrale (A1, Spec §5.3): was ein getrenntes Sales-System von der
Zentrale liest und ihr meldet, damit Antworten auf versendete Bewerbungen ankommen.

Zwei Routen unter `/api/eingang`, beide mit dem Schluessel im Kopf `X-Eingang-Key`
(`BEWERBUNG_EINGANG_KEY`; ein eigener Schluessel, nie der des Pults):

  GET  /warteliste   Vertrag v1: {stand, bewerbungen: [{application_id, firma, domains,
                     gesendet_am, an}], portal_absender: [...]}. `stand` ist jetzt (UTC,
                     ISO-8601); `an` ist beim Portal null; die am laengsten Wartenden
                     stehen vorn.
  POST /mails        {postfach, message_id, von, an, betreff, datum, text, kalender,
                     kandidaten}: 200 {"status": "angenommen"}, oder {"status": "bekannt"}
                     bei einer `message_id`, die schon da ist (Sales darf wiederholen).

`text` ist Pflicht und ein Text; hoechstens 20 000 Zeichen. Eine Mail ohne Textteil (etwa
eine reine Kalendereinladung) meldet Sales mit `""`; `null` oder ein fehlendes Feld ist
`eingabe_ungueltig`. `kalender` ist `{start, ende, organisator}` oder `null` (oder fehlt).

Jede Fehlerantwort ist JSON `{"detail": "<Code>"}`: 503 `misconfigured:
BEWERBUNG_EINGANG_KEY` (kein Schluessel konfiguriert: alles zu), 401 `unauthorized`
(fehlender oder falscher Schluessel), 413 `rumpf_zu_gross` (Rumpf ueber `MAX_RUMPF` Byte),
422 `eingabe_ungueltig` | `kandidaten_unbekannt` (keiner der Kandidaten wartet noch), 500
`fehler`. Nie steht darin ein Ausnahmetext, ein Pfad, ein Mailtext oder der Schluessel.

Reihenfolge: erst der Schluessel, dann der Rumpf. Bei 503 und 401 wird der Rumpf nicht
gelesen; danach wird er mit laufender Grenze gelesen (`Content-Length` fehlt bei chunked und
koennte luegen) und der Route wieder vorgelegt.

Der Router enthaelt nur Schluessel, Rumpfgrenze, Abbildung der Ausnahmen und Eingabemodell;
die Daten und ihre Pruefung liegen in `antworten`. Er erlaubt nur diese zwei Routen: keine
Entscheidung, keine Aktion nach aussen.
"""

import logging
from collections.abc import Callable, Coroutine, Iterator
from contextlib import aclosing
from datetime import datetime, timezone
from hmac import compare_digest
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive

from .antworten import PORTAL_ABSENDER, EingangFehler, mail_melden, warteliste
from .datenbank import ZentraleRepository

MAX_RUMPF = 256 * 1024

_SCHLUESSEL_KOPF = "x-eingang-key"
# Diese Codes der Meldung gehen als 422 hinaus; jeder andere waere ein Fehler im Code (500).
_MELDE_CODES = frozenset({"eingabe_ungueltig", "kandidaten_unbekannt"})
_LOG = logging.getLogger(__name__)


def _antwort(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


async def _rumpf_lesen(request: Request) -> bytes | None:
    """Der Rumpf, oder None, wenn er `MAX_RUMPF` Byte ueberschreitet (dann wird nicht
    weitergelesen)."""
    try:
        if int(request.headers.get("content-length", "0")) > MAX_RUMPF:
            return None
    except ValueError:
        pass  # Unlesbare Angabe: zaehlt nicht, mitgezaehlt wird trotzdem.
    teile: list[bytes] = []
    gelesen = 0
    async with aclosing(request.stream()) as strom:
        async for stueck in strom:
            gelesen += len(stueck)
            if gelesen > MAX_RUMPF:
                return None
            teile.append(stueck)
    return b"".join(teile)


def _rumpf_wiederholen(rumpf: bytes, receive: Receive) -> Receive:
    """Ein `receive`, das den gelesenen Rumpf noch einmal liefert; danach gilt das echte
    (es meldet das Ende der Verbindung)."""
    geliefert = False

    async def wiederholt() -> Message:
        nonlocal geliefert
        if not geliefert:
            geliefert = True
            return {"type": "http.request", "body": rumpf, "more_body": False}
        return await receive()

    return wiederholt


class _Mail(BaseModel):
    """Die Meldung einer Mail (Vertrag v1). Nur Typen und die Feldnamen: Laengen, Postfach,
    Datum, Kalender und Kandidaten prueft `mail_melden`."""

    model_config = ConfigDict(extra="forbid")

    postfach: str
    message_id: str
    von: str
    an: str
    betreff: str
    datum: str
    text: str
    kalender: dict[str, str] | None = None
    kandidaten: list[str]


def eingang_router(
    open_repository: Callable[[], Iterator[ZentraleRepository]], *, schluessel: str
) -> APIRouter:
    """Der Router fuer `/api/eingang`. `schluessel` leer heisst: jede Route 503."""
    erwartet = schluessel.encode("utf-8")

    class _EingangRoute(APIRoute):
        """Schluessel, Rumpfgrenze und Abbildung der Ausnahmen fuer jede Eingangsroute.
        Der Schluessel kommt vor allem anderen, auch vor dem Lesen des Rumpfs."""

        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handler = super().get_route_handler()

            def fehler(request: Request) -> Response:
                # Im except-Zweig aufrufen: Weder Text noch Pfad nach aussen; der
                # Stapel nur ins Protokoll (der Rumpf steht nie darin).
                _LOG.exception(
                    "Eingangs-Anfrage fehlgeschlagen: %s %s", request.method, self.path
                )
                return _antwort(500, "fehler")

            async def eingang_handler(request: Request) -> Response:
                if not erwartet:
                    return _antwort(503, "misconfigured: BEWERBUNG_EINGANG_KEY")
                gesendet = request.headers.get(_SCHLUESSEL_KOPF)
                # Bytes, nie str: compare_digest wirft bei Nicht-ASCII ein TypeError.
                # Der Kopf kommt Latin-1-dekodiert an; so sind es wieder die Bytes
                # der Leitung, und die konfigurierte Seite ist UTF-8 wie die Datei.
                if gesendet is None or not compare_digest(gesendet.encode("latin-1"), erwartet):
                    return _antwort(401, "unauthorized")
                try:
                    rumpf = await _rumpf_lesen(request)
                except ClientDisconnect:
                    # Die Gegenseite ist weg; die Antwort liest niemand mehr.
                    return _antwort(400, "abgebrochen")
                if rumpf is None:
                    return _antwort(413, "rumpf_zu_gross")
                vorgelegt = Request(request.scope, _rumpf_wiederholen(rumpf, request.receive))
                try:
                    return await handler(vorgelegt)
                except RequestValidationError:
                    return _antwort(422, "eingabe_ungueltig")
                except StarletteHTTPException:
                    raise
                except EingangFehler as ausnahme:
                    if ausnahme.code in _MELDE_CODES:
                        return _antwort(422, ausnahme.code)
                    return fehler(request)
                except Exception:
                    return fehler(request)

            return eingang_handler

    router = APIRouter(route_class=_EingangRoute)
    Repository = Annotated[ZentraleRepository, Depends(open_repository)]

    @router.get("/warteliste")
    def warteliste_lesen(repository: Repository) -> dict[str, object]:
        stand = datetime.now(timezone.utc).replace(microsecond=0)
        return {
            "stand": stand.isoformat(),
            "bewerbungen": [
                {
                    "application_id": wartend.application_id,
                    "firma": wartend.firma,
                    "domains": list(wartend.domains),
                    "gesendet_am": wartend.gesendet_am,
                    "an": wartend.an,
                }
                for wartend in warteliste(repository, jetzt=stand)
            ],
            "portal_absender": list(PORTAL_ABSENDER),
        }

    @router.post("/mails")
    def mail_melden_route(mail: _Mail, repository: Repository) -> dict[str, str]:
        return {"status": mail_melden(repository, **mail.model_dump())}

    return router
