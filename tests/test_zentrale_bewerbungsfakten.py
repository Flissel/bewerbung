"""Fakten je Bewerbung (H2 Task 2): Antworten, Feedback-Texte und Standardwerte
gelten fuer genau eine Bewerbung als belegt — in der Annahme, in den Werkzeugen
des Agenten und in der Wiederholung vor dem Rendern."""

from __future__ import annotations

from pathlib import Path

import pytest

from bot_hilfen import (
    ANZEIGE,
    BRIEF,
    bis_zur_unterlagenfreigabe,
    neue_bewerbung,
    profil_anlegen,
)
from bewerbung import fakten, profil
from bewerbung.zentrale.bewerbungsfakten import (
    PruefFakten,
    fakten_texte,
    pruef_fakten,
    standardwerte_texte,
    vereinige,
    zusatzwerte,
)
from bewerbung.zentrale import ueberarbeitung
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion
from bewerbung.zentrale.entwuerfe import entwurf_fuer_version, pflichtpruefung
from bewerbung.zentrale.pruefnotiz import (
    antworten_erfassen,
    pruefnotiz_aus_eingabe,
    pruefnotiz_setzen,
)
from bewerbung.zentrale.pult_daten import feedback_erfassen

# Das Testprofil (profil_anlegen) kennt weder 2026 noch 2027 noch "72.000".
TEXT_EINTRITT = (
    "Mit Python habe ich Automatisierung umgesetzt. Ich kann ab dem 01.12.2026 beginnen."
)
TEXT_AGENTEN = "Mit Python habe ich 12 Agenten für die Automatisierung gebaut."
TEXT_JAHRE = "Mit Python habe ich 12 Jahre Automatisierung gemacht."
TEXT_GEHALT = "Mit Python habe ich Automatisierung umgesetzt. Mein Wunsch sind 72.000 Euro."
_ANDERE_STELLE = "https://jobs.example.test/stelle/2"


def _zeilen(text: str, ergebnis: PruefFakten) -> tuple[str, ...]:
    return pflichtpruefung(
        text,
        BRIEF,
        ANZEIGE,
        korpus=ergebnis.korpus,
        zahl_kontexte=ergebnis.zahl_kontexte,
        verboten=ergebnis.verboten,
    ).zeilen


