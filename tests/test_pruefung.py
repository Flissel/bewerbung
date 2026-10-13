from __future__ import annotations

from pathlib import Path

import pytest

from bot_hilfen import PROFIL_YAML
from bewerbung import fakten, profil
from bewerbung.pruefung import anzeige_begriffe, main, pruefe_entwurf, verbotene_treffer

KORPUS = {"python", "automatisierung", "agenten", "12", "ki", "vector", "datenbanken"}
ANZEIGE = (
    "Wir suchen Unterstützung für KI-Tools mit Python und Django. "
    "Über 400 Mitarbeitende in 50 Teams."
)


def test_erfundene_zahl_faellt_durch_auch_wenn_die_anzeige_sie_nennt() -> None:
    """Bruch: eine Zahl aus der Anzeige ("400 Mitarbeitende") deckt eine
    erfundene Zahl ueber den Kandidaten ("400 Agenten")."""
    befund = pruefe_entwurf("Ich habe 400 Agenten gebaut.", ANZEIGE, KORPUS, ())

    assert not befund.ok
    assert [c.text for c in befund.muss] == ["400"]
    assert "unbelegt (zahl): 400" in befund.zeilen()


def test_belegte_zahl_besteht() -> None:
    befund = pruefe_entwurf("Ich habe 12 Agenten gebaut.", ANZEIGE, KORPUS, ())

    assert befund.ok
    assert befund.muss == ()


def test_verbotene_formulierung_faellt_durch_ohne_gross_klein() -> None:
    befund = pruefe_entwurf(
        "Ich bin LEIDENSCHAFTLICH dabei.", ANZEIGE, KORPUS, ("leidenschaftlich",)
    )

    assert not befund.ok
    assert befund.verboten == ("leidenschaftlich",)


def test_verbotene_formulierung_wird_nicht_getrimmt() -> None:
    """Bruch: " CTO" (mit Leerzeichen, so in cv-facts.json) wird getrimmt und
    trifft dann "Vector"."""
    assert pruefe_entwurf(
        "Ich arbeite mit Vector-Datenbanken.", ANZEIGE, KORPUS, (" CTO",)
    ).verboten == ()
    assert pruefe_entwurf(
        "Ich war nie als CTO tätig.", ANZEIGE, KORPUS, (" CTO",)
    ).verboten == (" CTO",)


def test_bindestrich_kompositum_mit_belegtem_kuerzel_ist_nur_zu_sichten() -> None:
    befund = pruefe_entwurf("Ich baue KI-Systeme.", "", KORPUS, ())

    assert befund.muss == ()
    assert [c.text for c in befund.sichten] == ["KI-Systeme"]


def test_unbelegtes_kuerzel_im_kompositum_bleibt_muss() -> None:
    befund = pruefe_entwurf("Ich betreibe AWS-Systeme.", "", KORPUS, ())

    assert [c.text for c in befund.muss] == ["AWS-Systeme"]


def test_markup_wird_vor_der_pruefung_entfernt() -> None:
    befund = pruefe_entwurf("> **Python** und Automatisierung", "", KORPUS, ())

    assert befund.ok
    assert befund.woerter == 3


def test_anzeigebegriffe_ohne_reine_zahlen_aber_mit_teilen() -> None:
    begriffe = anzeige_begriffe(ANZEIGE)

    assert {"KI-Tools", "KI", "Tools", "Python", "Django"} <= begriffe
    assert "400" not in begriffe and "50" not in begriffe


# --- Controller-Rulings zu Task 4 ------------------------------------------


def test_monat_aus_einem_iso_datum_im_profil_belegt_keine_zahl() -> None:
    """M1-Ruling: "2025-12" im Profil darf "12 Jahre" nicht belegen."""
    korpus = profil.korpus_aus_werten(["2025-12"])

    befund = pruefe_entwurf("Ich habe 12 Jahre Erfahrung.", "", korpus, ())

    assert [c.text for c in befund.muss] == ["12"]


ERGEBNISSE = '    ergebnis:\n      - "42 Agenten im Betrieb"\n      - "20 — Spaces"\n'


def _profil_mit_zahlen(verzeichnis: Path) -> Path:
    """bot_hilfen-Profil plus zwei Kennzahlen am Projekt "Agentenplattform"."""
    verzeichnis.mkdir(parents=True, exist_ok=True)
    text = PROFIL_YAML.replace(
        "  - name: Agentenplattform\n", "  - name: Agentenplattform\n" + ERGEBNISSE
    )
    assert text != PROFIL_YAML
    (verzeichnis / "master.yaml").write_text(text, encoding="utf-8")
    return verzeichnis


def _pruefe_gegen_profil(text: str, verzeichnis: Path) -> list[str]:
    befund = pruefe_entwurf(
        text,
        "",
        fakten.korpus(verzeichnis),
        (),
        zahl_kontexte=fakten.zahl_kontexte(verzeichnis),
    )
    return [c.text for c in befund.muss]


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
