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
