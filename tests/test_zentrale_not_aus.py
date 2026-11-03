"""Not-Aus (A2, Task 2, Schema 9): ein Schalter, der den autonomen Versand und jeden
Mail-Versand anhaelt. Er kommt aus `bot.env` (`BEWERBUNG_NOT_AUS`) oder aus dem Pult;
der Wert aus `bot.env` gilt immer, das Pult kann ihn nicht loesen."""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import AKTEUR_PRAEFIX
from bewerbung.zentrale.not_aus import (
    MAX_GRUND,
    UMGEBUNG,
    NotAus,
    not_aus_lesen,
    not_aus_setzen,
    umgebung_not_aus,
)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


def _eintraege(repo: ZentraleRepository) -> int:
    return int(repo.connection.execute("SELECT COUNT(*) FROM not_aus").fetchone()[0])


def test_konstanten() -> None:
    assert UMGEBUNG == "BEWERBUNG_NOT_AUS"
    assert MAX_GRUND == 500


def test_not_aus_anfangs_aus(repo: ZentraleRepository) -> None:
    zustand = not_aus_lesen(repo, umgebung=False)

    assert zustand.an is False
    assert zustand.quelle is None
    assert (zustand.von, zustand.seit, zustand.grund) == (None, None, None)
    assert zustand.als_dict() == {"an": False, "quelle": None, "von": None, "seit": None, "grund": None}


def test_not_aus_setzen_und_loesen(repo: ZentraleRepository) -> None:
    gesetzt = not_aus_setzen(repo, an=True, von="felix", grund="Test")

    assert gesetzt.an is True
    assert gesetzt.quelle == "pult"
    assert gesetzt.von == "sales-ui:felix" == f"{AKTEUR_PRAEFIX}felix"
    assert gesetzt.grund == "Test"
    assert not_aus_lesen(repo, umgebung=False) == gesetzt

    geloest = not_aus_setzen(repo, an=False, von="anna@example.org", grund=None)

    assert geloest.an is False
    assert geloest.quelle == "pult"  # gesetzt wurde er einmal, nur gilt er nicht mehr
    assert geloest.von == "sales-ui:anna@example.org"
    assert geloest.grund is None
    assert not_aus_lesen(repo, umgebung=False) == geloest
    assert _eintraege(repo) == 2  # der alte Eintrag bleibt als Spur stehen


def test_juengster_eintrag_gilt(repo: ZentraleRepository) -> None:
    for an, von in ((True, "a"), (False, "b"), (True, "c"), (False, "d"), (True, "e")):
        not_aus_setzen(repo, an=an, von=von, grund=None)

    zustand = not_aus_lesen(repo, umgebung=False)

    assert (zustand.an, zustand.von) == (True, "sales-ui:e")
    not_aus_setzen(repo, an=False, von="f", grund=None)
    assert not_aus_lesen(repo, umgebung=False).an is False


def test_seit_ist_utc_und_von_jetzt(repo: ZentraleRepository) -> None:
    vorher = datetime.now().astimezone()

    zustand = not_aus_setzen(repo, an=True, von="felix", grund=None)

    assert zustand.seit is not None
    seit = datetime.fromisoformat(zustand.seit)
    assert seit.utcoffset() == timedelta(0)
    assert abs(seit - vorher) < timedelta(minutes=1)
    assert repo.connection.execute("SELECT gesetzt_am FROM not_aus").fetchone()[0] == zustand.seit


def test_umgebung_schlaegt_pult(repo: ZentraleRepository) -> None:
    not_aus_setzen(repo, an=True, von="felix", grund="Pult")
    not_aus_setzen(repo, an=False, von="felix", grund="Pult loest")

    aus_umgebung = not_aus_lesen(repo, umgebung=True)

    assert aus_umgebung.an is True
    assert aus_umgebung.quelle == "bot.env"
    assert (aus_umgebung.von, aus_umgebung.seit, aus_umgebung.grund) == (None, None, None)
    # Ohne den Wert aus bot.env gilt wieder, was das Pult sagt.
    assert not_aus_lesen(repo, umgebung=False).an is False


def test_umgebung_gilt_auch_ohne_eintrag(repo: ZentraleRepository) -> None:
    zustand = not_aus_lesen(repo, umgebung=True)

    assert (zustand.an, zustand.quelle) == (True, "bot.env")
    assert _eintraege(repo) == 0


