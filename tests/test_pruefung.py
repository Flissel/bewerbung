from __future__ import annotations

import json
from pathlib import Path

import pytest

from bot_hilfen import BRIEF, PROFIL_YAML
from bewerbung import fakten, profil
from bewerbung.pruefung import (
    anzeige_begriffe,
    main,
    profilverzeichnis_aus_umgebung,
    pruefe_entwurf,
    verbotene_treffer,
)
from bewerbung.verify import Claim

KORPUS = {"python", "automatisierung", "agenten", "12", "ki", "vector", "datenbanken"}
# Fix-Runde 1 (I2): zahl_kontexte ist Pflicht. "12 Agenten" ist hier belegt.
KONTEXTE = {("12", "agent")}
ANZEIGE = (
    "Wir suchen Unterstützung für KI-Tools mit Python und Django. "
    "Über 400 Mitarbeitende in 50 Teams."
)


def test_erfundene_zahl_faellt_durch_auch_wenn_die_anzeige_sie_nennt() -> None:
    """Bruch: eine Zahl aus der Anzeige ("400 Mitarbeitende") deckt eine
    erfundene Zahl ueber den Kandidaten ("400 Agenten")."""
    befund = pruefe_entwurf(
        "Ich habe 400 Agenten gebaut.", ANZEIGE, KORPUS, (), zahl_kontexte=KONTEXTE
    )

    assert not befund.ok
    assert [c.text for c in befund.muss] == ["400"]
    assert "unbelegt (zahl): 400" in befund.zeilen()


def test_belegte_zahl_besteht() -> None:
    befund = pruefe_entwurf(
        "Ich habe 12 Agenten gebaut.", ANZEIGE, KORPUS, (), zahl_kontexte=KONTEXTE
    )

    assert befund.ok
    assert befund.muss == ()


def test_verbotene_formulierung_faellt_durch_ohne_gross_klein() -> None:
    befund = pruefe_entwurf(
        "Ich bin LEIDENSCHAFTLICH dabei.",
        ANZEIGE,
        KORPUS,
        ("leidenschaftlich",),
        zahl_kontexte=KONTEXTE,
    )

    assert not befund.ok
    assert befund.verboten == ("leidenschaftlich",)


def test_verbotene_formulierung_wird_nicht_getrimmt() -> None:
    """Bruch: " CTO" (mit Leerzeichen, so in cv-facts.json) wird getrimmt und
    trifft dann "Vector"."""
    assert pruefe_entwurf(
        "Ich arbeite mit Vector-Datenbanken.", ANZEIGE, KORPUS, (" CTO",), zahl_kontexte=KONTEXTE
    ).verboten == ()
    assert pruefe_entwurf(
        "Ich war nie als CTO tätig.", ANZEIGE, KORPUS, (" CTO",), zahl_kontexte=KONTEXTE
    ).verboten == (" CTO",)


def test_bindestrich_kompositum_mit_belegtem_kuerzel_ist_nur_zu_sichten() -> None:
    befund = pruefe_entwurf("Ich baue KI-Systeme.", "", KORPUS, (), zahl_kontexte=KONTEXTE)

    assert befund.muss == ()
    assert [c.text for c in befund.sichten] == ["KI-Systeme"]


def test_unbelegtes_kuerzel_im_kompositum_bleibt_muss() -> None:
    befund = pruefe_entwurf("Ich betreibe AWS-Systeme.", "", KORPUS, (), zahl_kontexte=KONTEXTE)

    assert [c.text for c in befund.muss] == ["AWS-Systeme"]


def test_markup_wird_vor_der_pruefung_entfernt() -> None:
    befund = pruefe_entwurf(
        "> **Python** und Automatisierung", "", KORPUS, (), zahl_kontexte=KONTEXTE
    )

    assert befund.ok
    assert befund.woerter == 3


def test_anzeigebegriffe_ohne_reine_zahlen_aber_mit_teilen() -> None:
    begriffe = anzeige_begriffe(ANZEIGE)

    assert {"KI-Tools", "KI", "Tools", "Python", "Django"} <= begriffe
    assert "400" not in begriffe and "50" not in begriffe


# --- Controller-Rulings zu Task 4 ------------------------------------------


def test_monat_aus_einem_iso_datum_im_profil_belegt_keine_zahl() -> None:
    """M1-Ruling: "2025-12" im Profil darf "12 Jahre" nicht belegen. Bewusst
    im Nur-Zahl-Modus (None), damit nur die ISO-Regel geprueft wird."""
    korpus = profil.korpus_aus_werten(["2025-12"])

    befund = pruefe_entwurf("Ich habe 12 Jahre Erfahrung.", "", korpus, (), zahl_kontexte=None)

    assert [c.text for c in befund.muss] == ["12"]


ERGEBNISSE = (
    "    ergebnis:\n"
    '      - "42 Agenten im Betrieb"\n'
    '      - "20 — Spaces"\n'
    '      - "100GB Index"\n'
)


def _profil_mit_zahlen(verzeichnis: Path) -> Path:
    """bot_hilfen-Profil plus Kennzahlen am Projekt "Agentenplattform"."""
    verzeichnis.mkdir(parents=True, exist_ok=True)
    text = PROFIL_YAML.replace(
        "  - name: Agentenplattform\n", "  - name: Agentenplattform\n" + ERGEBNISSE
    )
    assert text != PROFIL_YAML
    (verzeichnis / "master.yaml").write_text(text, encoding="utf-8")
    return verzeichnis


def _befund_gegen_profil(text: str, verzeichnis: Path):
    return pruefe_entwurf(
        text,
        "",
        fakten.korpus(verzeichnis),
        (),
        zahl_kontexte=fakten.zahl_kontexte(verzeichnis),
    )


def _pruefe_gegen_profil(text: str, verzeichnis: Path) -> list[str]:
    return [c.text for c in _befund_gegen_profil(text, verzeichnis).muss]


