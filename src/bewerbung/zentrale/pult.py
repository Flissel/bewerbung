"""Pult-API der Zentrale: was die Freigabeseite "Bewerbungen" der sales-ui
(H1, Spec §4 Schritt 5/6, §5.3) von der Zentrale liest und entscheidet.

Alle Routen liegen unter `/api/pult` und tragen den Schluessel im Kopf
`X-Pult-Key`:

  GET  /bewerbungen?status=offen|entschieden      Karten bzw. Verlauf
  GET  /bewerbungen/{id}/anschreiben.pdf?fassung  das PDF der aktuellen Fassung
  POST /bewerbungen/{id}/freigeben                {fassung, bindung, von, versand_an?}
  POST /bewerbungen/{id}/nicht-bewerben           {fassung, bindung, von, grund?}
  POST /bewerbungen/{id}/feedback                 {fassung, von, kommentar?, text?}
  POST /bewerbungen/{id}/versandziel              {fassung, kanal, an?, von}
  POST /bewerbungen/{id}/antworten                {fassung, antworten: [{frage_id, antwort}], von}
  GET  /laeufe/aktuell                            der Hermes-Lauf und Hermes' Zustand
  POST /laeufe                                    {von}: neuer Lauf, 201 {"lauf": ...}
  POST /laeufe/{lauf_id}/abbrechen                {von}: 200 {"lauf": ...}
  GET  /not-aus                                   der Not-Aus (A2): {an, quelle, von, seit, grund}
  POST /not-aus                                   {an, von, grund?}: setzt oder loest ihn, 200 wie GET
  POST /bewerbungen/{id}/portal/fenster|beenden|antworten|ausgang|selbst|am-pc|nicht-bewerben
  GET  /bewerbungen/{id}/portal/bild.png?lauf=&v=  das Bild des Fensters (Portal-Abgabe)
  GET  /bewerbungen/{id}/portal/bewerbung.pdf?lauf=  die Unterlagen, die der Worker hochlaedt
  GET  /portal/fenster                            {lauf_id, application_id, zustand}: wer das Fenster belegt

`versand_an` ist das Versandziel, das die Karte zeigte (`versand.an`; beim Portal
`""`): Es wird mit der Freigabe bestaetigt und muss zum aktuellen Ziel passen,
sonst 409 `versandziel_geaendert` und nichts ist verbraucht. Fehlt es, wird nicht
bestaetigt (die heutige sales-ui kennt es nicht). `versandziel` setzt es neu,
solange ueber die Fassung nicht entschieden ist (sonst 409 `schon_entschieden`):
Antwort `{"status": "gesetzt", "versand": {kanal, an, warnung}}`.

`antworten` haelt Felix' Antworten auf die offenen Fragen der Pruefnotiz fest (1 bis 5
je Aufruf, alle oder keine): Antwort `{"status": "erfasst", "anzahl": n}`. Die Karte
zeigt Notiz und Antworten (`pruefnotiz`). Die Laeufe liest und startet das Pult hier,
ausgefuehrt werden sie von Hermes (`laeufe`).

Der Not-Aus (`not_aus`) haelt den autonomen Versand und jedes `send.approve` an, solange er an
ist. `POST /not-aus` schreibt immer einen Eintrag des Pults (`an` muss ein JSON-bool sein,
`von` wie bei den anderen Routen, `grund` hoechstens eine Zeile). Die Antwort zeigt den Not-Aus,
der danach gilt: Steht `BEWERBUNG_NOT_AUS` in bot.env (`not_aus_umgebung`), bleibt er an
(`quelle: "bot.env"`), auch wenn das Pult ihn loest. `autonom` (BEWERBUNG_AUTONOM=an) schaltet
den Autonomie-Stand auf den Karten ein (`PultKarte.autonom`).

Jede Fehlerantwort ist JSON `{"detail": "<Code>"}` (Vertrag des Marketing-Pults,
dessen Client die sales-ui weiterverwendet): 401 `unauthorized`, 503
`misconfigured: BEWERBUNG_PULT_KEY` (kein Schluessel konfiguriert: alles zu), 404
`unbekannt` (nur auf Routen mit Kennung; bei `antworten` `bewerbung_unbekannt`) | `lauf_unbekannt`,
409 `fassung_veraltet` | `schon_entschieden` | `wartet_auf_durchsicht` | `nicht_offen` |
`versandziel_geaendert` | `lauf_laeuft` | `lauf_nicht_offen`, 422 `eingabe_ungueltig` |
`frage_unbekannt` | `antwort_ungueltig`, 500 `fehler`. Nie steht darin ein Ausnahmetext, ein
Pfad, ein Token oder der Schluessel.

Portal-Routen (Portal-Abgabe Teil 1): Felix sendet im Fenster selbst; `fenster` ist die
Freigabe dafuer, gebunden an Fassung, Lauf und Feldtabelle (Hash), und schreibt den Befehl
`oeffnen` ins Auftragsverzeichnis des Workers (`portal_auftraege`; None heisst Portal aus,
`fenster` und `beenden` antworten 409 `portal_aus`). `beenden` schreibt den Befehl `beenden`; kam
das Fenster noch nicht (`fenster_angefragt`), geht der Lauf gleich zurueck (R45): auf `bereit`,
im Selbst-Modus auf `selbst_bewerben` (`rueckfall`; ebenso `ausgang` `nicht_raus`).
Selbst-Fenster: `fenster-selbst` oeffnet aus `selbst_bewerben` das Fenster ohne Feldtabelle
(Befehl `selbst_oeffnen`, nur wenn der Bot das Formular nicht fand, sonst 409
`kein_selbst_fenster`); `fuellen` (Befehl `fuellen`) gilt nur im Selbst-Fenster in der Phase
`seite` (409 `fuellen_laeuft` | `schon_gefuellt`); `selbst` vermerkt den Grund `felix`.
Liegt fuer den Lauf eine Meldung des Workers, die der Tick noch nicht verarbeitet hat, antworten
`fenster` und `fenster-selbst` 409 `zustand_veraltet`, geprueft vor und nach dem Uebergang, und
`fuellen` ebenso, geprueft vor dem Setzen der Phase (R61, R69; das Pult liest dafuer nur die
Dateinamen in `portal_meldungen`, ihre Unsichtbarkeit warnt einmal je Ursache).
Zusaetzliche Codes: 409 `portal_aus` |
`not_aus` | `fenster_belegt` | `feldtabelle_veraltet` | `zustand_veraltet` | `kein_selbst_fenster` |
`fuellen_laeuft` | `schon_gefuellt`, 503
`befehl_nicht_geschrieben`.

Der Router enthaelt nur Schluessel, Abbildung der Ausnahmen und Eingabemodelle;
die Daten kommen aus `pult_daten`, das Entscheiden aus `freigaben`.
"""

