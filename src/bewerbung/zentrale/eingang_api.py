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
Ein anderer Kalender (etwa `organisator: null`) lehnt die Mail nicht ab: Er wird verworfen
und vermerkt (`antworten.mail_melden`).

Jede Fehlerantwort ist JSON `{"detail": "<Code>"}`: 503 `misconfigured:
BEWERBUNG_EINGANG_KEY` (kein Schluessel konfiguriert: alles zu), 401 `unauthorized`
(fehlender oder falscher Schluessel), 413 `rumpf_zu_gross` (Rumpf ueber `MAX_RUMPF` Byte),
422 `eingabe_ungueltig` | `kandidaten_unbekannt` (keiner der Kandidaten wartet noch), 500
`fehler`. Nie steht darin ein Ausnahmetext, ein Pfad, ein Mailtext oder der Schluessel.
Jede 422 steht im Log mit ihrem Code und der `message_id` der Meldung (soweit der Rumpf eine
lesbare nennt), sonst mit nichts aus dem Rumpf.

Reihenfolge: erst der Schluessel, dann der Rumpf. Bei 503 und 401 wird der Rumpf nicht
gelesen; danach wird er mit laufender Grenze gelesen (`Content-Length` fehlt bei chunked und
koennte luegen) und der Route wieder vorgelegt. Das Lesen und Wiederholen ist `rumpf`, derselbe
Baustein wie im Agent-Dienst.

Der Router enthaelt nur Schluessel, Rumpfgrenze, Abbildung der Ausnahmen und Eingabemodell;
die Daten und ihre Pruefung liegen in `antworten`. Er erlaubt nur diese zwei Routen: keine
Entscheidung, keine Aktion nach aussen.
"""

import json
import logging
from collections.abc import Callable, Coroutine, Iterator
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

from .antworten import PORTAL_ABSENDER, EingangFehler, mail_melden, warteliste
from .datenbank import ZentraleRepository
from .rumpf import rumpf_lesen, rumpf_wiederholen

MAX_RUMPF = 256 * 1024
# So viele Zeichen der `message_id` einer abgelehnten Meldung stehen im Log.
MAX_LOG_ID = 200

_SCHLUESSEL_KOPF = "x-eingang-key"
# Diese Codes der Meldung gehen als 422 hinaus; jeder andere waere ein Fehler im Code (500).
_MELDE_CODES = frozenset({"eingabe_ungueltig", "kandidaten_unbekannt"})
_LOG = logging.getLogger(__name__)


def _antwort(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


def _message_id(rumpf: bytes) -> str | None:
    """Die `message_id` aus dem Rumpf einer Meldung, wenn der Rumpf JSON mit einer solchen ist;
    sonst None. Gekuerzt auf `MAX_LOG_ID` Zeichen. Nur diese Kennung: sonst nichts aus dem Rumpf."""
    try:
        daten = json.loads(rumpf)
    except (ValueError, RecursionError):
        return None
    kennung = daten.get("message_id") if isinstance(daten, dict) else None
    return kennung[:MAX_LOG_ID] if isinstance(kennung, str) else None


def _abgelehnt(code: str, rumpf: bytes) -> JSONResponse:
    """Die Antwort 422 `code`, und im Log steht, welche Meldung abgelehnt wurde: der Code und
    die `message_id`, nie Text, Absender, Betreff oder Schluessel. Die `message_id` kommt von
    aussen: %r haelt Umbrueche und Steuerzeichen aus dem Log."""
    _LOG.warning("Eingangs-Meldung abgelehnt: %s, message_id=%r", code, _message_id(rumpf))
    return _antwort(422, code)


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
    # Beliebiger Wert: Ein Kalender, der nicht dem Vertrag entspricht, verwirft `mail_melden`
    # (die Mail bleibt angenommen). Ein strenger Typ hier lehnte die ganze Mail ab.
    kalender: Any = None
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
                    rumpf = await rumpf_lesen(
                        request.scope, request.receive, hoechstens=MAX_RUMPF
                    )
                except ClientDisconnect:
                    # Die Gegenseite ist weg; die Antwort liest niemand mehr.
                    return _antwort(400, "abgebrochen")
                if rumpf is None:
                    return _antwort(413, "rumpf_zu_gross")
                vorgelegt = Request(request.scope, rumpf_wiederholen(rumpf, request.receive))
                try:
                    return await handler(vorgelegt)
                except RequestValidationError:
                    return _abgelehnt("eingabe_ungueltig", rumpf)
                except StarletteHTTPException:
                    raise
                except EingangFehler as ausnahme:
                    if ausnahme.code in _MELDE_CODES:
                        return _abgelehnt(ausnahme.code, rumpf)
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
