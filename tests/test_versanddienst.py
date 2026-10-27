"""H4 Task 3: der Versanddienst (eigener Container, einziger Ort mit dem Gmail-
Passwort).

Alles ohne Netz: Gmail ist eine injizierte SMTP-Attrappe, der Dienst laeuft im
FastAPI-TestClient. Pruefstein ist "hoechstens einmal": jede Abgabe geht je
`effect_key` hoechstens einmal an Gmail — auch nach einem Absturz zwischen
Beanspruchen und Senden, bei einem Zeitfehler oder gleichzeitigen Aufrufen.
Kein Geheimnis (Passwort, Schluessel, Adresse, Betreff, Text) erscheint in Log
oder Antwort.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import smtplib
import sqlite3
import ssl
import sys
import threading
import urllib.request
from dataclasses import dataclass
from email.message import EmailMessage
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from bewerbung import cli
from bewerbung.versanddienst import dienst as modul
from bewerbung.versanddienst.dienst import Einstellungen, create_app
from bewerbung.versanddienst.speicher import Speicher
from versand_hilfen import (
    BENUTZER,
    PASSWORT,
    PROBE_AN,
    SCHLUESSEL,
    SmtpAttrappe,
    laufender_dienst,
)

PDF_ANSCHREIBEN = b"%PDF-1.4 Anschreiben"
PDF_LEBENSLAUF = b"%PDF-1.4 Lebenslauf"
BETREFF = "Bewerbung als Automation Engineer (m/w/d)"
TEXT = "Sehr geehrte Damen und Herren,\n\nanbei meine Bewerbung.\n\nMit freundlichen Grüßen\nErika Muster\n"
BELEG = re.compile(r"mail-[0-9a-f]{32}")


def anhang(name: str, inhalt: bytes) -> dict[str, str]:
    return {
        "name": name,
        "sha256": "sha256:" + sha256(inhalt).hexdigest(),
        "inhalt_b64": base64.b64encode(inhalt).decode("ascii"),
    }


def rumpf(**abweichungen: object) -> dict[str, object]:
    daten: dict[str, object] = {
        "effect_key": "sha256:" + "ab" * 32,
        "application_id": "bw-co-0123456789abcdef",
        "an": "hr@firma.de",
        "betreff": BETREFF,
        "text": TEXT,
        "von_name": "Erika Muster",
        "anhaenge": [
            anhang("Erika_Muster_Anschreiben.pdf", PDF_ANSCHREIBEN),
            anhang("Erika_Muster_Lebenslauf.pdf", PDF_LEBENSLAUF),
        ],
        "probe": False,
    }
    daten.update(abweichungen)
    return daten


def einstellungen(tmp_path: Path, **abweichungen: object) -> Einstellungen:
    werte: dict[str, object] = {
        "daten": tmp_path / "daten",
        "schluessel": SCHLUESSEL,
        "smtp_benutzer": BENUTZER,
        "smtp_passwort": PASSWORT,
        "probe_an": PROBE_AN,
    }
    werte.update(abweichungen)
    return Einstellungen(**werte)  # type: ignore[arg-type]


@dataclass
class Dienst:
    client: TestClient
    smtp: SmtpAttrappe
    einstellungen: Einstellungen

    def post(self, *, schluessel: str | bytes | None = SCHLUESSEL, **abweichungen: object):
        kopf: dict[str, str | bytes] = {}
        if schluessel is not None:
            kopf["X-Versand-Key"] = schluessel
        return self.client.post("/senden", json=rumpf(**abweichungen), headers=kopf)

    def senden(self, **abweichungen: object) -> dict[str, object]:
        antwort = self.post(**abweichungen)
        assert antwort.status_code == 200, antwort.text
        return antwort.json()


def baue(tmp_path: Path, smtp: SmtpAttrappe | None = None, **abweichungen: object) -> Dienst:
    smtp = smtp if smtp is not None else SmtpAttrappe()
    werte = einstellungen(tmp_path, **abweichungen)
    return Dienst(TestClient(create_app(werte, smtp_factory=smtp)), smtp, werte)


@pytest.fixture
def smtp_attrappe() -> SmtpAttrappe:
    return SmtpAttrappe()


@pytest.fixture
def dienst(tmp_path: Path, smtp_attrappe: SmtpAttrappe) -> Dienst:
    return baue(tmp_path, smtp_attrappe)


# --- Einmal-Versand ------------------------------------------------------------------------


def test_gleicher_effect_key_versendet_nie_zweimal(dienst, smtp_attrappe):
    r1 = dienst.senden(effect_key="e1")
    r2 = dienst.senden(effect_key="e1")
    assert r1["ergebnis"] == "gesendet" and BELEG.fullmatch(str(r1["beleg"]))
    assert r1["grund"] is None
    assert r2 == r1
    assert smtp_attrappe.anzahl == 1 and smtp_attrappe.verbindungen == 1


def test_verschiedene_effect_keys_senden_je_einmal(dienst, smtp_attrappe):
    r1 = dienst.senden(effect_key="e1")
    r2 = dienst.senden(effect_key="e2")
    assert r1["beleg"] != r2["beleg"]
    assert smtp_attrappe.anzahl == 2


def test_beleg_ist_hash_der_message_id(dienst, smtp_attrappe):
    antwort = dienst.senden()
    message_id = str(smtp_attrappe.nachrichten[0]["Message-ID"])
    assert re.fullmatch(r"<[^<>@\s]+@bewerbung\.local>", message_id)
    assert antwort["beleg"] == "mail-" + sha256(message_id.encode("utf-8")).hexdigest()[:32]


def test_zwei_mails_haben_verschiedene_message_ids(dienst, smtp_attrappe):
    dienst.senden(effect_key="e1")
    dienst.senden(effect_key="e2")
    ids = {str(nachricht["Message-ID"]) for nachricht in smtp_attrappe.nachrichten}
    assert len(ids) == 2


def test_nachricht_genau_wie_beauftragt(dienst, smtp_attrappe):
    dienst.senden()
    nachricht = smtp_attrappe.nachrichten[0]
    (absender,) = nachricht["From"].addresses
    assert (absender.display_name, absender.addr_spec) == ("Erika Muster", BENUTZER)
    assert [adresse.addr_spec for adresse in nachricht["To"].addresses] == ["hr@firma.de"]
    assert nachricht["Subject"] == BETREFF
    assert nachricht["Date"] is not None
    for kopf in ("Cc", "Bcc", "Reply-To", "Resent-To", "Resent-Cc", "Resent-Bcc"):
        assert nachricht[kopf] is None, kopf
    assert nachricht.get_body(preferencelist=("plain",)).get_content() == TEXT
    anhaenge = list(nachricht.iter_attachments())
    assert [(a.get_filename(), a.get_content_type()) for a in anhaenge] == [
        ("Erika_Muster_Anschreiben.pdf", "application/pdf"),
        ("Erika_Muster_Lebenslauf.pdf", "application/pdf"),
    ]
    assert [a.get_content() for a in anhaenge] == [PDF_ANSCHREIBEN, PDF_LEBENSLAUF]
    # Umschlag: genau ein Empfaenger, Absender das Versandkonto; Anmeldung mit den Zugangsdaten.
    assert smtp_attrappe.umschlaege == [(BENUTZER, ["hr@firma.de"])]
    assert smtp_attrappe.anmeldungen == [(BENUTZER, PASSWORT)]
    assert smtp_attrappe.beendet == 1


def test_umlaute_in_name_betreff_und_text_bleiben_7bit_sicher(dienst, smtp_attrappe):
    dienst.senden(von_name="Jürgen Weiß", betreff="Bewerbung für Küche", text="Grüße aus Köln\n")
    nachricht = smtp_attrappe.nachrichten[0]
    (absender,) = nachricht["From"].addresses
    assert absender.display_name == "Jürgen Weiß"
    assert nachricht["Subject"] == "Bewerbung für Küche"
    assert nachricht.get_body(preferencelist=("plain",)).get_content() == "Grüße aus Köln\n"
    # Wie beim Benachrichtiger: ohne 8BITMIME kaemen Umlaute verstuemmelt an.
    nachricht.as_bytes().decode("ascii")


def test_ohne_anhaenge_geht_eine_einfache_mail_raus(dienst, smtp_attrappe):
    assert dienst.senden(anhaenge=[])["ergebnis"] == "gesendet"
    assert list(smtp_attrappe.nachrichten[0].iter_attachments()) == []


# --- Absturz und Wiederholung --------------------------------------------------------------


def test_absturz_nach_beanspruchen_gibt_unklar(tmp_path, smtp_attrappe):
    """Eine Zeile 'reserviert' ohne Ergebnis: der Dienst starb zwischen Beanspruchen
    und Buchen. Ob Gmail die Mail hat, weiss niemand — also unklar, nie ein Versuch."""
    werte = einstellungen(tmp_path)
    assert Speicher(werte.daten).beanspruchen("e1") is None  # vor dem Absturz beansprucht
    # Neuer Prozess, gleicher Datenordner (Volume).
    neu = Dienst(TestClient(create_app(werte, smtp_factory=smtp_attrappe)), smtp_attrappe, werte)
    antwort = neu.senden(effect_key="e1")
    assert antwort["ergebnis"] == "unklar" and antwort["beleg"] is None
    assert antwort["grund"] == "reserviert"
    assert smtp_attrappe.verbindungen == 0
    # Und es bleibt unklar.
    assert neu.senden(effect_key="e1")["ergebnis"] == "unklar"
    assert smtp_attrappe.verbindungen == 0


def test_beanspruchte_schluessel_ueberleben_den_neustart(tmp_path):
    erster = baue(tmp_path)
    antwort = erster.senden(effect_key="e1")
    zweiter = baue(tmp_path)  # neuer Prozess, gleiches Volume
    assert zweiter.senden(effect_key="e1") == antwort
    assert zweiter.smtp.verbindungen == 0


def test_zweiter_aufruf_nach_nicht_gesendet_bleibt_nicht_gesendet(dienst, smtp_attrappe):
    smtp_attrappe.fehler_login = smtplib.SMTPAuthenticationError(535, b"abgelehnt")
    r1 = dienst.senden(effect_key="e1")
    assert r1 == {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "smtp_anmeldung"}
    smtp_attrappe.fehler_login = None  # selbst wenn es inzwischen ginge: kein zweiter Versuch
    assert dienst.senden(effect_key="e1") == r1
    assert smtp_attrappe.verbindungen == 1 and smtp_attrappe.anzahl == 0


@pytest.mark.parametrize(
    ("fehler", "grund"),
    [
        (smtplib.SMTPRecipientsRefused({"hr@firma.example": (550, b"x")}), "smtp_empfaenger_abgelehnt"),
        (smtplib.SMTPSenderRefused(553, b"x", BENUTZER), "smtp_absender_abgelehnt"),
    ],
)
def test_vor_data_abgelehnt_ist_gebucht_und_bleibt_nicht_gesendet(
    dienst, smtp_attrappe, fehler, grund
):
    smtp_attrappe.fehler_senden = fehler
    r1 = dienst.senden(effect_key="e1")
    assert r1 == {"ergebnis": "nicht_gesendet", "beleg": None, "grund": grund}
    smtp_attrappe.fehler_senden = None  # kein zweiter Versuch mit demselben Schluessel
    assert dienst.senden(effect_key="e1") == r1
    assert smtp_attrappe.anzahl == 1
    stand = Speicher(dienst.einstellungen.daten).lesen("e1")
    assert stand is not None and (stand.zustand, stand.grund) == ("nicht_gesendet", grund)


def test_zweiter_aufruf_nach_unklar_bleibt_unklar(dienst, smtp_attrappe):
    smtp_attrappe.fehler_senden = smtplib.SMTPServerDisconnected("weg")
    r1 = dienst.senden(effect_key="e1")
    assert r1["ergebnis"] == "unklar"
    smtp_attrappe.fehler_senden = None
    assert dienst.senden(effect_key="e1") == r1
    assert smtp_attrappe.anzahl == 1


def test_gespeicherter_stand_geht_der_konfiguration_und_den_anhaengen_vor(tmp_path):
    """Ein bekannter Schluessel liefert seinen alten Stand — auch wenn der Dienst
    inzwischen ohne Zugangsdaten laeuft oder die Anfrage kaputte Anhaenge traegt.
    Sonst meldete eine Wiederholung 'nicht_gesendet' fuer eine Mail, die rausging."""
    erster = baue(tmp_path)
    antwort = erster.senden(effect_key="e1")
    ohne_zugang = baue(tmp_path, smtp_passwort="", probe_an="")
    kaputt = anhang("Erika_Muster_Lebenslauf.pdf", PDF_LEBENSLAUF)
    kaputt["sha256"] = "sha256:" + "0" * 64
    assert ohne_zugang.senden(effect_key="e1", anhaenge=[kaputt]) == antwort
    assert ohne_zugang.smtp.verbindungen == 0


def test_gleichzeitige_aufrufe_mit_demselben_schluessel_senden_einmal(tmp_path):
    smtp = SmtpAttrappe()
    smtp.verzoegerung = 0.3  # das Fenster zwischen Beanspruchen und Buchen
    app = create_app(einstellungen(tmp_path), smtp_factory=smtp)
    antworten: list[dict[str, object]] = []
    start = threading.Barrier(4)

    def lauf() -> None:
        client = TestClient(app)
        start.wait()
        antwort = client.post(
            "/senden", json=rumpf(effect_key="e1"), headers={"X-Versand-Key": SCHLUESSEL}
        )
        antworten.append(antwort.json())

    faeden = [threading.Thread(target=lauf) for _ in range(4)]
    for faden in faeden:
        faden.start()
    for faden in faeden:
        faden.join()
    # Genau eine Mail, genau ein Aufrufer, der sie gesendet hat. Die anderen kamen
    # entweder vor der Buchung (unklar) oder danach (die alte Antwort, gesendet) an;
    # welches von beiden, entscheidet nur der Zeitpunkt.
    ergebnisse = [str(antwort["ergebnis"]) for antwort in antworten]
    assert len(ergebnisse) == 4 and ergebnisse.count("gesendet") >= 1
    assert set(ergebnisse) <= {"gesendet", "unklar"}
    assert smtp.anzahl == 1
    belege = {antwort["beleg"] for antwort in antworten if antwort["ergebnis"] == "gesendet"}
    assert len(belege) == 1  # jede gesendet-Antwort nennt dieselbe Mail


# --- Probe ---------------------------------------------------------------------------------


def test_probe_geht_nur_an_probeadresse(dienst, smtp_attrappe):
    antwort = dienst.senden(an="hr@firma.de", probe=True)
    assert antwort["ergebnis"] == "gesendet"
    assert smtp_attrappe.empfaenger == [PROBE_AN]
    assert smtp_attrappe.betreff == f"[Probe → hr@firma.de] {BETREFF}"
    nachricht = smtp_attrappe.nachrichten[0]
    assert [adresse.addr_spec for adresse in nachricht["To"].addresses] == [PROBE_AN]
    for kopf in ("Cc", "Bcc", "Resent-To"):
        assert nachricht[kopf] is None
    # Die Firmenadresse steht nur im Betreff, nie im Umschlag oder in einem Adresskopf.
    assert "hr@firma.de" not in str(nachricht["To"]) + str(nachricht["From"])
    assert all("hr@firma.de" not in empfaenger for _, liste in smtp_attrappe.umschlaege for empfaenger in liste)
    # Der Text und die Anhaenge sind die der echten Mail.
    assert nachricht.get_body(preferencelist=("plain",)).get_content() == TEXT
    assert len(list(nachricht.iter_attachments())) == 2


def test_probe_und_echter_versand_teilen_den_schluessel_nicht(dienst, smtp_attrappe):
    probe = dienst.senden(effect_key="e1", probe=True)
    echt = dienst.senden(effect_key="e1", probe=False)
    assert probe["ergebnis"] == echt["ergebnis"] == "gesendet"
    assert smtp_attrappe.anzahl == 2
    # Beide sind je fuer sich einmalig.
    assert dienst.senden(effect_key="e1", probe=True) == probe
    assert dienst.senden(effect_key="e1", probe=False) == echt
    assert smtp_attrappe.anzahl == 2
    assert smtp_attrappe.umschlaege[0][1] == [PROBE_AN]
    assert smtp_attrappe.umschlaege[1][1] == ["hr@firma.de"]


def test_probe_ohne_probeadresse_nicht_gesendet(tmp_path, smtp_attrappe):
    leer = baue(tmp_path, smtp_attrappe, probe_an="")
    antwort = leer.senden(probe=True)
    assert antwort == {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "probe_adresse_fehlt"}
    assert smtp_attrappe.verbindungen == 0
    # Der echte Versand ist davon unberuehrt.
    assert leer.senden(probe=False)["ergebnis"] == "gesendet"


def test_ohne_smtp_zugang_nicht_gesendet_und_nichts_beansprucht(tmp_path, smtp_attrappe):
    ohne = baue(tmp_path, smtp_attrappe, smtp_passwort="")
    antwort = ohne.senden(effect_key="e1")
    assert antwort == {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "smtp_nicht_eingerichtet"}
    assert smtp_attrappe.verbindungen == 0
    # Nichts beansprucht: mit eingetragenem Passwort geht derselbe Schluessel noch.
    mit = baue(tmp_path, smtp_attrappe)
    assert mit.senden(effect_key="e1")["ergebnis"] == "gesendet"


# --- Fehlerklassen -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ort", "fehler", "ergebnis", "grund", "versendet"),
    [
        ("verbinden", OSError("kein Netz"), "nicht_gesendet", "smtp_verbindung", 0),
        ("verbinden", TimeoutError("zu langsam"), "nicht_gesendet", "smtp_verbindung", 0),
        ("login", smtplib.SMTPAuthenticationError(535, b"abgelehnt"), "nicht_gesendet", "smtp_anmeldung", 0),
        ("login", smtplib.SMTPServerDisconnected("weg"), "nicht_gesendet", "smtp_anmeldung", 0),
        ("login", TimeoutError("zu langsam"), "nicht_gesendet", "smtp_anmeldung", 0),
        ("senden", smtplib.SMTPServerDisconnected("weg"), "unklar", "smtp_senden", 1),
        ("senden", TimeoutError("zu langsam"), "unklar", "smtp_senden", 1),
        ("senden", smtplib.SMTPDataError(554, b"nein"), "unklar", "smtp_senden", 1),
        # Vor DATA abgelehnt (RCPT TO bzw. MAIL FROM): Gmail hat die Mail sicher nicht.
        (
            "senden",
            smtplib.SMTPRecipientsRefused({"hr@firma.example": (550, b"unbekannt")}),
            "nicht_gesendet",
            "smtp_empfaenger_abgelehnt",
            1,
        ),
        (
            "senden",
            smtplib.SMTPSenderRefused(553, b"nicht erlaubt", BENUTZER),
            "nicht_gesendet",
            "smtp_absender_abgelehnt",
            1,
        ),
        ("senden", smtplib.SMTPResponseException(451, b"spaeter"), "unklar", "smtp_senden", 1),
        ("senden", RuntimeError("irgendwas"), "unklar", "smtp_senden", 1),
    ],
)
def test_anmeldefehler_nicht_gesendet_abbruch_nach_senden_unklar(
    dienst, smtp_attrappe, ort, fehler, ergebnis, grund, versendet
):
    setattr(smtp_attrappe, {"verbinden": "fehler_verbinden", "login": "fehler_login", "senden": "fehler_senden"}[ort], fehler)
    antwort = dienst.senden()
    assert antwort == {"ergebnis": ergebnis, "beleg": None, "grund": grund}
    assert smtp_attrappe.anzahl == versendet
    # Eine aufgebaute Verbindung wird auch im Fehlerfall abgemeldet.
    assert smtp_attrappe.beendet == (0 if ort == "verbinden" else 1)


def test_standardverbindung_ist_gmail_ueber_geprueftes_tls(monkeypatch):
    """smtplib prueft ohne eigenen Kontext weder Zertifikat noch Hostname; hier
    gehen Konto und Passwort ueber die Leitung."""
    aufrufe: list[tuple[tuple, dict]] = []

    class Gmail:
        def __init__(self, *argumente, **woerter) -> None:
            aufrufe.append((argumente, woerter))

    monkeypatch.setattr(modul.smtplib, "SMTP_SSL", Gmail)
    assert isinstance(modul.standard_smtp(), Gmail)
    ((argumente, woerter),) = aufrufe
    assert argumente == ("smtp.gmail.com", 465)
    assert woerter["timeout"] == 30.0
    kontext = woerter["context"]
    assert kontext.verify_mode == ssl.CERT_REQUIRED and kontext.check_hostname is True


def test_fehler_beim_abmelden_aendert_das_ergebnis_nicht(dienst, smtp_attrappe):
    """Gmail hat die Mail angenommen (send_message kehrte zurueck); ein Fehler
    beim Abmelden danach macht daraus kein 'unklar'."""
    smtp_attrappe.fehler_quit = smtplib.SMTPServerDisconnected("weg")
    antwort = dienst.senden()
    assert antwort["ergebnis"] == "gesendet" and BELEG.fullmatch(str(antwort["beleg"]))


@pytest.mark.parametrize(
    ("fehler", "zustand", "grund"),
    [
        (None, "gesendet", None),
        ("login", "nicht_gesendet", "smtp_anmeldung"),
        ("senden", "unklar", "smtp_senden"),
    ],
)
def test_ergebnis_ist_gebucht_bevor_abgemeldet_wird(
    tmp_path, smtp_attrappe, fehler, zustand, grund
):
    """Haengt QUIT (Gmail antwortet nicht), darf die Zeile nicht 'reserviert'
    bleiben und die Antwort nicht an QUIT haengen: gebucht wird vor dem Abmelden."""
    dienst = baue(tmp_path, smtp_attrappe)
    if fehler == "login":
        smtp_attrappe.fehler_login = smtplib.SMTPAuthenticationError(535, b"abgelehnt")
    elif fehler == "senden":
        smtp_attrappe.fehler_senden = smtplib.SMTPServerDisconnected("weg")
    stand: list[object] = []
    smtp_attrappe.beim_quit = lambda: stand.append(
        Speicher(dienst.einstellungen.daten).lesen("e1")
    )
    antwort = dienst.senden(effect_key="e1")
    (gebucht,) = stand
    assert (gebucht.zustand, gebucht.grund) == (zustand, grund)
    assert gebucht.beleg == antwort["beleg"]
    assert smtp_attrappe.beendet == 1


def test_abmelden_hat_ein_kurzes_zeitlimit(dienst, smtp_attrappe):
    """Ein QUIT, auf das Gmail nicht antwortet, wartet hoechstens QUIT_ZEITLIMIT_S
    (nicht die 30 s der Verbindung): der Socket bekommt das Limit vor QUIT."""
    dienst.senden()
    assert modul.QUIT_ZEITLIMIT_S <= 5
    assert smtp_attrappe.ablauf == [
        "login",
        "send_message",
        f"settimeout:{modul.QUIT_ZEITLIMIT_S:g}",
        "quit",
    ]


def test_geheimnis_in_fehlertexten_gelangt_nicht_in_antwort_oder_log(dienst, smtp_attrappe, caplog):
    caplog.set_level(logging.DEBUG)
    smtp_attrappe.fehler_login = RuntimeError(f"boom {PASSWORT} {SCHLUESSEL} hr@firma.de")
    antwort_login = dienst.post(effect_key="e1")
    smtp_attrappe.fehler_login = None
    smtp_attrappe.fehler_senden = RuntimeError(f"boom {PASSWORT} {SCHLUESSEL} hr@firma.de")
    antwort_senden = dienst.post(effect_key="e2")
    for antwort in (antwort_login, antwort_senden):
        assert antwort.status_code == 200
        for geheim in (PASSWORT, SCHLUESSEL, "hr@firma.de", "boom"):
            assert geheim not in antwort.text
    for geheim in (PASSWORT, SCHLUESSEL, "hr@firma.de", "boom"):
        assert geheim not in caplog.text


# --- Eingabe -------------------------------------------------------------------------------


def test_anhang_hash_falsch_nicht_gesendet(dienst, smtp_attrappe):
    kaputt = anhang("Erika_Muster_Lebenslauf.pdf", PDF_LEBENSLAUF)
    kaputt["sha256"] = "sha256:" + "0" * 64
    antwort = dienst.senden(
        effect_key="e1",
        anhaenge=[anhang("Erika_Muster_Anschreiben.pdf", PDF_ANSCHREIBEN), kaputt],
    )
    assert antwort == {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "anhang_hash"}
    assert smtp_attrappe.verbindungen == 0
    # Vor dem Beanspruchen geprueft: derselbe Schluessel geht mit richtigen Anhaengen noch.
    assert dienst.senden(effect_key="e1")["ergebnis"] == "gesendet"
    assert smtp_attrappe.anzahl == 1


def test_anhang_kein_base64_nicht_gesendet(dienst, smtp_attrappe):
    kaputt = anhang("Erika_Muster_Anschreiben.pdf", PDF_ANSCHREIBEN)
    kaputt["inhalt_b64"] = "das ist kein base64!"
    antwort = dienst.senden(anhaenge=[kaputt])
    assert antwort == {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "anhang_hash"}
    assert smtp_attrappe.verbindungen == 0


@pytest.mark.parametrize(
    "abweichung",
    [
        {"effect_key": ""},
        {"effect_key": "mit leerzeichen"},
        {"effect_key": "x" * 129},
        {"application_id": "bw co"},
        {"application_id": 5},
        {"an": "a@firma.de, b@firma.de"},
        {"an": "a@firma.de\n"},
        {"an": "Felix <a@firma.de>"},
        {"an": "a@fïrma.de"},
        {"an": ""},
        {"an": None},
        {"betreff": ""},
        {"betreff": "Zeile 1\nBcc: x@firma.de"},
        {"betreff": "Zeile 1\r"},
        {"von_name": "Erika\nMuster"},
        {"von_name": ""},
        {"text": ""},
        {"probe": "true"},
        {"probe": None},
        {"anhaenge": "nichts"},
        {"anhaenge": [anhang(f"A{i}.pdf", b"x") for i in range(5)]},
        {"anhaenge": [{"name": "../x.pdf", "sha256": "sha256:" + "0" * 64, "inhalt_b64": ""}]},
        {"anhaenge": [{"name": "a.pdf", "sha256": "md5:abc", "inhalt_b64": ""}]},
        {"anhaenge": [{"name": "a.pdf", "sha256": "sha256:" + "0" * 64}]},
        {"anhaenge": [{**anhang("a.pdf", b"x"), "extra": 1}]},
        {"unbekannt": 1},
    ],
)
def test_eingabefehler_ergeben_422_und_beanspruchen_nichts(dienst, smtp_attrappe, abweichung):
    antwort = dienst.post(**abweichung)
    assert antwort.status_code == 422
    assert antwort.json() == {"detail": "eingabe_ungueltig"}  # nie ein Echo der Eingabe
    assert smtp_attrappe.verbindungen == 0
    assert dienst.senden()["ergebnis"] == "gesendet"  # der Standardschluessel war frei


@pytest.mark.parametrize("fehlt", ["effect_key", "application_id", "an", "betreff", "text", "von_name", "anhaenge", "probe"])
def test_jedes_feld_ist_pflicht(dienst, smtp_attrappe, fehlt):
    daten = rumpf()
    del daten[fehlt]
    antwort = dienst.client.post("/senden", json=daten, headers={"X-Versand-Key": SCHLUESSEL})
    assert antwort.status_code == 422
    assert smtp_attrappe.verbindungen == 0


def test_kein_json_ergibt_422(dienst, smtp_attrappe):
    for inhalt in (b"", b"kein json", b"[]", b'"text"', b"null"):
        antwort = dienst.client.post(
            "/senden",
            content=inhalt,
            headers={"X-Versand-Key": SCHLUESSEL, "Content-Type": "application/json"},
        )
        assert antwort.status_code == 422, inhalt
        assert antwort.json() == {"detail": "eingabe_ungueltig"}
    assert smtp_attrappe.verbindungen == 0


def test_zu_grosser_rumpf_ergibt_422(dienst, smtp_attrappe, monkeypatch):
    monkeypatch.setattr(modul, "MAX_RUMPF", 2000)
    antwort = dienst.post(text="x" * 5000)
    assert antwort.status_code == 422
    assert smtp_attrappe.verbindungen == 0


def test_rumpf_wird_beim_lesen_begrenzt_nicht_nach_content_length(dienst, smtp_attrappe, monkeypatch):
    """Ein Aufrufer ohne (oder mit falschem) Content-Length darf den Dienst nicht
    beliebig fuellen: das Lesen bricht ab, sobald die Grenze ueberschritten ist."""
    monkeypatch.setattr(modul, "MAX_RUMPF", 2000)

    def stuecke():  # chunked: kein Content-Length
        yield b'{"text": "'
        for _ in range(100):
            yield b"x" * 100

    antwort = dienst.client.post(
        "/senden",
        content=stuecke(),
        headers={"X-Versand-Key": SCHLUESSEL, "Content-Type": "application/json"},
    )
    assert antwort.status_code == 422 and antwort.json() == {"detail": "eingabe_ungueltig"}
    assert smtp_attrappe.verbindungen == 0


def test_lesen_hoert_nach_der_grenze_auf_zu_lesen():
    class Anfrage:
        def __init__(self) -> None:
            self.gelesen = 0

        async def stream(self):
            for _ in range(1000):
                self.gelesen += 1
                yield b"x" * 100

    anfrage = Anfrage()
    assert asyncio.run(modul._rumpf_lesen(anfrage, 1000)) is None  # type: ignore[arg-type]
    assert anfrage.gelesen == 11  # das elfte Stueck bringt es ueber 1000, danach wird nichts mehr gelesen
    anfrage = Anfrage()
    assert asyncio.run(modul._rumpf_lesen(anfrage, 100_000)) == b"x" * 100_000  # type: ignore[arg-type]
    assert anfrage.gelesen == 1000


def test_echter_versand_darf_nicht_mit_dem_probe_praefix_beginnen(dienst, smtp_attrappe):
    """Probe-Schluessel werden als `probe-<effect_key>` gefuehrt. Ein echter
    Schluessel mit diesem Anfang koennte einen fremden Probe-Eintrag treffen:
    er wird abgewiesen, bevor etwas beansprucht wird."""
    antwort = dienst.post(effect_key="probe-abc", probe=False)
    assert antwort.status_code == 422 and antwort.json() == {"detail": "eingabe_ungueltig"}
    assert smtp_attrappe.verbindungen == 0
    # Die Probe selbst darf so heissen (der Client schickt "probe-<hex>") ...
    probe = dienst.senden(effect_key="probe-abc", probe=True)
    assert probe["ergebnis"] == "gesendet"
    # ... und auch ein Schluessel, der nur das Wort enthaelt, ist ein echter.
    assert dienst.senden(effect_key="xprobe-abc", probe=False)["ergebnis"] == "gesendet"
    assert smtp_attrappe.anzahl == 2


def test_serialisierung_scheitert_vor_dem_beanspruchen(tmp_path, smtp_attrappe, monkeypatch):
    """Wie smtplib die Mail flachklopft, wird sie schon vor dem Beanspruchen
    flachgeklopft: eine Ablehnung dort ist 'mail_ungueltig' (nichts geschehen),
    nicht 'unklar' nach dem Beanspruchen."""
    dienst = baue(tmp_path, smtp_attrappe)

    class Unserialisierbar(EmailMessage):
        def as_bytes(self, *argumente, **woerter):  # type: ignore[no-untyped-def]
            raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")

    monkeypatch.setattr(modul, "EmailMessage", Unserialisierbar)
    antwort = dienst.senden(effect_key="e1")
    assert antwort == {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "mail_ungueltig"}
    assert smtp_attrappe.verbindungen == 0
    monkeypatch.undo()
    # Nichts beansprucht: derselbe Schluessel geht danach noch.
    assert dienst.senden(effect_key="e1")["ergebnis"] == "gesendet"
    assert smtp_attrappe.anzahl == 1


def test_serialisierung_geschieht_wie_in_smtplib(dienst, smtp_attrappe, monkeypatch):
    aufrufe: list[object] = []
    echt = EmailMessage.as_bytes

    def aufzeichnen(self, *argumente, **woerter):  # type: ignore[no-untyped-def]
        aufrufe.append(woerter.get("policy"))
        return echt(self, *argumente, **woerter)

    monkeypatch.setattr(EmailMessage, "as_bytes", aufzeichnen)
    dienst.senden()
    (policy,) = aufrufe
    assert policy is not None and policy.linesep == "\r\n"  # die Zeilenenden der Leitung


def test_einzelner_surrogat_erreicht_den_mailbau_nie(dienst, smtp_attrappe):
    """Ein einzelner Surrogat (`\\ud800`) ist kein gueltiges JSON fuer pydantic:
    422, bevor ein Schluessel beansprucht wird. Direkt gebaut lehnt ihn der
    Mailbau ab (UnicodeEncodeError, im Dienst 'mail_ungueltig')."""
    roh = json.dumps(rumpf(betreff="Bewerbung \ud800")).encode("ascii")  # ensure_ascii: "\\ud800"
    antwort = dienst.client.post(
        "/senden",
        content=roh,
        headers={"X-Versand-Key": SCHLUESSEL, "Content-Type": "application/json"},
    )
    assert antwort.status_code == 422
    assert smtp_attrappe.verbindungen == 0
    auftrag = modul._Senden.model_construct(**{**rumpf(betreff="Bewerbung \ud800"), "anhaenge": []})
    with pytest.raises(UnicodeEncodeError):
        modul._nachricht(dienst.einstellungen, auftrag, "hr@firma.de", [])


# --- Schluessel ----------------------------------------------------------------------------


def test_schluessel_401_503_und_kein_geheimnis_im_log(tmp_path, smtp_attrappe, caplog):
    caplog.set_level(logging.DEBUG)
    dienst = baue(tmp_path, smtp_attrappe)
    falsch = "falscher-schluessel-abc"
    for kopf in (falsch, None, "", SCHLUESSEL + "x", SCHLUESSEL[:-1]):
        antwort = dienst.post(schluessel=kopf)
        assert antwort.status_code == 401, kopf
        assert antwort.json() == {"detail": "unauthorized"}
    # Der Schluessel wird vor dem Rumpf geprueft: auch Muell mit falschem Schluessel ist 401.
    muell = dienst.client.post(
        "/senden", content=b"kein json", headers={"X-Versand-Key": falsch, "Content-Type": "application/json"}
    )
    assert muell.status_code == 401
    # Nicht-ASCII im Kopf ist ein falscher Schluessel, kein 500.
    assert dienst.post(schluessel="schlüssel".encode("latin-1")).status_code == 401
    assert smtp_attrappe.verbindungen == 0

    # Leerer Schluessel: der Dienst ist geschlossen, immer 503 — auch mit "leerem Treffer".
    zu = baue(tmp_path / "zu", smtp_attrappe, schluessel="")
    for kopf in (SCHLUESSEL, "", None, falsch):
        antwort = zu.post(schluessel=kopf)
        assert antwort.status_code == 503, kopf
        assert antwort.json() == {"detail": "misconfigured: VERSAND_DIENST_KEY"}
    assert smtp_attrappe.verbindungen == 0
    for geheim in (SCHLUESSEL, falsch, PASSWORT):
        assert geheim not in caplog.text


def test_healthz_braucht_keinen_schluessel(dienst):
    antwort = dienst.client.get("/healthz")
    assert antwort.status_code == 200 and antwort.json() == {"status": "ok"}
    zu = baue(dienst.einstellungen.daten.parent / "zu", schluessel="")
    assert zu.client.get("/healthz").json() == {"status": "ok"}


def test_healthz_meldet_unbrauchbaren_speicher(tmp_path):
    dienst = baue(tmp_path)
    datei = dienst.einstellungen.daten / "versand.sqlite3"
    datei.unlink()
    datei.mkdir()  # ein Ordner statt der Datenbank: sqlite3 kann sie nicht oeffnen
    antwort = dienst.client.get("/healthz")
    assert antwort.status_code == 503 and antwort.json() == {"status": "unavailable"}


def test_kaputter_speicher_beim_beanspruchen_ist_nicht_gesendet(tmp_path, smtp_attrappe):
    dienst = baue(tmp_path, smtp_attrappe)
    datei = dienst.einstellungen.daten / "versand.sqlite3"
    datei.unlink()
    datei.mkdir()
    antwort = dienst.senden()
    assert antwort == {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "speicher"}
    assert smtp_attrappe.verbindungen == 0


def test_unbekannte_wege_und_dokumentation_sind_zu(dienst):
    for pfad in ("/docs", "/redoc", "/openapi.json"):
        assert dienst.client.get(pfad).status_code == 404
    assert dienst.client.get("/senden").status_code == 405


# --- Log -----------------------------------------------------------------------------------


def test_log_nennt_nur_bewerbung_ergebnis_und_grund(dienst, smtp_attrappe, caplog):
    caplog.set_level(logging.DEBUG)
    dienst.senden(effect_key="e1")
    dienst.senden(effect_key="e2", probe=True)
    smtp_attrappe.fehler_login = smtplib.SMTPAuthenticationError(
        535, f"Konto {BENUTZER} mit {PASSWORT} abgelehnt".encode()
    )
    dienst.senden(effect_key="e3")
    smtp_attrappe.fehler_login = None
    smtp_attrappe.fehler_senden = smtplib.SMTPServerDisconnected(f"{PASSWORT} hr@firma.de")
    dienst.senden(effect_key="e4")
    dienst.post(effect_key="e5", an="kein-adresse")  # 422
    dienst.post(schluessel="falsch")  # 401
    zeilen = [e.getMessage() for e in caplog.records if e.name == "bewerbung.versanddienst"]
    assert any("bw-co-0123456789abcdef" in z and "gesendet" in z for z in zeilen)
    assert any("nicht_gesendet" in z and "smtp_anmeldung" in z for z in zeilen)
    assert any("unklar" in z and "smtp_senden" in z for z in zeilen)
    verboten = [
        PASSWORT, SCHLUESSEL, "falsch", BENUTZER, PROBE_AN, "hr@firma.de", "firma.de", BETREFF,
        "Sehr geehrte", "Erika", "Muster", "Grüße", "Probe", "@bewerbung.local", "Konto",
    ]  # fmt: skip
    for geheim in verboten:
        assert geheim not in caplog.text, geheim


def test_antworten_enthalten_nur_ergebnis_beleg_grund(dienst):
    antwort = dienst.senden()
    assert set(antwort) == {"ergebnis", "beleg", "grund"}
    text = json.dumps(antwort)
    for geheim in (PASSWORT, SCHLUESSEL, "hr@firma.de", BENUTZER):
        assert geheim not in text


def test_jedes_ergebnis_ausser_gesendet_ist_eine_warnung(dienst, smtp_attrappe, caplog):
    """Nur `gesendet` ist Routine (INFO); alles andere - auch eine Wiederholung
    von nicht_gesendet oder unklar - faellt im Protokoll auf (WARNING)."""
    caplog.set_level(logging.INFO)
    dienst.senden(effect_key="e1")  # gesendet
    smtp_attrappe.fehler_login = smtplib.SMTPAuthenticationError(535, b"abgelehnt")
    dienst.senden(effect_key="e2")  # nicht_gesendet
    smtp_attrappe.fehler_login = None
    smtp_attrappe.fehler_senden = smtplib.SMTPServerDisconnected("weg")
    dienst.senden(effect_key="e3")  # unklar
    dienst.senden(effect_key="e3")  # Wiederholung: unklar
    dienst.senden(effect_key="e2")  # Wiederholung: nicht_gesendet
    dienst.senden(effect_key="e1")  # Wiederholung: gesendet
    dienst.senden(effect_key="e4", anhaenge=[{**anhang("a.pdf", b"x"), "sha256": "sha256:" + "0" * 64}])
    zeilen = [
        (eintrag.levelno, eintrag.getMessage())
        for eintrag in caplog.records
        if eintrag.name == "bewerbung.versanddienst"
    ]
    kopf = "Versand bw-co-0123456789abcdef: "
    assert zeilen == [
        (logging.INFO, kopf + "gesendet (grund=None)"),
        (logging.WARNING, kopf + "nicht_gesendet (grund=smtp_anmeldung)"),
        (logging.WARNING, kopf + "unklar (grund=smtp_senden)"),
        (logging.WARNING, kopf + "unklar (grund=smtp_senden)"),
        (logging.WARNING, kopf + "nicht_gesendet (grund=smtp_anmeldung)"),
        (logging.INFO, kopf + "gesendet (grund=None)"),
        (logging.WARNING, kopf + "nicht_gesendet (grund=anhang_hash)"),
    ]


# --- Protokoll im laufenden Prozess --------------------------------------------------------


@pytest.fixture(autouse=True)
def _protokoll_zuruecksetzen():
    """protokoll_einrichten haengt einen Handler an den Logger des Dienstes; kein Test
    darf ihn dem naechsten hinterlassen."""
    yield
    logger = logging.getLogger("bewerbung.versanddienst")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.setLevel(logging.NOTSET)


def _roh_senden(url: str, **abweichungen: object) -> dict[str, object]:
    anfrage = urllib.request.Request(
        url + "/senden",
        data=json.dumps(rumpf(**abweichungen)).encode("utf-8"),
        headers={"X-Versand-Key": SCHLUESSEL, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(anfrage, timeout=15) as antwort:
        return json.loads(antwort.read())


def test_protokoll_der_ergebnisse_erreicht_im_echten_start_den_stderr(tmp_path, capsys):
    """Ohne Einrichtung bleibt die Wurzel auf WARNING und uvicorn richtet nur seine
    eigenen Logger ein: die INFO-Zeile je Versand ginge verloren. Hier die echte
    Einrichtung (dieselbe Funktion wie im Befehl), dann der echte uvicorn mit seiner
    Logging-Konfiguration - und die Zeilen stehen auf stderr, ohne caplog."""
    modul.protokoll_einrichten()
    modul.protokoll_einrichten()  # beliebig oft, immer genau ein Handler
    logger = logging.getLogger("bewerbung.versanddienst")
    assert logger.level == logging.INFO and len(logger.handlers) == 1
    smtp = SmtpAttrappe()
    with laufender_dienst(einstellungen(tmp_path), smtp) as url:  # Config: dictConfig
        assert _roh_senden(url, effect_key="e1")["ergebnis"] == "gesendet"
        smtp.fehler_senden = smtplib.SMTPServerDisconnected("weg")
        assert _roh_senden(url, effect_key="e2")["ergebnis"] == "unklar"
    zeilen = capsys.readouterr().err.splitlines()
    kopf = "bewerbung.versanddienst: Versand bw-co-0123456789abcdef: "
    assert any(z.endswith(kopf + "gesendet (grund=None)") and " INFO " in z for z in zeilen), zeilen
    assert any(
        z.endswith(kopf + "unklar (grund=smtp_senden)") and " WARNING " in z for z in zeilen
    ), zeilen
    for geheim in (PASSWORT, SCHLUESSEL, "hr@firma.de", BETREFF, BENUTZER):
        assert geheim not in "\n".join(zeilen)


def test_versand_dienst_richtet_das_protokoll_vor_dem_start_ein(monkeypatch):
    stand: list[tuple[int, int]] = []

    def run(app, **optionen):
        logger = logging.getLogger("bewerbung.versanddienst")
        stand.append((logger.level, len(logger.handlers)))

    monkeypatch.setattr(modul, "create_app", lambda werte, **o: SimpleNamespace())
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=run))
    _umgebung_setzen(monkeypatch)
    assert cli.main(["versand-dienst"]) == 0
    assert stand == [(logging.INFO, 1)]


# --- Speicher ------------------------------------------------------------------------------


def test_speicher_beansprucht_atomar(tmp_path):
    speicher = Speicher(tmp_path / "daten")
    ergebnisse: list[object] = []
    start = threading.Barrier(8)

    def lauf() -> None:
        start.wait()
        ergebnisse.append(speicher.beanspruchen("e1"))

    faeden = [threading.Thread(target=lauf) for _ in range(8)]
    for faden in faeden:
        faden.start()
    for faden in faeden:
        faden.join()
    assert ergebnisse.count(None) == 1
    assert all(r is None or r.zustand == "reserviert" for r in ergebnisse)


def test_speicher_bucht_nur_aus_reserviert(tmp_path):
    speicher = Speicher(tmp_path)
    assert speicher.beanspruchen("e1") is None
    speicher.buchen("e1", "gesendet", beleg="mail-" + "0" * 32)
    bekannt = speicher.beanspruchen("e1")
    assert bekannt is not None and (bekannt.zustand, bekannt.beleg) == ("gesendet", "mail-" + "0" * 32)
    with pytest.raises(RuntimeError):
        speicher.buchen("e1", "unklar")  # ein endgueltiger Stand wird nie ueberschrieben
    with pytest.raises(RuntimeError):
        speicher.buchen("nie-beansprucht", "unklar")
    with pytest.raises(ValueError):
        speicher.buchen("e1", "irgendwas")


def test_speicher_haelt_nur_schluessel_und_ergebnis_keine_personendaten(tmp_path, smtp_attrappe):
    dienst = baue(tmp_path, smtp_attrappe)
    dienst.senden(effect_key="e1")
    smtp_attrappe.fehler_login = smtplib.SMTPAuthenticationError(535, b"Konto hr@firma.de abgelehnt")
    dienst.senden(effect_key="e2")
    datei = dienst.einstellungen.daten / "versand.sqlite3"
    verbindung = sqlite3.connect(datei)
    try:
        spalten = [zeile[1] for zeile in verbindung.execute("PRAGMA table_info(versuche)")]
        zeilen = verbindung.execute("SELECT effect_key, zustand FROM versuche ORDER BY effect_key").fetchall()
    finally:
        verbindung.close()
    assert spalten == ["effect_key", "zustand", "beleg", "grund", "angelegt"]
    assert zeilen == [("e1", "gesendet"), ("e2", "nicht_gesendet")]
    rohdaten = datei.read_bytes()
    for personenbezogen in (b"hr@firma.de", b"Erika", PASSWORT.encode(), SCHLUESSEL.encode(), BETREFF.encode()):
        assert personenbezogen not in rohdaten


# --- Einstellungen und Start ---------------------------------------------------------------


UMGEBUNG = {
    "VERSAND_DATEN": "/daten",
    "VERSAND_SMTP_USER": " versand@example.org ",
    "VERSAND_SMTP_PASSWORT": "abcd wxyz abcd wxyz",
    "VERSAND_PROBE_AN": "Probe@Example.org",
    "VERSAND_DIENST_KEY": " dienst-key ",
}


def test_einstellungen_aus_umgebung():
    werte = Einstellungen.aus_umgebung(UMGEBUNG)
    assert werte.daten == Path("/daten")
    assert werte.smtp_benutzer == "versand@example.org"
    # Google zeigt App-Passwoerter in Vierergruppen; die Leerzeichen gehoeren nicht dazu.
    assert werte.smtp_passwort == "abcdwxyzabcdwxyz"
    assert werte.probe_an == "probe@example.org"
    assert werte.schluessel == "dienst-key"
    # Geheimnisse stehen nie in der Darstellung.
    for geheim in ("abcdwxyzabcdwxyz", "dienst-key"):
        assert geheim not in repr(werte)


def test_einstellungen_leere_werte_heissen_nicht_eingerichtet():
    werte = Einstellungen.aus_umgebung({"VERSAND_DATEN": "/daten"})
    assert (werte.smtp_benutzer, werte.smtp_passwort, werte.probe_an, werte.schluessel) == ("", "", "", "")


@pytest.mark.parametrize(
    ("name", "wert"),
    [
        ("VERSAND_DATEN", ""),
        ("VERSAND_SMTP_USER", "kein-at-zeichen"),
        ("VERSAND_SMTP_USER", "versänd@example.org"),
        ("VERSAND_SMTP_PASSWORT", "pässwort"),
        ("VERSAND_SMTP_PASSWORT", "pass​wort"),
        ("VERSAND_PROBE_AN", "a@firma.de, b@firma.de"),
        ("VERSAND_PROBE_AN", "Felix <a@firma.de>"),
        ("VERSAND_DIENST_KEY", "schlüssel"),
    ],
)
def test_einstellungen_ungueltig_nennt_nur_den_namen(name, wert):
    with pytest.raises(ValueError) as fehler:
        Einstellungen.aus_umgebung({**UMGEBUNG, name: wert})
    assert name in str(fehler.value)
    assert wert.strip() not in str(fehler.value) or wert.strip() == ""


def test_einstellungen_ohne_datenordner():
    umgebung = {k: v for k, v in UMGEBUNG.items() if k != "VERSAND_DATEN"}
    with pytest.raises(ValueError, match="Umgebungsvariable fehlt: VERSAND_DATEN"):
        Einstellungen.aus_umgebung(umgebung)


def _start_aufzeichnen(monkeypatch) -> dict[str, list]:
    """uvicorn und create_app ersetzt: haelt fest, was der Start uebergibt und wie die
    Umgebung in dem Augenblick aussah, in dem der Server laeuft."""
    aufgezeichnet: dict[str, list] = {"app": [], "run": [], "umgebung": []}

    def create_app_attrappe(werte, **optionen):
        aufgezeichnet["app"].append(werte)
        return SimpleNamespace(title="Versanddienst")

    def run(app, **optionen):
        aufgezeichnet["run"].append(optionen)
        aufgezeichnet["umgebung"].append(
            {n: n in os.environ for n in ("VERSAND_SMTP_PASSWORT", "VERSAND_DIENST_KEY")}
        )

    monkeypatch.setattr(modul, "create_app", create_app_attrappe)
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=run))
    return aufgezeichnet


def _umgebung_setzen(monkeypatch, **abweichungen: str | None) -> None:
    for name, wert in {**UMGEBUNG, **abweichungen}.items():
        if wert is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, wert)
    monkeypatch.delenv("BEWERBUNG_IM_CONTAINER", raising=False)


def test_versand_dienst_entfernt_passwort_und_schluessel_aus_der_umgebung(monkeypatch):
    auf = _start_aufzeichnen(monkeypatch)
    _umgebung_setzen(monkeypatch)
    assert cli.main(["versand-dienst"]) == 0
    (werte,) = auf["app"]
    assert werte.smtp_passwort == "abcdwxyzabcdwxyz" and werte.schluessel == "dienst-key"
    # Schon beim Start des Servers (nicht erst danach) sind beide weg.
    assert auf["umgebung"] == [{"VERSAND_SMTP_PASSWORT": False, "VERSAND_DIENST_KEY": False}]
    assert "VERSAND_SMTP_PASSWORT" not in os.environ and "VERSAND_DIENST_KEY" not in os.environ
    (optionen,) = auf["run"]
    assert (optionen["host"], optionen["port"]) == ("127.0.0.1", 8790)
    # Kein Zugriffsprotokoll.
    assert optionen["access_log"] is False


def test_versand_dienst_im_container_bindet_an_alle_schnittstellen(monkeypatch):
    auf = _start_aufzeichnen(monkeypatch)
    _umgebung_setzen(monkeypatch)
    monkeypatch.setenv("BEWERBUNG_IM_CONTAINER", "1")
    assert cli.main(["versand-dienst"]) == 0
    assert auf["run"][0]["host"] == "0.0.0.0"


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "LOCALHOST"])
def test_versand_dienst_bindet_ausserhalb_des_containers_nur_an_loopback(monkeypatch, capsys, host):
    auf = _start_aufzeichnen(monkeypatch)
    _umgebung_setzen(monkeypatch)
    assert cli.main(["versand-dienst", "--host", host]) == 1
    ausgabe = capsys.readouterr()
    assert "nur an 127.0.0.1 oder localhost" in ausgabe.err
    assert auf["run"] == []
    assert "abcdwxyzabcdwxyz" not in ausgabe.out + ausgabe.err


@pytest.mark.parametrize(
    "abweichung",
    [{"VERSAND_DATEN": None}, {"VERSAND_SMTP_USER": "kaputt"}, {"VERSAND_SMTP_PASSWORT": "pässwort"}],
)
def test_versand_dienst_start_mit_ungueltiger_umgebung_endet_mit_2_ohne_werte(
    monkeypatch, capsys, abweichung
):
    auf = _start_aufzeichnen(monkeypatch)
    _umgebung_setzen(monkeypatch, **abweichung)
    assert cli.main(["versand-dienst"]) == 2
    ausgabe = capsys.readouterr()
    assert auf["run"] == []
    for wert in ("kaputt", "pässwort", "abcdwxyzabcdwxyz", "dienst-key"):
        assert wert not in ausgabe.out + ausgabe.err
    # Auch beim Fehlstart sind die Geheimnisse aus der Umgebung entfernt.
    assert "VERSAND_SMTP_PASSWORT" not in os.environ and "VERSAND_DIENST_KEY" not in os.environ
