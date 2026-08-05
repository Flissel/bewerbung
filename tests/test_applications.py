"""Tests fuer die Bewerbungshistorie.

Ohne diese Datei laeuft die 90-Tage-Sperre gegen Doppelbewerbungen ins Leere:
`filter.check` bekommt ein leeres Dict und blockiert nie. Geschrieben wurde sie
bisher von niemandem — die Anleitung sagte nur, die Sitzung solle eine Zeile
anhaengen, ohne Formatpruefung.
"""

from datetime import date

import pytest

from bewerbung.store import (
    ApplicationError,
    append_application,
    letzte_bewerbung_je_firma,
    read_applications,
)


def eintrag(**overrides) -> dict:
    basis = dict(
        job_id="a1b2c3d4",
        firma="Acme GmbH",
        rolle="AI Engineer",
        kanal="portal",
        versendet_am="2026-08-04",
    )
    basis.update(overrides)
    return basis


# ------------------------------------------------------------- Schreiben

def test_writes_and_reads_back_one_application(tmp_path):
    path = tmp_path / "applications.jsonl"
    append_application(path, eintrag())
    gelesen = read_applications(path)
    assert len(gelesen) == 1
    assert gelesen[0]["firma"] == "Acme GmbH"


def test_creates_the_parent_directory(tmp_path):
    path = tmp_path / "state" / "applications.jsonl"
    append_application(path, eintrag())
    assert path.exists()


def test_appends_instead_of_overwriting(tmp_path):
    path = tmp_path / "applications.jsonl"
    append_application(path, eintrag())
    append_application(path, eintrag(firma="Beta GmbH", job_id="zzz"))
    assert len(read_applications(path)) == 2


def test_sets_status_versendet_by_default(tmp_path):
    path = tmp_path / "applications.jsonl"
    append_application(path, eintrag())
    assert read_applications(path)[0]["status"] == "versendet"


def test_computes_a_follow_up_date_when_none_is_given(tmp_path):
    """Ohne Nachfassdatum erscheint die Bewerbung nie in der Wiedervorlage."""
    path = tmp_path / "applications.jsonl"
    append_application(path, eintrag(versendet_am="2026-08-04"))
    assert read_applications(path)[0]["follow_up_am"] == "2026-08-18"


def test_keeps_an_explicit_follow_up_date(tmp_path):
    path = tmp_path / "applications.jsonl"
    append_application(path, eintrag(follow_up_am="2026-09-01"))
    assert read_applications(path)[0]["follow_up_am"] == "2026-09-01"


# -------------------------------------------------------------- Pruefung

@pytest.mark.parametrize("fehlend", ["job_id", "firma", "rolle", "kanal", "versendet_am"])
def test_a_missing_required_field_is_refused(tmp_path, fehlend):
    daten = eintrag()
    del daten[fehlend]
    with pytest.raises(ApplicationError, match=fehlend):
        append_application(tmp_path / "a.jsonl", daten)


def test_an_empty_required_field_is_refused(tmp_path):
    with pytest.raises(ApplicationError, match="firma"):
        append_application(tmp_path / "a.jsonl", eintrag(firma="   "))


def test_an_unknown_channel_is_refused(tmp_path):
    with pytest.raises(ApplicationError, match="kanal"):
        append_application(tmp_path / "a.jsonl", eintrag(kanal="brieftaube"))


def test_a_malformed_date_is_refused(tmp_path):
    with pytest.raises(ApplicationError, match="versendet_am"):
        append_application(tmp_path / "a.jsonl", eintrag(versendet_am="04.08.2026"))


def test_nothing_is_written_when_validation_fails(tmp_path):
    """Sonst stuende eine halbe Zeile in der Datei, die spaeter jede Lesung
    stoert."""
    path = tmp_path / "a.jsonl"
    with pytest.raises(ApplicationError):
        append_application(path, eintrag(kanal="brieftaube"))
    assert not path.exists()


# ---------------------------------------------------------------- Lesen

def test_reading_a_missing_file_gives_an_empty_list(tmp_path):
    assert read_applications(tmp_path / "fehlt.jsonl") == []


