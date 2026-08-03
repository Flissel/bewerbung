from bewerbung.verify import extract_claims, uncovered

CORPUS = {
    "python", "typescript", "bmw", "2013", "2016", "la_fungus_search",
    "docker", "32", "150", "software", "agenten",
}


def test_extract_claims_finds_years():
    kinds = {(c.kind, c.text) for c in extract_claims("Von 2013 bis 2016 bei BMW.")}
    assert ("jahr", "2013") in kinds
    assert ("jahr", "2016") in kinds


def test_extract_claims_finds_plain_numbers():
    assert ("zahl", "32") in {(c.kind, c.text) for c in extract_claims("Ich betreibe 32 MCP-Server.")}


def test_extract_claims_does_not_report_a_year_as_a_plain_number():
    kinds = {(c.kind, c.text) for c in extract_claims("Im Jahr 2013.")}
    assert ("zahl", "2013") not in kinds


def test_extract_claims_finds_capitalised_terms():
    texts = {c.text for c in extract_claims("Ich nutze Python und Docker täglich.")}
    assert "Python" in texts
    assert "Docker" in texts


def test_common_german_filler_words_are_not_claims():
    assert extract_claims("Deshalb passe ich gut zu Ihnen.") == []


def test_the_german_salutation_and_closing_produce_no_claims():
    assert extract_claims("Sehr geehrte Damen und Herren, mit freundlichen Grüßen.") == []


def test_a_fully_covered_text_has_no_findings():
    text = "Von 2013 bis 2016 war ich bei BMW. Ich arbeite mit Python und Docker."
    assert uncovered(text, CORPUS, set()) == []


def test_an_invented_year_is_reported():
    findings = uncovered("Seit 2011 entwickle ich Software.", CORPUS, set())
    assert [f.text for f in findings] == ["2011"]


def test_an_invented_number_is_reported():
    assert [f.text for f in uncovered("Ich habe 400 Agenten gebaut.", CORPUS, set())] == ["400"]


def test_an_invented_technology_is_reported():
    assert [f.text for f in uncovered("Ich beherrsche Kubernetes.", CORPUS, set())] == ["Kubernetes"]


def test_an_invented_term_at_the_start_of_a_sentence_is_still_reported():
    """Regression: eine Satzanfang-Ausnahme liesse erfundene Begriffe durch,
    sobald der Satz mit ihnen beginnt."""
    assert [f.text for f in uncovered("Kubernetes betreibe ich täglich.", CORPUS, set())] == ["Kubernetes"]


def test_terms_from_the_job_posting_are_allowed():
    assert uncovered("Ich beherrsche Kubernetes.", CORPUS, {"kubernetes"}) == []


def test_the_check_is_case_insensitive():
    assert uncovered("Ich nutze PYTHON.", CORPUS, set()) == []


def test_each_uncovered_term_is_reported_only_once():
    findings = uncovered("Kubernetes hier, Kubernetes dort.", CORPUS, set())
    assert len(findings) == 1
