from bewerbung.verify import extract_claims, uncovered, zahlen_mit_kontext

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


# --- Fix-Runde 1 (Review nach Task 8) -----------------------------------
#
# Reviewer-Messung an drei echten Anschreiben (283 Woerter, ausschliesslich
# belegte Fakten): 33 Fehlalarme. Groesster Hebel: deutsche Bindestrich-
# Komposita ("Python-Kenntnisse", "BMW-Ausbildung") wurden als Ganzes gegen
# den Corpus geprueft statt Segment fuer Segment.


def test_a_hyphenated_compound_of_a_covered_term_and_a_stopword_is_covered():
    assert uncovered("Meine Python-Kenntnisse sind stark.", CORPUS, set()) == []


def test_a_hyphenated_compound_with_an_invented_segment_is_reported():
    findings = uncovered("Ich betreibe einen Kubernetes-Cluster.", CORPUS, set())
    assert [f.text for f in findings] == ["Kubernetes-Cluster"]


def test_a_hyphenated_term_that_is_itself_in_the_corpus_is_covered():
    """Ein Fachbegriff, der selbst mit Bindestrich im Corpus steht (z.B. ein
    Skill wie 'MCP-Server'), darf nicht durch ein zufaellig unbelegtes
    Segment auseinandergerissen werden."""
    corpus = CORPUS | {"mcp-server"}
    assert uncovered("Ich administriere den MCP-Server.", corpus, set()) == []


def test_additional_sentence_openers_without_fact_content_are_not_claims():
    """Reviewer-Fund: Fehlalarme waren fast ausschliesslich grossgeschriebene
    Satzanfaenge ohne Faktengehalt (Zuvor, Bereits, Anschliessend, ...)."""
    text = (
        "Zuvor war ich dort. Bereits davor half ich mit. Anschließend ging ich weiter. "
        "Aktuell bin ich hier. Fachlich bin ich sicher. Davor war es anders. "
        "Insgesamt war es gut. Kurz gesagt, es passt. Technisch bin ich fit. "
        "Ebenso bin ich sicher. Persönlich bin ich froh."
    )
    assert extract_claims(text) == []


def test_ss_and_sharp_s_are_only_equated_via_casefold_not_lower():
    """Regression: '.casefold()' faltet 'ss' auf 'ss (ß->ss)', '.lower()' nicht.
    Eine SYMMETRISCHE Ersetzung aller '.casefold()'-Aufrufe in verify.py durch
    '.lower()' (die naheliegende 'Vereinfachung') darf diesen Test nicht mehr
    gruen lassen, selbst wenn beide Seiten des Vergleichs gleichermassen
    umgestellt werden - anders als bei einer einseitigen Aenderung reicht hier
    reine Konsistenz zwischen den Vergleichsseiten nicht aus, weil der Corpus-
    Eintrag woertlich 'ß' schreibt und der Anschreiben-Text woertlich 'ss'."""
    assert uncovered("Ich habe einen Abschluss.", {"abschluß"}, set()) == []


def test_a_day_month_pair_in_a_german_date_is_not_reported_as_a_number():
    """TT.MM.JJJJ: der Tag-Monat-Teil steht nie im Corpus, weil das Profil
    Daten als JJJJ-MM fuehrt. Nur die Jahreszahl ist eine pruefbare Behauptung."""
    kinds = {(c.kind, c.text) for c in extract_claims("Am 13.09.2013 habe ich bei BMW begonnen.")}
    assert ("zahl", "13.09") not in kinds
    assert ("jahr", "2013") in kinds


# --- Fix-Runde 1, zweiter Durchgang -------------------------------------
#
# Erste Messung an den drei Anschreiben (siehe Bericht): 33 -> 24 Fundstellen.
# Die verbleibenden 24 zerfallen in zwei Gruppen: (a) unvollstaendig befuellte
# Kategorien, die im Code schon existieren (Anrede/Gruszformel, Pronomen/
# Artikel) - z.B. "Mein" (Nominativ) fehlte neben "meine"/"meinen"/"meiner",
# "Ihrem" (Dativ) fehlte neben "Ihre"/"Ihren"/"Ihrer"/"Ihr"/"Ihnen", Monatsnamen
# fehlten komplett, alternative Gruszformeln ("Liebes Team", "Freundliche
# Gruesze", "Herzliche Gruesze") fehlten. Das wird hier nachgezogen - risikolos,
# weil keiner dieser Begriffe je eine erfundene Tatsachenbehauptung waere.
# (b) generische Substantive (Projekt, Thema, Gelegenheit, Frontend, ...) -
# die bleiben bewusst unangetastet, siehe Bericht/CONCERNS.


