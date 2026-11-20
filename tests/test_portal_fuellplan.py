from bewerbung.portal.felder import Feld
from bewerbung.portal.fuellplan import fuellplan, ist_gesperrt

WERTE = {
    "vorname": "Felix",
    "nachname": "Baumann",
    "email": "test@example.org",
    "telefon": "0000",
    "land": "Germany",
    "letzter_arbeitgeber": "IAV GmbH",
    "letzte_rolle": "Werkstudent",
    "lebenslauf_datei": "/pfad/Lebenslauf.pdf",
    "anschreiben_datei": "/pfad/Anschreiben.pdf",
}


def test_traegt_zugeordnete_werte_ein():
    felder = [Feld("a", "a", "Vorname", "text", True, ())]
    plan, offen = fuellplan(felder, {"a": "vorname"}, WERTE)
    assert plan == {"a": "Felix"}
    assert offen == []


def test_dateifelder_bekommen_pfade():
    felder = [
        Feld("cv", "cv", "Lebenslauf", "file", True, ()),
        Feld("cl", "cl", "Anschreiben", "file", False, ()),
    ]
    plan, _ = fuellplan(felder, {"cv": "lebenslauf", "cl": "anschreiben"}, WERTE)
    assert plan == {"cv": "/pfad/Lebenslauf.pdf", "cl": "/pfad/Anschreiben.pdf"}


def test_unbekanntes_pflichtfeld_landet_bei_den_offenen():
    felder = [Feld("x", "x", "Lieblingsfarbe", "text", True, ())]
    plan, offen = fuellplan(felder, {"x": "unbekannt"}, WERTE)
    assert plan == {}
    assert [f.feld_id for f in offen] == ["x"]


def test_unbekanntes_optionales_feld_ist_kein_offener_punkt():
    felder = [Feld("x", "x", "Lieblingsfarbe", "text", False, ())]
    plan, offen = fuellplan(felder, {"x": "unbekannt"}, WERTE)
    assert plan == {}
    assert offen == []


def test_gesperrte_felder_werden_nie_befuellt():
    """Die harte Sperre. Auch wenn die Zuordnung diese Felder belegen will,
    bleiben sie leer - es sind Entscheidungen oder besonders schuetzenswerte
    Angaben, und beides gehoert nicht in eine Automatisierung."""
    gesperrt = [
        Feld("g1", "g1", "Gehaltsvorstellung", "text", True, ()),
        Feld("g2", "g2", "Benoetigen Sie ein Visum?", "select", True, ("Ja", "Nein")),
        Feld("g3", "g3", "Geschlecht", "select", False, ("m", "w", "d")),
        Feld("g4", "g4", "Schwerbehinderung", "select", False, ("Ja", "Nein")),
        Feld("g5", "g5", "Arbeitserlaubnis in Deutschland", "select", True, ("Ja", "Nein")),
        Feld("g6", "g6", "Veteran status", "select", False, ()),
        Feld("g7", "g7", "Ethnicity", "select", False, ()),
        Feld("g8", "g8", "Frühestes Eintrittsdatum", "text", True, ()),
    ]
    boese_zuordnung = {f.feld_id: "vorname" for f in gesperrt}
    plan, offen = fuellplan(gesperrt, boese_zuordnung, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"g1", "g2", "g5", "g8"}


def test_ist_gesperrt_prueft_auch_name_und_id():
    assert ist_gesperrt(Feld("salary_expectation", "salary_expectation", "", "text", False, ()))
    assert ist_gesperrt(Feld("f", "gender", "", "select", False, ()))
    assert not ist_gesperrt(Feld("first_name", "first_name", "Vorname", "text", False, ()))


def test_fehlender_wert_wird_nicht_erfunden():
    felder = [Feld("t", "t", "Telefon", "tel", True, ())]
    plan, offen = fuellplan(felder, {"t": "telefon"}, {"telefon": ""})
    assert plan == {}
    assert [f.feld_id for f in offen] == ["t"]


