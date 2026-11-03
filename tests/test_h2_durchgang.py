"""H2 als Ganzes (modulübergreifend, keine Mocks der Zentrale): Lauf anfordern, Hermes' Auswahl
und Schreiben über die echten Werkzeuge, die Werkstatt (Tick) macht die Karte, Felix beantwortet
die offene Frage der Prüfnotiz, und die Antwort belegt eine Zahl für jede spätere Prüfung.

Nur das, was nicht zur Zentrale gehört, ist ersetzt: der PDF-Bau (`pdf_attrappe`, kein
LibreOffice), die Seitenzählung (eine Seite), das Netz (es gibt hier keines) und die Uhr.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from bot_hilfen import (
    ANZEIGE,
    BRIEF,
    profil_anlegen,
    tick,
    werkstatt_runtime,
)
from bewerbung import fakten
from bewerbung.anschreiben import Brief
from bewerbung.zentrale import laeufe
from bewerbung.zentrale.agent_werkzeuge import (
    AgentUmgebung,
    auswahl_abschliessen,
    bewertung_einreichen,
    entwurf_vorlegen,
)
from bewerbung.zentrale.aufnahme import job_id_fuer
from bewerbung.zentrale.bewerbungsfakten import pruef_fakten, zusatzwerte
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import pflichtpruefung
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.pruefnotiz import antworten_erfassen
from bewerbung.zentrale.pult_daten import offene_bewerbungen

HEUTE = date(2026, 10, 27)
DATUM = "München, 27.10.2026"  # Ort aus der Adresse des Testprofils, Tag aus HEUTE
URL = "https://jobs.example.test/stelle/1"
# Ohne unbelegtes Hauptwort: Die Pflichtpruefung nennt kein Wort zum Sichten (A2.1, Task 3), die
# Pruefnotiz muss also nichts abhaken.
TEXT = "Mit Python habe ich Automatisierung umgesetzt. Ich freue mich darauf, Sie kennenzulernen."
# Dieselbe Behauptung mit einer Zahl, die das Profil nicht kennt: erst die Antwort belegt sie.
TEXT_MIT_ZAHL = "Mit Python habe ich 8 Jahre Erfahrung in der Automatisierung gesammelt."
FRAGE = "Wie viele Jahre Python-Erfahrung darf der Brief nennen?"
ANTWORT = "Ich arbeite seit 8 Jahren mit Python."
NOTIZ = {
    "zusammenfassung": "Pflichtprüfung bestanden, eine Zahl fehlt im Profil.",
    "geprueft": ["Zahlen gegen das Profil"],
    "fragen": [FRAGE],
}


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


def _brief() -> dict[str, object]:
    return {**BRIEF.als_dict(), "datum": DATUM}


def test_ein_lauf_von_der_auswahl_bis_zur_antwort_auf_die_frage(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    profil_pfad = profil_anlegen(tmp_path / "profil")
    profil_dir = profil_pfad.parent
    umgebung = AgentUmgebung(
        profil_dir=profil_dir,
        kandidaten_dir=tmp_path / "kandidaten",
        heute=lambda: HEUTE,
        seiten=lambda _anschreiben, _brief: 1,
    )
    umgebung.kandidaten_dir.mkdir()
    (umgebung.kandidaten_dir / "20261027T040312Z.jsonl").write_text(
        json.dumps(
            {
                "url": URL,
                "firma": "Beispiel GmbH",
                "titel": "Automation Engineer (m/w/d)",
                "ort": "München",
                "quelle": "arbeitsagentur",
                "jd_text": ANZEIGE,
                "gefunden_am": "2026-10-27T04:03:12Z",
                "vermittler": False,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    # 1. Felix fordert einen Lauf an, der Treiber holt die Auswahl.
    lauf = laeufe.lauf_anfordern(repo, von="sales-ui:felix", ziel=1)
    auswahl = laeufe.aufgabe_holen(repo)
    assert (auswahl.art, auswahl.lauf_id, auswahl.ziel) == ("auswahl", lauf.lauf_id, 1)
    assert auswahl.schritt_id is not None

    # 2. Hermes bewertet die Stelle und schliesst die Auswahl ab.
    bewertung = bewertung_einreichen(
        repo,
        umgebung,
        lauf_id=lauf.lauf_id,
        kandidat_id=job_id_fuer(URL),
        score=4.3,
        bericht="## Rolle\nAutomation Engineer. Python und Automatisierung passen.",
        kanal="portal",
        groesste_luecke="Wenig Cloud-Betrieb",
        stellenart="ai_developer",
    )
    application_id = bewertung["application_id"]
    assert isinstance(application_id, str)
    assert (bewertung["ergebnis"], bewertung["angelegt"], bewertung["ziel"]) == ("angelegt", 1, 1)
    auswahl_abschliessen(repo, umgebung, lauf_id=lauf.lauf_id, begruendung="Eine Stelle passt.")
    assert laeufe.schritt_beenden(
        repo, auswahl.schritt_id, exit_code=0, dauer_s=5.0, modellaufrufe=4, kontingent=False, zeitlimit=False
    ) == "ok"

    # 3. Der Treiber holt das Schreiben, Hermes legt Entwurf und Prüfnotiz mit einer Frage vor.
    schreiben = laeufe.aufgabe_holen(repo)
    assert (schreiben.art, schreiben.application_id) == ("schreiben", application_id)
    assert schreiben.schritt_id is not None
    vorgelegt = entwurf_vorlegen(
        repo,
        umgebung,
        application_id=application_id,
        anschreiben=TEXT,
        brief=_brief(),
        pruefnotiz=NOTIZ,
    )
    assert vorgelegt["vorgelegt"] is True, vorgelegt
    # Der Bericht der Bewertung traegt die Stellenart, der angenommene Entwurf seine Merkmale.
    ereignisse = {e.event_type: e for e in repo.list_events(application_id)}
    assert ereignisse["bewertung.bericht"].payload["stellenart"] == "ai_developer"
    merkmale = ereignisse["merkmale.erfasst"].payload
    assert set(merkmale) == {"woerter", "stil_stand"} and merkmale["woerter"] > 0
    assert laeufe.schritt_beenden(
        repo, schreiben.schritt_id, exit_code=0, dauer_s=30.0, modellaufrufe=9, kontingent=False, zeitlimit=False
    ) == "ok"
    stand = laeufe.lauf_uebersicht(repo)["lauf"]["bewerbungen"][0]["stand"]
    assert stand == "wird_verarbeitet"  # eingereicht, die Werkstatt hat noch keine Karte gemacht
    assert laeufe.aufgabe_holen(repo) == laeufe.Aufgabe("nichts")
    assert laeufe.letzter_lauf(repo).status == "fertig"  # type: ignore[union-attr]

    # 4. Die Werkstatt (Tick) verarbeitet den Entwurf: dieselben Fakten wie die Annahme.
    artefakte = tmp_path / "applications"
    ergebnis = tick(
        werkstatt_runtime(
            repo,
            artefakte,
            profil_pfad,
            korpus=fakten.korpus,
            zahl_kontexte=frozenset(fakten.zahl_kontexte(profil_dir)),
            verboten=fakten.verbotene_formulierungen(profil_dir),
            zusatzfakten=lambda kennung: zusatzwerte(repo, profil_dir, kennung),
        )
    )
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    assert bewerbung.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert laeufe.lauf_uebersicht(repo)["lauf"]["bewerbungen"][0]["stand"] == "vorgelegt"

    # 5. Die Karte zeigt die Prüfnotiz mit der offenen Frage.
    (karte,) = offene_bewerbungen(repo, artifact_root=artefakte)
    assert karte.application_id == application_id
    assert karte.pruefnotiz is not None
    assert karte.pruefnotiz["zusammenfassung"] == NOTIZ["zusammenfassung"]
    (frage,) = karte.pruefnotiz["fragen"]
    assert frage["frage"] == FRAGE
    assert frage["antwort"] is None

    # Vor der Antwort ist die Zahl unbelegt, ...
    vorher = _pruefe(repo, profil_dir, application_id, TEXT_MIT_ZAHL)
    assert vorher.zeilen and any("8" in zeile for zeile in vorher.zeilen), vorher.zeilen

    # 6. Felix antwortet im Pult.
    assert (
        antworten_erfassen(
            repo,
            application_id,
            fassung=karte.fassung,
            antworten=[(frage["id"], ANTWORT)],
            von="felix",
        )
        == 1
    )

    # 7. Die Karte zeigt die Antwort an der Frage, ...
    (danach,) = offene_bewerbungen(repo, artifact_root=artefakte)
    assert danach.pruefnotiz is not None
    (beantwortet,) = danach.pruefnotiz["fragen"]
    assert (beantwortet["id"], beantwortet["antwort"]) == (frage["id"], ANTWORT)

    # ... und die Zahl aus der Antwort besteht Faktenpruefung und Pflichtpruefung dieser Bewerbung.
    nachher = _pruefe(repo, profil_dir, application_id, TEXT_MIT_ZAHL)
    assert nachher.zeilen == (), nachher.zeilen
    # Nur fuer diese Bewerbung: eine andere Bewerbung kennt die Antwort nicht.
    fremd = pruef_fakten(repo, profil_dir, "bw-co-unbekannt")
    assert ("8", "jahr") not in fremd.zahl_kontexte


def _pruefe(repo: ZentraleRepository, profil_dir: Path, application_id: str, anschreiben: str):
    pruef = pruef_fakten(repo, profil_dir, application_id)
    return pflichtpruefung(
        anschreiben,
        Brief.aus_dict(_brief()),
        ANZEIGE,
        korpus=pruef.korpus,
        zahl_kontexte=pruef.zahl_kontexte,
        verboten=pruef.verboten,
    )