def test_month_names_are_not_claims():
    text = (
        "Im Januar, im Februar, im März, im April, im Mai, im Juni, im Juli, "
        "im August, im September, im Oktober, im November und im Dezember war ich dort."
    )
    assert extract_claims(text) == []


def test_extended_possessive_pronoun_forms_are_not_claims():
    assert extract_claims("Mein Team ist klasse, Ihrem Team ist das auch klar.") == []


def test_greeting_closing_variants_are_not_claims():
    assert extract_claims("Freundliche Grüße") == []
    assert extract_claims("Herzliche Grüße") == []
    assert extract_claims("Beste Grüße") == []
    assert extract_claims("Viele Grüße") == []
    assert extract_claims("Liebes Team,") == []


# --- Fix-Runde 2 (Nach-Review der Fix-Runde 1) --------------------------
#
# Befund: die _DATE-Regex prueft nur die Ziffernanzahl, nicht ob Tag und
# Monat gueltige Kalenderwerte sind. Dadurch wurde jeder Zahlenwert im
# Format TT.MM. komplett von der Zahlenpruefung ausgenommen, sobald eine
# belegte Jahreszahl dahinter stand - "42.99.1996" waere unsichtbar
# geworden. Gewaehlter Weg: _DATE auf gueltige Bereiche eingeengt
# (Tag 1-31, Monat 1-12), siehe Bericht fuer die Begruendung.


def test_a_valid_calendar_date_still_excludes_the_day_month_pair_from_zahl():
    kinds = {(c.kind, c.text) for c in extract_claims("Am 13.09.2013 habe ich bei BMW begonnen.")}
    assert ("zahl", "13.09") not in kinds
    assert ("jahr", "2013") in kinds


def test_an_invalid_calendar_date_no_longer_hides_the_number():
    """Regression: ein Monat > 12 (oder ein Tag > 31) ist kein echtes Datum -
    die Zahl muss weiter als 'zahl' gemeldet werden, auch wenn eine belegte
    Jahreszahl direkt danach folgt."""
    kinds = {(c.kind, c.text) for c in extract_claims("Am 42.99.1996 habe ich begonnen.")}
    assert ("zahl", "42.99") in kinds


def test_day_zero_and_month_zero_are_not_treated_as_a_valid_date():
    kinds = {(c.kind, c.text) for c in extract_claims("Am 00.00.1996 habe ich begonnen.")}
    assert ("zahl", "00.00") in kinds


def test_known_limitation_a_calendar_valid_but_fabricated_day_month_with_a_covered_year_is_not_caught():
    """Dokumentierte Grenze, keine Zusicherung: Tag und Monat sind hier beide
    einzeln kalendarisch gueltig (31. Dezember existiert), die Jahreszahl 1996
    ist belegt (Geburtsjahr im Profil) - aber dass ausgerechnet DIESER Tag
    gemeint ist, kann die Pruefung nicht wissen, weil das Profil Daten nur auf
    Monatsgenauigkeit (JJJJ-MM) fuehrt, nie auf Tagesgenauigkeit. Der
    Tag-Monat-Teil bleibt deshalb unsichtbar, wenn er kalendarisch gueltig
    aussieht - das ist eine Grenze der Datengrundlage, kein Regex-Bug."""
    findings = uncovered("Am 31.12.1996 habe ich begonnen.", {"1996"}, set())
    assert [f.text for f in findings] == []


# --- M3 Task 4: ISO-Daten, Uhrzeiten, Zahl mit Folgewort -------------------
#
# M1-Ruling: Monat und Tag aus "2024-06" / "2026-08-05" sowie Stunde und
# Minute aus "12:34" sind keine Zahlenbehauptungen - sonst landen sie ueber
# korpus_aus_werten im Korpus und belegen "12 Jahre Erfahrung". Die
# Jahreszahl bleibt eine Behauptung, wie beim deutschen Datum.


def test_month_and_day_of_an_iso_date_are_not_numbers():
    kinds = {(c.kind, c.text) for c in extract_claims("Seit 2024-06, Abgabe am 2026-08-05.")}
    assert ("jahr", "2024") in kinds and ("jahr", "2026") in kinds
    assert [text for kind, text in kinds if kind == "zahl"] == []


