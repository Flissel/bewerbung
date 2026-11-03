import time
import unicodedata

import pytest

from bewerbung import verify
from bewerbung.verify import (
    extract_claims,
    uncovered,
    zahlen_mit_folgewort,
    zahlen_mit_kontext,
)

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


def test_a_year_with_an_attached_unit_is_a_number_claim():
    """A2.1 Task 2 (vorher: "jahr"): "2048GB" hat kein Jahreswort davor und ein Folgewort
    ("GB", kein Stoppwort), ist also eine Anzahl wie "2025 Tests". Eine Luecke zwischen
    _YEAR und _NUMBER bleibt es nicht: die Behauptung wird geprueft."""
    kinds = {(c.kind, c.text) for c in extract_claims("2048GB Speicher")}
    assert ("zahl", "2048") in kinds
    assert ("jahr", "2048") not in kinds


def test_month_and_year_with_a_slash_is_a_date_not_a_number():
    kinds = {(c.kind, c.text) for c in extract_claims("seit 06/2024 und 6/2023")}
    assert ("jahr", "2024") in kinds and ("jahr", "2023") in kinds
    assert [text for kind, text in kinds if kind == "zahl"] == []
    assert ("zahl", "13") in {(c.kind, c.text) for c in extract_claims("am 13/2024")}


# --- A2.1 Task 2: Zahlwoerter und Jahreszahlen ohne Jahreskontext -----------------
#
# Mit Autonomie liest niemand mehr jeden Brief. Zwei Luecken der Zahlenpruefung
# werden geschlossen: ausgeschriebene Zahlen ("zwoelf Jahre") und Jahreszahlen,
# die in Wahrheit Anzahlen sind ("2025 Tests"). Profil und Entwurf lesen beide
# ueber dieselben Funktionen, die Regel gilt also auf beiden Seiten gleich.

# Kardinalzahlen von 2 bis 999999 (die Umschrift ue/oe/ss gilt wie ü/ö/ß), "Dutzend" und die
# vagen Plurale "hunderte(n)" und "tausende(n)".
ZAHLWORT_WERTE = [
    ("zwei", 2), ("drei", 3), ("vier", 4), ("fünf", 5), ("fuenf", 5), ("sechs", 6), ("sieben", 7),
    ("acht", 8), ("neun", 9), ("zehn", 10), ("elf", 11), ("zwölf", 12), ("zwoelf", 12),
    ("dreizehn", 13), ("vierzehn", 14), ("fünfzehn", 15), ("fuenfzehn", 15), ("sechzehn", 16),
    ("siebzehn", 17), ("achtzehn", 18), ("neunzehn", 19),
    ("zwanzig", 20), ("dreißig", 30), ("dreissig", 30), ("vierzig", 40), ("fünfzig", 50),
    ("fuenfzig", 50), ("sechzig", 60), ("siebzig", 70), ("achtzig", 80), ("neunzig", 90),
    ("einundzwanzig", 21), ("zweiundzwanzig", 22), ("fünfundzwanzig", 25),
    ("fuenfundzwanzig", 25), ("dreiunddreißig", 33), ("dreiunddreissig", 33),
    ("sechsundsechzig", 66), ("neunundneunzig", 99),
    ("hundert", 100), ("einhundert", 100), ("hunderteins", 101), ("hundertzwei", 102),
    ("hundertzehn", 110), ("hundertfünfzehn", 115), ("hundertundzwanzig", 120),
    ("zweihundert", 200), ("dreihundertfünfundzwanzig", 325), ("neunhundertneunundneunzig", 999),
    ("tausend", 1000), ("eintausend", 1000), ("tausendeins", 1001), ("tausendfünfhundert", 1500),
    ("dreitausend", 3000), ("zweitausendzwanzig", 2020),
    ("neuntausendneunhundertneunundneunzig", 9999),
    # A2.1 Final-Review F2: der Faktor vor "tausend" ist jede Zahl von 1 bis 999.
    ("zehntausend", 10000), ("zwölftausend", 12000), ("zwoelftausend", 12000),
    ("zwanzigtausend", 20000), ("dreiundzwanzigtausend", 23000), ("hunderttausend", 100000),
    ("einhunderttausend", 100000), ("dreihunderttausend", 300000),
    ("zweihundertfünfzigtausend", 250000), ("zweihundertfuenfzigtausend", 250000),
    ("hundertzwanzigtausend", 120000), ("zwanzigtausendfünfhundert", 20500),
    ("hunderttausendeins", 100001), ("zweihunderttausenddreihundert", 200300),
    ("neunhundertneunundneunzigtausend", 999000),
    ("neunhundertneunundneunzigtausendneunhundertneunundneunzig", 999999),
    ("dutzend", 12), ("hunderte", 100), ("hunderten", 100), ("tausende", 1000), ("tausenden", 1000),
]  # fmt: skip