import logging
from collections.abc import Callable, Coroutine, Iterator, Mapping
from datetime import datetime, timezone
from hmac import compare_digest
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool
from starlette.exceptions import HTTPException as StarletteHTTPException

from bewerbung.portal.protokoll import (
    BILD_MAX,
    LAUF_ID,
    BefehlV1,
    befehl_schreiben,
    meldungen_stand,
)

from .datenbank import ZentraleRepository
from .freigaben import (
    ApprovalError,
    PultAblehnung,
    _lebendige_freigabe,
    entscheiden_ohne_token,
    versand_ablehnen_ohne_token,
)
from .laeufe import LaufFehler, lauf_abbrechen, lauf_anfordern
from .modelle import CommandRecord
from .not_aus import not_aus_lesen, not_aus_setzen
from .pruefnotiz import MAX_FRAGEN, AntwortFehler, antworten_erfassen
from .modelle import ApplicationStatus
from .portal_laeufe import (
    ENDZUSTAENDE,
    PortalLauf,
    PortalLaufFehler,
    aktualisieren,
    befehl_nummer,
    feldtabelle_sha256,
    lauf_lesen,
    rueckfall,
    selbst_fenster_erlaubt,
    uebergang,
)
from .portal_weg import abgeschickt_verbuchen
from .pult_daten import (
    _VON,
    AKTEUR_PRAEFIX,
    MAX_ENTSCHIEDEN,
    _optionaler_text,
    entschiedene_bewerbungen,
    feedback_erfassen,
    fenster_belegt_von,
    lauf_darstellung,
    lauf_uebersicht_darstellung,
    offene_bewerbungen,
    portal_karten,
    versand_darstellung,
    versandziel_im_pult_setzen,
)
from .zustellung import UnterlageFehlt, UnterlageNichtErreichbar, _anschreiben

ENTSCHEIDUNG_GRUND = "entscheidung.grund"
MAX_GRUND = 500
# Laenger als jede Adresse (RFC 5321: 254); alles darueber ist ohnehin kein Ziel.
MAX_ADRESSE = 254
# SQLite-INTEGER-sicher und weit ueber jeder echten Fassung: eine Zahl darueber
# waere beim Binden ein OverflowError (500) statt eines Eingabefehlers.
_MAX_FASSUNG = 2**31 - 1
_SCHLUESSEL_KOPF = "x-pult-key"
# Welche Antwort zu welchem Fehler gehoert; ein anderer Code ist ein Fehler im Code (500).
_LAUF_STATUS = {"lauf_laeuft": 409, "lauf_unbekannt": 404, "lauf_nicht_offen": 409}
_MAX_ANTWORT = 500
_PORTAL_PDF = "Felix_Baumann_Bewerbung.pdf"
_LOG = logging.getLogger(__name__)


