from datetime import date, datetime, timezone

from bewerbung.filter import Rejection
from bewerbung.models import Job
from bewerbung.report import weekly
from bewerbung.sources import SourceError

SINCE = date(2026, 7, 27)


def make_job(company: str = "Acme", title: str = "AI Engineer") -> Job:
    return Job(
        source="arbeitsagentur", company=company, title=title, location="München",
        remote=False, url="https://x.example/1", description="d",
        posted_at=date(2026, 8, 1), fetched_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
    )


def test_report_lists_every_kept_job_with_company_and_title():
    text = weekly([make_job()], [], [], SINCE)
    assert "Acme" in text
    assert "AI Engineer" in text


def test_report_states_the_counts():
    text = weekly([make_job(), make_job("Beta")], [(make_job("Gamma"), Rejection("x", "y"))], [], SINCE)
    assert "2" in text
    assert "1" in text


def test_source_errors_appear_prominently():
    text = weekly([], [], [SourceError("remoteok", "-", "ConnectError: weg")], SINCE)
    assert "remoteok" in text
    assert "ConnectError: weg" in text


def test_a_run_without_results_but_with_errors_does_not_read_as_success():
    text = weekly([], [], [SourceError("arbeitsagentur", "AI", "Timeout")], SINCE)
    assert "Quellen mit Fehlern" in text
    assert "Timeout" in text


def test_a_clean_empty_run_says_so_plainly():
    text = weekly([], [], [], SINCE)
    assert "Keine neuen Treffer" in text


def test_rejected_jobs_are_summarised_by_rule():
    # Abweichung vom Brief (angeordnet): max_required_years darf nicht nur gezaehlt
    # werden, weil eine aussortierte Stelle sonst spurlos verschwindet und die Regel
    # strukturell nicht aufloesen kann, wessen Erfahrung ("Firmenhistorie" vs.
    # "Anforderung") gemeint war. Andere Regeln (hier title_blocklist) bleiben eine
    # reine Zaehlung, weil dort die Ablehnung eindeutig ist.
    rejected = [
        (make_job("A"), Rejection("title_blocklist", "Titel enthält 'Praktikum'")),
        (make_job("B"), Rejection("title_blocklist", "Titel enthält 'Praktikum'")),
        (make_job("C"), Rejection("max_required_years", "verlangt 8 Jahre Erfahrung")),
    ]
    text = weekly([], rejected, [], SINCE)
    # title_blocklist bleibt eine Zaehlung ...
    assert "title_blocklist: 2" in text
    # ... max_required_years wird stattdessen einzeln aufgelistet: Firma, Titel, Grund.
    assert "max_required_years" in text
    assert "C" in text
    assert "verlangt 8 Jahre Erfahrung" in text


def test_a_job_rejected_for_required_years_is_listed_individually_with_company_and_title():
    rejected = [
        (make_job("Foo GmbH", "Senior AI Engineer"), Rejection("max_required_years", "verlangt 12 Jahre Erfahrung")),
    ]
    text = weekly([], rejected, [], SINCE)
    assert "Foo GmbH" in text
    assert "Senior AI Engineer" in text
    assert "verlangt 12 Jahre Erfahrung" in text


def test_identical_errors_are_collapsed_with_a_count():
    """Der taegliche Task laeuft mehrfach; derselbe Quellausfall steht dann
    mehrfach identisch in der Fehlerdatei. Am 2026-08-04 fuellten so 28
    Zeilen den Report, die dieselben sechs Ausfaelle beschrieben."""
    dieselbe = SourceError("arbeitsagentur", "AI Engineer", "404 Not Found")
    text = weekly([], [], [dieselbe, dieselbe, dieselbe], SINCE)
    assert text.count("404 Not Found") == 1
    assert "3×" in text or "(3" in text


def test_different_errors_stay_separate():
    a = SourceError("arbeitsagentur", "AI Engineer", "404")
    b = SourceError("remoteok", "-", "Timeout")
    text = weekly([], [], [a, b], SINCE)
    assert "arbeitsagentur" in text and "remoteok" in text


def test_the_error_headline_counts_distinct_failures_not_repetitions():
    dieselbe = SourceError("arbeitsagentur", "AI Engineer", "404")
    andere = SourceError("remoteok", "-", "Timeout")
    text = weekly([], [], [dieselbe, dieselbe, andere], SINCE)
    assert "Quellen mit Fehlern (2)" in text


def test_already_evaluated_jobs_are_named_as_skipped():
    """Bewertetes soll nicht erneut Kontext kosten — aber auch nicht spurlos
    fehlen, sonst wirkt der Report unvollstaendig."""
    text = weekly([make_job()], [], [], SINCE, schon_bewertet=12)
    assert "12" in text
    assert "bewertet" in text.lower()


def test_no_skip_line_when_nothing_was_evaluated_before():
    text = weekly([make_job()], [], [], SINCE, schon_bewertet=0)
    assert "schon bewertet" not in text.lower()


def test_due_follow_ups_are_listed():
    """Faellige Nachfassungen standen bisher nur in der Anleitung — im Report
    tauchten sie nicht auf, also sah sie niemand."""
    faellig = [
        {"firma": "Acme GmbH", "rolle": "AI Engineer",
         "versendet_am": "2026-07-01", "follow_up_am": "2026-07-15",
         "status": "versendet"},
    ]
    text = weekly([], [], [], SINCE, nachfassen=faellig)
    assert "Acme GmbH" in text
    assert "nachfass" in text.lower()


def test_no_follow_up_section_when_nothing_is_due():
    text = weekly([], [], [], SINCE, nachfassen=[])
    assert "nachfass" not in text.lower()


def test_the_follow_up_entry_names_how_long_ago_it_was_sent():
    faellig = [{"firma": "Acme", "rolle": "Dev", "versendet_am": "2026-07-01",
                "follow_up_am": "2026-07-15", "status": "versendet"}]
    text = weekly([], [], [], SINCE, nachfassen=faellig)
    assert "2026-07-01" in text
