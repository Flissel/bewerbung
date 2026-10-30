"""Pruefnotiz, offene Fragen und Antworten (H2 Task 2).

Die Pruefnotiz haengt an genau einem Entwurf; die Antworten auf ihre Fragen
haengen an Bewerbung, Fassung und Frage. Beides sind Ereignisse im Protokoll."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    neue_bewerbung,
    profil_anlegen,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen, entwurf_fuer_version
from bewerbung.zentrale.freigaben import AKTEUR_PRAEFIX
from bewerbung.zentrale.pruefnotiz import (
    ANTWORT,
    MAX_ANTWORT,
    PRUEFNOTIZ,
    AntwortFehler,
    Frage,
    Pruefnotiz,
    antworten,
    antworten_erfassen,
    pruefnotiz_aus_eingabe,
    pruefnotiz_fuer_fassung,
    pruefnotiz_mit_zeit,
    pruefnotiz_setzen,
)


_ANDERE_STELLE = "https://jobs.example.test/stelle/2"


def _notiz(*fragen: str) -> Pruefnotiz:
    return pruefnotiz_aus_eingabe({"zusammenfassung": "Geprüft.", "fragen": list(fragen)})


def _eingereicht(
    repository: ZentraleRepository, text: str = TEXT_GUT, **kandidat: object
) -> tuple[str, str]:
    """Eine neue Bewerbung mit angenommenem Entwurf; (application_id, sha256)."""
    application_id = neue_bewerbung(repository, **kandidat)
    quittung = entwurf_einreichen(
        repository,
        application_id,
        text,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )
    assert quittung.angenommen, quittung
    return application_id, quittung.entwurf_sha256


def _wartend(tmp_path: Path) -> tuple[ZentraleRepository, str]:
    """Fassung 1 liegt zur Unterlagenfreigabe vor; die Notiz mit zwei Fragen
    (f1, f2) haengt an ihrem Entwurf."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id, _ = bis_zur_unterlagenfreigabe(repository, tmp_path / "applications", profil)
    entwurf = entwurf_fuer_version(repository, application_id, 1)
    assert entwurf is not None
    pruefnotiz_setzen(
        repository,
        application_id,
        entwurf_sha256=entwurf.sha256,
        notiz=_notiz("Wann ist der früheste Eintritt?", "Welches Gehalt?"),
    )
    return repository, application_id


def _ereignisse(repository: ZentraleRepository, application_id: str, typ: str):
    return [e for e in repository.list_events(application_id) if e.event_type == typ]


# --- pruefnotiz_aus_eingabe -------------------------------------------------------------


def test_pruefnotiz_grenzen() -> None:
    notiz = pruefnotiz_aus_eingabe(
        {"zusammenfassung": "Alles geprüft", "fragen": ["Wann?", "Wie viel?", "Wo?"]}
    )

    assert notiz.fragen == (Frage("f1", "Wann?"), Frage("f2", "Wie viel?"), Frage("f3", "Wo?"))
    assert notiz.geprueft == notiz.geaendert == notiz.quellen == ()

    ungueltig: list[object] = [
        {"zusammenfassung": "ok", "fragen": [f"Frage {n}?" for n in range(6)]},  # 6 Fragen
        {"zusammenfassung": "ok", "fragen": ["Wann\x00?"]},  # Steuerzeichen
        {"zusammenfassung": "ok", "fragen": ["Wann‮?"]},  # unsichtbares Formatzeichen
        {"zusammenfassung": "ok\x1b[31m"},
        {"zusammenfassung": "ok", "x": "unbekannter Schlüssel"},
        {"zusammenfassung": "ok", "fragen": [""]},  # leere Frage
        {"zusammenfassung": "ok", "fragen": ["   \n "]},  # nur Leerraum
        {"zusammenfassung": "ok", "fragen": ["x" * 301]},
        {"zusammenfassung": ""},
        {"zusammenfassung": "x" * 601},
        {"fragen": ["Wann?"]},  # Zusammenfassung fehlt
        {"zusammenfassung": "ok", "geprueft": ["x"] * 11},
        {"zusammenfassung": "ok", "geprueft": ["x" * 201]},
        {"zusammenfassung": "ok", "geaendert": ["x"] * 11},
        {"zusammenfassung": "ok", "geaendert": ["x" * 201]},
        {"zusammenfassung": "ok", "quellen": ["x"] * 6},
        {"zusammenfassung": "ok", "quellen": ["x" * 301]},
        {"zusammenfassung": "ok", "geprueft": "keine Liste"},
        {"zusammenfassung": "ok", "geprueft": [7]},
        {"zusammenfassung": 7},
        "keine Zuordnung",
        None,
        ["zusammenfassung"],
    ]
    for roh in ungueltig:
        with pytest.raises(ValueError):
            pruefnotiz_aus_eingabe(roh)