# Kein Zahlwort: Artikel, Ordnungszahlen, Ableitungen, Zusammensetzungen, Zahlen ueber 999999,
# Buchstabensalat und Schreibweisen, die nur unter Unicode-Regeln wie "i" aussehen. "Million"
# ist kein Kardinalzahlwort dieser Funktion: zahlwoerter_als_ziffern liest es als Mengenwort
# (siehe test_million_...).
KEINE_ZAHLWOERTER = [
    "", "x", "12", "und", "ein", "Ein", "eine", "einen", "einem", "einer", "eines", "eins",
    "erste", "zweite", "zweiten", "dritte", "vierte", "zehnte", "hundertste", "zwanzigsten",
    "null", "halb", "Viertel", "Zehntel", "Drittel", "Dreieck", "achtsam", "Hundertwasser",
    "zweitens", "Tausendsassa", "Million", "Millionen", "Milliarde",
    "zweizwei", "undzwanzig", "einund", "einundeins", "dreimal", "zwölfjährige", "zehnfach",
    "sıeben", "ZWEİ",
    # F2: "tausend" nur einmal, kein Faktor von 1000 und mehr, Buchstabensalat davor
    "tausendtausend", "zehntausendtausend", "hundertausend", "hunderttausende", "zehntausende",
    "fünfhundertsiebenhundertfünfzigtausend", "einsundzwanzigtausend", "xtausend",
]  # fmt: skip


def _kinds(text: str) -> set[tuple[str, str]]:
    return {(c.kind, c.text) for c in extract_claims(text)}


def _zahlen(text: str) -> list[str]:
    return [c.text for c in extract_claims(text) if c.kind == "zahl"]


def _jahre(text: str) -> list[str]:
    return [c.text for c in extract_claims(text) if c.kind == "jahr"]


def _schreibweisen(wort: str) -> list[str]:
    """klein, gross am Anfang, ganz gross und mit getrenntem Umlaut (NFD)."""
    return [wort, wort.capitalize(), wort.upper(), unicodedata.normalize("NFD", wort)]


@pytest.mark.parametrize(("wort", "wert"), ZAHLWORT_WERTE)
def test_zahlwort_wert_liest_kardinalzahlen(wort: str, wert: int):
    for schreibweise in _schreibweisen(wort):
        assert verify.zahlwort_wert(schreibweise) == wert, schreibweise


@pytest.mark.parametrize("wort", KEINE_ZAHLWOERTER)
def test_zahlwort_wert_ist_none_fuer_alles_andere(wort: str):
    """Artikel ("ein", "eine", "eins"), Ordnungszahlen, Ableitungen und alles ueber 9999
    sind keine Zahlwoerter; ein Wort, das sich nicht lesen laesst, ist None statt eines Fehlers."""
    assert verify.zahlwort_wert(wort) is None


@pytest.mark.parametrize(("wort", "wert"), ZAHLWORT_WERTE)
def test_jedes_zahlwort_wird_zur_ziffer_gross_wie_klein(wort: str, wert: int):
    for schreibweise in _schreibweisen(wort):
        assert verify.zahlwoerter_als_ziffern(f"{schreibweise} Kunden") == f"{wert} Kunden", schreibweise


def test_ein_wort_das_sich_nicht_lesen_laesst_bleibt_unveraendert_und_wirft_nie():
    """Fix-Runde 1: "sıeben" (punktloses i) und "ZWEİ" (i mit Punkt) passen zu re.IGNORECASE,
    nicht aber zur Tabelle; die erste Fassung warf dort einen KeyError."""
    for text in ("sıeben Jahre", "ZWEİ Jahre", "ſieben Jahre", "İİİ ıııı Jahre"):
        ergebnis = verify.zahlwoerter_als_ziffern(text)
        assert ergebnis.endswith(" Jahre"), text
        assert zahlen_mit_folgewort(text) is not None
        assert extract_claims(text) is not None
    assert verify.zahlwoerter_als_ziffern("sıeben Jahre") == "sıeben Jahre"
    assert verify.zahlwoerter_als_ziffern("ZWEİ Jahre") == "ZWEİ Jahre"


