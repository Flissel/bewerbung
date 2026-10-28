"""Werkstatt der Zentrale: der echte Verarbeitungs-Port fuer ControlRuntime.

Ersetzt ab Meilenstein 3 die AutoGen-Verarbeitung (control/composition.py
bleibt liegen, Spec §5.3). Der Port erfindet nichts: Er liest den Entwurf,
der fuer genau diese Fassung eingereicht wurde, wiederholt die
Pflichtpruefungen gegen das aktuelle profil/ (das kann sich seit der
Einreichung geaendert haben), rendert das Anschreiben zu genau einer Seite und
veroeffentlicht das Ergebnis mit dem Publication-Permit der Runtime. Erst
danach stellt die Runtime die Unterlagen-Freigaben aus.

Die Wiederholung ist dieselbe Pruefung wie bei der Annahme
(`entwuerfe.pflichtpruefung`: Faktencheck mit Zahl+Folgewort-Regel,
verbotene Formulierungen auch im Adressblock, Wortgrenze MAX_WOERTER) — nur
mit Korpus, Zahl-Kontexten und verbotenen Formulierungen, wie das Profil sie
jetzt liefert. Dazu kommen die Fakten der einen Bewerbung (`zusatzfakten`:
Felix' Antworten, sein Feedback-Text, die Standardwerte; `bewerbungsfakten`),
damit ein Fakt, den die Annahme kannte, die Wiederholung nicht blockiert.

Bindung: Der Hash des veroeffentlichten Manifests ist die Freigabe-Bindung;
das Manifest enthaelt den vollstaendigen Brieftext. Das PDF liegt als eigenes
Artefakt `anschreiben-pdf` derselben Fassung in der Datenbank — geschrieben
nur mit lebendem Permit und nur einmal. Mail-Anhang, Vorschau und der
spaetere Versand pruefen die Bytes gegen genau diesen Hash.
(ProcessingResultV1 und das Manifest haben kein Feld fuer Artefakt-Verweise;
der PDF-Hash steht deshalb nur in dieser einmal geschriebenen Zeile.)

Fehler: Ein nicht lesbares Profil oder ein gescheitertes PDF (AnschreibenFehler,
RenderError, ProfileError, OSError) endet als veroeffentlichtes `blockiert`
mit Befundzeile; die Bewerbung bleibt nie in `verarbeitung_laeuft` haengen.
Das PDF entsteht in einem Bauordner und ersetzt Anschreiben.pdf atomar. Scheitert
seine Bindung oder danach die Veroeffentlichung, nimmt die Werkstatt genau diese
Zeile und Datei zurueck: keine `anschreiben-pdf`-Zeile ohne Verarbeitungsergebnis.

Jeder Block — veroeffentlicht oder nicht, auch nach einer Ausnahme beim
Rendern, beim Binden des PDFs oder beim Veroeffentlichen — hinterlaesst ein
Ereignis `werkstatt.blockiert` mit festem Code und Fassung (nie Token, Entwurf
oder Fehlertext). Herausfuehren kann danach nur der Betreiber
(`bewerbung bewerbung-archivieren`, zentrale/bedienung.py).
"""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from bewerbung import profil
from bewerbung.anschreiben import (
    Absender,
    AnschreibenFehler,
    Brief,
    absender_aus_profil,
    baue_pdf,
)
from bewerbung.control.contracts import ProcessingPublicationPermit
from bewerbung.processing.contracts import (
    DraftBundleV1,
    EvidenceMatrixV1,
    ProcessingRequestV1,
    ProcessingResultV1,
    ReviewResultV1,
    SourceDocumentV1,
)
from bewerbung.processing.pipeline import ReflectionOutcome
from bewerbung.processing.publish import (
    PublishConflict,
    publish_blocked_processing_result,
    publish_processing_result,
)
from bewerbung.processing.validation import validate_outcome
from bewerbung.render import RenderError
from bewerbung.zentrale.bewerbungsfakten import vereinige
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationConflictError,
    ArtifactPublicationPreconditionError,
    ControlPreconditionError,
    ZentraleRepository,
)
from bewerbung.zentrale.entwuerfe import (
    MAX_WOERTER,
    Entwurf,
    Pflichtbefund,
    entwurf_fuer_version,
    pflichtpruefung,
    wortzahl,
)
from bewerbung.zentrale.modelle import ApplicationStatus

