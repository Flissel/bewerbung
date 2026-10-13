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
jetzt liefert.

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
"""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
import re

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
from bewerbung.pruefung import Befund
from bewerbung.render import RenderError
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationPreconditionError,
    ZentraleRepository,
)
from bewerbung.zentrale.entwuerfe import (
    MAX_WOERTER,
    Entwurf,
    entwurf_fuer_version,
    pflichtpruefung,
)
from bewerbung.zentrale.modelle import ApplicationStatus

ANSCHREIBEN_PDF = "anschreiben-pdf"
# MAX_WOERTER kommt aus entwuerfe (eine Grenze fuer Annahme und Werkstatt).
__all__ = [
    "ANSCHREIBEN_PDF",
    "MAX_WOERTER",
    "EingabeAnbieter",
    "KorpusQuelle",
    "PdfBauer",
    "VerbotQuelle",
    "WerkstattVerarbeitung",
    "ZahlKontextQuelle",
    "baue_anschreiben_pdf",
    "eingabe_anbieter",
]
_SICHERE_KOMPONENTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
PdfBauer = Callable[[str, Brief, Absender, Path], Path]
KorpusQuelle = Callable[[Path], set[str]]
ZahlKontextQuelle = Callable[[Path], set[tuple[str, str]]]
VerbotQuelle = Callable[[Path], tuple[str, ...]]
EingabeAnbieter = Callable[[str, str, int], tuple[ProcessingRequestV1, Path]]


def baue_anschreiben_pdf(text: str, brief: Brief, absender: Absender, ausgabe: Path) -> Path:
    """Standard-PdfBauer: Lebenslauf-Vorlage aus BEWERBUNG_LEBENSLAUF_VORLAGE."""
    return baue_pdf(text, brief, absender, ausgabe)


def _gekuerzt(text: str, grenze: int = 1_000) -> str:
    einzeilig = " ".join(str(text).split()) or "-"
    return einzeilig if len(einzeilig) <= grenze else einzeilig[: grenze - 1] + "…"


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
    ) -> None:
        self._repository = repository
        self._output_root = Path(output_root)
        self._profil_verzeichnis = Path(profil_verzeichnis)
        self._korpus = korpus
        self._zahl_kontexte = zahl_kontexte
        self._verboten = verboten
        self._pdf_bauen = pdf_bauen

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
            return _blockiert("processing_precondition_failed")
        entwurf = entwurf_fuer_version(
            self._repository, request.application_id, request.artifact_version
        )
        if entwurf is None:
            return _blockiert("entwurf_fehlt")

        befund, probleme = self._pruefen(request, entwurf)
        brieftext = entwurf.brieftext()
        woerter = len(brieftext.split())
        if not probleme:
            probleme.extend(
                self._rendern(request, entwurf, Path(profile_path), publication_permit)
            )
        bereit = not probleme

        if bereit:
            sichten = (
                ", ".join(claim.text for claim in befund.sichten) if befund is not None else ""
            )
            review = ReviewResultV1(
                verdict="approved",
                issues=(_gekuerzt(f"Bitte sichten: {sichten}"),) if sichten else (),
                unsupported_claims=(),
                word_count=min(woerter, 20_000),
            )
        else:
            muss = befund.muss if befund is not None else ()
            review = ReviewResultV1(
                verdict="blocked",
                issues=tuple(_gekuerzt(zeile) for zeile in probleme[:100]),
                unsupported_claims=tuple(
                    _gekuerzt(f"{claim.kind}: {claim.text}") for claim in muss[:100]
                ),
                word_count=min(woerter, 20_000),
            )
        outcome = ReflectionOutcome(
            matrix=EvidenceMatrixV1(rows=()),
            draft=DraftBundleV1(cover_letter=brieftext, cv_adjustments=(), used_fact_ids=()),
            review=review,
            revision_count=0,
            status="pruefbereit" if bereit else "blockiert",
        )
        validierung = validate_outcome(outcome, (), max_cover_letter_words=MAX_WOERTER)
        veroeffentlichen = (
            publish_processing_result
            if validierung.status == "pruefbereit"
            else publish_blocked_processing_result
        )
        try:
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
        except ArtifactPublicationPreconditionError:
            return _blockiert("processing_precondition_failed")
        except PublishConflict:
            return _blockiert("publication_conflict")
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

    def _pruefen(
        self, request: ProcessingRequestV1, entwurf: Entwurf
    ) -> tuple[Befund | None, list[str]]:
        """Dieselbe Pflichtpruefung wie bei der Annahme, gegen das Profil von
        jetzt. Ein unlesbares Profil ist ein Befund, kein Absturz: Die
        Bewerbung endet veroeffentlicht in `blockiert`."""
        try:
            korpus = self._korpus(self._profil_verzeichnis)
            zahl_kontexte = self._zahl_kontexte(self._profil_verzeichnis)
            verboten = self._verboten(self._profil_verzeichnis)
        except (profil.ProfileError, OSError) as fehler:
            return None, [f"profil_nicht_lesbar: {type(fehler).__name__}: {fehler}"]
        pflicht = pflichtpruefung(
            entwurf.anschreiben,
            entwurf.brief,
            request.job.content,
            korpus=korpus,
            zahl_kontexte=zahl_kontexte,
            verboten=verboten,
        )
        return pflicht.befund, list(pflicht.zeilen)

    def _versionsordner(self, request: ProcessingRequestV1) -> Path:
        for wert in (request.application_id, request.run_id):
            if _SICHERE_KOMPONENTE.fullmatch(wert) is None:
                raise ValueError("unsichere Pfadkomponente")
        ordner = (
            self._output_root.resolve()
            / request.application_id
            / request.run_id
            / f"v{request.artifact_version:03d}"
        )
        ordner.mkdir(parents=True, exist_ok=True)
        return ordner

    def _rendern(
        self,
        request: ProcessingRequestV1,
        entwurf: Entwurf,
        profile_path: Path,
        permit: ProcessingPublicationPermit,
    ) -> list[str]:
        try:
            ziel = self._versionsordner(request) / "Anschreiben.pdf"
            absender = absender_aus_profil(profil.load(profile_path))
            pdf = Path(self._pdf_bauen(entwurf.anschreiben, entwurf.brief, absender, ziel))
            inhalt = pdf.read_bytes()
            am_ort = pdf.resolve() == ziel.resolve()
        except AnschreibenFehler as fehler:
            return [f"anschreiben_nicht_gebaut: {fehler}"]
        except (RenderError, profil.ProfileError, OSError) as fehler:
            return [f"rendern_fehlgeschlagen: {type(fehler).__name__}: {fehler}"]
        if not am_ort:
            return ["rendern_fehlgeschlagen: PDF liegt nicht am erwarteten Ort"]
        self._repository.record_document_artifact(
            permit, kind=ANSCHREIBEN_PDF, path=str(ziel), digest=sha256(inhalt).hexdigest()
        )
        return []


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