def test_getrennte_umlaute_werden_gelesen():
    """NFC vorab: "fünf" mit u + kombinierendem Trema ist dasselbe Wort wie "fünf"."""
    getrennt = unicodedata.normalize("NFD", "fünf Jahre")
    assert getrennt != "fünf Jahre"
    assert verify.zahlwoerter_als_ziffern(getrennt) == "5 Jahre"
    assert zahlen_mit_kontext(getrennt) == [("5", "jahre")]


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        ("zwölfjährige Erfahrung", "12jährige Erfahrung"),
        ("Zwölfjährige Erfahrung", "12jährige Erfahrung"),
        ("ZWÖLFJÄHRIGE Erfahrung", "12JÄHRIGE Erfahrung"),
        ("zwoelfjaehrige Erfahrung", "12jaehrige Erfahrung"),
        ("dreijährige Ausbildung", "3jährige Ausbildung"),
        ("fünfundzwanzigjährig", "25jährig"),
        ("zehnfach schneller", "10fach schneller"),
        ("Ich war dreimal dort", "Ich war 3mal dort"),
        ("hundertmal", "100mal"),
        ("dreißigfach", "30fach"),
    ],
)
def test_zahl_vor_jahr_fach_und_mal_wird_zur_ziffer(text: str, erwartet: str):
    """Nur der Zahlteil wird zur Ziffer; der Rest ist das Folgewort der Zahl+Folgewort-Regel."""
    assert verify.zahlwoerter_als_ziffern(text) == erwartet


def test_einmal_einfach_und_einjaehrig_bleiben_woerter():
    """"ein" allein ist eine Artikelform, auch vor einer Endung."""
    for text in ("einmal", "einfach", "einjährig", "Normal", "Formal", "zweitens", "Zehntel"):
        assert verify.zahlwoerter_als_ziffern(text) == text


def test_zusammensetzung_mit_endung_ist_eine_zahl_mit_folgewort():
    assert zahlen_mit_folgewort("eine zwölfjährige Erfahrung") == [("12", "jährige")]
    assert zahlen_mit_kontext("dreimal") == [("3", "mal")]
    assert _zahlen("Ich bin zehnfach schneller und dreimal so alt.") == ["10", "3"]


def test_zahlwoerter_als_ziffern_laesst_den_uebrigen_text_unveraendert():
    text = "Ich habe  drei Agenten,\nsieben Tools (und 5 Repos) – zwölf Jahre!"
    assert verify.zahlwoerter_als_ziffern(text) == (
        "Ich habe  3 Agenten,\n7 Tools (und 5 Repos) – 12 Jahre!"
    )
    assert verify.zahlwoerter_als_ziffern("Kein Zahlwort hier.") == "Kein Zahlwort hier."
    assert verify.zahlwoerter_als_ziffern("") == ""


def test_zahlwoerter_nur_als_ganzes_wort():
    """Ordnungszahlen, Ableitungen und Zusammensetzungen sind keine Zahlwoerter."""
    text = "Im zweiten Jahr: Dreieck, Viertel, Zehntel, achtsam, Hundertwasser, zweitens, hundertste."
    assert verify.zahlwoerter_als_ziffern(text) == text


def test_ein_bindestrich_ist_eine_wortgrenze_wie_bei_ziffern():
    """"Drei-Tage-Woche" liest die Pruefung wie "3-Tage-Woche": die Zahl zaehlt."""
    assert verify.zahlwoerter_als_ziffern("Drei-Tage-Woche") == "3-Tage-Woche"
    assert _zahlen("Eine Drei-Tage-Woche") == ["3"]


def test_zahlwoerter_als_ziffern_ist_idempotent():
    text = "Zwölf Jahre, ein Dutzend Projekte, hundert Prozent, 5 Tools"
    einmal = verify.zahlwoerter_als_ziffern(text)
    assert verify.zahlwoerter_als_ziffern(einmal) == einmal


def test_ein_zahlwort_ist_eine_zahl_behauptung():
    assert ("zahl", "12") in _kinds("Ich habe zwölf Jahre Erfahrung.")
    assert ("zahl", "12") in _kinds("Zwölf Jahre Erfahrung bringe ich mit.")
    assert {("zahl", "30"), ("zahl", "3")} <= _kinds("Ich betreue dreißig Kunden und drei Teams.")
    # Als Ziffer und als Wort ist es dieselbe Behauptung.
    assert _kinds("Ich habe zwölf Jahre Erfahrung.") == _kinds("Ich habe 12 Jahre Erfahrung.")


def test_ein_zahlwort_am_satzanfang_ist_kein_begriff_mehr():
    """"Zwölf" war ein grossgeschriebenes Wort ohne Beleg ("sichten"); jetzt ist es die Zahl 12."""
    kinds = _kinds("Zwölf Jahre Erfahrung bringe ich mit.")
    assert ("begriff", "Zwölf") not in kinds