ANSCHREIBEN_PDF = "anschreiben-pdf"
# Ereignis je Werkstatt-Block mit festem Code (entwurf_fehlt, publication_conflict,
# processing_precondition_failed, profil_nicht_lesbar, pflichtpruefung_nicht_bestanden,
# anschreiben_nicht_gebaut, rendern_fehlgeschlagen, validierung_blockiert,
# unerwarteter_fehler).
BLOCKIERT_EREIGNIS = "werkstatt.blockiert"
_RENDER_GRUENDE = ("anschreiben_nicht_gebaut", "rendern_fehlgeschlagen")
_PDF_NAME = "Anschreiben.pdf"
# MAX_WOERTER kommt aus entwuerfe (eine Grenze fuer Annahme und Werkstatt).
__all__ = [
    "ANSCHREIBEN_PDF",
    "BLOCKIERT_EREIGNIS",
    "MAX_WOERTER",
    "EingabeAnbieter",
    "KorpusQuelle",
    "PdfBauer",
    "VerbotQuelle",
    "WerkstattVerarbeitung",
    "ZahlKontextQuelle",
    "ZusatzQuelle",
    "baue_anschreiben_pdf",
    "eingabe_anbieter",
]
_SICHERE_KOMPONENTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
PdfBauer = Callable[[str, Brief, Absender, Path], Path]
KorpusQuelle = Callable[[Path], set[str]]
ZahlKontextQuelle = Callable[[Path], set[tuple[str, str]]]
VerbotQuelle = Callable[[Path], tuple[str, ...]]
# Die Texte, die fuer genau diese Bewerbung (application_id) zusaetzlich als belegt gelten.
ZusatzQuelle = Callable[[str], tuple[str, ...]]
EingabeAnbieter = Callable[[str, str, int], tuple[ProcessingRequestV1, Path]]


def baue_anschreiben_pdf(text: str, brief: Brief, absender: Absender, ausgabe: Path) -> Path:
    """Standard-PdfBauer: Briefbasis aus BEWERBUNG_BRIEF_VORLAGE (sonst der Lebenslauf-Vorlage)."""
    return baue_pdf(text, brief, absender, ausgabe)


def _gekuerzt(text: str, grenze: int = 1_000) -> str:
    einzeilig = " ".join(str(text).split()) or "-"
    return einzeilig if len(einzeilig) <= grenze else einzeilig[: grenze - 1] + "…"


def _unter_wurzel(pfad: Path, wurzel: Path) -> None:
    """Wie publish.py: der aufgeloeste Pfad bleibt unter output_root — eine
    verlinkte Pfadkomponente verlegt nichts nach draussen."""
    try:
        pfad.resolve().relative_to(wurzel)
    except ValueError:
        raise ValueError("Anschreiben-Pfad muss unter output_root bleiben") from None


def _pdf_entfernen(pfad: Path, digest: str) -> None:
    """Loescht die Datei nur, solange sie genau die gebundenen Bytes traegt."""
    try:
        if pfad.is_file() and sha256(pfad.read_bytes()).hexdigest() == digest:
            pfad.unlink()
    except OSError:
        pass


def _render_ausnahme_grund(fehler: Exception) -> tuple[str, dict[str, str]]:
    """Fester Code fuer eine Ausnahme aus _rendern; die Art nur, wo der Code
    allein nichts sagt — nie der Fehlertext."""
    if isinstance(fehler, (ArtifactPublicationPreconditionError, ControlPreconditionError)):
        return "processing_precondition_failed", {}
    if isinstance(fehler, ArtifactPublicationConflictError):
        return "publication_conflict", {}
    return "rendern_fehlgeschlagen", {"art": type(fehler).__name__}


def _blockiert(warnung: str) -> ProcessingResultV1:
    return ProcessingResultV1(
        status="blockiert",
        revision_count=0,
        job_analysis=None,
        company_analysis=None,
        profile_analysis=None,
        evidence_matrix=None,
        draft=None,
        review=None,
        warnings=(warnung,),
    )