def test_loesen_im_pult_aendert_die_umgebung_nicht(repo: ZentraleRepository) -> None:
    not_aus_setzen(repo, an=False, von="felix", grund="loesen")

    assert not_aus_lesen(repo, umgebung=True).an is True


@pytest.mark.parametrize("wert", ["", None, "0", "aus", "  ", " 0 ", 0, False])
def test_umgebung_wert_aus(wert: object) -> None:
    assert umgebung_not_aus(wert) is False


@pytest.mark.parametrize("wert", ["1", "an", " 1 ", "an\n", 1])
def test_umgebung_wert_an(wert: object) -> None:
    assert umgebung_not_aus(wert) is True


@pytest.mark.parametrize("wert", ["vielleicht", "2", "true", "ja", "geheim-0815"])
def test_umgebung_wert_unbekannt(wert: str) -> None:
    with pytest.raises(ValueError) as fehler:
        umgebung_not_aus(wert)

    meldung = str(fehler.value)
    assert "BEWERBUNG_NOT_AUS" in meldung
    assert wert not in meldung
    assert wert.strip() not in meldung


@pytest.mark.parametrize(
    "von",
    ["", "fe lix", "fe:lix", "fe\nlix", "felix\n", "<b>", "felix/..", "x" * 61, "föhn", None, 7],
)
def test_not_aus_eingaben_von(repo: ZentraleRepository, von: object) -> None:
    with pytest.raises(ValueError, match="von"):
        not_aus_setzen(repo, an=True, von=von, grund="ok")  # type: ignore[arg-type]

    assert _eintraege(repo) == 0


@pytest.mark.parametrize(
    "grund",
    [
        "zwei\nZeilen",
        "Ende\n",
        "Wagen\rrücklauf",
        "Tab\tulator",
        "Nullbreite​leer",
        "Zeilentrenner hier",
        "x" * (MAX_GRUND + 1),
        42,
    ],
)
def test_not_aus_eingaben_grund(repo: ZentraleRepository, grund: object) -> None:
    with pytest.raises(ValueError, match="grund"):
        not_aus_setzen(repo, an=True, von="felix", grund=grund)  # type: ignore[arg-type]

    assert _eintraege(repo) == 0
    assert not_aus_lesen(repo, umgebung=False).quelle is None


def test_not_aus_eingaben_an_der_grenze(repo: ZentraleRepository) -> None:
    zustand = not_aus_setzen(repo, an=True, von="x" * 60, grund="ä" * MAX_GRUND)

    assert zustand.von == AKTEUR_PRAEFIX + "x" * 60
    assert zustand.grund == "ä" * MAX_GRUND


@pytest.mark.parametrize("grund", [None, "", "   "])
def test_not_aus_leerer_grund_ist_kein_grund(repo: ZentraleRepository, grund: str | None) -> None:
    zustand = not_aus_setzen(repo, an=True, von="felix", grund=grund)

    assert zustand.grund is None
    assert repo.connection.execute("SELECT grund FROM not_aus").fetchone()[0] is None


@pytest.mark.parametrize("an", [1, 0, "ja", None])
def test_not_aus_an_muss_ein_bool_sein(repo: ZentraleRepository, an: object) -> None:
    with pytest.raises(TypeError):
        not_aus_setzen(repo, an=an, von="felix", grund=None)  # type: ignore[arg-type]

    assert _eintraege(repo) == 0


def test_not_aus_setzen_rollt_bei_einem_fehler_zurueck(repo: ZentraleRepository) -> None:
    repo.connection.execute("DROP TABLE not_aus")
    repo.connection.commit()

    with pytest.raises(sqlite3.OperationalError):  # die Tabelle fehlt
        not_aus_setzen(repo, an=True, von="felix", grund=None)

    assert not repo.connection.in_transaction


def test_als_dict_und_unveraenderlich(repo: ZentraleRepository) -> None:
    zustand = not_aus_setzen(repo, an=True, von="felix", grund="Test")

    assert zustand.als_dict() == {
        "an": True,
        "quelle": "pult",
        "von": "sales-ui:felix",
        "seit": zustand.seit,
        "grund": "Test",
    }
    assert isinstance(zustand, NotAus)
    with pytest.raises(dataclasses.FrozenInstanceError):
        zustand.an = False  # type: ignore[misc]