def test_artikel_und_ordnungszahlen_sind_keine_zahl():
    for text in (
        "Ich leite ein Projekt.",
        "Ich bewerbe mich auf eine Stelle.",
        "Ich bleibe einen Monat.",
        "Ich bin im zweiten Jahr.",
        "Das ist eins.",
        "Der dritte Anlauf klappte.",
    ):
        assert _zahlen(text) == [], text


def test_dutzend_ist_zwoelf_mit_folgewort():
    assert zahlen_mit_folgewort("ein Dutzend Projekte") == [("12", "Projekte")]
    assert zahlen_mit_kontext("ein Dutzend Projekte") == [("12", "proje")]


def test_zahlen_mit_kontext_liest_zahlwoerter_wie_ziffern():
    assert zahlen_mit_kontext("zwölf Jahre Praxis") == zahlen_mit_kontext("12 Jahre Praxis") == [
        ("12", "jahre")
    ]
    assert zahlen_mit_kontext("drei bis fünf Jahre") == [("3", "bis"), ("5", "jahre")]


@pytest.mark.parametrize(
    ("text", "jahre"),
    [
        ("Ich arbeite seit 2021 dort.", ["2021"]),
        ("Ich war im Jahr 2024 dort.", ["2024"]),
        ("Von 2019 bis 2023 war ich dort.", ["2019", "2023"]),
        ("Ich war 2021–2023 dort.", ["2021", "2023"]),
        ("Ich war 2021-2023 dort.", ["2021", "2023"]),
        ("Ich war 2021 – 2023 dort.", ["2021", "2023"]),
        ("Ich war 2019 bei BMW.", ["2019"]),
        ("Abschluss 2020.", ["2020"]),
        ("Abschluss 2020", ["2020"]),
        ("Abschluss (2020)", ["2020"]),
        ("Abschluss 2020, danach Praxis.", ["2020"]),
    ],
)
def test_jahreszahl_im_kontext(text: str, jahre: list[str]):
    assert _jahre(text) == jahre
    assert _zahlen(text) == []


@pytest.mark.parametrize(
    "vorwort",
    [
        "seit", "im", "in", "ab", "bis", "von", "vom", "Jahr", "Jahres", "Anfang", "Ende", "Mitte",
        "Jahre", "Jahren", "zwischen", "Frühjahr", "Fruehjahr", "Sommer", "Herbst", "Winter",
        "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
        "Oktober", "November", "Dezember", "SEIT", "Seit",
    ],
)  # fmt: skip
def test_jahreszahl_nach_einem_jahreswort_bleibt_ein_jahr(vorwort: str):
    """Das Folgewort ("Projekte") ist weder Stoppwort noch Zahl: nur das Wort davor rettet die Jahreszahl."""
    text = f"{vorwort} 2022 Projekte"
    assert _jahre(text) == ["2022"], text
    assert _zahlen(text) == [], text


def test_ein_jahreswort_in_der_vorzeile_zaehlt_nicht():
    assert _zahlen("seit\n2022 Projekte") == ["2022"]
    assert _jahre("seit\n2022 Projekte") == []


@pytest.mark.parametrize(
    ("text", "jahre"),
    [
        ("zwischen 2019 und 2021 Projekte", ["2019", "2021"]),
        ("Zwischen 2019 und 2021 Projekte", ["2019", "2021"]),
        ("In den Jahren 2019 und 2020 Projekte", ["2019", "2020"]),
        ("In den Jahren 2019 bis 2020 Projekte", ["2019", "2020"]),
        ("Die Jahre 2019 Projekte", ["2019"]),
        ("2019 und 2020 Projekte", ["2019", "2020"]),
    ],
)
def test_zwei_jahreszahlen_mit_und_sind_ein_zeitraum(text: str, jahre: list[str]):
    """Fix-Runde 1: "zwischen 2019 und 2021" und "In den Jahren 2019 und 2020" sind normale
    Lebenslauf-Saetze; " und " verbindet zwei Jahreszahlen wie " bis " und "–"."""
    assert _jahre(text) == jahre
    assert _zahlen(text) == []


def test_und_zwischen_einer_jahreszahl_und_einer_anzahl_ist_kein_zeitraum():
    """Nur zwei Jahreszahlen bilden einen Zeitraum: "2019 und 12 Projekte" bleibt fuer die 12 eine Zahl."""
    assert _zahlen("In den Jahren 2019 und 12 Projekte") == ["12"]
    assert _jahre("In den Jahren 2019 und 12 Projekte") == ["2019"]
    assert _zahlen("Ich schrieb Tests und 2020 Zeilen") == ["2020"]