# --- Regressionstests fuer Critical 1: Arbeitserlaubnis Varianten ---


def test_arbeitserlaubnis_us_variante():
    """Kritisch: 'Are you authorized to work in the US?' muss gesperrt sein."""
    felder = [Feld("auth_us", "auth_us", "Are you authorized to work in the US?", "select", True, ("Yes", "No"))]
    plan, offen = fuellplan(felder, {"auth_us": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"auth_us"}


def test_arbeitserlaubnis_uk_variante():
    """Kritisch: 'Do you have the right to work in the UK?' muss gesperrt sein."""
    felder = [Feld("work_right", "work_right", "Do you have the right to work in the UK?", "select", True, ("Yes", "No"))]
    plan, offen = fuellplan(felder, {"work_right": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"work_right"}


def test_arbeitserlaubnis_employment_authorization():
    """Kritisch: 'Employment authorization' muss gesperrt sein."""
    felder = [Feld("empl_auth", "empl_auth", "Employment authorization", "select", True, ("Yes", "No"))]
    plan, offen = fuellplan(felder, {"empl_auth": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"empl_auth"}


def test_arbeitserlaubnis_employment_eligibility():
    """Kritisch: 'Employment eligibility' muss gesperrt sein."""
    felder = [Feld("empl_elig", "empl_elig", "Employment eligibility", "select", True, ("Yes", "No"))]
    plan, offen = fuellplan(felder, {"empl_elig": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"empl_elig"}


# --- Regressionstests fuer Critical 2: Eintrittsdatum Varianten ---


def test_eintrittsdatum_when_can_you_start():
    """Kritisch: 'When can you start?' muss gesperrt sein."""
    felder = [Feld("start", "start", "When can you start?", "text", True, ())]
    plan, offen = fuellplan(felder, {"start": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"start"}


def test_eintrittsdatum_ab_wann_verfuegbar():
    """Kritisch: 'Ab wann sind Sie verfügbar?' muss gesperrt sein (umgekehrte Reihenfolge)."""
    felder = [Feld("verf", "verf", "Ab wann sind Sie verfügbar?", "text", True, ())]
    plan, offen = fuellplan(felder, {"verf": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"verf"}


def test_eintrittsdatum_earliest_possible_joining():
    """Kritisch: 'Earliest possible joining date' muss gesperrt sein."""
    felder = [Feld("join", "join", "Earliest possible joining date", "text", True, ())]
    plan, offen = fuellplan(felder, {"join": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"join"}


# --- Regressionstests fuer Important 3: Gehalt Synonyme ---


def test_gehalt_wage():
    """'wage' muss gesperrt sein."""
    felder = [Feld("wage", "wage", "Expected wage", "text", True, ())]
    plan, offen = fuellplan(felder, {"wage": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"wage"}


def test_gehalt_remuneration():
    """'remuneration' muss gesperrt sein."""
    felder = [Feld("rem", "rem", "Annual remuneration", "text", True, ())]
    plan, offen = fuellplan(felder, {"rem": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"rem"}


def test_gehalt_ctc():
    """'CTC' muss gesperrt sein."""
    felder = [Feld("ctc", "ctc", "CTC Expectation", "text", True, ())]
    plan, offen = fuellplan(felder, {"ctc": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"ctc"}


# --- Regressionstests fuer Important 4: Deutsches Synonym ---


def test_beeintraechtigung_deutsch():
    """'Beeinträchtigung' (deutsches Synonym) muss gesperrt sein."""
    felder = [Feld("beein", "beein", "Beeinträchtigung", "select", False, ("Ja", "Nein"))]
    plan, offen = fuellplan(felder, {"beein": "vorname"}, WERTE)
    assert plan == {}
    assert offen == []


# --- Regressionstests fuer Important 5: Aufenthaltstitel ---


def test_aufenthaltstitel():
    """'Aufenthaltstitel' muss gesperrt sein."""
    felder = [Feld("aufent", "aufent", "Aufenthaltstitel", "select", True, ("Ja", "Nein"))]
    plan, offen = fuellplan(felder, {"aufent": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"aufent"}


# --- Regressionstests fuer Important 6: Optionen-Prüfung ---


def test_geschlecht_optionen_pruefung():
    """Feld mit Geschlecht-Optionen (Male/Female/Diverse) muss gesperrt sein,
    auch wenn label/name/id keine Sperrmuster enthalten."""
    felder = [Feld("q1", "q1", "Angaben zur Person", "select", False, ("Male", "Female", "Diverse"))]
    plan, offen = fuellplan(felder, {"q1": "vorname"}, WERTE)
    assert plan == {}
    assert offen == []


# --- Fix Round 2: Fehlende Muster und Überblockungen ---


def test_gehalt_pay():
    """Fix R2: 'pay' war vergessen, muss gesperrt sein."""
    felder = [Feld("exp_pay", "exp_pay", "Expected pay", "text", True, ())]
    plan, offen = fuellplan(felder, {"exp_pay": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"exp_pay"}


# --- Regressionstests: Überblockungen vermeiden ---


def test_optimale_kontaktzeit_nicht_gesperrt():
    """Fix R2: 'Optimale Kontaktzeit' sollte NICHT gesperrt sein.
    'male' in GESPERRT trifft nicht 'Optimale' durch Wortgrenzen."""
    felder = [Feld("opt", "opt", "Optimale Kontaktzeit", "text", False, ())]
    plan, offen = fuellplan(felder, {"opt": "vorname"}, WERTE)
    assert plan == {"opt": "Felix"}
    assert offen == []


def test_diverses_sonstiges_nicht_gesperrt():
    """Fix R2: 'Sonstiges / Diverses' sollte NICHT gesperrt sein.
    'diverse' in GESPERRT trifft nicht 'diverses' durch Wortgrenzen."""
    felder = [Feld("misc", "misc", "Sonstiges / Diverses", "select", False, ())]
    plan, offen = fuellplan(felder, {"misc": "vorname"}, WERTE)
    assert plan == {"misc": "Felix"}
    assert offen == []


def test_interview_availability_nicht_gesperrt():
    """Fix R2: 'Interview availability' sollte NICHT gesperrt sein.
    'availability' wurde entfernt, 'available to start' ist spezifischer."""
    felder = [Feld("avail", "avail", "Interview availability", "text", False, ())]
    plan, offen = fuellplan(felder, {"avail": "vorname"}, WERTE)
    assert plan == {"avail": "Felix"}
    assert offen == []


def test_ab_wann_erfahrung_nicht_gesperrt():
    """Fix R2: 'Ab wann haben Sie Erfahrung...' sollte NICHT gesperrt sein.
    'ab wann sind' ist spezifischer als nur 'ab wann'."""
    felder = [Feld("exp", "exp", "Ab wann haben Sie Erfahrung in der Softwareentwicklung?", "text", False, ())]
    plan, offen = fuellplan(felder, {"exp": "vorname"}, WERTE)
    assert plan == {"exp": "Felix"}
    assert offen == []


# --- Fix Round 3: Wortgrenzen für "pay", Meldefrage-Sperr-Absicht ---


def test_gehalt_pay_mit_wortgrenzen():
    """Fix R3: 'pay' mit Wortgrenzen, nicht Substring.
    'Expected pay' soll gesperrt sein, aber nicht 'payment details' oder 'PayPal'."""
    felder = [Feld("pay_exp", "pay_exp", "Expected pay", "text", True, ())]
    plan, offen = fuellplan(felder, {"pay_exp": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"pay_exp"}


def test_payment_details_nicht_gesperrt():
    """Fix R3: 'payment details' sollte NICHT gesperrt sein.
    'pay' mit Wortgrenzen trifft nicht 'payment' (das 'ment' folgt)."""
    felder = [Feld("pay_meth", "pay_meth", "Payment details", "text", False, ())]
    plan, offen = fuellplan(felder, {"pay_meth": "vorname"}, WERTE)
    assert plan == {"pay_meth": "Felix"}
    assert offen == []


def test_paypal_konto_nicht_gesperrt():
    """Fix R3: 'PayPal-Konto' sollte NICHT gesperrt sein.
    'pay' mit Wortgrenzen trifft nicht 'PayPal' (das 'Pal' folgt)."""
    felder = [Feld("bank", "bank", "PayPal-Konto", "text", False, ())]
    plan, offen = fuellplan(felder, {"bank": "vorname"}, WERTE)
    assert plan == {"bank": "Felix"}
    assert offen == []


def test_ab_wann_in_deutschland_gemeldet_gesperrt():
    """Fix R3: 'Ab wann sind Sie in Deutschland gemeldet?' ist intentional gesperrt.
    Aufenthaltsort ist schuetzenswert wie Herkunft/Aufenthaltstitel und gehoert nicht
    in automatisierte Bewerbungen. Das ist KEINE Ueberblockung, sondern beabsichtigte
    Sperre aus demselben Grund wie die verwandten Fragen."""
    felder = [Feld("melding", "melding", "Ab wann sind Sie in Deutschland gemeldet?", "text", True, ())]
    plan, offen = fuellplan(felder, {"melding": "vorname"}, WERTE)
    assert plan == {}
    assert {f.feld_id for f in offen} == {"melding"}


# --- plane / gesperrt_art --------------------------------------------------
import hashlib  # noqa: E402

from bewerbung.portal.fuellplan import gesperrt_art, plane  # noqa: E402


def _f(feld_id, label="", typ="text", pflicht=False, optionen=()):
    return Feld(feld_id, feld_id, label, typ, pflicht, tuple(optionen))


def _fid(feld_id):
    return "f-" + hashlib.sha256(feld_id.encode()).hexdigest()[:12]


_W = {"vorname": "Felix", "nachname": "Baumann"}
_DATEIEN = {
    "gesamt": "Felix_Baumann_Bewerbung.pdf",
    "anschreiben": "Anschreiben.pdf",
    "lebenslauf": "Lebenslauf.pdf",
}


def _plan(felder, zuordnung=None, standard=None, antworten=None, dateien=_DATEIEN):
    return plane(
        felder,
        zuordnung or {},
        _W,
        standardwerte=standard or {},
        antworten=antworten or {},
        dateien=dateien,
    )


def test_gesperrt_art_gruppen():
    assert gesperrt_art(_f("x", "Gehaltsvorstellung")) == "gehalt"
    assert gesperrt_art(_f("x", "Arbeitserlaubnis?")) == "arbeitserlaubnis"
    assert gesperrt_art(_f("x", "Earliest join date")) == "eintritt"
    assert gesperrt_art(_f("x", "Geschlecht")) == "sensibel"
    assert gesperrt_art(_f("x", "Vorname")) is None


def test_plane_zugeordnet_und_unzugeordnet():
    p = _plan(
        [_f("v", "Vorname"), _f("n", "Nachname"), _f("z", "Zusatz"), _f("t", "Tel")],
        {"v": "vorname", "n": "nachname", "t": "telefon"},
    )
    assert p.werte == {"v": "Felix", "n": "Baumann"}
    quellen = {z.feld: z.quelle for z in p.zeilen}
    assert quellen == {"Vorname": "profil", "Nachname": "profil", "Zusatz": "leer", "Tel": "leer"}
    assert p.fragen == ()


def test_plane_gesperrte_felder():
    felder = [
        _f("g", "Gehaltsvorstellung", pflicht=True),
        _f("e", "Eintrittsdatum", pflicht=True),
        _f("a", "Arbeitserlaubnis", pflicht=True),
        _f("s", "Geschlecht", pflicht=True, optionen=["Männlich", "Weiblich", "Keine Angabe"]),
        _f("s2", "Herkunft", pflicht=True, optionen=["A", "B"]),
        _f("s3", "Behinderung", pflicht=True, optionen=["Ja", "Nein"]),
    ]
    # Auch eine fehlerhafte Zuordnung darf ein gesperrtes Feld nie aus dem Profil fuellen.
    zuordnung = {"g": "vorname"}
    p = _plan(
        felder,
        zuordnung,
        standard={"eintritt": "1.1.", "arbeitserlaubnis": "ja", "gehalt": "", "sensibel": "X"},
        antworten={_fid("s3"): "Nein"},
    )
    assert p.werte == {"e": "1.1.", "a": "ja", "s": "Keine Angabe", "s3": "Nein"}
    zeilen = {z.feld: z for z in p.zeilen}
    assert zeilen["Eintrittsdatum"].quelle == "standardwert"
    assert zeilen["Geschlecht"].quelle == "keine_angabe"
    assert zeilen["Behinderung"].quelle == "antwort"
    assert zeilen["Gehaltsvorstellung"].quelle == "leer"
    # Gehalt ohne Standardwert und sensibles Pflichtfeld ohne Option werden Fragen.
    assert {(f.art, f.frage_id) for f in p.fragen} == {
        ("gehalt", _fid("g")),
        ("sensibel", _fid("s2")),
    }
    s2 = next(f for f in p.fragen if f.art == "sensibel")
    assert s2.optionen == ("A", "B") and s2.feld == "Herkunft"


def test_plane_gehalt_antwort_und_optionale_felder():
    p = _plan(
        [_f("g", "Gehalt", pflicht=True), _f("g2", "Salary", pflicht=False)],
        antworten={_fid("g"): "70k"},
    )
    assert p.werte == {"g": "70k"}
    assert p.fragen == ()
    assert [z.quelle for z in p.zeilen] == ["antwort", "leer"]


def test_plane_sensibel_nie_aus_standardwerten():
    p = _plan(
        [_f("s", "Gender", pflicht=True, optionen=["M", "F"])],
        standard={"sensibel": "M", "gehalt": "M"},
    )
    assert p.werte == {}
    assert len(p.fragen) == 1 and p.fragen[0].art == "sensibel"


def test_agb_haekchen_nie_im_plan():
    p = _plan(
        [_f("agb", "Ich akzeptiere die Datenschutzerklärung", typ="checkbox", pflicht=True)],
        {"agb": "vorname"},
    )
    assert p.werte == {}
    assert p.fragen == ()
    assert p.zeilen[0].wert == "" and p.zeilen[0].quelle == "leer"
    assert p.zeilen[0].hinweis == "setzt Felix"


def test_ein_dateifeld_bekommt_gesamt_pdf_zwei_getrennte():
    p = _plan([_f("cv", typ="file")], {"cv": "lebenslauf"})
    assert p.dateien == {"cv": "Felix_Baumann_Bewerbung.pdf"}
    assert p.zeilen[0].quelle == "datei"

    p = _plan(
        [_f("cv", typ="file"), _f("al", typ="file"), _f("zz", typ="file", pflicht=True)],
        {"cv": "lebenslauf", "al": "anschreiben"},
    )
    assert p.dateien == {"cv": "Lebenslauf.pdf", "al": "Anschreiben.pdf"}
    assert p.zeilen[2].quelle == "leer" and p.zeilen[2].hinweis == "selbst im Formular hochladen"

    # Fehlt die Datei im Auftrag, wird sie wie ein sonstiger Upload behandelt.
    p = _plan([_f("cv", typ="file")], {"cv": "lebenslauf"}, dateien={})
    assert p.dateien == {}
    assert p.zeilen[0].hinweis == "selbst im Formular hochladen"


def test_gesperrtes_dateifeld_wird_keine_frage():
    p = _plan(
        [_f("gn", "Gehaltsnachweis", typ="file", pflicht=True)],
        {"gn": "lebenslauf"},
        standard={"gehalt": "70k"},
        antworten={_fid("gn"): "70k"},
    )
    assert p.werte == {}
    assert p.dateien == {}
    assert p.fragen == ()
    assert p.zeilen[0].quelle == "leer"
    assert p.zeilen[0].hinweis == "selbst im Formular hochladen"
