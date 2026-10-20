"""Task 3 (M4 Teil 1): "Was ist neu" zwischen zwei Fassungen eines Anschreibens.

Die Durchsicht-Mail ab Fassung 2 sagt, was sich gegenueber der Vorfassung
geaendert hat: erst die Briefangaben (je Feld eine Zeile), dann der Text
satzweise. `was_ist_neu` ist reine Textarbeit auf zwei `Entwurf`-Werten.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from bot_hilfen import BRIEF, TEXT_GUT, TEXT_ZWEI
from bewerbung.anschreiben import Brief
from bewerbung.zentrale.aenderungen import was_ist_neu
from bewerbung.zentrale.entwuerfe import Entwurf, entwurf_sha256

KEIN_UNTERSCHIED = ["Kein Unterschied zum Text der Vorfassung."]


def _entwurf(text: str, **brief_felder: object) -> Entwurf:
    brief: Brief = replace(BRIEF, **brief_felder)
    return Entwurf("app-1", 1, text, brief, entwurf_sha256(text, brief))


def test_geaenderter_betreff_und_neuer_satz() -> None:
    zeilen = was_ist_neu(
        _entwurf(TEXT_GUT, betreff="A"), _entwurf(TEXT_GUT + " Neuer Satz.", betreff="B")
    )

    assert zeilen[0] == "Betreff: „A“ → „B“"
    assert "+ neu: Neuer Satz." in zeilen
    # Der Rest des Textes ist unveraendert und bleibt ungenannt.
    assert zeilen == ["Betreff: „A“ → „B“", "+ neu: Neuer Satz."]


def test_gleicher_text_meldet_keinen_unterschied() -> None:
    assert was_ist_neu(_entwurf(TEXT_GUT), _entwurf(TEXT_GUT)) == KEIN_UNTERSCHIED


def test_viele_aenderungen_werden_gekappt() -> None:
    alt = _entwurf("Satz eins. Satz zwei. Satz drei.")
    neu = _entwurf("Neu eins. Neu zwei. Neu drei.")

    zeilen = was_ist_neu(alt, neu, hoechstens=3)

    assert len(zeilen) == 3 and zeilen[-1].startswith("… und ")
    # Sechs Aenderungen insgesamt: zwei bleiben stehen, vier fallen weg.
    assert zeilen == [
        "– gestrichen: Satz eins.",
        "– gestrichen: Satz zwei.",
        "… und 4 weitere Änderungen",
    ]


def test_genau_hoechstens_viele_zeilen_werden_nicht_gekappt() -> None:
    zeilen = was_ist_neu(
        _entwurf("Satz eins. Satz zwei."), _entwurf("Satz eins. Satz drei."), hoechstens=2
    )

    assert zeilen == ["– gestrichen: Satz zwei.", "+ neu: Satz drei."]


def test_vorgabe_hoechstens_ist_zwoelf() -> None:
    # Die Zahl steht nicht vor dem Punkt: "Alt 7." gilt als Ordinalzahl ("7. Mai").
    alt = _entwurf(" ".join(f"Satz {n} alt." for n in range(20)))
    neu = _entwurf(" ".join(f"Satz {n} neu." for n in range(20)))

    zeilen = was_ist_neu(alt, neu)

    assert len(zeilen) == 12
    assert zeilen[-1] == "… und 29 weitere Änderungen"


def test_nur_der_letzte_satz_geaendert_nennt_nur_ihn() -> None:
    zeilen = was_ist_neu(_entwurf(TEXT_GUT), _entwurf(TEXT_ZWEI))

    assert zeilen == [
        "– gestrichen: Ich freue mich auf ein Gespräch.",
        "+ neu: Ich freue mich auf ein Kennenlernen.",
    ]


def test_gestrichener_satz_ohne_ersatz() -> None:
    zeilen = was_ist_neu(_entwurf("Eins. Zwei! Drei?"), _entwurf("Eins. Drei?"))

    assert zeilen == ["– gestrichen: Zwei!"]


def test_saetze_enden_an_punkt_ausrufezeichen_und_fragezeichen() -> None:
    zeilen = was_ist_neu(_entwurf("A. B! C? D."), _entwurf("A. X! C? Y."))

    assert zeilen == [
        "– gestrichen: B!",
        "+ neu: X!",
        "– gestrichen: D.",
        "+ neu: Y.",
    ]


def test_zahl_mit_punkt_trennt_keinen_satz() -> None:
    """Ein Punkt ohne folgendes Leerzeichen ("4.2", "z.B.x") beendet keinen Satz."""
    zeilen = was_ist_neu(_entwurf("Ich habe 4.2 Jahre gebaut."), _entwurf("Ich habe 5.1 Jahre gebaut."))

    assert zeilen == ["– gestrichen: Ich habe 4.2 Jahre gebaut.", "+ neu: Ich habe 5.1 Jahre gebaut."]


def test_betreff_anrede_gruss_und_empfaenger_je_eine_zeile_in_dieser_reihenfolge() -> None:
    alt = _entwurf(TEXT_GUT)
    neu = _entwurf(
        TEXT_GUT,
        betreff="Neuer Betreff",
        anrede="Guten Tag,",
        gruss="Beste Grüße",
        empfaenger=("Andere GmbH", "Weg 2"),
    )

    assert was_ist_neu(alt, neu) == [
        f"Betreff: „{BRIEF.betreff}“ → „Neuer Betreff“",
        f"Anrede: „{BRIEF.anrede}“ → „Guten Tag,“",
        f"Gruß: „{BRIEF.gruss}“ → „Beste Grüße“",
        "Empfänger: „Beispiel GmbH / Musterstraße 1 / 80331 München“ → „Andere GmbH / Weg 2“",
    ]


def test_briefangaben_stehen_vor_den_satzaenderungen() -> None:
    zeilen = was_ist_neu(
        _entwurf(TEXT_GUT), _entwurf(TEXT_ZWEI, anrede="Guten Tag,")
    )

    assert [z.split(":")[0] for z in zeilen] == ["Anrede", "– gestrichen", "+ neu"]


def test_das_datum_zaehlt_nicht() -> None:
    assert was_ist_neu(
        _entwurf(TEXT_GUT, datum="München, 01.01.2026"),
        _entwurf(TEXT_GUT, datum="München, 02.02.2026"),
    ) == KEIN_UNTERSCHIED


def test_zeilenumbruch_und_leerraum_sind_kein_unterschied() -> None:
    assert was_ist_neu(
        _entwurf("Erster Satz.   Zweiter Satz."), _entwurf("Erster Satz.\nZweiter  Satz.")
    ) == KEIN_UNTERSCHIED


def test_markup_ist_kein_unterschied_der_lesbare_text_zaehlt() -> None:
    """Verglichen wird der gedruckte Text (klartext), so wie Anschreiben.txt ihn
    zeigt: Fettdruck-Sterne und "> " des Zitatblocks sind kein Inhalt."""
    assert was_ist_neu(
        _entwurf("Ich nutze **Python** täglich."), _entwurf("Ich nutze Python täglich.")
    ) == KEIN_UNTERSCHIED


def test_jede_zeile_ist_einzeilig_auch_bei_zitatbloecken() -> None:
    alt = _entwurf("Davor.\n\n> Python im Alltag\n> Automatisierung\n\nDanach.")
    neu = _entwurf("Davor.\n\n> Python im Alltag\n> Automatisierung mit Augenmaß\n\nDanach.")

    zeilen = was_ist_neu(alt, neu)

    assert zeilen == [
        "– gestrichen: Python im Alltag Automatisierung",
        "+ neu: Python im Alltag Automatisierung mit Augenmaß",
    ]
    assert all("\n" not in zeile for zeile in zeilen)


def test_leerer_text_beider_seiten_meldet_keinen_unterschied() -> None:
    assert was_ist_neu(_entwurf(" "), _entwurf("\n")) == KEIN_UNTERSCHIED


def test_text_von_leer_zu_etwas_nennt_nur_neue_saetze() -> None:
    assert was_ist_neu(_entwurf(" "), _entwurf("Hallo.")) == ["+ neu: Hallo."]


# --- Final-Review (Ledger T3): Ordinalzahlen und Abkuerzungen trennen keinen Satz ----------


@pytest.mark.parametrize(
    ("alt", "neu"),
    [
        ("Ab dem 1. Januar bin ich frei.", "Ab dem 15. März bin ich frei."),
        ("Am 24. Dezember 2026 geht es los.", "Am 2. Januar 2027 geht es los."),
    ],
    ids=["1-januar", "24-dezember"],
)
def test_ordinalzahl_mit_punkt_trennt_keinen_satz(alt: str, neu: str) -> None:
    zeilen = was_ist_neu(_entwurf(f"Hallo. {alt} Danke."), _entwurf(f"Hallo. {neu} Danke."))

    assert zeilen == [f"– gestrichen: {alt}", f"+ neu: {neu}"]


def test_jahreszahl_mit_punkt_beendet_den_satz_weiterhin() -> None:
    """Nur ein- und zweistellige Zahlen gelten als Ordinalzahl ("1. Januar")."""
    zeilen = was_ist_neu(
        _entwurf("Ich baue seit 2019. Danach kam A."), _entwurf("Ich baue seit 2019. Danach kam B.")
    )

    assert zeilen == ["– gestrichen: Danach kam A.", "+ neu: Danach kam B."]


@pytest.mark.parametrize(
    "abkuerzung",
    ["z. B.", "z.B.", "u. a.", "d. h.", "bzw.", "ca.", "Dr.", "Nr.", "etc.", "usw.", "ggf."],
)
def test_abkuerzung_trennt_keinen_satz(abkuerzung: str) -> None:
    alt = f"Ich nutze {abkuerzung} Python seit Jahren."
    neu = f"Ich nutze {abkuerzung} Rust seit Jahren."

    zeilen = was_ist_neu(_entwurf(f"Hallo. {alt} Danke."), _entwurf(f"Hallo. {neu} Danke."))

    assert zeilen == [f"– gestrichen: {alt}", f"+ neu: {neu}"]


def test_abkuerzung_am_satzanfang_trennt_keinen_satz() -> None:
    zeilen = was_ist_neu(
        _entwurf("Hallo. Z. B. Python passt. Danke."), _entwurf("Hallo. Z. B. Rust passt. Danke.")
    )

    assert zeilen == ["– gestrichen: Z. B. Python passt.", "+ neu: Z. B. Rust passt."]


def test_einzelner_buchstabe_ohne_zweiten_teil_beendet_den_satz() -> None:
    """Nur "z. B.", "u. a." und "d. h." als Paar; ein "d." allein bleibt ein Satzende."""
    zeilen = was_ist_neu(_entwurf("Plan A. Plan d. Ende X."), _entwurf("Plan A. Plan d. Ende Y."))

    assert zeilen == ["– gestrichen: Ende X.", "+ neu: Ende Y."]
