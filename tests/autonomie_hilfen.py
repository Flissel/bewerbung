"""Bausteine fuer die Tests des autonomen Versands (A2, Tasks 3 bis 7 und 9).

`hermes_fassung_anlegen` baut eine Bewerbung so, wie Hermes sie hinterlaesst und wie sie auf
Felix' Entscheidung (oder die Autonomie) wartet: Hermes-Lauf mit Bewertung `angelegt`, ein
Entwurf von `hermes` mit Pruefnotiz, das Versandziel, das geholte Impressum, und dann die
Verarbeitung durch die echte Werkstatt bis `wartet_auf_unterlagenfreigabe`. Die lebendigen
documents-Freigaben der Fassung entstehen dabei wie im Betrieb; die Fassung ist also genau das,
was `ControlRuntime` spaeter mit `documents.approve` weiterverarbeiten kann. Alle Firmen,
Domains und Adressen sind erfunden.

Mehrere Bewerbungen in einer Datenbank: Jede braucht eine eigene Firma (die Sperrfrist der
Aufnahme gilt je Firma), ihre Adresse und ihre Impressum-Domain dazu, etwa

    fassung = hermes_fassung_anlegen(
        repository, tmp_path, firma=f"Firma{n} GmbH", an=f"jobs@firma{n}.de",
        impressum=(f"firma{n}.de", f"Firma{n} GmbH, Musterstr. {n}"),
    )

Alle Bewerbungen eines Tests teilen den einen offenen Hermes-Lauf (der erste Aufruf legt ihn an,
er bleibt offen) und dieselben Verzeichnisse unter `tmp_path` (`artefakte_wurzel`, `profil_pfad`):
Wer spaeter eine eigene `ControlRuntime` baut (`bot_hilfen.werkstatt_runtime`), nimmt diese
beiden Pfade.

`autonom_runtime` baut die Runtime des Ticks mit dem Mail-Weg (Schalter `email`) und einer
`DienstAttrappe` statt des Versanddienstes: `documents.approve` fuehrt sie bis zur Absende-
freigabe, `send.approve` bis zum Versand.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from bot_hilfen import (
    ANZEIGE,
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    betriebsumgebung,
    neue_bewerbung,
    profil_anlegen,
    tick,
    werkstatt_attrappe,
    werkstatt_runtime,
)

from bewerbung import render
from bewerbung.control.runtime import ControlRuntime
from bewerbung.zentrale import laeufe
from bewerbung.zentrale.antworten import AKTEUR_HERMES
from bewerbung.zentrale.betrieb import baue_runtime
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.pruefnotiz import pruefnotiz_aus_eingabe, pruefnotiz_setzen
from bewerbung.zentrale.versand import DienstAntwort, Versandauftrag
from bewerbung.zentrale.versandziel import versandziel_setzen

# Der Name des Ereignisses, das `agent_werkzeuge.impressum_holen` schreibt (`antworten` haelt
# ihn ebenfalls fest, weil es `agent_werkzeuge` nicht laden darf).
IMPRESSUM_GEHOLT = "impressum.geholt"


def artefakte_wurzel(tmp_path: Path) -> Path:
    """Wo die Werkstatt die Unterlagen der Fassungen ablegt."""
    return tmp_path / "applications"


def profil_pfad(tmp_path: Path) -> Path:
    """Die erfundene `master.yaml` fuer die Werkstatt (`bot_hilfen.profil_anlegen`)."""
    return tmp_path / "profil" / "master.yaml"


def _kennung(firma: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", firma.lower()).strip("-")


def hermes_fassung_anlegen(
    repository: ZentraleRepository,
    tmp_path: Path,
    *,
    an: str = "jobs@acme.de",
    firma: str = "Acme GmbH",
    fragen: Sequence[str] = (),
    impressum: tuple[str, str] | None = ("acme.de", "Acme GmbH, Musterstr. 1"),
    anzeige_mit_adresse: bool = True,
    auch_in_anzeige: Sequence[str] = (),
    entwurf_von: str = AKTEUR_HERMES,
    im_lauf: bool = True,
    mit_pruefnotiz: bool = True,
    verarbeiten: bool = True,
) -> str:
    """Legt eine Bewerbung der Firma `firma` an und fuehrt sie bis
    `wartet_auf_unterlagenfreigabe` (Fassung 1). Liefert die `application_id`.

    Was Hermes dazu getan hat:
      - `im_lauf`: Die Bewerbung steht mit `angelegt` in `lauf_bewertungen` (Hermes-Lauf);
      - `entwurf_von`: der Akteur von `entwurf.eingereicht` (Betreiber-Entwurf: ein anderer Name);
      - `mit_pruefnotiz`: die Pruefnotiz mit den Fragen `fragen` (IDs `f1`, `f2`, ...), sonst keine;
      - das Versandziel ist E-Mail an `an` (Quelle `hermes`);
      - `impressum` = (Domain, Text): das geholte Impressum, das die Firma belegt; `None` holt
        keines, die Domain ist dann nicht belegt;
      - `verarbeiten`: False laesst die Bewerbung in `neu` mit dem eingereihten `processing.start`
        stehen. Die Verarbeitung gehoert dann dem Tick des Tests; erst er stellt die Freigaben aus.

    Die Anzeige nennt `an` ("Bewerbungen bitte an ..."), ausser `anzeige_mit_adresse` ist False,
    und dazu die Adressen aus `auch_in_anzeige` (fuer Tests, in denen Felix das Ziel auf eine
    andere Adresse stellt, die die Anzeige nennt)."""
    adressen = [*([an] if anzeige_mit_adresse else []), *auch_in_anzeige]
    anzeige = ANZEIGE if not adressen else f"{ANZEIGE} Bewerbungen bitte an {' oder '.join(adressen)}."
    application_id = neue_bewerbung(
        repository,
        firma=firma,
        url=f"https://jobs.example.test/stelle/{_kennung(firma)}",
        anzeigentext=anzeige,
    )
    bewerbung = repository.get_application(application_id)
    assert bewerbung is not None

    if im_lauf:
        lauf = laeufe.offener_lauf(repository) or laeufe.lauf_anfordern(
            repository, von="sales-ui:felix"
        )
        laeufe.bewertung_vermerken(
            repository,
            lauf.lauf_id,
            job_id=bewerbung.job_id,
            firma=bewerbung.company,
            rolle=bewerbung.role,
            score=4.2,
            ergebnis="angelegt",
            absagegrund=None,
            application_id=application_id,
        )

    quittung = entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
        actor=entwurf_von,
    )
    assert quittung.angenommen, quittung
    if mit_pruefnotiz:
        pruefnotiz_setzen(
            repository,
            application_id,
            entwurf_sha256=quittung.entwurf_sha256,
            notiz=pruefnotiz_aus_eingabe(
                {"zusammenfassung": "Brief gegen das Profil geprüft.", "fragen": list(fragen)}
            ),
            von=AKTEUR_HERMES,
        )
    versandziel_setzen(
        repository, application_id, kanal="email", an=an, quelle=AKTEUR_HERMES, von=AKTEUR_HERMES
    )
    if impressum is not None:
        domain, text = impressum
        repository.append_event(
            application_id,
            bewerbung.run_id,
            IMPRESSUM_GEHOLT,
            AKTEUR_HERMES,
            {"domain": domain, "url": f"https://{domain}/impressum", "text": text},
        )

    if not verarbeiten:
        return application_id
    profil_anlegen(tmp_path / "profil")
    ergebnis = tick(
        werkstatt_runtime(repository, artefakte_wurzel(tmp_path), profil_pfad(tmp_path))
    )
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    return application_id


# --- Runtime mit dem Mail-Weg (A2, Task 4) --------------------------------------------------

BEISPIEL_MAILTEXT = Path(__file__).resolve().parents[1] / "deploy" / "bot" / "versand_mail.beispiel.txt"
BELEG = "mail-" + "0123456789abcdef" * 2


class DienstAttrappe:
    """Versanddienst ohne Netz (Protokoll `VersandDienst`): merkt sich jeden Aufruf und meldet
    `gesendet`."""

    def __init__(self) -> None:
        self.aufrufe: list[tuple[Versandauftrag, str, bool]] = []

    def senden(self, auftrag: Versandauftrag, effect_key: str, *, probe: bool) -> DienstAntwort:
        self.aufrufe.append((auftrag, effect_key, probe))
        return DienstAntwort("gesendet", BELEG, None)


def _pdf_rendern(_docx: Path, pdf: Path) -> Path:
    Path(pdf).write_bytes(b"%PDF-1.4 Lebenslauf")
    return Path(pdf)


def autonom_runtime(
    repository: ZentraleRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    dienst: DienstAttrappe | None = None,
) -> ControlRuntime:
    """Die Runtime des Ticks mit dem Mail-Weg (`BEWERBUNG_VERSAND=email`): Sie verarbeitet
    `documents.approve` bis zur Absendefreigabe und `send.approve` ueber `MailVersand` und die
    Dienst-Attrappe `dienst`. Statt LibreOffice rendert eine Attrappe den Lebenslauf. Dieselben
    Verzeichnisse wie `hermes_fassung_anlegen` (`artefakte_wurzel`, `profil_pfad`)."""
    vorlagen = tmp_path / "vorlagen"
    vorlagen.mkdir(exist_ok=True)
    mailtext = vorlagen / "versand_mail.txt"
    mailtext.write_bytes(BEISPIEL_MAILTEXT.read_bytes())
    lebenslauf = vorlagen / "lebenslauf_de.docx"
    lebenslauf.write_bytes(b"docx-attrappe des Lebenslaufs")
    monkeypatch.setenv("BEWERBUNG_LEBENSLAUF_VORLAGE", str(lebenslauf))
    monkeypatch.setattr(render, "docx_to_pdf", _pdf_rendern)
    umgebung = replace(betriebsumgebung(tmp_path), versand="email", versand_vorlage=mailtext)
    return baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(
            repository, artefakte_wurzel(tmp_path), profil_pfad(tmp_path)
        ),
        dienst=dienst or DienstAttrappe(),
    )