def _antwort(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


def _von_pruefen(wert: str) -> str:
    if _VON.fullmatch(wert) is None:
        raise ValueError("von")
    return wert


def _grund_pruefen(wert: str | None) -> str | None:
    return _optionaler_text(wert, "grund", MAX_GRUND)


def _lauf_id_pruefen(wert: str) -> str:
    if LAUF_ID.fullmatch(wert) is None:
        raise ValueError("lauf_id")
    return wert


_LaufId = Annotated[str, AfterValidator(_lauf_id_pruefen)]
_Fassung = Annotated[int, Field(strict=True, ge=0, le=_MAX_FASSUNG)]
_Von = Annotated[str, AfterValidator(_von_pruefen)]


class _Entscheidung(BaseModel):
    """Freigeben, gebunden an die Fassung und Bindung, die das Pult gezeigt hat."""

    model_config = ConfigDict(extra="forbid")

    fassung: _Fassung
    bindung: str = Field(max_length=128)
    von: _Von


class _Freigabe(_Entscheidung):
    """Freigeben samt Versandziel, das die Karte zeigte (`versand.an`, beim Portal
    `""`). Fehlt es, wird nur freigegeben, nicht bestaetigt. Den Vergleich mit dem
    aktuellen Ziel macht `entscheiden_ohne_token`."""

    versand_an: str | None = Field(default=None, max_length=MAX_ADRESSE)


class _Ablehnung(_Entscheidung):
    grund: Annotated[str | None, AfterValidator(_grund_pruefen)] = None


class _Feedback(BaseModel):
    """Grenzen und "mindestens eines von beiden" prueft `feedback_erfassen`."""

    model_config = ConfigDict(extra="forbid")

    fassung: _Fassung
    von: _Von
    kommentar: str | None = None
    text: str | None = None


class _Versandziel(BaseModel):
    """Das neue Ziel einer Fassung. Welche Kombination aus Kanal und Adresse gilt,
    prueft `versandziel_im_pult_setzen`."""

    model_config = ConfigDict(extra="forbid")

    fassung: _Fassung
    kanal: Literal["email", "portal"]
    an: str | None = Field(default=None, max_length=MAX_ADRESSE)
    von: _Von


class _Lauf(BaseModel):
    """Neuer Lauf und Abbrechen: nur wer es tut. Das Ziel (Vorgabe 5) gibt es noch
    nicht als Eingabe."""

    model_config = ConfigDict(extra="forbid")

    von: _Von


class _NotAus(BaseModel):
    """Den Not-Aus setzen (`an`) oder loesen. `an` muss ein echtes JSON-bool sein (`StrictBool`):
    Ein Text wie `"false"` oder eine Zahl wuerde sonst still als Setzen oder Loesen gelten
    (und `not_aus_setzen` wirft bei einem Nicht-bool einen TypeError, der ein 500 waere). Ob `von`
    und `grund` taugen (`grund`: hoechstens eine Zeile mit `not_aus.MAX_GRUND` Zeichen), prueft
    `not_aus_setzen`; sein ValueError ist hier ein 422."""

    model_config = ConfigDict(extra="forbid")

    an: StrictBool
    von: _Von
    grund: str | None = None


class _Antwort(BaseModel):
    """Eine Antwort auf eine Frage der Pruefnotiz. Ob die Frage existiert und die
    Antwort taugt, prueft `antworten_erfassen`."""

    model_config = ConfigDict(extra="forbid")

    frage_id: str
    antwort: str


class _Antworten(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fassung: _Fassung
    antworten: Annotated[list[_Antwort], Field(min_length=1, max_length=MAX_FRAGEN)]
    von: _Von


class _PortalLauf(BaseModel):
    """Portal-Routen ohne weitere Angaben: welcher Lauf, wer."""

    model_config = ConfigDict(extra="forbid")

    lauf_id: _LaufId
    von: _Von


class _PortalFenster(_PortalLauf):
    fassung: _Fassung
    feldtabelle_sha256: str = Field(max_length=128)


class _PortalFensterSelbst(_PortalLauf):
    fassung: _Fassung


class _PortalAntwort(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frage_id: str = Field(min_length=1, max_length=40)
    antwort: str = Field(min_length=1, max_length=_MAX_ANTWORT)


class _PortalAntworten(_PortalLauf):
    antworten: Annotated[list[_PortalAntwort], Field(min_length=1, max_length=20)]


class _PortalAusgang(_PortalLauf):
    ausgang: Literal["raus", "nicht_raus"]


class _PortalAmPc(_PortalLauf):
    am_pc: StrictBool


class _PortalAblehnung(_PortalLauf):
    fassung: _Fassung
    grund: Annotated[str | None, AfterValidator(_grund_pruefen)] = None


class _Verweigert(Exception):
    """Eine Portal-Route lehnt mit einem festen Code und Status ab."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def pult_router(
    open_repository: Callable[[], Iterator[ZentraleRepository]],
    *,
    artifact_root: Path | None,
    schluessel: str,
    durchsicht_aktiv: bool,
    pdf_kopfzeilen: Mapping[str, str],
    autonom: bool = False,
    not_aus_umgebung: bool = False,
    portal_auftraege: Path | None = None,
    portal_meldungen: Path | None = None,
) -> APIRouter:
    """Der Router fuer `/api/pult`. `schluessel` leer heisst: jede Route 503.
    `durchsicht_aktiv` geht an die Karten und an die Entscheidung, damit beide
    dieselbe Sperre zeigen. `pdf_kopfzeilen` sind die Kopfzeilen des PDFs.
    `autonom` (BEWERBUNG_AUTONOM=an) zeigt den Autonomie-Stand auf den Karten,
    `not_aus_umgebung` (BEWERBUNG_NOT_AUS=1 in bot.env) haelt den Not-Aus an, den das
    Pult nicht loesen kann; beide kommen aus denselben Funktionen wie beim Tick.
    `portal_auftraege` (BEWERBUNG_PORTAL=an) ist das Verzeichnis, in das das Pult Befehle fuer
    den Portal-Worker schreibt; None heisst Portal aus. Mit ihm ist `portal_meldungen` Pflicht
    (nur gelesen, nur Dateinamen): `fenster` antwortet 409 `zustand_veraltet`, solange eine
    Meldung des Laufs unverarbeitet liegt (R61)."""
    if portal_auftraege is not None and portal_meldungen is None:
        raise ValueError("portal_meldungen fehlt: ohne sie gibt das Pult kein Fenster frei (R61)")
    erwartet = schluessel.encode("utf-8")
    meldungen_gewarnt: set[str] = set()  # Ursachen, die schon einmal gewarnt haben (R69)

    class _PultRoute(APIRoute):
        """Schluessel und Abbildung der Ausnahmen fuer jede Pult-Route. Der
        Schluessel kommt vor allem anderen, auch vor dem Lesen des Rumpfs."""

        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handler = super().get_route_handler()
            # 404 `unbekannt` heisst "diese Bewerbung gibt es nicht" und gibt es nur
            # auf Routen mit Kennung; sonst ist ein KeyError ein Fehler im Code (500).
            mit_kennung = "{application_id}" in self.path

            def fehler(request: Request) -> Response:
                # Im except-Zweig aufrufen: Weder Text noch Pfad nach aussen; der
                # Stapel nur ins Protokoll.
                _LOG.exception("Pult-Anfrage fehlgeschlagen: %s %s", request.method, self.path)
                return _antwort(500, "fehler")

            async def pult_handler(request: Request) -> Response:
                if not erwartet:
                    return _antwort(503, "misconfigured: BEWERBUNG_PULT_KEY")
                gesendet = request.headers.get(_SCHLUESSEL_KOPF)
                # Bytes, nie str: compare_digest wirft bei Nicht-ASCII ein TypeError.
                # Der Kopf kommt Latin-1-dekodiert an; so sind es wieder die Bytes
                # der Leitung, und die konfigurierte Seite ist UTF-8 wie die Datei.
                if gesendet is None or not compare_digest(gesendet.encode("latin-1"), erwartet):
                    return _antwort(401, "unauthorized")
                try:
                    return await handler(request)
                except RequestValidationError:
                    return _antwort(422, "eingabe_ungueltig")
                except StarletteHTTPException:
                    raise
                except PultAblehnung as ablehnung:
                    return _antwort(409, ablehnung.grund)
                except _Verweigert as verweigert:
                    return _antwort(verweigert.status, verweigert.code)
                except PortalLaufFehler as ausnahme:
                    if ausnahme.grund == "unbekannt":
                        return _antwort(404, "unbekannt")
                    return _antwort(409, "zustand_veraltet")
                # Vor ValueError: AntwortFehler ist ein ValueError, hat aber einen eigenen Code.
                except AntwortFehler as ausnahme:
                    veraltet = ausnahme.code == "fassung_veraltet"
                    return _antwort(409 if veraltet else 422, ausnahme.code)
                except LaufFehler as ausnahme:
                    status = _LAUF_STATUS.get(ausnahme.code)
                    return fehler(request) if status is None else _antwort(status, ausnahme.code)
                except KeyError:
                    return _antwort(404, "unbekannt") if mit_kennung else fehler(request)
                except ApprovalError:
                    # Eingaben sind hier typisiert; ein anderer ApprovalError heisst:
                    # die Freigabe liess sich nicht (mehr) verbrauchen.
                    return _antwort(409, "nicht_offen")
                except ValueError:
                    return _antwort(422, "eingabe_ungueltig")
                except Exception:
                    return fehler(request)

            return pult_handler

    router = APIRouter(route_class=_PultRoute)
    Repository = Annotated[ZentraleRepository, Depends(open_repository)]

    @router.get("/bewerbungen")
    def bewerbungen(
        repository: Repository,
        art: Annotated[Literal["offen", "entschieden"], Query(alias="status")] = "offen",
    ) -> dict[str, list[dict[str, object]]]:
        if art == "offen":
            karten = [
                *offene_bewerbungen(
                    repository,
                    artifact_root=artifact_root,
                    durchsicht_aktiv=durchsicht_aktiv,
                    autonom=autonom,
                ),
                *portal_karten(
                    repository, artifact_root=artifact_root, jetzt=datetime.now(timezone.utc)
                ),
            ]
            karten.sort(key=lambda karte: karte.seit)
            eintraege = [karte.als_dict() for karte in karten]
        else:
            eintraege = [
                verlauf.als_dict()
                for verlauf in entschiedene_bewerbungen(repository, grenze=MAX_ENTSCHIEDEN)
            ]
        return {"bewerbungen": eintraege}

    @router.get("/bewerbungen/{application_id}/anschreiben.pdf")
    def anschreiben_pdf(
        application_id: str,
        fassung: Annotated[int, Query(ge=0, le=_MAX_FASSUNG)],
        repository: Repository,
    ) -> Response:
        bewerbung = repository.get_application(application_id)
        if bewerbung is None or artifact_root is None:
            return _antwort(404, "unbekannt")
        if fassung != bewerbung.artifact_version:
            raise PultAblehnung("fassung_veraltet")
        try:
            # Ausgeliefert werden genau die Bytes, deren Hash zum Beleg passt.
            pdf = _anschreiben(
                repository, application_id, fassung, Path(artifact_root).resolve(strict=True)
            )
        except (UnterlageFehlt, UnterlageNichtErreichbar, OSError, ValueError) as fehler:
            # Nur die Art des Fehlers: Pfade und Texte gehoeren nicht ins Protokoll.
            _LOG.warning(
                "Pult: Anschreiben-PDF von %s Fassung %d nicht lieferbar (%s)",
                application_id,
                fassung,
                type(fehler).__name__,
            )
            return _antwort(404, "unbekannt")
        return Response(
            content=pdf.inhalt, media_type="application/pdf", headers=dict(pdf_kopfzeilen)
        )

    @router.post("/bewerbungen/{application_id}/freigeben")
    def freigeben(
        application_id: str, anfrage: _Freigabe, repository: Repository
    ) -> dict[str, str]:
        befehl = entscheiden_ohne_token(
            repository,
            application_id,
            entscheidung="approve",
            artifact_version=anfrage.fassung,
            binding_sha256=anfrage.bindung,
            actor=f"{AKTEUR_PRAEFIX}{anfrage.von}",
            durchsicht_aktiv=durchsicht_aktiv,
            versand_an=anfrage.versand_an,
        )
        return {"status": "freigegeben", "kommando": befehl.command_id}

    @router.post("/bewerbungen/{application_id}/nicht-bewerben")
    def nicht_bewerben(
        application_id: str, anfrage: _Ablehnung, repository: Repository
    ) -> dict[str, str]:
        befehl = entscheiden_ohne_token(
            repository,
            application_id,
            entscheidung="reject",
            artifact_version=anfrage.fassung,
            binding_sha256=anfrage.bindung,
            actor=f"{AKTEUR_PRAEFIX}{anfrage.von}",
            durchsicht_aktiv=durchsicht_aktiv,
        )
        if anfrage.grund is not None:
            _grund_festhalten(repository, befehl, anfrage.fassung, anfrage.grund, anfrage.von)
        return {"status": "abgelehnt", "kommando": befehl.command_id}

    @router.post("/bewerbungen/{application_id}/feedback")
    def feedback(
        application_id: str, anfrage: _Feedback, repository: Repository
    ) -> dict[str, str]:
        feedback_erfassen(
            repository,
            application_id,
            fassung=anfrage.fassung,
            kommentar=anfrage.kommentar,
            text=anfrage.text,
            von=anfrage.von,
        )
        return {"status": "erfasst"}

    @router.post("/bewerbungen/{application_id}/versandziel")
    def versandziel(
        application_id: str, anfrage: _Versandziel, repository: Repository
    ) -> dict[str, object]:
        ziel = versandziel_im_pult_setzen(
            repository,
            application_id,
            fassung=anfrage.fassung,
            kanal=anfrage.kanal,
            an=anfrage.an,
            von=anfrage.von,
        )
        return {"status": "gesetzt", "versand": versand_darstellung(ziel)}

    @router.post("/bewerbungen/{application_id}/antworten", response_model=None)
    def antworten(application_id: str, anfrage: _Antworten, repository: Repository) -> Response:
        try:
            anzahl = antworten_erfassen(
                repository,
                application_id,
                fassung=anfrage.fassung,
                antworten=[(eintrag.frage_id, eintrag.antwort) for eintrag in anfrage.antworten],
                von=anfrage.von,
            )
        except KeyError:
            # Wie bei den anderen Routen mit Kennung, aber mit dem Code, den die Seite kennt.
            return _antwort(404, "bewerbung_unbekannt")
        return JSONResponse({"status": "erfasst", "anzahl": anzahl})

    # --- Portal-Abgabe ---------------------------------------------------------------

    def lauf_der_bewerbung(
        repository: ZentraleRepository, application_id: str, lauf_id: str
    ) -> PortalLauf:
        """Der Lauf, wenn er zu dieser Bewerbung gehoert; sonst KeyError (404 `unbekannt`)."""
        lauf = lauf_lesen(repository, lauf_id)
        if lauf is None or lauf.application_id != application_id:
            raise KeyError(lauf_id)
        return lauf

    def befehl_ablegen(
        repository: ZentraleRepository,
        lauf: PortalLauf,
        *,
        art: Literal["oeffnen", "beenden", "selbst_oeffnen", "fuellen"],
        hash_hex: str | None,
        antworten_: dict[str, str],
    ) -> None:
        """Nummer aus der Datenbank, dann die Datei. OSError heisst: nicht geschrieben."""
        assert portal_auftraege is not None
        nummer = befehl_nummer(repository, lauf.lauf_id)
        befehl_schreiben(
            portal_auftraege,
            BefehlV1(
                schema_version="1",
                lauf_id=lauf.lauf_id,
                nr=nummer,
                art=art,
                feldtabelle_sha256=hash_hex,
                antworten=antworten_,
            ),
        )

    def meldungen_unverarbeitet(lauf: PortalLauf) -> bool:
        """Liegt eine Meldung des Workers, die der Tick noch nicht verarbeitet hat (R61)? Etwa
        das unklare Ende einer Sitzung mit gemeldeter Marke: Ein neues `oeffnen` liesse den
        Worker die Marke loeschen und neu fuellen, bevor der Lauf `unklar` wird. Nur Dateinamen;
        im Zweifel ja (`meldungen_stand`, fail closed). Sieht das Pult die Meldungen nicht, warnt
        es einmal je Ursache, danach nur Debug (R69)."""
        assert portal_meldungen is not None
        stand: str
        try:
            stand = meldungen_stand(portal_meldungen, lauf.lauf_id, lauf.letzte_meldung)
        except ValueError:
            stand = "lauf_id_ungueltig"
        if stand == "keine":
            return False
        if stand == "neue":
            _LOG.info("Pult: Fenster fuer Lauf %s verweigert, Meldungen des Workers liegen noch "
                      "unverarbeitet", lauf.lauf_id)
        elif stand not in meldungen_gewarnt:
            meldungen_gewarnt.add(stand)
            _LOG.warning("Pult: Meldungen des Workers nicht sichtbar (%s), kein Fenster bis das "
                         "Meldungsverzeichnis stimmt", stand)
        else:
            _LOG.debug("Pult: Meldungen des Workers nicht sichtbar (%s), Lauf %s", stand,
                       lauf.lauf_id)
        return True

    @router.post("/bewerbungen/{application_id}/portal/fenster")
    def portal_fenster(
        application_id: str, anfrage: _PortalFenster, repository: Repository
    ) -> dict[str, str]:
        if portal_auftraege is None:
            raise _Verweigert(409, "portal_aus")
        if not_aus_lesen(repository, umgebung=not_aus_umgebung).an:
            raise _Verweigert(409, "not_aus")
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        lauf = lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        if anfrage.fassung != bewerbung.artifact_version or lauf.artifact_version != anfrage.fassung:
            raise _Verweigert(409, "fassung_veraltet")
        if bewerbung.status is not ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE:
            raise _Verweigert(409, "zustand_veraltet")
        if lauf.zustand != "bereit":
            raise _Verweigert(409, "zustand_veraltet")
        if meldungen_unverarbeitet(lauf):
            raise _Verweigert(409, "zustand_veraltet")
        if fenster_belegt_von(repository, ausser_lauf=lauf.lauf_id) is not None:
            raise _Verweigert(409, "fenster_belegt")
        aktuell = feldtabelle_sha256(lauf.feldtabelle, lauf.antworten)
        if not compare_digest(anfrage.feldtabelle_sha256.encode(), aktuell.encode()):
            raise _Verweigert(409, "feldtabelle_veraltet")
        akteur = f"{AKTEUR_PRAEFIX}{anfrage.von}"
        lauf = uebergang(
            repository,
            lauf.lauf_id,
            von="bereit",
            nach="fenster_angefragt",
            akteur=akteur,
            jetzt=datetime.now(timezone.utc),
            art="fenster_freigabe",
            freigabe_von=akteur,
            fehler=None,
            status_code=None,
        )
        gebunden = feldtabelle_sha256(lauf.feldtabelle, lauf.antworten)

        def zurueck(fehler: str) -> None:
            uebergang(
                repository,
                lauf.lauf_id,
                von="fenster_angefragt",
                nach="bereit",
                akteur=akteur,
                jetzt=datetime.now(timezone.utc),
                art="fenster_zurueck",
                fehler=fehler,
            )

        if gebunden != aktuell:
            # Zwischen Pruefung und Uebergang wurde geantwortet: die Freigabe galt der alten Tabelle.
            zurueck("feldtabelle_veraltet")
            raise _Verweigert(409, "feldtabelle_veraltet")
        if fenster_belegt_von(repository, ausser_lauf=lauf.lauf_id) is not None:
            # Ein zweiter Lauf hat das Fenster zwischen Pruefung und Uebergang belegt (§13 Nr. 6).
            zurueck("fenster_belegt")
            raise _Verweigert(409, "fenster_belegt")
        if meldungen_unverarbeitet(lauf):
            # Der Worker hat zwischen Pruefung und Uebergang gemeldet (R69): kein `oeffnen`.
            zurueck("zustand_veraltet")
            raise _Verweigert(409, "zustand_veraltet")
        try:
            befehl_ablegen(
                repository,
                lauf,
                art="oeffnen",
                hash_hex=gebunden,
                antworten_=dict(lauf.antworten),
            )
        except Exception as fehler:  # noqa: BLE001 - jede Ursache heisst: kein Befehl, Lauf zurueck
            _LOG.warning(
                "Pult: Befehl oeffnen fuer Lauf %s nicht geschrieben (%s)",
                lauf.lauf_id,
                type(fehler).__name__,
            )
            zurueck("befehl_nicht_geschrieben")
            raise _Verweigert(503, "befehl_nicht_geschrieben") from None
        _LOG.info("Pult: Fenster fuer Lauf %s angefragt", lauf.lauf_id)
        return {"status": "angefragt"}

    @router.post("/bewerbungen/{application_id}/portal/fenster-selbst")
    def portal_fenster_selbst(
        application_id: str, anfrage: _PortalFensterSelbst, repository: Repository
    ) -> dict[str, str]:
        if portal_auftraege is None:
            raise _Verweigert(409, "portal_aus")
        if not_aus_lesen(repository, umgebung=not_aus_umgebung).an:
            raise _Verweigert(409, "not_aus")
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        lauf = lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        if anfrage.fassung != bewerbung.artifact_version or lauf.artifact_version != anfrage.fassung:
            raise _Verweigert(409, "fassung_veraltet")
        if bewerbung.status is not ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE:
            raise _Verweigert(409, "zustand_veraltet")
        if lauf.zustand != "selbst_bewerben":
            raise _Verweigert(409, "zustand_veraltet")
        if not selbst_fenster_erlaubt(lauf):
            # Nur wo der Bot das Formular nicht fand (etwa ein CAPTCHA davor) hilft ein Fenster.
            raise _Verweigert(409, "kein_selbst_fenster")
        if meldungen_unverarbeitet(lauf):
            raise _Verweigert(409, "zustand_veraltet")
        if fenster_belegt_von(repository, ausser_lauf=lauf.lauf_id) is not None:
            raise _Verweigert(409, "fenster_belegt")
        akteur = f"{AKTEUR_PRAEFIX}{anfrage.von}"
        lauf = uebergang(
            repository,
            lauf.lauf_id,
            von="selbst_bewerben",
            nach="fenster_angefragt",
            akteur=akteur,
            jetzt=datetime.now(timezone.utc),
            art="fenster_freigabe_selbst",
            freigabe_von=akteur,
            modus="selbst",
            fehler=None,
            status_code=None,
        )

        def zurueck(fehler: str) -> None:
            uebergang(
                repository,
                lauf.lauf_id,
                von="fenster_angefragt",
                nach="selbst_bewerben",
                akteur=akteur,
                jetzt=datetime.now(timezone.utc),
                art="fenster_zurueck",
                fehler=fehler,
            )

        if fenster_belegt_von(repository, ausser_lauf=lauf.lauf_id) is not None:
            zurueck("fenster_belegt")
            raise _Verweigert(409, "fenster_belegt")
        if meldungen_unverarbeitet(lauf):
            zurueck("zustand_veraltet")
            raise _Verweigert(409, "zustand_veraltet")
        try:
            befehl_ablegen(
                repository,
                lauf,
                art="selbst_oeffnen",
                hash_hex=None,
                antworten_=dict(lauf.antworten),
            )
        except Exception as fehler:  # noqa: BLE001 - jede Ursache heisst: kein Befehl, Lauf zurueck
            _LOG.warning(
                "Pult: Befehl selbst_oeffnen fuer Lauf %s nicht geschrieben (%s)",
                lauf.lauf_id,
                type(fehler).__name__,
            )
            zurueck("befehl_nicht_geschrieben")
            raise _Verweigert(503, "befehl_nicht_geschrieben") from None
        _LOG.info("Pult: Selbst-Fenster fuer Lauf %s angefragt", lauf.lauf_id)
        return {"status": "angefragt"}

    @router.post("/bewerbungen/{application_id}/portal/fuellen")
    def portal_fuellen(
        application_id: str, anfrage: _PortalLauf, repository: Repository
    ) -> dict[str, str]:
        if portal_auftraege is None:
            raise _Verweigert(409, "portal_aus")
        if not_aus_lesen(repository, umgebung=not_aus_umgebung).an:
            raise _Verweigert(409, "not_aus")
        lauf = lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        if lauf.zustand != "im_fenster" or lauf.modus != "selbst":
            raise _Verweigert(409, "zustand_veraltet")
        if lauf.fenster_phase == "fuellt":
            raise _Verweigert(409, "fuellen_laeuft")
        if lauf.fenster_phase == "gefuellt":
            raise _Verweigert(409, "schon_gefuellt")
        if lauf.fenster_phase != "seite":
            raise _Verweigert(409, "zustand_veraltet")
        if meldungen_unverarbeitet(lauf):
            raise _Verweigert(409, "zustand_veraltet")
        akteur = f"{AKTEUR_PRAEFIX}{anfrage.von}"
        lauf = aktualisieren(
            repository,
            lauf.lauf_id,
            zustand="im_fenster",
            akteur=akteur,
            jetzt=datetime.now(timezone.utc),
            art="fuellen_angefragt",
            fenster_phase="fuellt",
            fuell_fehler=None,
        )
        try:
            # Der Worker fuellt mit den Antworten dieses Befehls, wie bei `fenster-selbst`.
            befehl_ablegen(
                repository, lauf, art="fuellen", hash_hex=None, antworten_=dict(lauf.antworten)
            )
        except Exception as fehler:  # noqa: BLE001 - jede Ursache heisst: kein Befehl
            _LOG.warning(
                "Pult: Befehl fuellen fuer Lauf %s nicht geschrieben (%s)",
                lauf.lauf_id,
                type(fehler).__name__,
            )
            aktualisieren(
                repository,
                lauf.lauf_id,
                zustand="im_fenster",
                akteur=akteur,
                jetzt=datetime.now(timezone.utc),
                art="fuellen_zurueck",
                fenster_phase="seite",
                fuell_fehler="befehl_nicht_geschrieben",
            )
            raise _Verweigert(503, "befehl_nicht_geschrieben") from None
        _LOG.info("Pult: Fuellen fuer Lauf %s angefragt", lauf.lauf_id)
        return {"status": "angefragt"}

    @router.post("/bewerbungen/{application_id}/portal/beenden")
    def portal_beenden(
        application_id: str, anfrage: _PortalLauf, repository: Repository
    ) -> dict[str, str]:
        if portal_auftraege is None:
            raise _Verweigert(409, "portal_aus")
        lauf = lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        if lauf.zustand not in ("fenster_angefragt", "im_fenster"):
            raise _Verweigert(409, "zustand_veraltet")
        try:
            befehl_ablegen(repository, lauf, art="beenden", hash_hex=None, antworten_={})
        except OSError:
            _LOG.warning("Pult: Befehl beenden fuer Lauf %s nicht geschrieben", lauf.lauf_id)
            raise _Verweigert(503, "befehl_nicht_geschrieben") from None
        if lauf.zustand == "fenster_angefragt":
            # Das Fenster kam (noch) nicht: gleich zurueck (`bereit`, im Selbst-Modus
            # `selbst_bewerben`), sonst hinge der Lauf, wenn der Worker nie antwortet. Spaete
            # Meldungen wirkt der Tick (R45).
            try:
                uebergang(
                    repository,
                    lauf.lauf_id,
                    von="fenster_angefragt",
                    nach=rueckfall(lauf),
                    akteur=f"{AKTEUR_PRAEFIX}{anfrage.von}",
                    jetzt=datetime.now(timezone.utc),
                    art="fenster_beendet",
                )
            except PortalLaufFehler:
                pass  # inzwischen meldete der Worker (etwa `im_fenster`): der Befehl genuegt
        return {"status": "beendet"}

    @router.post("/bewerbungen/{application_id}/portal/antworten")
    def portal_antworten(
        application_id: str, anfrage: _PortalAntworten, repository: Repository
    ) -> dict[str, object]:
        lauf = lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        if lauf.zustand not in ("frage_offen", "bereit"):
            raise _Verweigert(409, "zustand_veraltet")
        fragen = {frage.frage_id: frage for frage in lauf.fragen}
        neu: dict[str, str] = {}
        for eintrag in anfrage.antworten:
            frage = fragen.get(eintrag.frage_id)
            if frage is None:
                raise _Verweigert(422, "frage_unbekannt")
            if frage.optionen and eintrag.antwort not in frage.optionen:
                raise _Verweigert(422, "antwort_ungueltig")
            neu[eintrag.frage_id] = eintrag.antwort
        gesamt = {**lauf.antworten, **neu}
        offen = sum(1 for frage_id in fragen if frage_id not in gesamt)
        akteur = f"{AKTEUR_PRAEFIX}{anfrage.von}"
        jetzt = datetime.now(timezone.utc)
        if offen == 0 and lauf.zustand == "frage_offen":
            uebergang(
                repository,
                lauf.lauf_id,
                von="frage_offen",
                nach="bereit",
                akteur=akteur,
                jetzt=jetzt,
                art="antworten",
                antworten=gesamt,
            )
        else:
            aktualisieren(
                repository,
                lauf.lauf_id,
                zustand=lauf.zustand,
                akteur=akteur,
                jetzt=jetzt,
                art="antworten",
                antworten=gesamt,
            )
        return {"status": "erfasst", "offen": offen}

    @router.post("/bewerbungen/{application_id}/portal/ausgang")
    def portal_ausgang(
        application_id: str, anfrage: _PortalAusgang, repository: Repository
    ) -> dict[str, str]:
        lauf = lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        akteur = f"{AKTEUR_PRAEFIX}{anfrage.von}"
        jetzt = datetime.now(timezone.utc)
        if anfrage.ausgang == "raus":
            if lauf.zustand not in ("unklar", "selbst_bewerben"):
                raise _Verweigert(409, "zustand_veraltet")
            abgeschickt_verbuchen(repository, lauf, akteur=akteur, jetzt=jetzt)
            return {"status": "abgeschickt"}
        if lauf.zustand != "unklar":
            raise _Verweigert(409, "zustand_veraltet")
        ziel = rueckfall(lauf)
        uebergang(
            repository,
            lauf.lauf_id,
            von="unklar",
            nach=ziel,
            akteur=akteur,
            jetzt=jetzt,
            art="nicht_raus",
        )
        return {"status": ziel}

    @router.post("/bewerbungen/{application_id}/portal/selbst")
    def portal_selbst(
        application_id: str, anfrage: _PortalLauf, repository: Repository
    ) -> dict[str, str]:
        lauf = lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        uebergang(
            repository,
            lauf.lauf_id,
            von=frozenset({"wartet_auf_worker", "frage_offen", "bereit"}),
            nach="selbst_bewerben",
            akteur=f"{AKTEUR_PRAEFIX}{anfrage.von}",
            jetzt=datetime.now(timezone.utc),
            art="selbst_bewerben",
            selbst_grund="felix",
        )
        return {"status": "selbst_bewerben"}

    @router.post("/bewerbungen/{application_id}/portal/am-pc")
    def portal_am_pc(
        application_id: str, anfrage: _PortalAmPc, repository: Repository
    ) -> dict[str, str]:
        lauf = lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        if lauf.zustand in ENDZUSTAENDE:
            raise _Verweigert(409, "zustand_veraltet")
        aktualisieren(
            repository,
            lauf.lauf_id,
            zustand=lauf.zustand,
            akteur=f"{AKTEUR_PRAEFIX}{anfrage.von}",
            jetzt=datetime.now(timezone.utc),
            art="am_pc",
            am_pc=anfrage.am_pc,
        )
        return {"status": "gesetzt"}

    @router.post("/bewerbungen/{application_id}/portal/nicht-bewerben")
    def portal_nicht_bewerben(
        application_id: str, anfrage: _PortalAblehnung, repository: Repository
    ) -> dict[str, str]:
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        lauf_der_bewerbung(repository, application_id, anfrage.lauf_id)
        if anfrage.fassung != bewerbung.artifact_version:
            raise PultAblehnung("fassung_veraltet")
        zeile = _lebendige_freigabe(repository, application_id, "reject", stage="send")
        if zeile is None:
            raise PultAblehnung("nicht_offen")
        befehl = versand_ablehnen_ohne_token(
            repository,
            application_id,
            artifact_version=anfrage.fassung,
            binding_sha256=zeile["binding_sha256"],
            actor=f"{AKTEUR_PRAEFIX}{anfrage.von}",
            grund=anfrage.grund,
        )
        return {"status": "abgelehnt", "kommando": befehl.command_id}

    def portal_datei(
        repository: ZentraleRepository, application_id: str, lauf_id: str, *, bild: bool
    ) -> bytes | None:
        """Inhalt einer festen Datei im Ordner des Laufs, nie ein Pfad aus der Eingabe."""
        if LAUF_ID.fullmatch(lauf_id) is None or artifact_root is None:
            return None
        lauf = lauf_lesen(repository, lauf_id)
        if lauf is None or lauf.application_id != application_id:
            return None
        if bild and lauf.bild_version < 1:
            return None
        name = f"bild-{lauf.bild_version}.png" if bild else _PORTAL_PDF
        try:
            ordner = Path(artifact_root).resolve(strict=True) / "portal" / lauf.lauf_id
            pfad = ordner / name
            if ordner.is_symlink() or pfad.is_symlink() or not pfad.is_file():
                return None
            if pfad.stat().st_size > BILD_MAX:
                return None
            return pfad.read_bytes()
        except OSError:
            return None

    @router.get("/bewerbungen/{application_id}/portal/bild.png")
    def portal_bild(
        application_id: str,
        lauf: Annotated[str, Query(max_length=100)],
        repository: Repository,
        v: Annotated[str | None, Query(max_length=20)] = None,
    ) -> Response:
        # `v` ist nur ein Cache-Brecher der Seite und wird nicht gelesen.
        inhalt = portal_datei(repository, application_id, lauf, bild=True)
        if inhalt is None:
            return _antwort(404, "unbekannt")
        kopf = {k: w for k, w in pdf_kopfzeilen.items() if k.lower() != "content-disposition"}
        kopf["Cache-Control"] = "private, no-store"
        return Response(content=inhalt, media_type="image/png", headers=kopf)

    @router.get("/bewerbungen/{application_id}/portal/bewerbung.pdf")
    def portal_pdf(
        application_id: str, lauf: Annotated[str, Query(max_length=100)], repository: Repository
    ) -> Response:
        inhalt = portal_datei(repository, application_id, lauf, bild=False)
        if inhalt is None:
            return _antwort(404, "unbekannt")
        kopf = dict(pdf_kopfzeilen)
        kopf["Content-Disposition"] = f'inline; filename="{_PORTAL_PDF}"'
        return Response(content=inhalt, media_type="application/pdf", headers=kopf)

    @router.get("/portal/fenster")
    def portal_fenster_status(repository: Repository) -> dict[str, str | None]:
        belegt = fenster_belegt_von(repository)
        if belegt is None:
            return {"lauf_id": None, "application_id": None, "zustand": None}
        return {
            "lauf_id": belegt.lauf_id,
            "application_id": belegt.application_id,
            "zustand": belegt.zustand,
        }

    @router.get("/laeufe/aktuell")
    def lauf_aktuell(repository: Repository) -> dict[str, Any]:
        return lauf_uebersicht_darstellung(repository)

    @router.post("/laeufe", status_code=201)
    def lauf_neu(anfrage: _Lauf, repository: Repository) -> dict[str, Any]:
        lauf = lauf_anfordern(repository, von=f"{AKTEUR_PRAEFIX}{anfrage.von}")
        return {"lauf": lauf_darstellung(repository, lauf)}

    @router.post("/laeufe/{lauf_id}/abbrechen")
    def lauf_beenden(lauf_id: str, anfrage: _Lauf, repository: Repository) -> dict[str, Any]:
        lauf = lauf_abbrechen(repository, lauf_id, von=f"{AKTEUR_PRAEFIX}{anfrage.von}")
        return {"lauf": lauf_darstellung(repository, lauf)}

    @router.get("/not-aus")
    def not_aus_anzeigen(repository: Repository) -> dict[str, object]:
        return not_aus_lesen(repository, umgebung=not_aus_umgebung).als_dict()

    @router.post("/not-aus")
    def not_aus_aendern(anfrage: _NotAus, repository: Repository) -> dict[str, object]:
        not_aus_setzen(repository, an=anfrage.an, von=anfrage.von, grund=anfrage.grund)
        # Der Not-Aus, der jetzt gilt: Steht er in bot.env, bleibt er auch nach dem Loesen an.
        return not_aus_lesen(repository, umgebung=not_aus_umgebung).als_dict()

    return router


def _grund_festhalten(
    repository: ZentraleRepository, befehl: CommandRecord, fassung: int, grund: str, von: str
) -> None:
    """Das Ereignis `entscheidung.grund` zur gerade verbuchten Ablehnung. Die
    Entscheidung steht bereits: scheitert das Schreiben, kommt es ins Protokoll
    (ohne den Grund) und die Antwort bleibt der Erfolg."""
    try:
        repository.append_event(
            befehl.application_id,
            befehl.run_id,
            ENTSCHEIDUNG_GRUND,
            f"{AKTEUR_PRAEFIX}{von}",
            {"fassung": fassung, "grund": grund, "von": von},
        )
    except Exception:
        _LOG.exception(
            "Pult: Ablehnungsgrund zu %s nicht festgehalten, die Entscheidung steht",
            befehl.application_id,
        )