def test_hours_and_minutes_of_a_time_are_not_numbers():
    kinds = {(c.kind, c.text) for c in extract_claims("Termin um 9:30 oder 12:34 Uhr.")}
    assert [text for kind, text in kinds if kind == "zahl"] == []


def test_an_invalid_iso_month_or_time_still_reports_the_number():
    kinds = {(c.kind, c.text) for c in extract_claims("Stand 2025-13, Quote 25:61.")}
    assert {("zahl", "13"), ("zahl", "25"), ("zahl", "61")} <= kinds
    assert ("jahr", "2025") in kinds


def test_zahlen_mit_kontext_reads_the_word_after_each_number():
    assert zahlen_mit_kontext(
        "Ich habe 42 Agenten, 20 — Spaces, 400+ Nutzer, 35 % weniger und 12."
    ) == [("42", "agent"), ("20", "space"), ("400", "nutze"), ("35", "wenig"), ("12", None)]


def test_zahlen_mit_kontext_keeps_short_words_whole_and_folds_case():
    assert zahlen_mit_kontext("3,5 ms und 7 GRÖSSEN") == [("3,5", "ms"), ("7", "gröss")]


def test_zahlen_mit_kontext_sees_exactly_the_numbers_extract_claims_reports():
    text = "Seit 2024 mit 12 Agenten, am 05.08.2026 um 12:34, Stand 2025-12."
    zahlen = [zahl for zahl, _stamm in zahlen_mit_kontext(text)]
    assert zahlen == [c.text for c in extract_claims(text) if c.kind == "zahl"] == ["12"]


def test_a_line_break_ends_the_context_of_a_number():
    assert zahlen_mit_kontext("Agenten: 42\nNächste Zeile") == [("42", None)]


def test_the_same_number_is_reported_once_per_occurrence():
    assert zahlen_mit_kontext("12 Agenten und 12 Jahre") == [("12", "agent"), ("12", "jahre")]


# --- M3 Task 4, Fix-Runde 1 ---------------------------------------------------


def test_brackets_quotes_and_markup_do_not_hide_the_word_after_a_number():
    """I1: jedes Zeichen ausser Satzzeichen und Zeilenumbruch wird uebersprungen."""
    for text in ("20 (Jahre)", "20 „Jahre“", "20 «Jahre»", "20 *Jahre*", "20 | Jahre", "20/Jahre"):
        assert zahlen_mit_kontext(text) == [("20", "jahre")], text


def test_profile_side_bold_numbers_and_table_cells_yield_pairs():
    assert zahlen_mit_kontext("**7** Tools") == [("7", "tools")]
    assert zahlen_mit_kontext("| 9 | Repos |") == [("9", "repos")]


def test_clause_punctuation_and_line_breaks_still_end_the_context():
    for text in ("Agenten: 42.", "42. Agenten", "20, Jahre", "20; Jahre", "42\nAgenten", "42\r\nAgenten"):
        assert [stamm for _zahl, stamm in zahlen_mit_kontext(text)] == [None], text


def test_numbers_with_an_attached_unit_or_more_than_six_digits_are_claims():
    """I3: "10x", "40h", "100GB", "42Agenten" und lange Zahlen sind Zahlen -
    auf der Profil- wie auf der Entwurfsseite (dieselbe Funktion)."""
    claims = extract_claims("10x schneller, 40h, 100GB, 42Agenten, 12345678 Zeilen")
    assert [c.text for c in claims if c.kind == "zahl"] == ["10", "40", "100", "42", "12345678"]
    assert zahlen_mit_kontext("100GB und 42Agenten") == [("100", "gb"), ("42", "agent")]


def test_a_year_with_an_attached_unit_is_still_a_year_claim():
    kinds = {(c.kind, c.text) for c in extract_claims("2048GB Speicher")}
    assert ("jahr", "2048") in kinds


def test_month_and_year_with_a_slash_is_a_date_not_a_number():
    kinds = {(c.kind, c.text) for c in extract_claims("seit 06/2024 und 6/2023")}
    assert ("jahr", "2024") in kinds and ("jahr", "2023") in kinds
    assert [text for kind, text in kinds if kind == "zahl"] == []
    assert ("zahl", "13") in {(c.kind, c.text) for c in extract_claims("am 13/2024")}