def test_das_wort_vor_der_jahreszahl_wird_im_64_zeichen_fenster_gesucht():
    """Das Fenster reicht 64 Zeichen vor die Jahreszahl; das Wort davor darf ganz darin liegen,
    nicht ein Zeichen weiter weg. Ein am Fensterrand abgeschnittenes Wort ist kein eigenes Wort."""
    innen = "seit" + " " * 60 + "2022 Projekte"  # "seit" beginnt genau 64 Zeichen vor der Jahreszahl
    aussen = "seit" + " " * 61 + "2022 Projekte"  # ein Zeichen weiter
    abgeschnitten = "x" * 70 + "seit 2022 Projekte"  # ein Wort, das auf "seit" endet

    assert (_jahre(innen), _zahlen(innen)) == (["2022"], [])
    assert (_jahre(aussen), _zahlen(aussen)) == ([], ["2022"])
    assert (_jahre(abgeschnitten), _zahlen(abgeschnitten)) == ([], ["2022"])


def test_jahreszahl_mit_stoppwort_dahinter_bleibt_ein_jahr():
    for text in ("2019 bei BMW", "2019 und 2020 war ich dort", "2019 in Berlin", "2019 als Entwickler"):
        assert "2019" in _jahre(text), text
        assert "2019" not in _zahlen(text), text


def test_jahreszahl_als_anzahl():
    for text in ("Ich habe 2025 Tests geschrieben.", "Ich habe über 2025 Zeilen geschrieben."):
        assert "2025" in _zahlen(text), text
        assert "2025" not in _jahre(text), text
    assert ("zahl", "2025") in _kinds("2025 Tests")


def test_jahreszahl_am_satzanfang_mit_verb():
    """Die Regel rät nicht: "2019 begann ich" ist keine erkennbare Jahresangabe.
    Hermes schreibt "Im Jahr 2019 ..."."""
    assert _zahlen("2019 begann ich bei BMW.") == ["2019"]
    assert _jahre("Im Jahr 2019 begann ich bei BMW.") == ["2019"]
    assert _zahlen("Im Jahr 2019 begann ich bei BMW.") == []


def test_dieselbe_jahreszahl_als_jahr_und_als_anzahl():
    kinds = _kinds("Seit 2025 schreibe ich 2025 Tests.")
    assert {("jahr", "2025"), ("zahl", "2025")} <= kinds


def test_datum_iso_datum_und_monat_jahr_bleiben_jahresangaben():
    for text in ("Am 13.09.2025 Tests", "Stand 2025-12 Tests", "Seit 2025-06-01 Tests", "06/2025 Tests"):
        assert _jahre(text) == ["2025"], text
        assert _zahlen(text) == [], text


def test_viele_jahreszahlen_auf_einer_langen_zeile_bleiben_schnell():
    """Das Wort vor der Jahreszahl wird in einem kleinen Fenster gesucht, nicht ab Zeilenanfang:
    20 000 Jahreszahlen ohne Zeilenumbruch waeren sonst quadratisch (Minuten statt Zehntelsekunden)."""
    text = "seit 2021 Wort " * 20_000 + "2025 Tests"
    start = time.perf_counter()

    kinds = _kinds(text)

    assert {("jahr", "2021"), ("zahl", "2025")} <= kinds
    assert time.perf_counter() - start < 10


def test_zahlen_mit_kontext_liest_jahreszahlen_als_anzahl():
    text = "2025 Tests, seit 2021 dabei, 2019 bei BMW, Abschluss 2020."
    assert zahlen_mit_kontext(text) == [("2025", "tests")]
    assert zahlen_mit_folgewort("über 2025 Zeilen") == [("2025", "Zeilen")]


def test_zahlen_mit_kontext_sieht_mit_zahlwoertern_und_jahreszahlen_genau_die_zahl_behauptungen():
    text = "Seit 2024 mit zwölf Agenten, 2025 Tests, am 05.08.2026 um 12:34, Stand 2025-12."
    zahlen = [zahl for zahl, _stamm in zahlen_mit_kontext(text)]
    assert zahlen == [c.text for c in extract_claims(text) if c.kind == "zahl"] == ["12", "2025"]


# --- A2.1 Final-Review F1: Zahl + Endung ("fuenfkoepfig", "dreimonatig") -----------------

