"""Hermes' Werkzeuge im Schritt `ueberarbeiten` (Task 6, Spec §7.4): `bewerbung_lesen` zeigt
Fassung, Feedback und Pruefnotiz, `entwurf_pruefen` zaehlt die Runden auf den Schritt,
`ueberarbeitung_vorlegen` reicht die neue Fassung ein, `feedback_nicht_umsetzbar` lehnt das
Feedback begruendet ab. Alle Personendaten sind erfunden."""

# ruff: noqa: F811  (die importierten Fixtures heissen wie die Testparameter)
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from bot_hilfen import TEXT_GUT, bis_zur_unterlagenfreigabe, umschlag
from test_agent_schreiben import NOTIZ, TEXT, TEXT_ERFUNDEN, _brief, repo, seiten, umgebung  # noqa: F401

from bewerbung.zentrale import laeufe, pult_daten
from bewerbung.zentrale.agent_werkzeuge import (
    FREMDER_TEXT,
    MAX_PRUEFRUNDEN,
    AgentFehler,
    AgentUmgebung,
    bewerbung_lesen,
    entwurf_pruefen,
    entwurf_vorlegen,
    feedback_nicht_umsetzbar,
    ueberarbeitung_vorlegen,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_fuer_version
from bewerbung.zentrale.freigaben import approval_binding_by_id, consume_approval
from bewerbung.zentrale.pruefnotiz import (
    pruefnotiz_aus_eingabe,
    pruefnotiz_fuer_fassung,
    pruefnotiz_setzen,
)
from bewerbung.zentrale.ueberarbeitung import MAX_BEGRUENDUNG, feedback_ablehnen, offenes_feedback_lesen

KOMMENTAR = "Bitte kürzer und weniger förmlich"


@dataclass
class Ueberarbeiten:
    application_id: str
    schritt_id: int
    feedback_event_id: int
    ergebnis: object


def _ueberarbeiten(repo: ZentraleRepository, umgebung: AgentUmgebung, tmp_path: Path) -> Ueberarbeiten:
    """Fassung 1 liegt zur Freigabe vor, Felix gibt Feedback, und der Treiber bekommt den
    Schritt `ueberarbeiten` zu dieser Bewerbung."""
    application_id, ergebnis = bis_zur_unterlagenfreigabe(
        repo, tmp_path / "applications", umgebung.profil_dir / "master.yaml"
    )
    pult_daten.feedback_erfassen(
        repo, application_id, fassung=1, kommentar=KOMMENTAR, text=None, von="felix"
    )
    feedback = offenes_feedback_lesen(repo, application_id)
    assert feedback is not None
    aufgabe = laeufe.aufgabe_holen(repo)
    assert aufgabe.art == "ueberarbeiten" and aufgabe.application_id == application_id
    assert aufgabe.schritt_id is not None
    return Ueberarbeiten(application_id, aufgabe.schritt_id, feedback.event_id, ergebnis)


@pytest.fixture
def ue(repo: ZentraleRepository, umgebung: AgentUmgebung, tmp_path: Path) -> Ueberarbeiten:
    return _ueberarbeiten(repo, umgebung, tmp_path)


def _schritt_beenden(repo: ZentraleRepository, schritt_id: int) -> str:
    return laeufe.schritt_beenden(
        repo,
        schritt_id,
        exit_code=0,
        dauer_s=1.0,
        modellaufrufe=1,
        kontingent=False,
        zeitlimit=False,
    )


def _schritt_ordentlich_beenden(repo: ZentraleRepository, ue: Ueberarbeiten) -> None:
    """Das Feedback ist erledigt (abgelehnt), der Schritt endet mit `ok` und ist danach zu."""
    feedback_ablehnen(
        repo, ue.application_id, feedback_event_id=ue.feedback_event_id, begruendung="erledigt"
    )
    assert _schritt_beenden(repo, ue.schritt_id) == "ok"


def _typen(repo: ZentraleRepository, application_id: str) -> list[str]:
    return [e.event_type for e in repo.list_events(application_id)]


def _vorlegen(
    repo: ZentraleRepository,
    umgebung: AgentUmgebung,
    ue: Ueberarbeiten,
    *,
    anschreiben: str = TEXT,
    application_id: str | None = None,
) -> dict[str, object]:
    return ueberarbeitung_vorlegen(
        repo,
        umgebung,
        application_id=application_id or ue.application_id,
        anschreiben=anschreiben,
        brief=_brief(),
        pruefnotiz=NOTIZ,
    )


def test_bewerbung_lesen_zeigt_fassung_und_feedback(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    antwort = bewerbung_lesen(repo, umgebung, application_id=ue.application_id)

    assert antwort["hinweis"] == FREMDER_TEXT
    assert antwort["application_id"] == ue.application_id
    assert antwort["pruefrunden_uebrig"] == MAX_PRUEFRUNDEN
    fassung = antwort["ueberarbeitung"]
    assert isinstance(fassung, dict)
    entwurf = entwurf_fuer_version(repo, ue.application_id, 1)
    assert entwurf is not None
    assert fassung["fassung"] == 1
    assert fassung["anschreiben"] == TEXT_GUT == entwurf.anschreiben
    assert fassung["brief"] == entwurf.brief.als_dict()
    assert fassung["brieftext"] == entwurf.brieftext()
    assert fassung["feedback"] == {"kommentar": KOMMENTAR, "text": None}
    assert fassung["pruefnotiz"] is None


def test_bewerbung_lesen_nennt_die_gespeicherte_pruefnotiz(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    entwurf = entwurf_fuer_version(repo, ue.application_id, 1)
    assert entwurf is not None
    notiz = pruefnotiz_aus_eingabe(NOTIZ)
    pruefnotiz_setzen(repo, ue.application_id, entwurf_sha256=entwurf.sha256, notiz=notiz)

    fassung = bewerbung_lesen(repo, umgebung, application_id=ue.application_id)["ueberarbeitung"]

    assert isinstance(fassung, dict)
    assert fassung["pruefnotiz"] == notiz.als_dict()


def test_bewerbung_lesen_ohne_schritt_bleibt_beim_alten_weg(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    _schritt_ordentlich_beenden(repo, ue)

    # Die Bewerbung ist nicht `neu` und ihr Lauf laeuft nicht: wie bisher `nicht_in_arbeit`.
    with pytest.raises(AgentFehler) as fehler:
        bewerbung_lesen(repo, umgebung, application_id=ue.application_id)
    assert fehler.value.code == "nicht_in_arbeit"


def test_entwurf_pruefen_zaehlt_runden_im_ueberarbeiten_schritt(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    for runde in range(1, MAX_PRUEFRUNDEN + 1):
        antwort = entwurf_pruefen(
            repo, umgebung, application_id=ue.application_id, anschreiben=TEXT, brief=_brief()
        )
        assert (antwort["bestanden"], antwort["runde"]) == (True, runde)
    schritt = laeufe.schritt_lesen(repo, ue.schritt_id)
    assert schritt is not None and schritt.pruefrunden == MAX_PRUEFRUNDEN

    with pytest.raises(AgentFehler) as fehler:
        entwurf_pruefen(
            repo, umgebung, application_id=ue.application_id, anschreiben=TEXT, brief=_brief()
        )
    assert fehler.value.code == "runden_erschoepft"
    _nur_ueberarbeiten_rat(fehler.value.meldung, "ueberarbeitung_vorlegen")
    antwort = bewerbung_lesen(repo, umgebung, application_id=ue.application_id)
    assert antwort["pruefrunden_uebrig"] == 0


def _nur_ueberarbeiten_rat(meldung: str, werkzeug: str) -> None:
    """Im Schritt `ueberarbeiten` fuehren `entwurf_vorlegen` und `bewerbung_aufgeben` zu
    `nicht_in_arbeit`: Der Rat nennt `werkzeug` und `feedback_nicht_umsetzbar`."""
    assert werkzeug in meldung and "feedback_nicht_umsetzbar" in meldung
    assert "entwurf_vorlegen" not in meldung and "bewerbung_aufgeben" not in meldung


def test_ueberarbeitung_vorlegen_mit_verbrauchten_runden_rat_ist_feedback_nicht_umsetzbar(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    with repo.connection:
        repo.connection.execute(
            "UPDATE lauf_schritte SET pruefrunden = ? WHERE schritt_id = ?",
            (MAX_PRUEFRUNDEN + 1, ue.schritt_id),
        )

    with pytest.raises(AgentFehler) as fehler:
        _vorlegen(repo, umgebung, ue)

    assert fehler.value.code == "runden_erschoepft"
    _nur_ueberarbeiten_rat(fehler.value.meldung, "ueberarbeitung_vorlegen")


def test_ueberarbeitung_vorlegen_reiht_revise_ein(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    antwort = _vorlegen(repo, umgebung, ue)

    assert antwort["vorgelegt"] is True
    assert isinstance(antwort["command_id"], str) and antwort["command_id"]
    assert "feedback.umgesetzt" in _typen(repo, ue.application_id)
    assert offenes_feedback_lesen(repo, ue.application_id) is None
    # Die Pruefnotiz haengt am neuen Entwurf (Fassung 2).
    entwurf = entwurf_fuer_version(repo, ue.application_id, 2)
    assert entwurf is not None and entwurf.anschreiben == TEXT
    notiz = pruefnotiz_fuer_fassung(repo, ue.application_id, 2)
    assert notiz is not None and notiz.zusammenfassung == NOTIZ["zusammenfassung"]
    assert _schritt_beenden(repo, ue.schritt_id) == "ok"


def test_ueberarbeitung_vorlegen_mit_unbelegter_angabe_durchgefallen(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    vorher = _typen(repo, ue.application_id)

    antwort = _vorlegen(repo, umgebung, ue, anschreiben=TEXT_ERFUNDEN)

    assert antwort["vorgelegt"] is False
    assert antwort["meldungen"]
    assert _typen(repo, ue.application_id) == vorher
    assert offenes_feedback_lesen(repo, ue.application_id) is not None
    assert entwurf_fuer_version(repo, ue.application_id, 2) is None


def test_ueberarbeitung_vorlegen_ohne_schritt_kein_schritt(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    _schritt_ordentlich_beenden(repo, ue)

    with pytest.raises(AgentFehler) as fehler:
        _vorlegen(repo, umgebung, ue)
    assert fehler.value.code == "kein_schritt"
    with pytest.raises(AgentFehler) as fehler:
        feedback_nicht_umsetzbar(repo, umgebung, application_id=ue.application_id, grund="nein")
    assert fehler.value.code == "kein_schritt"


def test_ueberarbeitung_vorlegen_nach_entscheidung_nicht_mehr_offen(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    geklickt = umschlag(ue.ergebnis, "approve")  # type: ignore[arg-type]
    consume_approval(
        repo,
        geklickt.approval_id,
        geklickt.token,  # type: ignore[arg-type]
        approval_binding_by_id(repo, geklickt.approval_id),  # type: ignore[arg-type]
        "approve",
    )

    with pytest.raises(AgentFehler) as fehler:
        _vorlegen(repo, umgebung, ue)
    assert fehler.value.code == "nicht_mehr_offen"
    with pytest.raises(AgentFehler) as fehler:
        feedback_nicht_umsetzbar(repo, umgebung, application_id=ue.application_id, grund="geht nicht")
    assert fehler.value.code == "nicht_mehr_offen"
    assert entwurf_fuer_version(repo, ue.application_id, 2) is None
    # Der Schritt endet trotzdem ordentlich.
    assert _schritt_beenden(repo, ue.schritt_id) == "ok"


def test_feedback_nicht_umsetzbar_lehnt_ab(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    antwort = feedback_nicht_umsetzbar(
        repo, umgebung, application_id=ue.application_id, grund="  Die Angabe steht nicht im Profil.  "
    )

    assert antwort == {"abgelehnt": True}
    abgelehnt = [e for e in repo.list_events(ue.application_id) if e.event_type == "feedback.abgelehnt"]
    assert len(abgelehnt) == 1 and abgelehnt[0].payload["grund"] == "Die Angabe steht nicht im Profil."
    assert offenes_feedback_lesen(repo, ue.application_id) is None


def test_feedback_nicht_umsetzbar_grenzen(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    for grund in ("", "   ", "x" * (MAX_BEGRUENDUNG + 1)):
        with pytest.raises(AgentFehler) as fehler:
            feedback_nicht_umsetzbar(repo, umgebung, application_id=ue.application_id, grund=grund)
        assert fehler.value.code == "ungueltig"
    assert offenes_feedback_lesen(repo, ue.application_id) is not None

    antwort = feedback_nicht_umsetzbar(
        repo, umgebung, application_id=ue.application_id, grund="x" * MAX_BEGRUENDUNG
    )
    assert antwort == {"abgelehnt": True}


def test_werkzeuge_nur_fuer_die_bewerbung_des_schritts(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    for fremd in ("bw-gibt-es-nicht", ue.application_id + "-x"):
        with pytest.raises(AgentFehler) as fehler:
            _vorlegen(repo, umgebung, ue, application_id=fremd)
        assert fehler.value.code == "kein_schritt"
        with pytest.raises(AgentFehler) as fehler:
            feedback_nicht_umsetzbar(repo, umgebung, application_id=fremd, grund="nein")
        assert fehler.value.code == "kein_schritt"
    assert offenes_feedback_lesen(repo, ue.application_id) is not None


def test_schreibwerkzeug_gilt_im_ueberarbeiten_schritt_nicht(
    repo: ZentraleRepository, umgebung: AgentUmgebung, ue: Ueberarbeiten
) -> None:
    with pytest.raises(AgentFehler) as fehler:
        entwurf_vorlegen(
            repo,
            umgebung,
            application_id=ue.application_id,
            anschreiben=TEXT,
            brief=_brief(),
            pruefnotiz=NOTIZ,
        )
    assert fehler.value.code == "nicht_in_arbeit"