def test_zahl_aus_dem_profil_deckt_keine_zahl_mit_anderem_folgewort(tmp_path: Path) -> None:
    """Ruling: "20 — Spaces" im Profil belegt kein erfundenes "20 Jahre"."""
    verzeichnis = _profil_mit_zahlen(tmp_path)
    assert "20" in fakten.korpus(verzeichnis)  # die Zahl allein waere belegt

    assert _pruefe_gegen_profil("Ich habe 20 Jahre Erfahrung.", verzeichnis) == ["20"]


def test_zahl_mit_demselben_folgewort_ist_belegt(tmp_path: Path) -> None:
    verzeichnis = _profil_mit_zahlen(tmp_path)

    assert _pruefe_gegen_profil("Ich betreibe 42 Agenten.", verzeichnis) == []
    assert _pruefe_gegen_profil("Ich betreibe 20 Spaces.", verzeichnis) == []


def test_beugung_innerhalb_des_fuenf_buchstaben_stamms_ist_belegt(tmp_path: Path) -> None:
    """"Agenten" im Profil, "Agent" im Entwurf: gleicher Stamm "agent"."""
    verzeichnis = _profil_mit_zahlen(tmp_path)

    assert _pruefe_gegen_profil("Ich steuere 42 Agent-Prozesse.", verzeichnis) == []


def test_zahl_am_satzende_faellt_auf_die_zahl_allein_zurueck(tmp_path: Path) -> None:
    verzeichnis = _profil_mit_zahlen(tmp_path)

    assert _pruefe_gegen_profil("Agenten im Betrieb: 42.", verzeichnis) == []
    assert _pruefe_gegen_profil("Agenten im Betrieb: 99.", verzeichnis) == ["99"]


def test_jede_fundstelle_einer_zahl_braucht_ihren_kontext(tmp_path: Path) -> None:
    """Dieselbe Zahl zweimal: belegt beim ersten, erfunden beim zweiten Mal."""
    verzeichnis = _profil_mit_zahlen(tmp_path)

    assert _pruefe_gegen_profil(
        "Ich betreibe 42 Agenten seit 42 Monaten.", verzeichnis
    ) == ["42"]


def test_zahl_aus_der_anzeige_zaehlt_auch_mit_kontext_nicht(tmp_path: Path) -> None:
    verzeichnis = _profil_mit_zahlen(tmp_path)
    befund = pruefe_entwurf(
        "Bei Ihnen arbeiten 400 Mitarbeitende.",
        ANZEIGE,
        fakten.korpus(verzeichnis),
        (),
        zahl_kontexte=fakten.zahl_kontexte(verzeichnis),
    )

    assert [c.text for c in befund.muss] == ["400"]


@pytest.mark.parametrize(
    "text",
    ["CTO war ich nie.", "Eine Rolle (CTO) habe ich nicht.", "als cto"],
)
def test_randleerzeichen_trifft_am_textanfang_und_nach_satzzeichen(text: str) -> None:
    assert verbotene_treffer(text, (" CTO",)) == (" CTO",)


def test_randleerzeichen_trifft_nie_im_wortinneren() -> None:
    assert verbotene_treffer("Vector", (" CTO",)) == ()
    assert verbotene_treffer("BScience", ("BSc ",)) == ()
    assert verbotene_treffer("Ein BSc.", ("BSc ",)) == ("BSc ",)
    assert verbotene_treffer("Abschluss BSc", ("BSc ",)) == ("BSc ",)


def test_leere_formulierung_trifft_nichts() -> None:
    assert verbotene_treffer("Irgendein Text", ("", "   ")) == ()


def test_main_liest_das_profil_aus_bewerbung_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    verzeichnis = _profil_mit_zahlen(tmp_path / "profil")
    (verzeichnis / "stil").mkdir()
    (verzeichnis / "stil" / "verbotene_formulierungen.txt").write_text(" CTO\n", encoding="utf-8")
    ordner = tmp_path / "stelle"
    ordner.mkdir()
    (ordner / "stelle.txt").write_text("Wir suchen Python.", encoding="utf-8")
    monkeypatch.setenv("BEWERBUNG_PROFILE", str(verzeichnis / "master.yaml"))

    (ordner / "anschreiben.txt").write_text(
        "Ich bin Erika Muster und betreibe 42 Agenten mit Python.", encoding="utf-8"
    )
    assert main([str(ordner)]) == 0

    (ordner / "anschreiben.txt").write_text(
        "Ich war nie (CTO) und habe 20 Jahre Erfahrung.", encoding="utf-8"
    )
    assert main([str(ordner)]) == 1
    ausgabe = capsys.readouterr().out
    assert "zahl '20'" in ausgabe
    assert "' CTO'" in ausgabe


def test_main_ohne_passende_argumente_zeigt_die_hilfe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([]) == 2
    assert "pruefe_anschreiben.py" in capsys.readouterr().err


# --- Fix-Runde 1 --------------------------------------------------------------


def test_ohne_zahl_kontexte_ist_der_aufruf_ein_fehler() -> None:
    """I2: kein stiller Nur-Zahl-Modus — wer zahl_kontexte vergisst, scheitert."""
    with pytest.raises(TypeError):
        pruefe_entwurf("Ich habe 12 Agenten gebaut.", "", KORPUS, ())  # type: ignore[call-arg]


def test_leere_zahl_kontexte_melden_eine_zahl_mit_folgewort() -> None:
    text = "Ich habe 12 Agenten gebaut."

    assert [c.text for c in pruefe_entwurf(text, "", KORPUS, (), zahl_kontexte=set()).muss] == [
        "12"
    ]
    assert pruefe_entwurf(text, "", KORPUS, (), zahl_kontexte=None).muss == ()