# (Wort, Text nach zahlwoerter_als_ziffern): nur die Zahl wird zur Ziffer, die Endung bleibt
# stehen und ist das Folgewort. Je eine Zeile pro Endung der Liste, dazu die Umlautformen.
ZAHL_MIT_ENDUNG = [
    ("fünfköpfigen", "5köpfigen"), ("fuenfkoepfigen", "5koepfigen"), ("Fünfköpfige", "5köpfige"),
    ("dreimonatiges", "3monatiges"), ("Dreimonatiges", "3monatiges"),
    ("zweiwöchige", "2wöchige"), ("zweiwoechige", "2woechige"), ("ZWEIWÖCHIGE", "2WÖCHIGE"),
    ("dreitägiger", "3tägiger"), ("dreitaegiger", "3taegiger"),
    ("sechsstelliges", "6stelliges"), ("zweistellig", "2stellig"),
    ("dreijährig", "3jährig"), ("Zweijahresplan", "2jahresplan"), ("zehnfach", "10fach"),
    ("viermal", "4mal"), ("dreistündiger", "3stündiger"), ("zehnminütige", "10minütige"),
    ("zweisprachig", "2sprachig"), ("hundertprozentig", "100prozentig"),
    ("zweiteilig", "2teilig"), ("dreiseitig", "3seitig"), ("zwanzigseitig", "20seitig"),
    ("zwölfmonatig", "12monatig"), ("fünfundzwanzigköpfig", "25köpfig"),
    ("zehntausendstellig", "10000stellig"),
]  # fmt: skip

# Kein Zahlwort mit Endung: das Wort bleibt unveraendert.
KEIN_ZAHLWORT_MIT_ENDUNG = [
    "Zweifel", "Achtung", "Dreieck", "Dreisatz", "Achtsamkeit", "Vierteljahr", "Elfmeter",
    "Zehntel", "Dreikönigstag", "Dreikoenigstag", "Zweitsprache", "Achtelfinale", "Zweigstelle",
    "Dreirad", "einmal", "einfach", "einmonatig", "einsprachig", "Einwöchige", "Einstellig",
    "Dreitagewoche", "Zweitaktmotor", "Fünfkampf", "Viertelstunde", "Siebensachen",
]  # fmt: skip


@pytest.mark.parametrize(("wort", "erwartet"), ZAHL_MIT_ENDUNG)
def test_zahl_mit_endung_wird_zur_ziffer(wort: str, erwartet: str):
    assert verify.zahlwoerter_als_ziffern(wort) == erwartet


@pytest.mark.parametrize("wort", KEIN_ZAHLWORT_MIT_ENDUNG)
def test_wort_ohne_zahl_mit_endung_bleibt_unveraendert(wort: str):
    assert verify.zahlwoerter_als_ziffern(wort) == wort
    assert _zahlen(f"Das ist {wort} hier.") == []


def test_zahl_mit_endung_ist_eine_behauptung_mit_der_endung_als_folgewort():
    assert zahlen_mit_folgewort("in einem fünfköpfigen Team") == [("5", "köpfigen")]
    assert zahlen_mit_kontext("in einem fünfköpfigen Team") == [("5", "köpfi")]
    for text, zahl in (
        ("ein dreimonatiges Praktikum", "3"),
        ("eine zweiwöchige Schulung", "2"),
        ("ein dreitägiger Workshop", "3"),
        ("ein sechsstelliges Budget", "6"),
        ("eine zweisprachige Ausbildung", "2"),
        ("eine hundertprozentige Auslastung", "100"),
        ("eine dreiteilige Serie", "3"),
        ("eine vierseitige Anleitung", "4"),
        ("eine zweistündige Besprechung", "2"),
        ("ein zehnminütiger Vortrag", "10"),
        ("ein Zweijahresplan", "2"),
    ):
        assert _zahlen(text) == [zahl], text


def test_zahl_mit_endung_belegt_der_stamm_wie_bei_der_ziffer():
    """Profil und Entwurf lesen dieselbe Funktion: "dreimonatiges" ist "3" mit dem Stamm "monat",
    wie "3 Monate" im Profil."""
    assert zahlen_mit_kontext("dreimonatiges Praktikum") == zahlen_mit_kontext("3 Monate Praktikum")
    assert zahlen_mit_kontext("dreimonatiges Praktikum") == [("3", "monat")]
    assert zahlen_mit_kontext("3monatiges Praktikum") == [("3", "monat")]
    assert zahlen_mit_kontext("fünfköpfiges Team") == zahlen_mit_kontext("5-köpfiges Team")


def test_zahl_mit_endung_wird_nicht_im_wortinneren_gesucht():
    """Die Endung steht direkt hinter dem Zahlwort; irgendwo im Wort zaehlt nicht."""
    assert verify.zahlwoerter_als_ziffern("Rundumdreimonatig") == "Rundumdreimonatig"


# --- A2.1 Final-Review F2: Zahlen ueber 9999 und Million/Milliarde ------------------------


