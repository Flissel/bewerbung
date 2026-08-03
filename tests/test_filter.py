from datetime import date, datetime, timedelta, timezone

import pytest

from bewerbung.filter import check, max_required_years, split
from bewerbung.models import Job

TODAY = date(2026, 8, 3)
RULES = {
    "title_blocklist": ["Praktikum", "Werkstudent", "Ausbildung"],
    "blocked_companies": ["Nervfirma GmbH"],
    "max_required_years": 4,
    "reapply_block_days": 90,
}


def make_job(**overrides) -> Job:
    defaults = dict(
        source="arbeitsagentur", company="Acme", title="AI Engineer",
        location="80331 München", remote=False, url="https://x.example/1",
        description="Wir suchen Verstärkung.", posted_at=date(2026, 8, 1),
        fetched_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
    )
    defaults.update(overrides)
    return Job(**defaults)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Mindestens 3 Jahre Erfahrung", 3),
        ("3-5 Jahre Berufserfahrung", 5),
        ("5+ years of experience", 5),
        ("mindestens 2 Jahren Praxis, ideal 7 Jahre Erfahrung", 7),
        ("Keine Angabe zur Erfahrung", None),
        ("Wir bieten 30 Tage Urlaub", None),
        # Die Jahresangabe zaehlt nur mit nachgestelltem Erfahrungswort.
        # "ideal 7 Jahre" ohne dieses Wort bleibt bewusst unberuecksichtigt.
        ("Ab 2 Jahren Erfahrung, ideal 7 Jahre", 2),
        # Review-Runde 1: das Erfahrungswort muss als eigenstaendiges Wort
        # (Wortgrenze) folgen, nicht als Teilstring in einem Kompositum wie
        # "Branchenerfahrung". Sonst schlaegt die Regex auf Firmenbio-Saetze
        # an, die die eigene Firmengeschichte beschreiben statt Anforderungen
        # an Bewerber:innen zu stellen.
        ("Die Firma bietet mit über 20 Jahren Branchenerfahrung exzellenten Service", None),
        # Review-Runde 1: "3 bis 5 Jahre" (Wort "bis", mit Leerzeichen) muss
        # ueber eine echte Alternative erkannt werden, nicht ueber eine
        # Zeichenklasse "[-–bis]", die zufaellig auch auf Buchstabensuppe wie
        # "sbi" anspringen wuerde. Die Schreibweise ohne Leerzeichen ("3-5
        # Jahre") deckt bereits der Fall "3-5 Jahre Berufserfahrung" oben ab.
        ("Gesucht: 3 bis 5 Jahre Erfahrung im Bereich Data Science", 5),
    ],
)
def test_max_required_years_reads_the_highest_demand(text, expected):
    assert max_required_years(text) == expected


def test_a_clean_job_passes():
    assert check(make_job(), RULES, {}, TODAY) is None


def test_a_blocked_title_word_is_rejected():
    rejection = check(make_job(title="Praktikum Data Science"), RULES, {}, TODAY)
    assert rejection is not None and rejection.rule == "title_blocklist"


def test_the_title_blocklist_ignores_case():
    assert check(make_job(title="werkstudent backend"), RULES, {}, TODAY) is not None


def test_a_blocklist_word_embedded_in_a_longer_word_is_not_rejected():
    # Reviewer-Beispiel: eine Beratungsrolle FUER Ausbildung ist keine
    # Ausbildungsstelle. "Ausbildung" darf nur als eigenstaendiges Wort
    # zaehlen, nicht als Teilstring von "Berufsausbildungsberater".
    assert check(make_job(title="Berufsausbildungsberater gesucht"), RULES, {}, TODAY) is None


def test_a_multi_word_blocklist_term_still_matches():
    rules = {**RULES, "title_blocklist": ["Duales Studium"]}
    rejection = check(make_job(title="Duales Studium BWL (m/w/d)"), rules, {}, TODAY)
    assert rejection is not None and rejection.rule == "title_blocklist"


def test_a_blocked_company_is_rejected():
    rejection = check(make_job(company="Nervfirma GmbH"), RULES, {}, TODAY)
    assert rejection is not None and rejection.rule == "blocked_companies"


def test_too_many_required_years_is_rejected():
    job = make_job(description="Mindestens 8 Jahre Erfahrung erforderlich")
    rejection = check(job, RULES, {}, TODAY)
    assert rejection is not None and rejection.rule == "max_required_years"


def test_years_at_the_threshold_still_pass():
    assert check(make_job(description="4 Jahre Erfahrung"), RULES, {}, TODAY) is None


def test_a_recent_application_to_the_same_company_is_rejected():
    applied = {"acme": date(2026, 7, 1)}
    rejection = check(make_job(), RULES, applied, TODAY)
    assert rejection is not None and rejection.rule == "reapply_block_days"


def test_an_old_application_to_the_same_company_no_longer_blocks():
    applied = {"acme": date(2026, 1, 1)}
    assert check(make_job(), RULES, applied, TODAY) is None


def test_a_reapplication_exactly_at_the_threshold_still_passes():
    applied = {"acme": TODAY - timedelta(days=90)}
    assert check(make_job(), RULES, applied, TODAY) is None


def test_a_reapplication_one_day_inside_the_threshold_is_rejected():
    applied = {"acme": TODAY - timedelta(days=89)}
    rejection = check(make_job(), RULES, applied, TODAY)
    assert rejection is not None and rejection.rule == "reapply_block_days"


def test_split_separates_kept_from_rejected():
    jobs = [make_job(), make_job(title="Praktikum", url="https://x.example/2")]
    kept, rejected = split(jobs, RULES, {}, TODAY)
    assert len(kept) == 1
    assert len(rejected) == 1
    assert rejected[0][1].rule == "title_blocklist"