def test_pruefnotiz_nimmt_die_obergrenzen_an_und_macht_jede_zeichenkette_einzeilig() -> None:
    notiz = pruefnotiz_aus_eingabe(
        {
            "zusammenfassung": "z" * 600,
            "geprueft": ["g" * 200] * 10,
            "geaendert": ["a" * 200] * 10,
            "quellen": ["q" * 300] * 5,
            "fragen": ["f" * 300] * 5,
        }
    )
    assert [f.id for f in notiz.fragen] == ["f1", "f2", "f3", "f4", "f5"]
    assert (len(notiz.geprueft), len(notiz.geaendert), len(notiz.quellen)) == (10, 10, 5)

    einzeilig = pruefnotiz_aus_eingabe(
        {
            "zusammenfassung": "  Erste\nZeile \r\n  und\tzweite  ",
            "geprueft": ["Lebenslauf\n liegt bei"],
            "fragen": ["Wann\nkönnen  Sie?"],
        }
    )
    assert einzeilig.zusammenfassung == "Erste Zeile und zweite"
    assert einzeilig.geprueft == ("Lebenslauf liegt bei",)
    assert einzeilig.fragen == (Frage("f1", "Wann können Sie?"),)
    # Die Grenze zaehlt nach dem Zusammenfassen des Leerraums.
    assert pruefnotiz_aus_eingabe({"zusammenfassung": "x" * 600 + "   \n  "})


def test_pruefnotiz_meldungen_sind_deutsch_und_nennen_das_feld() -> None:
    with pytest.raises(ValueError, match="fragen.*höchstens 5"):
        pruefnotiz_aus_eingabe({"zusammenfassung": "ok", "fragen": ["a"] * 6})
    with pytest.raises(ValueError, match="Schlüssel.*'x'"):
        pruefnotiz_aus_eingabe({"zusammenfassung": "ok", "x": 1})
    with pytest.raises(ValueError, match="Zusammenfassung"):
        pruefnotiz_aus_eingabe({})


def test_pruefnotiz_als_dict_ist_json_und_traegt_die_ids() -> None:
    notiz = pruefnotiz_aus_eingabe(
        {
            "zusammenfassung": "Geprüft.",
            "geprueft": ["Lebenslauf"],
            "geaendert": ["Anrede"],
            "quellen": ["profil/master.yaml"],
            "fragen": ["Wann?"],
        }
    )

    assert json.loads(json.dumps(notiz.als_dict())) == {
        "zusammenfassung": "Geprüft.",
        "geprueft": ["Lebenslauf"],
        "geaendert": ["Anrede"],
        "quellen": ["profil/master.yaml"],
        "fragen": [{"id": "f1", "frage": "Wann?"}],
    }


# --- pruefnotiz_setzen / pruefnotiz_fuer_fassung ------------------------------------------