class WerkstattVerarbeitung:
    """Implementiert den `_ProcessingPort` von ControlRuntime."""

    def __init__(
        self,
        *,
        repository: ZentraleRepository,
        output_root: Path,
        profil_verzeichnis: Path,
        korpus: KorpusQuelle,
        zahl_kontexte: ZahlKontextQuelle,
        verboten: VerbotQuelle,
        pdf_bauen: PdfBauer = baue_anschreiben_pdf,
        zusatzfakten: ZusatzQuelle = lambda _application_id: (),
    ) -> None:
        self._repository = repository
        self._output_root = Path(output_root)
        self._profil_verzeichnis = Path(profil_verzeichnis)
        self._korpus = korpus
        self._zahl_kontexte = zahl_kontexte
        self._verboten = verboten
        self._pdf_bauen = pdf_bauen
        self._zusatzfakten = zusatzfakten

    async def process(
        self,
        request: ProcessingRequestV1,
        profile_path: Path,
        *,
        publication_permit: ProcessingPublicationPermit | None = None,
    ) -> ProcessingResultV1:
        bewerbung = self._repository.get_application(request.application_id)
        if (
            publication_permit is None
            or bewerbung is None
            or bewerbung.run_id != request.run_id
            or bewerbung.artifact_version != request.artifact_version
            or bewerbung.status is not ApplicationStatus.VERARBEITUNG_LAEUFT
        ):
            self._grund_vermerken(request, "processing_precondition_failed")
            return _blockiert("processing_precondition_failed")
        entwurf = entwurf_fuer_version(
            self._repository, request.application_id, request.artifact_version
        )
        if entwurf is None:
            self._grund_vermerken(request, "entwurf_fehlt")
            return _blockiert("entwurf_fehlt")

        pflicht, probleme = self._pruefen(request, entwurf)
        grund: str | None = None
        if probleme:
            grund = "profil_nicht_lesbar" if pflicht is None else "pflichtpruefung_nicht_bestanden"
        woerter = (
            pflicht.woerter
            if pflicht is not None
            else wortzahl(entwurf.anschreiben, entwurf.brief)
        )
        pdf: tuple[str, str] | None = None
        if not probleme:
            try:
                render_probleme, pdf = self._rendern(
                    request, entwurf, Path(profile_path), publication_permit
                )
            except Exception as fehler:
                # Unsicherer Pfad (ValueError) oder gescheiterte PDF-Bindung:
                # _rendern hat Datei und Zeile schon zurueckgenommen, die
                # Runtime blockiert. Hier nur der Grund, dann weiter wie bisher.
                code, mehr = _render_ausnahme_grund(fehler)
                self._grund_vermerken(request, code, **mehr)
                raise
            if render_probleme:
                grund = next(
                    (
                        code
                        for code in _RENDER_GRUENDE
                        if render_probleme[0].startswith(code + ":")
                    ),
                    "rendern_fehlgeschlagen",
                )
            probleme.extend(render_probleme)

        try:
            outcome = self._ausgang(entwurf, pflicht, probleme, woerter)
            validierung = validate_outcome(outcome, (), max_cover_letter_words=MAX_WOERTER)
            veroeffentlichen = (
                publish_processing_result
                if validierung.status == "pruefbereit"
                else publish_blocked_processing_result
            )
            veroeffentlichen(
                self._repository,
                self._output_root,
                request,
                outcome,
                (),
                validation=validierung,
                max_cover_letter_words=MAX_WOERTER,
                publication_permit=publication_permit,
            )
        except BaseException as fehler:
            # Das PDF ist schon gebunden, das Ergebnis aber nicht veroeffentlicht:
            # keine `anschreiben-pdf`-Zeile ohne Verarbeitungsergebnis.
            if pdf is not None:
                self._pdf_zuruecknehmen(request, pdf)
            if isinstance(fehler, ArtifactPublicationPreconditionError):
                self._grund_vermerken(request, "processing_precondition_failed")
                return _blockiert("processing_precondition_failed")
            if isinstance(fehler, PublishConflict):
                self._grund_vermerken(request, "publication_conflict")
                return _blockiert("publication_conflict")
            if isinstance(fehler, Exception):
                # Die Runtime blockiert danach selbst; hier nur die Art, nie der Text.
                self._grund_vermerken(request, "unerwarteter_fehler", art=type(fehler).__name__)
            raise
        if validierung.status != "pruefbereit":
            self._grund_vermerken(request, grund or "validierung_blockiert")
        warnungen = (
            ()
            if validierung.status == "pruefbereit"
            else tuple(
                dict.fromkeys(("validation_blocked", *(_gekuerzt(z, 500) for z in probleme[:99])))
            )
        )
        return ProcessingResultV1(
            status=validierung.status,
            revision_count=0,
            job_analysis=None,
            company_analysis=None,
            profile_analysis=None,
            evidence_matrix=outcome.matrix,
            draft=outcome.draft,
            review=outcome.review,
            warnings=warnungen,
        )

    def _grund_vermerken(self, request: ProcessingRequestV1, code: str, **mehr: str) -> None:
        """Ereignis `werkstatt.blockiert`: fester Code und Fassung — nie Token,
        Entwurf, Brief oder Fehlertext. Es ist ein Hinweis fuer den Betreiber,
        der Block selbst haengt nicht daran: Eine offene fremde Transaktion wird
        nicht mitbestaetigt, ein Datenbankfehler hier aendert nichts."""
        if self._repository.connection.in_transaction:
            return
        try:
            self._repository.append_event(
                request.application_id,
                request.run_id,
                BLOCKIERT_EREIGNIS,
                "werkstatt",
                {"code": code, "artifact_version": request.artifact_version, **mehr},
            )
        except sqlite3.Error:
            pass

    @staticmethod
    def _ausgang(
        entwurf: Entwurf,
        pflicht: Pflichtbefund | None,
        probleme: list[str],
        woerter: int,
    ) -> ReflectionOutcome:
        bereit = not probleme
        if bereit:
            sichten = (
                ", ".join(claim.text for claim in pflicht.befund.sichten)
                if pflicht is not None
                else ""
            )
            review = ReviewResultV1(
                verdict="approved",
                issues=(_gekuerzt(f"Bitte sichten: {sichten}"),) if sichten else (),
                unsupported_claims=(),
                word_count=min(woerter, 20_000),
            )
        else:
            muss = pflicht.befund.muss if pflicht is not None else ()
            review = ReviewResultV1(
                verdict="blocked",
                issues=tuple(_gekuerzt(zeile) for zeile in probleme[:100]),
                unsupported_claims=tuple(
                    _gekuerzt(f"{claim.kind}: {claim.text}") for claim in muss[:100]
                ),
                word_count=min(woerter, 20_000),
            )
        return ReflectionOutcome(
            matrix=EvidenceMatrixV1(rows=()),
            draft=DraftBundleV1(
                cover_letter=entwurf.brieftext(), cv_adjustments=(), used_fact_ids=()
            ),
            review=review,
            revision_count=0,
            status="pruefbereit" if bereit else "blockiert",
        )

    def _pruefen(
        self, request: ProcessingRequestV1, entwurf: Entwurf
    ) -> tuple[Pflichtbefund | None, list[str]]:
        """Dieselbe Pflichtpruefung wie bei der Annahme, gegen das Profil von
        jetzt und die Fakten dieser einen Bewerbung (`zusatzfakten`). Ein
        unlesbares Profil (oder unlesbare Standardwerte) ist ein Befund, kein
        Absturz: Die Bewerbung endet veroeffentlicht in `blockiert`."""
        try:
            korpus = self._korpus(self._profil_verzeichnis)
            zahl_kontexte = self._zahl_kontexte(self._profil_verzeichnis)
            verboten = self._verboten(self._profil_verzeichnis)
            zusatz = self._zusatzfakten(request.application_id)
        except (profil.ProfileError, OSError) as fehler:
            return None, [f"profil_nicht_lesbar: {type(fehler).__name__}: {fehler}"]
        # Dieselbe Vereinigung wie bei der Annahme (`bewerbungsfakten.pruef_fakten`).
        korpus, zahl_kontexte = vereinige(korpus, zahl_kontexte, zusatz)
        pflicht = pflichtpruefung(
            entwurf.anschreiben,
            entwurf.brief,
            request.job.content,
            korpus=korpus,
            zahl_kontexte=zahl_kontexte,
            verboten=verboten,
        )
        return pflicht, list(pflicht.zeilen)

    def _versionsordner(self, request: ProcessingRequestV1) -> Path:
        for wert in (request.application_id, request.run_id):
            if _SICHERE_KOMPONENTE.fullmatch(wert) is None:
                raise ValueError("unsichere Pfadkomponente")
        wurzel = self._output_root.resolve()
        ordner = (
            wurzel / request.application_id / request.run_id / f"v{request.artifact_version:03d}"
        )
        ordner.mkdir(parents=True, exist_ok=True)
        _unter_wurzel(ordner, wurzel)
        return ordner

    def _rendern(
        self,
        request: ProcessingRequestV1,
        entwurf: Entwurf,
        profile_path: Path,
        permit: ProcessingPublicationPermit,
    ) -> tuple[list[str], tuple[str, str] | None]:
        """Baut das PDF und bindet es an die Fassung.

        Liefert Befundzeilen (nichts gebunden) oder die gebundene Identitaet
        (Pfad, Hash), damit `process` sie zuruecknehmen kann, wenn die
        Veroeffentlichung danach scheitert.

        Atomar: Der Bauer schreibt in einen eigenen Bauordner im
        Versionsordner; der Hash wird ueber genau diese Bytes gebildet, dann
        ersetzt `os.replace` Anschreiben.pdf in einem Schritt. Ein Abbruch
        hinterlaesst nie ein halbes Anschreiben.pdf. Scheitert die Bindung,
        wird die Datei wieder entfernt und der Fehler weitergereicht."""
        try:
            absender = absender_aus_profil(profil.load(profile_path))
            ordner = self._versionsordner(request)
            ziel = ordner / _PDF_NAME
            bauordner = Path(tempfile.mkdtemp(prefix=".anschreiben-", dir=ordner))
            try:
                teil = bauordner / _PDF_NAME
                pdf = Path(self._pdf_bauen(entwurf.anschreiben, entwurf.brief, absender, teil))
                if pdf.resolve() != teil.resolve():
                    return ["rendern_fehlgeschlagen: PDF liegt nicht am erwarteten Ort"], None
                digest = sha256(teil.read_bytes()).hexdigest()
                os.replace(teil, ziel)
            finally:
                shutil.rmtree(bauordner, ignore_errors=True)
        except AnschreibenFehler as fehler:
            return [f"anschreiben_nicht_gebaut: {fehler}"], None
        except (RenderError, profil.ProfileError, OSError) as fehler:
            return [f"rendern_fehlgeschlagen: {type(fehler).__name__}: {fehler}"], None
        try:
            _unter_wurzel(ziel, self._output_root.resolve())
            self._repository.record_document_artifact(
                permit, kind=ANSCHREIBEN_PDF, path=str(ziel), digest=digest
            )
        except BaseException:
            _pdf_entfernen(ziel, digest)
            raise
        return [], (str(ziel), digest)

    def _pdf_zuruecknehmen(self, request: ProcessingRequestV1, pdf: tuple[str, str]) -> None:
        """Kompensation nach gescheiterter Veroeffentlichung: genau die
        gebundene Zeile (Pfad und Hash) entfernen, dann die Datei, solange sie
        noch diese Bytes traegt."""
        pfad, digest = pdf
        self._repository.remove_artifact_evidence(
            application_id=request.application_id,
            kind=ANSCHREIBEN_PDF,
            version=request.artifact_version,
            path=pfad,
            sha256=digest,
        )
        _pdf_entfernen(Path(pfad), digest)