def _zwei_bewerbungen(tmp_path: Path) -> tuple[ZentraleRepository, Path, str, str]:
    """A wartet auf die Unterlagenfreigabe (Fassung 1, Notiz mit f1 und f2);
    B ist eine zweite, unberuehrte Bewerbung."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil_dir = tmp_path / "profil"
    profil_anlegen(profil_dir)
    a, _ = bis_zur_unterlagenfreigabe(repository, tmp_path / "applications", profil_dir / "master.yaml")
    b = neue_bewerbung(repository, url=_ANDERE_STELLE, firma="Zweite GmbH")
    entwurf = entwurf_fuer_version(repository, a, 1)
    assert entwurf is not None
    pruefnotiz_setzen(
        repository,
        a,
        entwurf_sha256=entwurf.sha256,
        notiz=pruefnotiz_aus_eingabe(
            {"zusammenfassung": "Geprüft.", "fragen": ["Wann ist der Eintritt?", "Wie viele?"]}
        ),
    )
    return repository, profil_dir, a, b


def _antworten(repository: ZentraleRepository, application_id: str, *antworten: str) -> None:
    antworten_erfassen(
        repository,
        application_id,
        fassung=1,
        antworten=[(f"f{n}", text) for n, text in enumerate(antworten, start=1)],
        von="felix",
    )


# --- Antworten ----------------------------------------------------------------------------


def test_antwort_belegt_zahl_nur_fuer_diese_bewerbung(tmp_path: Path) -> None:
    repository, profil_dir, a, b = _zwei_bewerbungen(tmp_path)
    assert _zeilen(TEXT_EINTRITT, pruef_fakten(repository, profil_dir, a)) == (
        "unbelegt (jahr): 2026",
    )

    _antworten(repository, a, "Frühester Eintritt 01.12.2026")

    assert _zeilen(TEXT_EINTRITT, pruef_fakten(repository, profil_dir, a)) == ()
    # Dieselbe Zahl bleibt fuer jede andere Bewerbung unbelegt.
    assert _zeilen(TEXT_EINTRITT, pruef_fakten(repository, profil_dir, b)) == (
        "unbelegt (jahr): 2026",
    )


def test_antwort_belegt_zahl_nur_mit_ihrem_folgewort(tmp_path: Path) -> None:
    repository, profil_dir, a, _ = _zwei_bewerbungen(tmp_path)
    _antworten(repository, a, "Frühester Eintritt 01.12.2026", "12 Agenten im Einsatz")

    ergebnis = pruef_fakten(repository, profil_dir, a)

    assert ("12", "agent") in ergebnis.zahl_kontexte
    assert _zeilen(TEXT_AGENTEN, ergebnis) == ()
    # "12 Agenten" belegt kein erfundenes "12 Jahre".
    assert any("unbelegt (zahl): 12" in zeile for zeile in _zeilen(TEXT_JAHRE, ergebnis))


def test_frage_und_antwort_sind_nicht_dasselbe(tmp_path: Path) -> None:
    """Belegt ist, was Felix antwortet — nicht, was die Frage nennt."""
    repository, profil_dir, a, _ = _zwei_bewerbungen(tmp_path)
    _antworten(repository, a, "Ja")

    assert fakten_texte(repository, a) == ("Ja",)
    assert "ja" in pruef_fakten(repository, profil_dir, a).korpus
    assert "eintritt" not in pruef_fakten(repository, profil_dir, a).korpus


def test_neueste_antwort_ersetzt_die_alte(tmp_path: Path) -> None:
    repository, profil_dir, a, _ = _zwei_bewerbungen(tmp_path)
    _antworten(repository, a, "Frühester Eintritt 01.12.2026", "12 Agenten im Einsatz")
    _antworten(repository, a, "Frühester Eintritt 01.01.2027")

    assert fakten_texte(repository, a) == ("Frühester Eintritt 01.01.2027", "12 Agenten im Einsatz")
    ergebnis = pruef_fakten(repository, profil_dir, a)
    assert _zeilen(TEXT_EINTRITT.replace("2026", "2027"), ergebnis) == ()
    # Die alte Antwort belegt nichts mehr.
    assert _zeilen(TEXT_EINTRITT, ergebnis) == ("unbelegt (jahr): 2026",)


# --- Feedback --------------------------------------------------------------------------------


def test_feedback_text_gilt_als_belegt(tmp_path: Path) -> None:
    repository, profil_dir, a, b = _zwei_bewerbungen(tmp_path)
    feedback_erfassen(
        repository, a, fassung=1, kommentar="Bitte den Eintritt ergänzen", text=None, von="felix"
    )
    assert fakten_texte(repository, a) == ()  # der Kommentar belegt nichts
    # Ein zweites Feedback nimmt die Zentrale erst an, wenn das erste beendet ist.
    offen = ueberarbeitung.offenes_feedback_lesen(repository, a)
    assert offen is not None
    with schreibtransaktion(repository):
        ueberarbeitung.abschliessen(
            repository, offen, ueberarbeitung.FEEDBACK_GESCHEITERT, akteur="zentrale"
        )

    feedback_erfassen(
        repository,
        a,
        fassung=1,
        kommentar=None,
        text="Ich kann ab dem 01.12.2026 beginnen.",
        von="felix",
    )

    assert fakten_texte(repository, a) == ("Ich kann ab dem 01.12.2026 beginnen.",)
    assert _zeilen(TEXT_EINTRITT, pruef_fakten(repository, profil_dir, a)) == ()
    assert fakten_texte(repository, b) == ()
    assert _zeilen(TEXT_EINTRITT, pruef_fakten(repository, profil_dir, b)) == (
        "unbelegt (jahr): 2026",
    )


def test_unlesbares_oder_leeres_feedback_belegt_nichts(tmp_path: Path) -> None:
    repository, _, a, _ = _zwei_bewerbungen(tmp_path)
    run_id = repository.get_application(a).run_id
    for nutzlast in ({"text": None}, {"text": "   "}, {"text": 7}, {"kommentar": "x"}, {}):
        repository.append_event(a, run_id, "feedback.erfasst", "test", nutzlast)
    repository.connection.execute(
        "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at)"
        " VALUES (?, ?, 'feedback.erfasst', 'test', 'kein json', '2026-10-27T00:00:00+00:00')",
        (a, run_id),
    )
    repository.connection.commit()

    assert fakten_texte(repository, a) == ()


# --- Standardwerte ----------------------------------------------------------------------------


def _standardwerte(ordner: Path, inhalt: str) -> Path:
    ordner.mkdir(parents=True, exist_ok=True)
    (ordner / "standardwerte.yaml").write_text(inhalt, encoding="utf-8")
    return ordner


def test_standardwerte(tmp_path: Path) -> None:
    # keine Datei -> nichts
    assert standardwerte_texte(tmp_path / "leer") == ()

    # alles null (so liefert die Vorlage sie aus) -> nichts
    nichts = _standardwerte(
        tmp_path / "null",
        "gehaltswunsch_brutto_jahr: null\nfruehester_eintritt: null\narbeitserlaubnis: null\n",
    )
    assert standardwerte_texte(nichts) == ()
    assert standardwerte_texte(_standardwerte(tmp_path / "leere-datei", "")) == ()
    assert standardwerte_texte(_standardwerte(tmp_path / "ohne-felder", "anderes: 1\n")) == ()
    assert standardwerte_texte(
        _standardwerte(tmp_path / "leer-str", 'arbeitserlaubnis: "  "\nfruehester_eintritt: ""\n')
    ) == ()

    # Gehalt: beide Schreibweisen; Eintritt: deutsch; Erlaubnis: unveraendert
    voll = _standardwerte(
        tmp_path / "voll",
        "gehaltswunsch_brutto_jahr: 72000\n"
        'fruehester_eintritt: "2026-12-01"\n'
        'arbeitserlaubnis: "EU-Bürger, keine Erlaubnis nötig"\n',
    )
    assert standardwerte_texte(voll) == (
        "72000 Euro",
        "72.000 Euro",
        "01.12.2026",
        "EU-Bürger, keine Erlaubnis nötig",
    )

    # YAML liest ein unquotiertes Datum als Datum; auch das wird "TT.MM.JJJJ".
    assert standardwerte_texte(
        _standardwerte(tmp_path / "datum", "fruehester_eintritt: 2026-11-01\n")
    ) == ("01.11.2026",)
    # Unter 1000 gibt es nur eine Schreibweise.
    assert standardwerte_texte(
        _standardwerte(tmp_path / "klein", "gehaltswunsch_brutto_jahr: 900\n")
    ) == ("900 Euro",)
    assert standardwerte_texte(
        _standardwerte(tmp_path / "million", "gehaltswunsch_brutto_jahr: 1234567\n")
    ) == ("1234567 Euro", "1.234.567 Euro")


@pytest.mark.parametrize(
    "inhalt",
    [
        "gehaltswunsch_brutto_jahr: viel\n",
        "gehaltswunsch_brutto_jahr: 72000.5\n",
        "gehaltswunsch_brutto_jahr: true\n",
        "gehaltswunsch_brutto_jahr: -5\n",
        "fruehester_eintritt: bald\n",
        'fruehester_eintritt: "2026-13-45"\n',
        "arbeitserlaubnis: 7\n",
        "- eine\n- Liste\n",
        "gehaltswunsch_brutto_jahr: [1\n",
    ],
    ids=[
        "gehalt-text",
        "gehalt-kommazahl",
        "gehalt-bool",
        "gehalt-negativ",
        "eintritt-text",
        "eintritt-kein-datum",
        "erlaubnis-zahl",
        "keine-zuordnung",
        "kein-yaml",
    ],
)
def test_kaputte_standardwerte_sind_ein_profilfehler(tmp_path: Path, inhalt: str) -> None:
    """Kein stilles Weglassen: Felix soll sehen, dass sein Wert nicht gilt."""
    ordner = _standardwerte(tmp_path / "kaputt", inhalt)

    with pytest.raises(profil.ProfileError, match="standardwerte.yaml"):
        standardwerte_texte(ordner)


def test_standardwerte_belegen_gehalt_fuer_jede_bewerbung(tmp_path: Path) -> None:
    repository, profil_dir, a, b = _zwei_bewerbungen(tmp_path)
    assert any("unbelegt" in zeile for zeile in _zeilen(TEXT_GEHALT, pruef_fakten(repository, profil_dir, a)))

    _standardwerte(profil_dir, "gehaltswunsch_brutto_jahr: 72000\n")

    for bewerbung in (a, b):
        assert _zeilen(TEXT_GEHALT, pruef_fakten(repository, profil_dir, bewerbung)) == ()
    # Die Zahl belegt nur ihr Folgewort: "72.000 Jahre" bleibt unbelegt.
    erfunden = TEXT_GEHALT.replace("Euro", "Jahre")
    assert any(
        "unbelegt (zahl): 72.000" in zeile
        for zeile in _zeilen(erfunden, pruef_fakten(repository, profil_dir, a))
    )


# --- pruef_fakten ------------------------------------------------------------------------------


def test_pruef_fakten_nimmt_das_profil_dazu_und_laesst_verbotene_unveraendert(
    tmp_path: Path,
) -> None:
    repository, profil_dir, a, _ = _zwei_bewerbungen(tmp_path)
    (profil_dir / "stil").mkdir()
    (profil_dir / "stil" / "verbotene_formulierungen.txt").write_text(
        "leidenschaftlich\n", encoding="utf-8"
    )
    _antworten(repository, a, "Frühester Eintritt 01.12.2026")
    _standardwerte(profil_dir, 'arbeitserlaubnis: "unbeschränkt"\n')

    ergebnis = pruef_fakten(repository, profil_dir, a)

    assert isinstance(ergebnis, PruefFakten)
    assert fakten.korpus(profil_dir) <= ergebnis.korpus
    assert {"2026", "unbeschränkt"} <= ergebnis.korpus
    assert fakten.zahl_kontexte(profil_dir) <= ergebnis.zahl_kontexte
    assert ergebnis.verboten == fakten.verbotene_formulierungen(profil_dir) == ("leidenschaftlich",)
    # Das Profil selbst bleibt unberuehrt (kein Zusatz haengt am Profil-Korpus).
    assert "2026" not in fakten.korpus(profil_dir)
    assert zusatzwerte(repository, profil_dir, a) == (
        "Frühester Eintritt 01.12.2026",
        "unbeschränkt",
    )


def test_pruef_fakten_ohne_zusatz_gleicht_dem_profil(tmp_path: Path) -> None:
    repository, profil_dir, _, b = _zwei_bewerbungen(tmp_path)

    ergebnis = pruef_fakten(repository, profil_dir, b)

    assert ergebnis.korpus == fakten.korpus(profil_dir)
    assert ergebnis.zahl_kontexte == fakten.zahl_kontexte(profil_dir)
    assert zusatzwerte(repository, profil_dir, b) == ()


def test_vereinige_ist_die_eine_vereinigung_und_laesst_die_eingaben_unberuehrt() -> None:
    korpus = {"python"}
    kontexte = {("12", "agent")}

    neuer_korpus, neue_kontexte = vereinige(
        korpus, kontexte, ("Frühester Eintritt 01.12.2026", "72.000 Euro")
    )

    assert {"python", "2026", "72.000", "frühester"} <= neuer_korpus
    assert neue_kontexte == {("12", "agent"), ("72.000", "euro")}
    assert (korpus, kontexte) == ({"python"}, {("12", "agent")})

    gleich_korpus, gleiche_kontexte = vereinige(korpus, kontexte, ())
    assert (gleich_korpus, gleiche_kontexte) == (korpus, kontexte)
    assert gleich_korpus is not korpus and gleiche_kontexte is not kontexte

    # Eine einmalig lesbare Folge (Generator) fuettert beide Teile.
    aus_generator = vereinige(set(), set(), (wert for wert in ["12 Agenten"]))
    assert "12" in aus_generator[0] and aus_generator[1] == {("12", "agent")}