@pytest.mark.parametrize(
    "zahl_im_text",
    ["20 (Jahre)", "20 „Jahre“", "20 «Jahre»", "20 *Jahre*", "20 | Jahre", "20/Jahre"],
)
def test_klammern_anfuehrung_und_markup_umgehen_die_zahlregel_nicht(
    tmp_path: Path, zahl_im_text: str
) -> None:
    """I1: Zeichen zwischen Zahl und Wort duerfen das Folgewort nicht verstecken."""
    verzeichnis = _profil_mit_zahlen(tmp_path)

    assert _pruefe_gegen_profil(f"Ich habe {zahl_im_text} Erfahrung.", verzeichnis) == ["20"]


@pytest.mark.parametrize(
    "text",
    [
        "Agenten im Betrieb: 42.",
        "Platz 42. Agenten gibt es viele.",
        "Es sind 20, Jahre spaeter mehr.",
        "> Im Betrieb: 20\n> Jahre Erfahrung",
    ],
)
def test_satzzeichen_und_zeilenumbruch_fallen_auf_die_zahl_allein_zurueck(
    tmp_path: Path, text: str
) -> None:
    verzeichnis = _profil_mit_zahlen(tmp_path)

    assert _pruefe_gegen_profil(text, verzeichnis) == []


def test_zahl_mit_angehaengter_einheit_wird_auf_beiden_seiten_gelesen(tmp_path: Path) -> None:
    """I3: "100GB" ist eine Zahl mit Folgewort "GB" — im Profil wie im Entwurf."""
    verzeichnis = _profil_mit_zahlen(tmp_path)

    assert _pruefe_gegen_profil("Ein 100GB grosser Index.", verzeichnis) == []
    assert _pruefe_gegen_profil("Ein 100TB grosser Index.", verzeichnis) == ["100"]
    assert _pruefe_gegen_profil("Ich bin 10x schneller.", verzeichnis) == ["10"]


def test_zeile_nennt_das_folgewort_wenn_das_profil_die_zahl_nur_anders_kennt(
    tmp_path: Path,
) -> None:
    befund = _befund_gegen_profil(
        "Ich habe 20 Jahre Erfahrung und 99 Kunden.", _profil_mit_zahlen(tmp_path)
    )

    assert befund.zeilen() == (
        "unbelegt (zahl): 20 Jahre – im Profil nur mit anderem Wort",
        "unbelegt (zahl): 99",
    )


def test_monat_und_jahr_mit_schraegstrich_ist_keine_zahl() -> None:
    befund = pruefe_entwurf(
        "Seit 06/2024 arbeite ich mit Python.", "", {"2024", "python"}, (), zahl_kontexte=set()
    )

    assert befund.muss == ()


def test_leerraum_wird_vor_dem_vergleich_zusammengefasst() -> None:
    phrase = "Chief Technology Officer"

    assert verbotene_treffer("Chief Technology  Officer", (phrase,)) == (phrase,)
    assert verbotene_treffer("Chief Technology Officer", ("Chief\tTechnology Officer",)) == (
        "Chief\tTechnology Officer",
    )
    assert verbotene_treffer("als CTO", (" CTO",)) == (" CTO",)
    assert verbotene_treffer("Vector", (" CTO",)) == ()


def test_profilverzeichnis_aus_bewerbung_profile_oder_aus_dem_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BEWERBUNG_PROFILE", str(tmp_path / "profil" / "master.yaml"))
    assert profilverzeichnis_aus_umgebung() == tmp_path / "profil"

    monkeypatch.delenv("BEWERBUNG_PROFILE")
    assert profilverzeichnis_aus_umgebung() == Path(__file__).resolve().parents[1] / "profil"


def test_main_meldet_profil_und_dateifehler_mit_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ordner = tmp_path / "stelle"
    ordner.mkdir()
    (ordner / "anschreiben.txt").write_text("Ich arbeite mit Python.", encoding="utf-8")

    monkeypatch.setenv("BEWERBUNG_PROFILE", str(tmp_path / "fehlt" / "master.yaml"))
    assert main([str(ordner)]) == 2
    assert "master.yaml" in capsys.readouterr().err

    _profil_mit_zahlen(tmp_path / "profil")
    monkeypatch.setenv("BEWERBUNG_PROFILE", str(tmp_path / "profil" / "master.yaml"))
    (ordner / "anschreiben.txt").write_bytes("Grüße".encode("cp1252"))
    assert main([str(ordner)]) == 2
    assert "FEHLER" in capsys.readouterr().err

    assert main([str(tmp_path / "gibt_es_nicht")]) == 2
    assert "FEHLER" in capsys.readouterr().err


# --- Vorpruefung liest brief.json (M4 Task 1) ---------------------------------

# Gegen _profil_mit_zahlen belegt ("42 Agenten im Betrieb"), sonst ohne Zahlen.
TEXT_GUT = "Ich bin Erika Muster und betreibe 42 Agenten mit Python."


def _ordner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, text: str = TEXT_GUT) -> Path:
    """Stellenordner mit anschreiben.txt und stelle.txt; das Profil kommt aus
    BEWERBUNG_PROFILE (_profil_mit_zahlen)."""
    verzeichnis = _profil_mit_zahlen(tmp_path / "profil")
    monkeypatch.setenv("BEWERBUNG_PROFILE", str(verzeichnis / "master.yaml"))
    ordner = tmp_path / "stelle"
    ordner.mkdir()
    (ordner / "anschreiben.txt").write_text(text, encoding="utf-8")
    (ordner / "stelle.txt").write_text("Wir suchen Python.", encoding="utf-8")
    return ordner


def _brief(ordner: Path, **felder: object) -> Path:
    """Schreibt ein gueltiges brief.json (Felder wie bot_hilfen.BRIEF, ueberschreibbar)."""
    daten = {**BRIEF.als_dict(), **felder}
    pfad = ordner / "brief.json"
    pfad.write_text(json.dumps(daten, ensure_ascii=False), encoding="utf-8")
    return pfad