def test_a_broken_line_does_not_hide_the_valid_ones(tmp_path):
    path = tmp_path / "a.jsonl"
    append_application(path, eintrag())
    with path.open("a", encoding="utf-8") as fh:
        fh.write("{kaputt\n")
    append_application(path, eintrag(firma="Beta", job_id="zzz"))
    assert len(read_applications(path)) == 2


# ------------------------------------------------ Speist die Sperre

def test_letzte_bewerbung_je_firma_normalises_the_company_name(tmp_path):
    path = tmp_path / "a.jsonl"
    append_application(path, eintrag(firma="  ACME GmbH  "))
    assert letzte_bewerbung_je_firma(path) == {"acme gmbh": date(2026, 8, 4)}


def test_letzte_bewerbung_je_firma_keeps_the_most_recent(tmp_path):
    path = tmp_path / "a.jsonl"
    append_application(path, eintrag(versendet_am="2026-05-01"))
    append_application(path, eintrag(versendet_am="2026-08-04", job_id="zzz"))
    assert letzte_bewerbung_je_firma(path)["acme gmbh"] == date(2026, 8, 4)


def test_lauf_id_wird_uebernommen(tmp_path):
    """Der Rueckimport aus dem Container braucht einen echten Schluessel fuer
    die Doppelerkennung. Das Freitextfeld notiz dafuer zu missbrauchen waere
    zerbrechlich: Der Nutzer pflegt die Datei auch von Hand."""
    pfad = tmp_path / "applications.jsonl"
    eintrag = append_application(
        pfad,
        {
            "job_id": "j1",
            "firma": "ADAC",
            "rolle": "R",
            "kanal": "portal",
            "versendet_am": "2026-08-05",
            "lauf_id": "abc123",
        },
    )
    assert eintrag["lauf_id"] == "abc123"
    assert read_applications(pfad)[0]["lauf_id"] == "abc123"


def test_lauf_id_ist_optional(tmp_path):
    eintrag = append_application(
        tmp_path / "applications.jsonl",
        {
            "job_id": "j1",
            "firma": "ADAC",
            "rolle": "R",
            "kanal": "email",
            "versendet_am": "2026-08-05",
        },
    )
    assert eintrag["lauf_id"] == ""


# -- Schlusspruefung: rohes AttributeError bei nicht-String lauf_id ---------
#
# Befund: (eintrag.get("lauf_id") or "").strip() nahm an, lauf_id sei immer
# eine Zeichenkette oder leer. Eine von Hand gepflegte laeufe.jsonl (der
# Rueckimport-Pfad aus dem Container) kann lauf_id aber z.B. als Zahl
# fuehren - das liess ein rohes AttributeError durch cmd_portal_import
# entkommen statt eines gefangenen ApplicationError, anders als bei jedem
# anderen Feld dieser Funktion.


def test_a_non_string_lauf_id_is_refused(tmp_path):
    with pytest.raises(ApplicationError, match="lauf_id"):
        append_application(tmp_path / "a.jsonl", eintrag(lauf_id=12345))


def test_nothing_is_written_when_lauf_id_is_not_a_string(tmp_path):
    path = tmp_path / "a.jsonl"
    with pytest.raises(ApplicationError):
        append_application(path, eintrag(lauf_id=12345))
    assert not path.exists()


def test_the_reapply_block_actually_bites_after_an_entry(tmp_path):
    """Der eigentliche Zweck der Datei: dieselbe Firma faellt danach aus dem
    Report."""
    from datetime import datetime, timezone

    from bewerbung.filter import check
    from bewerbung.models import Job

    path = tmp_path / "a.jsonl"
    append_application(path, eintrag(versendet_am="2026-08-01"))

    job = Job(source="careers", company="Acme GmbH", title="AI Engineer",
              location="München", remote=False, url="https://x.example/1",
              description="", posted_at=None,
              fetched_at=datetime(2026, 8, 4, tzinfo=timezone.utc))
    regeln = {"reapply_block_days": 90}

    ergebnis = check(job, regeln, letzte_bewerbung_je_firma(path), date(2026, 8, 4))

    assert ergebnis is not None
    assert ergebnis.rule == "reapply_block_days"