def test_zehntausend_ist_eine_zahl_behauptung():
    assert _zahlen("Wir haben zehntausend Nutzer.") == ["10000"]
    assert _zahlen("Wir haben zweihundertfünfzigtausend Nutzer.") == ["250000"]
    assert _zahlen("Wir haben Dreihunderttausend Nutzer.") == ["300000"]
    assert zahlen_mit_kontext("zehntausend Nutzer") == zahlen_mit_kontext("10000 Nutzer") == [
        ("10000", "nutze")
    ]


@pytest.mark.parametrize(
    ("text", "zahlen"),
    [
        ("eine Million Datensätze", ["1000000"]),
        ("Eine Million Datensätze", ["1000000"]),
        ("über eine Million Datensätze", ["1000000"]),
        ("1 Million Datensätze", ["1000000"]),
        ("zwei Millionen Nutzer", ["2000000"]),
        ("2 Millionen Nutzer", ["2000000"]),
        ("zwanzig Millionen Nutzer", ["20000000"]),
        ("hundert Millionen Nutzer", ["100000000"]),
        ("1,5 Millionen Euro", ["1500000"]),
        ("0,5 Millionen Euro", ["500000"]),
        ("eine Milliarde Euro", ["1000000000"]),
        ("drei Milliarden Euro", ["3000000000"]),
        ("3 Mrd. Euro", ["3000000000"]),
        ("3 Mrd Euro", ["3000000000"]),
        ("2 Mio. Euro", ["2000000"]),
        ("2 Mio Euro", ["2000000"]),
        ("2 MIO. Euro", ["2000000"]),
        ("zwei MILLIONEN Nutzer", ["2000000"]),
        ("Millionen von Nutzern", ["1000000"]),
        ("Eine Milliarde und eine Million", ["1000000000", "1000000"]),
        # Mehrdeutig (Punkt als Tausender- oder Dezimaltrenner): nicht multipliziert, beide Teile zaehlen.
        ("2.5 Millionen Euro", ["2.5", "1000000"]),
        ("1.000 Millionen Euro", ["1.000", "1000000"]),
    ],
)
def test_million_und_milliarde_sind_eine_zahl_behauptung(text: str, zahlen: list[str]):
    assert _zahlen(text) == zahlen, text
    assert not any(c.kind == "begriff" and c.text.startswith(("Milli", "Mio")) for c in extract_claims(text))


@pytest.mark.parametrize(
    "text",
    [
        "Millionär", "Millionenprojekt", "Milliardär", "Millionenstadt", "Mio", "Mrd.", "Mio-Projekt",
        "Er ist Millionär geworden.", "Premio Projekt", "Euromillion Lotterie", "Sie liebt das Camio.",
    ],
)
def test_million_nur_als_ganzes_wort(text: str):
    assert _zahlen(text) == [], text


def test_million_wird_beidseitig_gleich_gelesen():
    """Wort, Ziffer, Abkuerzung und ausgeschriebene Zahl sind dieselbe Behauptung."""
    gleich = ("zwei Millionen Datensätze", "2 Millionen Datensätze", "2 Mio. Datensätze", "2000000 Datensätze")
    for text in gleich:
        assert zahlen_mit_kontext(text) == [("2000000", "daten")], text
    assert zahlen_mit_kontext("eine Million Datensätze") == [("1000000", "daten")]
    assert zahlen_mit_kontext("1 Mio. Datensätze") == [("1000000", "daten")]


def test_eine_million_ohne_zahl_davor_bleibt_ein_wort_ohne_fehler():
    for text in ("", "Million", "Millionen", "Mio. Mrd.", "12 Millionär", "x Million", "- Million -"):
        assert extract_claims(text) is not None
        assert verify.zahlwoerter_als_ziffern(text) is not None


def test_zahlwoerter_als_ziffern_mit_million_ist_idempotent():
    text = "Eine Million, zwei Millionen, 1,5 Mio. und drei Milliarden, zehntausend, dreimonatig"
    einmal = verify.zahlwoerter_als_ziffern(text)
    assert verify.zahlwoerter_als_ziffern(einmal) == einmal


def test_ein_riesiger_faktor_vor_million_wirft_nie():
    """int() liest hoechstens 4300 Ziffern; die Pruefung darf daran nicht scheitern."""
    text = "9" * 5000 + " Millionen Nutzer"
    assert verify.zahlwoerter_als_ziffern(text) is not None
    assert extract_claims(text) is not None
    assert zahlen_mit_folgewort(text) is not None


def test_lange_texte_mit_vielen_woertern_bleiben_schnell():
    text = "Mit Python habe ich zwölf Millionen Zeilen und dreimonatig geschrieben. " * 5_000
    start = time.perf_counter()

    kinds = _kinds(text)

    assert ("zahl", "12000000") in kinds and ("zahl", "3") in kinds
    assert time.perf_counter() - start < 10