def eingabe_anbieter(repository: ZentraleRepository, profil_pfad: Path) -> EingabeAnbieter:
    """processing_input_provider fuer ControlRuntime: Anzeige aus `jobs`,
    Profil-Datei fuer die Eingabe-Bindung (die Runtime hasht ihren Inhalt)."""
    profil_datei = Path(profil_pfad)

    def eingabe(
        application_id: str, run_id: str, artifact_version: int
    ) -> tuple[ProcessingRequestV1, Path]:
        zeile = repository.connection.execute(
            """
            SELECT application.job_id, application.company, application.role,
                   job.title, job.description
            FROM applications AS application
            LEFT JOIN jobs AS job ON job.job_id = application.job_id
            WHERE application.application_id = ? AND application.run_id = ?
            """,
            (application_id, run_id),
        ).fetchone()
        if zeile is None or not zeile["title"] or not zeile["description"]:
            raise ValueError("Verarbeitungseingabe fehlt: Stelle ohne Titel oder Anzeigentext")
        inhalt = zeile["description"]
        return (
            ProcessingRequestV1(
                application_id=application_id,
                run_id=run_id,
                artifact_version=artifact_version,
                language="de",
                job=SourceDocumentV1(
                    source_ref=f"job:{zeile['job_id']}",
                    source_version="sha256:" + sha256(inhalt.encode("utf-8")).hexdigest(),
                    title=zeile["title"][:300],
                    content=inhalt,
                    trust="untrusted",
                ),
                company_materials=(),
                profile_query=f"{zeile['company']} {zeile['role']}"[:1000],
            ),
            profil_datei,
        )

    return eingabe