def test_ordner_mit_brief_json_prueft_zahl_im_betreff(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch)
    _brief(ordner, betreff="Bewerbung als Microsoft 365 Engineer")

    assert main([str(ordner)]) == 1
    ausgabe = capsys.readouterr().out
    assert "MUSS BELEGT SEIN (1)" in ausgabe
    assert "365" in ausgabe


def test_ordner_mit_brief_json_und_sauberem_betreff_besteht(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch)
    _brief(ordner, betreff="Bewerbung als Automation Engineer")

    assert main([str(ordner)]) == 0
    ausgabe = capsys.readouterr().out
    assert "MUSS BELEGT SEIN (0)" in ausgabe
    assert "VERBOTENE FORMULIERUNGEN (0)" in ausgabe


def test_ordner_mit_brief_json_prueft_anrede_und_gruss_auf_zahlen(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch)
    _brief(ordner, anrede="Hallo 77 Kollegen,", gruss="Beste Grüße von Platz 88 Team")

    assert main([str(ordner)]) == 1
    ausgabe = capsys.readouterr().out
    assert "'77'" in ausgabe
    assert "'88'" in ausgabe


def test_ordner_mit_brief_json_findet_verbotenes_im_adressblock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch)
    stil = tmp_path / "profil" / "stil"
    stil.mkdir()
    (stil / "verbotene_formulierungen.txt").write_text("Muster Holding\n", encoding="utf-8")
    _brief(ordner, empfaenger=["Muster Holding GmbH", "Musterstraße 1", "80331 München"])

    assert main([str(ordner)]) == 1
    ausgabe = capsys.readouterr().out
    assert "VERBOTENE FORMULIERUNGEN (1)" in ausgabe
    assert "'Muster Holding'" in ausgabe


def test_ordner_mit_brief_json_begrenzt_den_ganzen_brief_auf_450_woerter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch, text="Ich nutze Python. " + "Sachlich. " * 440)
    _brief(ordner)

    assert main([str(ordner)]) == 1
    ausgabe = capsys.readouterr().out
    assert "MUSS BELEGT SEIN (0)" in ausgabe
    assert "ZU LANG" in ausgabe
    assert "> 450" in ausgabe


def test_ordner_ohne_brief_json_prueft_wie_bisher(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch, text="Ich nutze Python. " + "Sachlich. " * 440)

    assert main([str(ordner)]) == 0
    assert "MUSS BELEGT SEIN (0)" in capsys.readouterr().out


def test_zwei_pfad_aufruf_ignoriert_ein_brief_json_im_ordner(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch)
    _brief(ordner, betreff="Bewerbung als Microsoft 365 Engineer")

    assert main([str(ordner / "anschreiben.txt"), str(ordner / "stelle.txt")]) == 0
    assert "MUSS BELEGT SEIN (0)" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("inhalt", "erwartet"),
    [
        ("{", "FEHLER  brief.json: kein gueltiges JSON (Zeile 1, Spalte 2)"),
        ("[]", "ein JSON-Objekt wird erwartet"),
        ('{"empfaenger": []}', "Feld fehlt oder ist leer"),
        (json.dumps({**BRIEF.als_dict(), "betreff": "a\nb"}), "muss eine einzelne Zeile sein"),
    ],
    ids=["kein_json", "keine_map", "pflichtfeld_leer", "zeilenumbruch"],
)
def test_kaputtes_brief_json_ist_bedienfehler(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    inhalt: str,
    erwartet: str,
) -> None:
    ordner = _ordner(tmp_path, monkeypatch)
    (ordner / "brief.json").write_text(inhalt, encoding="utf-8")

    assert main([str(ordner)]) == 2
    fehler = capsys.readouterr().err
    assert fehler.startswith("FEHLER  brief.json")
    assert erwartet in fehler
    assert "Traceback" not in fehler
    # Kein Ausnahmetext der JSON-Bibliothek ("Expecting ... line 1 column 2 (char 1)").
    assert "Expecting" not in fehler
    assert "char " not in fehler
    assert len(fehler.strip().splitlines()) == 1


def test_brief_json_in_falscher_kodierung_ist_bedienfehler(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch)
    (ordner / "brief.json").write_bytes('{"betreff": "Grüße"}'.encode("cp1252"))

    assert main([str(ordner)]) == 2
    # Genau eine Zeile, ohne den Text des Dekodierfehlers ("codec ... can't decode byte").
    assert capsys.readouterr().err == "FEHLER  brief.json: nicht als UTF-8 lesbar\n"