def test_pruefnotiz_haengt_am_entwurf_der_fassung(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id, sha_eins = _eingereicht(repository)
    anderer, _ = _eingereicht(repository, url=_ANDERE_STELLE, firma="Zweite GmbH")
    assert pruefnotiz_fuer_fassung(repository, application_id, 1) is None

    pruefnotiz_setzen(repository, application_id, entwurf_sha256=sha_eins, notiz=_notiz("Wann?"))

    assert pruefnotiz_fuer_fassung(repository, application_id, 1) == _notiz("Wann?")
    # Eine andere Bewerbung und eine Fassung ohne Entwurf haben keine Notiz.
    assert pruefnotiz_fuer_fassung(repository, anderer, 1) is None
    assert pruefnotiz_fuer_fassung(repository, application_id, 2) is None
    ereignis = _ereignisse(repository, application_id, PRUEFNOTIZ)[0]
    assert ereignis.actor == "hermes"
    assert ereignis.payload == {
        "entwurf_sha256": sha_eins,
        "notiz": _notiz("Wann?").als_dict(),
    }

    # Ein neuer Entwurf derselben Fassung ersetzt den alten: seine Notiz gilt,
    # die des alten Entwurfs nicht mehr.
    zweiter = entwurf_einreichen(
        repository,
        application_id,
        TEXT_ZWEI,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )
    assert zweiter.angenommen and zweiter.entwurf_sha256 != sha_eins
    assert pruefnotiz_fuer_fassung(repository, application_id, 1) is None

    pruefnotiz_setzen(
        repository, application_id, entwurf_sha256=zweiter.entwurf_sha256, notiz=_notiz("Wo?")
    )
    pruefnotiz_setzen(
        repository,
        application_id,
        entwurf_sha256=zweiter.entwurf_sha256,
        notiz=_notiz("Wohin?"),
        von="hermes-2",
    )
    # Die juengste Notiz zum Entwurf gewinnt.
    assert pruefnotiz_fuer_fassung(repository, application_id, 1) == _notiz("Wohin?")


def test_pruefnotiz_mit_zeit_nennt_den_zeitpunkt_der_juengsten_notiz(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id, sha = _eingereicht(repository)
    assert pruefnotiz_mit_zeit(repository, application_id, 1) is None

    pruefnotiz_setzen(repository, application_id, entwurf_sha256=sha, notiz=_notiz("Wann?"))
    pruefnotiz_setzen(repository, application_id, entwurf_sha256=sha, notiz=_notiz("Wo?"))
    neueste = _ereignisse(repository, application_id, PRUEFNOTIZ)[-1]

    assert pruefnotiz_mit_zeit(repository, application_id, 1) == (_notiz("Wo?"), neueste.created_at)
    # Dieselbe Notiz, die `pruefnotiz_fuer_fassung` liefert; eine Fassung ohne Entwurf hat keine.
    assert pruefnotiz_fuer_fassung(repository, application_id, 1) == _notiz("Wo?")
    assert pruefnotiz_mit_zeit(repository, application_id, 2) is None

    # Eine unlesbare juengere Notiz wird uebergangen; die Zeit ist die der lesbaren.
    repository.append_event(
        application_id,
        repository.get_application(application_id).run_id,
        PRUEFNOTIZ,
        "test",
        {"entwurf_sha256": sha, "notiz": {"zusammenfassung": 7, "fragen": "x"}},
    )
    assert pruefnotiz_mit_zeit(repository, application_id, 1) == (_notiz("Wo?"), neueste.created_at)


def test_pruefnotiz_setzen_kennt_nur_vorhandene_bewerbungen(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    with pytest.raises(KeyError):
        pruefnotiz_setzen(
            repository, "bw-unbekannt", entwurf_sha256="sha256:abc", notiz=_notiz("Wann?")
        )
    assert pruefnotiz_fuer_fassung(repository, "bw-unbekannt", 1) is None


def test_unlesbare_notiz_wird_uebergangen(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id, sha = _eingereicht(repository)
    pruefnotiz_setzen(repository, application_id, entwurf_sha256=sha, notiz=_notiz("Wann?"))
    run_id = repository.get_application(application_id).run_id
    # Neuere Ereignisse mit kaputter Nutzlast: weder JSON-Objekt noch passende Form.
    repository.connection.execute(
        "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at)"
        " VALUES (?, ?, ?, 'test', ?, '2026-10-27T00:00:00+00:00')",
        (application_id, run_id, PRUEFNOTIZ, "kein json"),
    )
    repository.connection.commit()
    repository.append_event(
        application_id,
        run_id,
        PRUEFNOTIZ,
        "test",
        {"entwurf_sha256": sha, "notiz": {"zusammenfassung": 7, "fragen": "x"}},
    )

    assert pruefnotiz_fuer_fassung(repository, application_id, 1) == _notiz("Wann?")


# --- antworten_erfassen / antworten -------------------------------------------------------


def test_antworten_erfassen_schreibt_je_antwort_ein_ereignis(tmp_path: Path) -> None:
    repository, application_id = _wartend(tmp_path)

    anzahl = antworten_erfassen(
        repository,
        application_id,
        fassung=1,
        antworten=[("f1", "  Frühester Eintritt 01.12.2026  "), ("f2", "72000 Euro")],
        von="felix",
    )

    assert anzahl == 2
    ereignisse = _ereignisse(repository, application_id, ANTWORT)
    assert [e.actor for e in ereignisse] == [f"{AKTEUR_PRAEFIX}felix"] * 2
    assert [e.payload for e in ereignisse] == [
        {
            "fassung": 1,
            "frage_id": "f1",
            "frage": "Wann ist der früheste Eintritt?",
            "antwort": "Frühester Eintritt 01.12.2026",
            "von": "felix",
        },
        {
            "fassung": 1,
            "frage_id": "f2",
            "frage": "Welches Gehalt?",
            "antwort": "72000 Euro",
            "von": "felix",
        },
    ]
    # Antworten sind Daten: kein Zustandswechsel, kein Kommando.
    assert repository.list_pending_commands() == []
    assert (
        repository.get_application(application_id).status.value
        == "wartet_auf_unterlagenfreigabe"
    )


def test_antworten_veraltete_fassung_und_unbekannte_frage(tmp_path: Path) -> None:
    repository, application_id = _wartend(tmp_path)

    def fehler(antworten_: list[tuple[str, str]], fassung: int = 1) -> str:
        with pytest.raises(AntwortFehler) as ausnahme:
            antworten_erfassen(
                repository, application_id, fassung=fassung, antworten=antworten_, von="felix"
            )
        assert isinstance(ausnahme.value, ValueError)
        return ausnahme.value.code

    assert fehler([("f1", "ok")], fassung=2) == "fassung_veraltet"
    assert fehler([("f1", "ok")], fassung=0) == "fassung_veraltet"
    assert fehler([("f1", "ok"), ("f3", "gibt es nicht")]) == "frage_unbekannt"
    assert fehler([("F1", "ok")]) == "frage_unbekannt"
    assert fehler([("f1", "ok"), ("f2", "")]) == "antwort_ungueltig"
    assert fehler([("f1", "   \n ")]) == "antwort_ungueltig"
    assert fehler([("f1", "x" * (MAX_ANTWORT + 1))]) == "antwort_ungueltig"
    assert fehler([("f1", "mit\x00Steuerzeichen")]) == "antwort_ungueltig"
    assert fehler([("f1", "zwei\nZeilen")]) == "antwort_ungueltig"
    assert fehler([("f1", "unsichtbar​")]) == "antwort_ungueltig"
    assert fehler([("f1", 7)]) == "antwort_ungueltig"  # type: ignore[list-item]

    # Eine ungueltige Antwort unter gueltigen schreibt gar nichts.
    assert _ereignisse(repository, application_id, ANTWORT) == []

    # Genau die Obergrenze ist noch gueltig.
    assert (
        antworten_erfassen(
            repository,
            application_id,
            fassung=1,
            antworten=[("f1", "x" * MAX_ANTWORT)],
            von="felix",
        )
        == 1
    )


def test_antworten_ohne_notiz_oder_ausserhalb_des_wartezustands(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    # Wartend, aber ohne Notiz: keine Frage ist bekannt. (Der Tick verarbeitet
    # alles, was ansteht; darum zuerst diese, dann die Bewerbung in `neu`.)
    profil = profil_anlegen(tmp_path / "profil")
    ohne_notiz, _ = bis_zur_unterlagenfreigabe(repository, tmp_path / "applications", profil)
    # Entwurf liegt vor, die Verarbeitung hat noch nicht gelaufen: Zustand `neu`.
    application_id, sha = _eingereicht(repository, url=_ANDERE_STELLE, firma="Zweite GmbH")
    pruefnotiz_setzen(repository, application_id, entwurf_sha256=sha, notiz=_notiz("Wann?"))

    for fassung in (0, 1):
        with pytest.raises(AntwortFehler) as nicht_wartend:
            antworten_erfassen(
                repository, application_id, fassung=fassung, antworten=[("f1", "x")], von="felix"
            )
        assert nicht_wartend.value.code == "fassung_veraltet"

    with pytest.raises(AntwortFehler) as unbekannt:
        antworten_erfassen(
            repository, ohne_notiz, fassung=1, antworten=[("f1", "x")], von="felix"
        )
    assert unbekannt.value.code == "frage_unbekannt"

    with pytest.raises(KeyError):
        antworten_erfassen(
            repository, "bw-unbekannt", fassung=1, antworten=[("f1", "x")], von="felix"
        )
    assert _ereignisse(repository, application_id, ANTWORT) == []
    assert _ereignisse(repository, ohne_notiz, ANTWORT) == []


def test_antworten_erfassen_schreibt_alles_oder_nichts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, application_id = _wartend(tmp_path)
    echt = repository._insert_event
    aufrufe: list[str] = []

    def zweiter_schlaegt_fehl(*argumente, **optionen):
        aufrufe.append(argumente[2])
        if len(aufrufe) == 2:
            raise RuntimeError("Platte voll")
        return echt(*argumente, **optionen)

    monkeypatch.setattr(repository, "_insert_event", zweiter_schlaegt_fehl)

    with pytest.raises(RuntimeError):
        antworten_erfassen(
            repository,
            application_id,
            fassung=1,
            antworten=[("f1", "erste"), ("f2", "zweite")],
            von="felix",
        )

    assert aufrufe == [ANTWORT, ANTWORT]
    assert not repository.connection.in_transaction
    assert _ereignisse(repository, application_id, ANTWORT) == []


def test_antworten_liefert_je_frage_nur_die_neueste(tmp_path: Path) -> None:
    repository, application_id = _wartend(tmp_path)
    antworten_erfassen(
        repository, application_id, fassung=1, antworten=[("f1", "erste"), ("f2", "zwei")], von="a"
    )
    antworten_erfassen(
        repository, application_id, fassung=1, antworten=[("f1", "geändert")], von="felix"
    )
    run_id = repository.get_application(application_id).run_id
    # Eine spaetere Fassung zaehlt eigenstaendig; unlesbare Zeilen fallen weg.
    repository.append_event(
        application_id,
        run_id,
        ANTWORT,
        "test",
        {"fassung": 2, "frage_id": "f1", "frage": "Neu?", "antwort": "Ja", "von": "felix"},
    )
    repository.append_event(application_id, run_id, ANTWORT, "test", {"antwort": 7})

    ergebnis = antworten(repository, application_id)

    assert [(a["fassung"], a["frage_id"], a["antwort"], a["von"]) for a in ergebnis] == [
        (1, "f1", "geändert", "felix"),
        (1, "f2", "zwei", "a"),
        (2, "f1", "Ja", "felix"),
    ]
    assert ergebnis[0]["frage"] == "Wann ist der früheste Eintritt?"
    assert all(set(a) == {"fassung", "frage_id", "frage", "antwort", "von", "am"} for a in ergebnis)
    assert all(isinstance(a["am"], str) and a["am"] for a in ergebnis)
    assert antworten(repository, "bw-unbekannt") == []