# --- A2.1 Final-Review F5: Zahlwoerter, wie der Entwurf sie schreibt ---------------------


def test_zahlwoerter_wie_geschrieben_nennt_die_woerter_des_textes():
    text = "Zwölf Kunden, zehntausend Nutzer, dreimal, zwei Millionen, 5 Tools, ein Dutzend, eine Million"
    assert verify.zahlwoerter_wie_geschrieben(text) == {
        "12": ("Zwölf", "Dutzend"),
        "10000": ("zehntausend",),
        "3": ("dreimal",),
        "2000000": ("zwei Millionen",),
        "1000000": ("eine Million",),
    }


def test_zahlwoerter_wie_geschrieben_nimmt_jedes_wort_einmal_und_ohne_ziffern():
    text = "Ich hatte zwölf Kunden, ZWÖLF Kunden, zwölf Projekte, 12 Tools und 7 Agenten."
    assert verify.zahlwoerter_wie_geschrieben(text) == {"12": ("zwölf",)}
    assert verify.zahlwoerter_wie_geschrieben("12 Kunden und 7 Agenten") == {}
    assert verify.zahlwoerter_wie_geschrieben("") == {}
    assert verify.zahlwoerter_wie_geschrieben("Ich leite ein Projekt im zweiten Jahr.") == {}


def test_zahlwoerter_wie_geschrieben_gibt_bei_einer_endung_das_ganze_wort():
    assert verify.zahlwoerter_wie_geschrieben("eine zwölfjährige Erfahrung") == {"12": ("zwölfjährige",)}
    assert verify.zahlwoerter_wie_geschrieben("ein fünfköpfiges Team") == {"5": ("fünfköpfiges",)}


def test_sieht_aus_wie_jahr():
    for jahr in ("1900", "1999", "2000", "2021", "2099"):
        assert verify.sieht_aus_wie_jahr(jahr), jahr
    for kein_jahr in ("", "12", "199", "2100", "1899", "20210", "2021 ", "5000", "abcd", "2.021"):
        assert not verify.sieht_aus_wie_jahr(kein_jahr), kein_jahr


# --- A2.1 Final-Review F6: Jahreszahl vor einem Funktionswort, nicht vor jedem Stoppwort ---

FUNKTIONSWOERTER = [
    "bei", "bis", "als", "und", "oder", "in", "im", "an", "am", "auf", "zu", "zum", "zur", "von",
    "vom", "aus", "mit", "nach", "vor", "für", "fuer", "über", "ueber", "durch", "der", "die", "das",
    "den", "dem", "ein", "eine", "es", "ich", "wir", "sie", "Bei", "UND", "Für", "Ich",
]  # fmt: skip


@pytest.mark.parametrize("wort", FUNKTIONSWOERTER)
def test_jahreszahl_vor_einem_funktionswort_bleibt_ein_jahr(wort: str):
    text = f"2019 {wort} Berlin"
    assert _jahre(text) == ["2019"], text
    assert _zahlen(text) == [], text


@pytest.mark.parametrize(
    "hauptwort",
    [
        "Unternehmen", "Team", "Aufgaben", "Kenntnisse", "Jahre", "Jahren", "Jahr", "Bewerbung",
        "Stelle", "Position", "Rolle", "Firma", "Erfahrung", "Interesse", "Damen", "Herren", "Tag",
    ],
)
def test_jahreszahl_vor_einem_hauptwort_der_stoppliste_ist_eine_anzahl(hauptwort: str):
    text = f"Für 2000 {hauptwort} im Einsatz"
    assert _zahlen(text) == ["2000"], text
    assert _jahre(text) == [], text


def test_fuer_2000_unternehmen_ist_eine_anzahl_und_2019_bei_bmw_ein_jahr():
    assert _zahlen("Für 2000 Unternehmen") == ["2000"]
    assert _zahlen("Ich betreue 2000 Unternehmen.") == ["2000"]
    assert _jahre("Für 2000 Unternehmen") == []
    assert _jahre("2019 bei BMW") == ["2019"]
    assert _jahre("2021 und 2023") == ["2021", "2023"]
    assert _jahre("2019 in Berlin") == ["2019"]


def test_ein_stoppwort_bleibt_ein_stoppwort_auch_wenn_es_kein_funktionswort_ist():
    """Die Stoppwortliste selbst ist nicht geaendert: "Unternehmen" ist weiter kein Begriff."""
    assert verify.ist_stoppwort("Unternehmen") and verify.ist_stoppwort("Team")
    assert extract_claims("Unternehmen Team Aufgaben") == []