def test_brief_json_mit_bom_wird_gelesen(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Notepad und PowerShell schreiben ein BOM; anschreiben.main und
    entwurf-einreichen lesen es (utf-8-sig), die Vorpruefung muss es auch."""
    ordner = _ordner(tmp_path, monkeypatch)
    inhalt = json.dumps(BRIEF.als_dict(), ensure_ascii=False)
    (ordner / "brief.json").write_text(inhalt, encoding="utf-8-sig")
    assert (ordner / "brief.json").read_bytes().startswith(b"\xef\xbb\xbf")

    assert main([str(ordner)]) == 0
    captured = capsys.readouterr()
    assert "MUSS BELEGT SEIN (0)" in captured.out
    assert captured.err == ""


def test_brief_json_mit_bom_meldet_befunde_aus_dem_inhalt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ordner = _ordner(tmp_path, monkeypatch)
    inhalt = json.dumps(
        {**BRIEF.als_dict(), "betreff": "Bewerbung als Microsoft 365 Engineer"},
        ensure_ascii=False,
    )
    (ordner / "brief.json").write_text(inhalt, encoding="utf-8-sig")

    assert main([str(ordner)]) == 1
    assert "zahl '365'" in capsys.readouterr().out


# --- A2.1 Task 2: Zahlwoerter und Jahreszahlen ohne Jahreskontext -------------------


def _belegt_aus(*werte: str) -> tuple[set[str], set[tuple[str, str]]]:
    """Korpus und Zahl-Kontexte aus Profilwerten, so wie fakten sie bildet."""
    return profil.korpus_aus_werten(werte), fakten.zahl_kontexte_aus_werten(werte)


def _muss_gegen(text: str, *profilwerte: str, anzeige: str = "") -> list[Claim]:
    korpus, kontexte = _belegt_aus(*profilwerte)
    return list(pruefe_entwurf(text, anzeige, korpus, (), zahl_kontexte=kontexte).muss)


def test_zahlwort_wird_geprueft() -> None:
    """Review Focus 1/3: "zwölf Jahre" ist eine Zahl-Behauptung 12, auch am Satzanfang."""
    for text in ("Ich bringe zwölf Jahre Erfahrung mit.", "Zwölf Jahre Erfahrung bringe ich mit."):
        befund = pruefe_entwurf(text, "", {"python"}, (), zahl_kontexte=set())

        assert Claim("12", "zahl") in befund.muss, text
        assert not befund.ok, text


def test_zahlwort_ohne_beleg_steht_als_ziffer_in_der_meldung() -> None:
    befund = pruefe_entwurf(
        "Ich habe hundert Kunden betreut.", "", {"python"}, (), zahl_kontexte=set()
    )

    assert befund.zeilen() == ("unbelegt (zahl): 100",)


def test_zahlwort_beidseitig() -> None:
    """Review Focus 3: ob Ziffer oder Wort, im Profil wie im Entwurf: dieselbe Behauptung."""
    mit_ziffer = "12 Jahre Praxis"
    mit_wort = "zwölf Jahre Praxis"

    assert fakten.zahl_kontexte_aus_werten([mit_ziffer]) == {("12", "jahre")}
    assert fakten.zahl_kontexte_aus_werten([mit_wort]) == {("12", "jahre")}
    assert "12" in profil.korpus_aus_werten([mit_wort])

    assert _muss_gegen("Ich bringe zwölf Jahre mit.", mit_ziffer) == []
    assert _muss_gegen("Ich bringe Zwölf Jahre mit.", mit_ziffer) == []
    assert _muss_gegen("Ich bringe 12 Jahre mit.", mit_wort) == []
    assert _muss_gegen("Ich bringe zwölf Jahre mit.", mit_wort) == []


def test_zahlwort_im_profil_belegt_nur_das_eigene_folgewort() -> None:
    assert _muss_gegen("Ich bringe zwölf Kunden mit.", "zwölf Jahre Praxis") == [Claim("12", "zahl")]
    assert _muss_gegen("Ich bringe 12 Kunden mit.", "zwölf Jahre Praxis") == [Claim("12", "zahl")]
    assert _muss_gegen("Ich bringe zwölf Jahre mit.", "5 Jahre Praxis") == [Claim("12", "zahl")]


def test_zahlwort_aus_dem_profil_belegt_die_ziffer_ueber_die_ganze_kette(tmp_path: Path) -> None:
    """Profil-Datei -> fakten.korpus/zahl_kontexte -> pruefe_entwurf, wie die Zentrale."""
    verzeichnis = tmp_path
    text = PROFIL_YAML.replace(
        "  - name: Agentenplattform\n",
        "  - name: Agentenplattform\n    ergebnis:\n      - zwölf Agenten im Betrieb\n",
    )
    assert text != PROFIL_YAML
    (verzeichnis / "master.yaml").write_text(text, encoding="utf-8")

    assert _pruefe_gegen_profil("Ich betreibe 12 Agenten.", verzeichnis) == []
    assert _pruefe_gegen_profil("Ich betreibe zwölf Agenten.", verzeichnis) == []
    assert _pruefe_gegen_profil("Ich betreibe zwölf Jahre.", verzeichnis) == ["12"]
    assert _pruefe_gegen_profil("Ich betreibe elf Agenten.", verzeichnis) == ["11"]


def test_artikel_sind_keine_zahl() -> None:
    for text in (
        "Ich leite ein Projekt.",
        "Ich bewerbe mich auf eine Stelle.",
        "Ich bleibe einen Monat.",
        "Ich bin im zweiten Jahr.",
    ):
        befund = pruefe_entwurf(text, "", {"python"}, (), zahl_kontexte=set())

        assert [c for c in befund.muss if c.kind in ("zahl", "jahr")] == [], text


def test_dutzend() -> None:
    assert _muss_gegen("Ich habe ein Dutzend Projekte gebaut.", "12 Projekte") == []
    assert _muss_gegen("Ich habe ein Dutzend Projekte gebaut.") == [Claim("12", "zahl")]
    assert _muss_gegen("Ich habe ein Dutzend Kunden betreut.", "12 Projekte") == [Claim("12", "zahl")]


def test_jahreszahl_im_kontext() -> None:
    """Review Focus 2: gewoehnliche Lebenslauf-Saetze bleiben Jahresangaben."""
    korpus, kontexte = _belegt_aus("2019", "2020", "2021", "2023", "2024", "BMW")
    for text in (
        "Ich arbeite seit 2021 dort.",
        "Ich war im Jahr 2024 dort.",
        "Von 2019 bis 2023 war ich dort.",
        "Ich war 2021–2023 dort.",
        "Ich war 2021-2023 dort.",
        "Ich war 2019 bei BMW.",
        "Abschluss 2020.",
    ):
        befund = pruefe_entwurf(text, "", korpus, (), zahl_kontexte=kontexte)

        assert befund.ok, text
        assert befund.muss == (), text
        assert befund.folgewoerter == (), text


def test_jahreszahl_im_kontext_ist_weiter_eine_jahr_behauptung() -> None:
    befund = pruefe_entwurf(
        "Ich arbeite seit 2031 dort.", "", {"python"}, (), zahl_kontexte=set()
    )

    assert befund.muss == (Claim("2031", "jahr"),)
    assert befund.zeilen() == ("unbelegt (jahr): 2031",)


def test_jahreszahl_als_anzahl() -> None:
    """Review Focus 2: "2025 Tests" faellt durch, auch wenn 2025 als Jahr im Profil steht."""
    korpus, kontexte = _belegt_aus("Seit 2025 im Betrieb")
    assert "2025" in korpus and kontexte == set()  # nur als Jahr belegt

    for text in ("Ich habe 2025 Tests geschrieben.", "Ich habe über 2025 Zeilen geschrieben."):
        befund = pruefe_entwurf(text, "", korpus, (), zahl_kontexte=kontexte)

        assert befund.muss == (Claim("2025", "zahl"),), text
        assert not befund.ok, text

    befund = pruefe_entwurf(
        "Ich habe 2025 Tests geschrieben.", "", korpus, (), zahl_kontexte=kontexte
    )
    assert befund.zeilen() == ("unbelegt (zahl): 2025 Tests – im Profil nur mit anderem Wort",)


def test_jahreszahl_als_anzahl_ist_belegt_wenn_das_profil_sie_so_fuehrt() -> None:
    assert _muss_gegen("Ich habe 2025 Tests geschrieben.", "2025 Tests im Betrieb") == []
    assert _muss_gegen("Ich habe 2025 Zeilen geschrieben.", "2025 Tests im Betrieb") == [
        Claim("2025", "zahl")
    ]


def test_jahreszahl_als_anzahl_ohne_jeden_beleg_ist_eine_zahl() -> None:
    assert _muss_gegen("Ich habe 2031 Tests geschrieben.", "Python") == [Claim("2031", "zahl")]


def test_jahreszahl_am_satzanfang_mit_verb() -> None:
    """Die Regel rät nicht: "2019 begann ich" zaehlt als Anzahl, "Im Jahr 2019 ..." als Jahr."""
    jahr_im_profil = ("Seit 2019 bei BMW",)

    assert _muss_gegen("2019 begann ich bei BMW.", *jahr_im_profil) == [Claim("2019", "zahl")]
    assert _muss_gegen("Im Jahr 2019 begann ich bei BMW.", *jahr_im_profil) == []


def test_jahr_und_anzahl_derselben_zahl_im_selben_brief() -> None:
    muss = _muss_gegen("Seit 2025 schreibe ich 2025 Tests.", "Seit 2025 im Betrieb")

    assert muss == [Claim("2025", "zahl")]


# --- A2.1 Task 2, Fix-Runde 1: alle Zahlwoerter, Jahresbereiche mit "und" -------------


@pytest.mark.parametrize(
    ("text", "zahl"),
    [
        ("Ich habe fünfzehn Jahre Erfahrung.", "15"),
        ("Ich habe dreizehn Jahre Erfahrung.", "13"),
        ("Ich betreue fünfundzwanzig Kunden.", "25"),
        ("Ich betreue zweihundert Kunden.", "200"),
        ("Ich habe eine zwölfjährige Erfahrung.", "12"),
        ("Ich habe eine dreijährige Ausbildung.", "3"),
        ("Ich war dreimal dort.", "3"),
        ("Ich bin zehnfach schneller.", "10"),
        ("Ich betreue tausende Kunden.", "1000"),
        ("Ich betreue hunderte Kunden.", "100"),
        ("Ich betreue Hunderten Kunden.", "100"),
        ("Ich habe dreitausendfünfhundert Zeilen geschrieben.", "3500"),
    ],
)
def test_ausgeschriebene_zahlen_ueber_die_tabelle_hinaus_werden_geprueft(
    text: str, zahl: str
) -> None:
    """Fix-Runde 1: gegen ein Profil mit nur "Python" ging jedes dieser Woerter ohne Befund durch."""
    befund = pruefe_entwurf(text, "", {"python"}, (), zahl_kontexte=set())

    assert Claim(zahl, "zahl") in befund.muss, text
    assert not befund.ok, text


def test_zusammensetzung_ist_beidseitig_dieselbe_behauptung() -> None:
    """"zwölfjährige" im Profil belegt "12jährige" im Entwurf und umgekehrt (Folgewort "jährige")."""
    assert fakten.zahl_kontexte_aus_werten(["zwölfjährige Erfahrung"]) == {("12", "jähri")}
    assert _muss_gegen("Ich bringe eine zwölfjährige Erfahrung mit.", "12jährige Erfahrung") == []
    assert _muss_gegen("Ich bringe eine 12jährige Erfahrung mit.", "zwölfjährige Erfahrung") == []
    assert _muss_gegen("Ich bringe eine zwölfjährige Erfahrung mit.", "12 Jahre Erfahrung") == [
        Claim("12", "zahl")
    ]


def test_ein_wort_das_sich_nicht_lesen_laesst_wirft_in_der_pruefung_nie() -> None:
    for text in ("Ich habe sıeben Jahre Erfahrung.", "Ich habe ZWEİ Jahre Erfahrung."):
        befund = pruefe_entwurf(text, "", {"python"}, (), zahl_kontexte=set())

        assert befund.muss == (), text


@pytest.mark.parametrize(
    "text",
    [
        "Ich war zwischen 2019 und 2021 dort.",
        "In den Jahren 2019 und 2020 war ich dort.",
        "Ich war in den Jahren 2019 und 2021 Berlin.",
    ],
)
def test_jahresbereiche_mit_und_bestehen(text: str) -> None:
    korpus, kontexte = _belegt_aus("2019", "2020", "2021", "Berlin")

    befund = pruefe_entwurf(text, "", korpus, (), zahl_kontexte=kontexte)

    assert befund.muss == (), text
    assert befund.folgewoerter == (), text


def test_jahresbereich_mit_und_braucht_beide_jahre_im_profil() -> None:
    assert _muss_gegen("Ich war zwischen 2019 und 2031 dort.", "2019") == [Claim("2031", "jahr")]


def test_bekannte_grenze_anzahl_wie_jahreszahl_nach_jahreswort() -> None:
    """Dokumentierte Grenze, keine Zusicherung (siehe Modulkopf von pruefung): Eine Anzahl, die
    zufaellig einer Jahreszahl des Profils gleicht, geht durch, wenn ein Jahreswort davor steht
    ("von", "in"). Dort wird nur die Zahl geprueft."""
    korpus, kontexte = _belegt_aus("Seit 2000 im Betrieb")

    for text in ("Von 2000 Nutzern.", "In 2000 Fällen."):
        befund = pruefe_entwurf(text, "", korpus, (), zahl_kontexte=kontexte)

        assert befund.muss == (), text
    # Ohne das Jahr im Profil faellt dieselbe Zahl durch.
    assert _muss_gegen("Von 2000 Nutzern.", "Python") == [Claim("2000", "jahr")]


def test_hauptwort_der_stoppliste_nach_einer_jahreszahl_ist_keine_grenze_mehr() -> None:
    """A2.1 Final-Review F6: Nur ein Funktionswort ("bei", "und", "in" ...) hinter der Jahreszahl
    macht sie zur Jahresangabe. "Unternehmen", "Team", "Aufgaben" sind Hauptwoerter, auch wenn
    sie auf der Stoppliste stehen: "Fuer 2000 Unternehmen" ist eine Anzahl und faellt durch,
    selbst wenn 2000 als Jahr im Profil steht."""
    korpus, kontexte = _belegt_aus("Seit 2000 im Betrieb", "2019", "2021", "2023", "BMW")

    for text in ("Für 2000 Unternehmen.", "Ich betreue 2000 Teams.", "Wir lösten 2000 Aufgaben."):
        befund = pruefe_entwurf(text, "", korpus, (), zahl_kontexte=kontexte)

        assert [c for c in befund.muss if c.text == "2000"] == [Claim("2000", "zahl")], text
    for text in ("2019 bei BMW", "2021 und 2023", "Ich war 2019 in Berlin."):
        assert pruefe_entwurf(text, "", korpus | {"berlin"}, (), zahl_kontexte=kontexte).ok, text


def test_bekannte_grenze_zwei_jahreszahlen_mit_und_gelten_als_zeitraum() -> None:
    """A2.1 Final-Review F7, dokumentierte Grenze (siehe Modulkopf von pruefung): Zwei Zahlen, die
    mit " und " verbunden sind und beide wie Jahreszahlen aussehen, gelten als Zeitraum und werden
    nur auf Belegung der Zahl geprueft - auch wenn sie Anzahlen meinen ("2019 und 2000 Kunden")."""
    korpus, kontexte = _belegt_aus("Seit 2019 dabei", "Von 2000 bis 2001 dort")
    assert {"2019", "2000"} <= korpus and kontexte == set()

    befund = pruefe_entwurf("Ich betreue 2019 und 2000 Kunden.", "", korpus, (), zahl_kontexte=kontexte)

    assert befund.muss == ()
    assert befund.folgewoerter == ()
    # Fehlt eine der beiden Zahlen im Profil, faellt der Zeitraum durch.
    assert _muss_gegen("Ich betreue 2019 und 2000 Kunden.", "Seit 2019 dabei") == [
        Claim("2000", "jahr")
    ]
    # Steht dagegen eine Anzahl ohne zweite Jahreszahl dort, ist es keine Grenze.
    assert _muss_gegen("Ich betreue 2019 und 12 Kunden.", "Seit 2019 dabei") == [Claim("12", "zahl")]


# --- A2.1 Final-Review F1: Zahl + Endung ("fuenfkoepfig", "dreimonatig") ------------------


@pytest.mark.parametrize(
    ("text", "zahl"),
    [
        ("Ich arbeite in einem fünfköpfigen Team.", "5"),
        ("Ich absolvierte ein dreimonatiges Praktikum.", "3"),
        ("Ich leitete eine zweiwöchige Schulung.", "2"),
        ("Ich gab einen dreitägigen Workshop.", "3"),
        ("Ich verantwortete ein sechsstelliges Budget.", "6"),
        ("Ich bin zweisprachig aufgewachsen und habe eine hundertprozentige Quote.", "2"),
        ("Ich schrieb eine dreiteilige Serie.", "3"),
        ("Ich schrieb eine vierseitige Anleitung.", "4"),
        ("Ich hielt einen zweistündigen Vortrag.", "2"),
        ("Ich hielt einen zehnminütigen Vortrag.", "10"),
        ("Ich folgte einem Zweijahresplan.", "2"),
    ],
)
def test_zahl_mit_endung_wird_geprueft(text: str, zahl: str) -> None:
    """Gegen ein Profil mit nur "Python" blieb jedes dieser Woerter ohne Befund."""
    befund = pruefe_entwurf(text, "", {"python"}, (), zahl_kontexte=set())

    assert Claim(zahl, "zahl") in befund.muss, text
    assert not befund.ok, text


def test_zahl_mit_endung_und_profil_belegen_sich_ueber_den_stamm() -> None:
    assert _muss_gegen("Ich absolvierte ein dreimonatiges Praktikum.", "3 Monate Praktikum") == []
    assert _muss_gegen("Ich absolvierte ein 3monatiges Praktikum.", "dreimonatiges Praktikum") == []
    assert _muss_gegen("Ich arbeite in einem fünfköpfigen Team.", "5-köpfiges Team") == []
    assert _muss_gegen("Ich absolvierte ein dreimonatiges Praktikum.", "3 Wochen Praktikum") == [
        Claim("3", "zahl")
    ]
    assert _muss_gegen("Ich absolvierte ein dreimonatiges Praktikum.", "Python") == [Claim("3", "zahl")]


@pytest.mark.parametrize(
    "wort",
    [
        "Zweifel", "Achtung", "Dreieck", "Dreisatz", "Achtsamkeit", "Vierteljahr", "Elfmeter",
        "Zehntel", "Dreikönigstag", "Zweitsprache", "Achtelfinale", "Zweigstelle", "Dreirad",
        "einmal", "einfach", "einmonatig", "einsprachig",
    ],
)  # fmt: skip
def test_wort_ohne_zahl_mit_endung_ist_keine_behauptung(wort: str) -> None:
    befund = pruefe_entwurf(f"Ich kenne {wort} gut.", "", {"python", wort.casefold()}, (), zahl_kontexte=set())

    assert [c for c in befund.muss if c.kind in ("zahl", "jahr")] == [], wort


# --- A2.1 Final-Review F2: Zahlen ueber 9999, Million und Milliarde ----------------------


@pytest.mark.parametrize(
    ("text", "zahl"),
    [
        ("Ich betreue zehntausend Nutzer.", "10000"),
        ("Ich betreue zweihundertfünfzigtausend Nutzer.", "250000"),
        ("Ich betreue dreihunderttausend Nutzer.", "300000"),
        ("Ich verwalte über eine Million Datensätze.", "1000000"),
        ("Ich verwalte zwei Millionen Datensätze.", "2000000"),
        ("Ich verwalte 1,5 Millionen Datensätze.", "1500000"),
        ("Ich verwalte 3 Mio. Datensätze.", "3000000"),
        ("Der Umsatz lag bei einer Milliarde Euro.", "1000000000"),
        ("Der Umsatz lag bei 2 Mrd. Euro.", "2000000000"),
        ("Millionen Nutzer vertrauen mir.", "1000000"),
    ],
)
def test_grosse_zahlen_und_million_werden_geprueft(text: str, zahl: str) -> None:
    befund = pruefe_entwurf(text, "", {"python"}, (), zahl_kontexte=set())

    assert Claim(zahl, "zahl") in befund.muss, text
    assert not [c for c in befund.muss if c.kind == "begriff"], text
    assert not befund.ok, text
    assert any(zahl in zeile for zeile in befund.zeilen()), text


def test_grosse_zahlen_und_million_belegen_sich_beidseitig() -> None:
    assert _muss_gegen("Ich betreue zehntausend Nutzer.", "10000 Nutzer") == []
    assert _muss_gegen("Ich betreue 10000 Nutzer.", "zehntausend Nutzer") == []
    assert _muss_gegen("Ich verwalte eine Million Datensätze.", "1 Million Datensätze") == []
    assert _muss_gegen("Ich verwalte 1 Mio. Datensätze.", "eine Million Datensätze") == []
    assert _muss_gegen("Ich verwalte 2 Millionen Datensätze.", "2000000 Datensätze") == []
    assert _muss_gegen("Ich verwalte zwei Millionen Datensätze.", "2 Mio. Datensätze") == []
    # Anderes Folgewort oder andere Zahl: faellt durch.
    assert _muss_gegen("Ich verwalte eine Million Kunden.", "1 Million Datensätze") == [
        Claim("1000000", "zahl")
    ]
    assert _muss_gegen("Ich verwalte zwei Millionen Datensätze.", "1 Million Datensätze") == [
        Claim("2000000", "zahl")
    ]
    assert _muss_gegen("Ich verwalte eine Million Datensätze.", "Python") == [Claim("1000000", "zahl")]


# --- A2.1 Final-Review F5: die Befundzeile mit dem Wort, wie der Entwurf es schreibt -------


def test_zeile_nennt_auf_wunsch_das_zahlwort_aus_dem_entwurf() -> None:
    """`Befund.zeilen()` bleibt bei den Ziffern (Format fuer Werkstatt und Pult); `Befund.zeile`
    haengt die Woerter an, wenn der Aufrufer sie kennt."""
    befund = pruefe_entwurf("Ich habe zwölf Kunden betreut.", "", {"python"}, (), zahl_kontexte=set())
    zwoelf = Claim("12", "zahl")

    assert befund.zeilen() == ("unbelegt (zahl): 12",)
    assert befund.zeile(zwoelf) == "unbelegt (zahl): 12"
    assert befund.zeile(zwoelf, geschrieben=()) == "unbelegt (zahl): 12"
    assert befund.zeile(zwoelf, geschrieben=("zwölf",)) == "unbelegt (zahl): 12 (zwölf)"
    assert befund.zeile(zwoelf, geschrieben=("Zwölf", "Dutzend")) == "unbelegt (zahl): 12 (Zwölf, Dutzend)"


def test_zeile_mit_zahlwort_und_abweichendem_folgewort() -> None:
    korpus, kontexte = _belegt_aus("12 Jahre Praxis")
    befund = pruefe_entwurf("Ich habe zwölf Kunden betreut.", "", korpus, (), zahl_kontexte=kontexte)
    zwoelf = Claim("12", "zahl")

    assert befund.zeilen() == ("unbelegt (zahl): 12 Kunden – im Profil nur mit anderem Wort",)
    assert befund.zeile(zwoelf, geschrieben=("zwölf",)) == (
        "unbelegt (zahl): 12 (zwölf) Kunden – im Profil nur mit anderem Wort"
    )


def test_zeile_gilt_fuer_jede_behauptung_des_befunds() -> None:
    befund = pruefe_entwurf(
        "Seit 2031 habe ich 400 Agenten gebaut.", "", {"python"}, (), zahl_kontexte=set()
    )

    assert [befund.zeile(claim) for claim in befund.muss] == list(befund.zeilen())

