"""Tests fuer die Relevanz-Vorsortierung.

Der Bestand lag am 2026-08-04 bei 1101 Stellen, ein erheblicher Teil davon
Hausmeister-, Kinderbetreuungs- und Kostenschaetzer-Stellen aus dem globalen
Remote-Board. Der Vorfilter kannte bisher nur Titel-Sperrwoerter, gesperrte
Firmen, Erfahrungsjahre und die Wiederbewerbungssperre — keine fachliche
Relevanz. Die grobe Sortierung stand nur in der Anleitung und wurde damit jede
Woche neu vom Modell gemacht.

Fehlerrichtung wie bei den Erfahrungsjahren: lieber eine unpassende Stelle
durchlassen als eine passende verlieren. Eine aussortierte Stelle sieht der
Nutzer nie wieder.
"""

from datetime import date, datetime, timezone

import pytest

from bewerbung.filter import check, ist_fachlich_relevant, split
from bewerbung.models import Job

HEUTE = date(2026, 8, 4)
SIGNALE = ["engineer", "developer", "entwickler", "software", "ai", "ki",
           "ml", "machine learning", "data", "python", "architekt", "devops"]
REGELN = {"relevanz_signalwoerter": SIGNALE}


def job(titel: str, **overrides) -> Job:
    daten = dict(
        source="careers", company="Acme", title=titel, location="München",
        remote=False, url="https://x.example/" + titel[:6], description="",
        posted_at=None, fetched_at=datetime(2026, 8, 4, tzinfo=timezone.utc),
    )
    daten.update(overrides)
    return Job(**daten)


# ------------------------------------------------------- Signalworterkennung

@pytest.mark.parametrize("titel", [
    "AI Engineer",
    "Senior Software Developer",
    "Softwareentwickler Python (m/w/d)",
    "Machine Learning Engineer",
    "Data Engineer",
    "DevOps Engineer",
    "Solutions Architekt",
    "KI-Entwickler",
])
def test_relevant_titles_pass(titel):
    assert ist_fachlich_relevant(titel, SIGNALE) is True


@pytest.mark.parametrize("titel", [
    "Hausmeister",
    "Nanny / Kinderbetreuung",
    "Estimator",
    "Vertriebsmitarbeiter Aussendienst",
    "Pflegefachkraft",
    "Buchhalter",
])
def test_irrelevant_titles_are_sorted_out(titel):
    assert ist_fachlich_relevant(titel, SIGNALE) is False


def test_matching_ignores_case():
    assert ist_fachlich_relevant("SENIOR AI ENGINEER", SIGNALE) is True


def test_matching_works_inside_german_compounds():
    """Deutsche Zusammensetzungen sind der Normalfall: 'Softwareentwickler'
    enthaelt 'software', aber nicht als eigenes Wort."""
    assert ist_fachlich_relevant("Softwareentwicklerin", SIGNALE) is True


def test_short_signals_do_not_match_inside_unrelated_words():
    """'ai' und 'ml' sind kurz. Ohne Wortgrenze wuerden sie in 'Trainer',
    'Sailor' oder 'Immobilienmakler' zufaellig treffen und die Sortierung
    wertlos machen."""
    for titel in ["Trainer", "Sailor", "Immobilienmakler", "Email Marketing Manager"]:
        assert ist_fachlich_relevant(titel, ["ai", "ml"]) is False, titel


def test_an_empty_signal_list_keeps_everything():
    """Ohne konfigurierte Signalwoerter darf die Regel nichts aussortieren."""
    assert ist_fachlich_relevant("Hausmeister", []) is True


def test_an_empty_title_is_kept():
    """Fehlender Titel ist ein Datenproblem, kein Grund zum Verwerfen."""
    assert ist_fachlich_relevant("", SIGNALE) is True


# ------------------------------------------------------- Einbindung im Filter

def test_check_rejects_an_irrelevant_job_with_its_own_rule():
    ergebnis = check(job("Hausmeister"), REGELN, {}, HEUTE)
    assert ergebnis is not None
    assert ergebnis.rule == "relevanz"


def test_check_keeps_a_relevant_job():
    assert check(job("AI Engineer"), REGELN, {}, HEUTE) is None


def test_the_rule_is_off_when_not_configured():
    """Bestehende Konfigurationen ohne den Schluessel duerfen sich nicht
    ploetzlich anders verhalten."""
    assert check(job("Hausmeister"), {}, {}, HEUTE) is None


def test_split_counts_the_sorted_out_jobs_instead_of_dropping_them():
    """Aussortiertes wird gezaehlt und benannt, nicht stillschweigend
    verschluckt — dieselbe Regel wie bei den uebrigen Filtern."""
    jobs = [job("AI Engineer"), job("Hausmeister"), job("Nanny")]
    kept, rejected = split(jobs, REGELN, {}, HEUTE)
    assert [j.title for j in kept] == ["AI Engineer"]
    assert sorted(r.rule for _, r in rejected) == ["relevanz", "relevanz"]


def test_the_rejection_names_the_title(tmp_path):
    ergebnis = check(job("Hausmeister"), REGELN, {}, HEUTE)
    assert "Hausmeister" in ergebnis.detail
