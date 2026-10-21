from __future__ import annotations

import base64
import io
import logging
import re
import smtplib
import ssl
import traceback
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest

from bot_hilfen import PROFIL_YAML, gesendete_nachrichten, profil_anlegen, smtp_attrappe
from bewerbung.zentrale.benachrichtigung import (
    BETREFF_MAXLAENGE,
    Anhang,
    Benachrichtiger,
    BenachrichtigungsFehler,
    EmpfaengerGesperrt,
    InhaltGesperrt,
    betreff_mit_fassung,
)

PASSWORT = "app-passwort-geheim"


def _benachrichtiger(tmp_path: Path) -> Benachrichtiger:
    return Benachrichtiger(
        profil_anlegen(tmp_path / "profil"), benutzer="bot@example.org", passwort=PASSWORT
    )


def test_mail_geht_nur_an_die_eigene_adresse_ueber_implizites_tls(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)

    _benachrichtiger(tmp_path).senden(
        "Freigabe Unterlagen: Beispiel GmbH",
        "Grüße\n",
        (Anhang("Anschreiben.pdf", b"%PDF-1.4 x"),),
    )

    (instanz,) = smtp.instanzen
    assert (instanz.host, instanz.port) == ("smtp.gmail.com", 465)
    assert isinstance(instanz.context, ssl.SSLContext)
    assert instanz.context.verify_mode == ssl.CERT_REQUIRED
    assert instanz.context.check_hostname is True
    assert instanz.timeout == 30.0
    assert instanz.login_daten == ("bot@example.org", PASSWORT)
    ((nachricht, von, an),) = instanz.gesendet
    assert (von, an) == ("bot@example.org", ["erika@example.org"])
    assert nachricht["To"] == "erika@example.org"
    assert nachricht.get_body(preferencelist=("plain",)).get_content() == "Grüße\n"
    anhang = next(nachricht.iter_attachments())
    assert (anhang.get_filename(), anhang.get_content()) == ("Anschreiben.pdf", b"%PDF-1.4 x")


def test_kopfzeilen_injektion_im_betreff_erzeugt_keinen_weiteren_empfaenger(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)

    _benachrichtiger(tmp_path).senden("Freigabe\r\nBcc: fremd@example.org", "Text\n")

    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    assert nachricht.get_all("Bcc") is None
    assert nachricht["Subject"] == "Freigabe Bcc: fremd@example.org"


def test_fremder_empfaenger_wird_vor_dem_verbindungsaufbau_verweigert(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _benachrichtiger(tmp_path)

    def mit_kopie(betreff, text, anhaenge=()):
        nachricht = EmailMessage()
        nachricht["From"] = "bot@example.org"
        nachricht["To"] = "erika@example.org"
        nachricht["Cc"] = "fremd@example.org"
        nachricht["Subject"] = betreff
        nachricht.set_content(text)
        return nachricht

    monkeypatch.setattr(benachrichtiger, "nachricht_bauen", mit_kopie)

    with pytest.raises(EmpfaengerGesperrt):
        benachrichtiger.senden("Freigabe", "Text\n")
    assert smtp.instanzen == []


def test_passwort_erscheint_in_keinem_fehlertext(tmp_path: Path, monkeypatch) -> None:
    smtp = smtp_attrappe(monkeypatch)
    kodiert = base64.b64encode(PASSWORT.encode("utf-8"))
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(
        535, b"5.7.8 rejected " + PASSWORT.encode("utf-8") + b" " + kodiert
    )
    benachrichtiger = _benachrichtiger(tmp_path)

    with pytest.raises(BenachrichtigungsFehler) as fehler:
        benachrichtiger.senden("Freigabe", "Text\n")

    meldung = str(fehler.value)
    assert "535" in meldung
    assert PASSWORT not in meldung
    assert kodiert.decode("ascii") not in meldung
    assert PASSWORT not in repr(benachrichtiger)


def test_profil_ohne_einzelne_adresse_wird_abgelehnt(tmp_path: Path) -> None:
    verzeichnis = tmp_path / "profil"
    verzeichnis.mkdir()
    (verzeichnis / "master.yaml").write_text(
        PROFIL_YAML.replace("erika@example.org", "erika@example.org, fremd@example.org"),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="kontakt.email"):
        Benachrichtiger(verzeichnis / "master.yaml", benutzer="bot@example.org", passwort=PASSWORT)
    with pytest.raises(ValueError, match="BENACHRICHTIGUNG_SMTP_PASSWORT"):
        Benachrichtiger(profil_anlegen(tmp_path / "gut"), benutzer="bot@example.org", passwort=" ")


@pytest.mark.parametrize(
    "ausloeser",
    [
        smtplib.SMTPAuthenticationError(535, ("rejected " + PASSWORT).encode("utf-8")),
        smtplib.SMTPResponseException(554, ("denied " + PASSWORT).encode("utf-8")),
        smtplib.SMTPServerDisconnected(f"connection lost after {PASSWORT}"),
        ssl.SSLError(1, f"[SSL] {PASSWORT}"),
        TimeoutError(PASSWORT),
        OSError(101, f"unreachable {PASSWORT}"),
    ],
    ids=["anmeldung", "antwort", "getrennt", "tls", "zeitlimit", "netz"],
)
def test_passwort_bleibt_auch_in_traceback_log_und_ausgabe_verborgen(
    tmp_path: Path, monkeypatch, caplog, capsys, ausloeser: BaseException
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    smtp.fehler_beim_login = ausloeser
    benachrichtiger = _benachrichtiger(tmp_path)
    kodiert = base64.b64encode(PASSWORT.encode("utf-8")).decode("ascii")
    plain_auth = base64.b64encode(f"\0bot@example.org\0{PASSWORT}".encode("utf-8")).decode("ascii")

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(BenachrichtigungsFehler) as fehler:
            benachrichtiger.senden("Freigabe", "Text\n")

    ausgabe = capsys.readouterr()
    sichtbar = "\n".join(
        [
            str(fehler.value),
            repr(fehler.value),
            "".join(traceback.format_exception(fehler.value)),
            caplog.text,
            ausgabe.out,
            ausgabe.err,
            repr(benachrichtiger),
        ]
    )
    for geheimnis in (PASSWORT, kodiert, plain_auth):
        assert geheimnis not in sichtbar


def test_passwort_mit_nicht_ascii_zeichen_wird_ohne_den_wert_abgelehnt(tmp_path: Path) -> None:
    unsichtbar = "\u200b"
    bereinigt = "geheim-apppasswort"

    with pytest.raises(ValueError, match="BENACHRICHTIGUNG_SMTP_PASSWORT") as fehler:
        Benachrichtiger(
            profil_anlegen(tmp_path / "profil"),
            benutzer="bot@example.org",
            passwort=f"geheim-app{unsichtbar}passwort",
        )

    sichtbar = str(fehler.value) + repr(fehler.value)
    assert "ASCII" in sichtbar
    assert unsichtbar not in sichtbar
    assert "u200b" not in sichtbar.lower()
    assert bereinigt not in sichtbar
    assert "geheim" not in sichtbar


def test_passwort_in_vierergruppen_mit_geschuetztem_leerzeichen_wird_zusammengezogen(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)

    Benachrichtiger(
        profil_anlegen(tmp_path / "profil"),
        benutzer="bot@example.org",
        passwort="abcd efgh\u00a0ijkl",
    ).senden("Freigabe", "Text\n")

    (instanz,) = smtp.instanzen
    assert instanz.login_daten == ("bot@example.org", "abcdefghijkl")


@pytest.mark.parametrize(
    "benutzer",
    ["bot@example.org\u200b", "bot\ufeff@example.org", "b\u00f6t@example.org"],
    ids=["zero-width-space", "bom", "umlaut"],
)
def test_benutzer_mit_nicht_ascii_zeichen_wird_ohne_den_wert_abgelehnt(
    tmp_path: Path, benutzer: str
) -> None:
    with pytest.raises(ValueError, match="BENACHRICHTIGUNG_SMTP_USER") as fehler:
        Benachrichtiger(profil_anlegen(tmp_path / "profil"), benutzer=benutzer, passwort=PASSWORT)

    sichtbar = str(fehler.value) + repr(fehler.value) + repr(fehler.value.args)
    fremdes_zeichen = next(zeichen for zeichen in benutzer if not zeichen.isascii())
    assert "ASCII" in sichtbar
    assert benutzer not in sichtbar
    assert fremdes_zeichen not in sichtbar
    assert "example.org" not in sichtbar
    assert PASSWORT not in sichtbar


def test_nicht_kodierbare_anmeldedaten_werden_zum_fehler_ohne_das_passwort(
    tmp_path: Path, monkeypatch, caplog, capsys
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    zeichen = "\u200b"
    # So meldet smtplib "\0Benutzer\0Passwort".encode("ascii"): Das Passwort steckt in
    # repr und args des Ausloesers — er darf nicht unverpackt nach aussen gelangen.
    ausloeser = UnicodeEncodeError(
        "ascii", f"\0bot@example.org{zeichen}\0{PASSWORT}", 16, 17, "ordinal not in range(128)"
    )
    assert PASSWORT in repr(ausloeser)
    smtp.fehler_beim_login = ausloeser
    benachrichtiger = _benachrichtiger(tmp_path)
    kodiert = base64.b64encode(PASSWORT.encode("utf-8")).decode("ascii")
    plain_auth = base64.b64encode(f"\0bot@example.org\0{PASSWORT}".encode("utf-8")).decode("ascii")

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(BenachrichtigungsFehler) as fehler:
            benachrichtiger.senden("Freigabe", "Text\n")

    ausgabe = capsys.readouterr()
    assert str(fehler.value) == "Anmeldedaten nicht ASCII-kodierbar"
    assert fehler.value.__cause__ is None
    assert fehler.value.__suppress_context__ is True
    sichtbar = "\n".join(
        [
            str(fehler.value),
            repr(fehler.value),
            repr(fehler.value.args),
            "".join(traceback.format_exception(fehler.value)),
            caplog.text,
            ausgabe.out,
            ausgabe.err,
        ]
    )
    for geheimnis in (PASSWORT, kodiert, plain_auth, zeichen):
        assert geheimnis not in sichtbar


@pytest.mark.parametrize(
    ("muster", "ersatz"),
    [
        (r"(?s)kontakt:.*?(?=position:)", "kontakt: [x]\n"),
        (r"(?s)stationen:.*?(?=projekte:)", "stationen: [x]\n"),
        (r"(?s)projekte:.*?(?=skills:)", "projekte: [x]\n"),
    ],
    ids=["kontakt", "stationen", "projekte"],
)
def test_schief_aufgebautes_profil_wird_zum_value_error(
    tmp_path: Path, muster: str, ersatz: str
) -> None:
    yaml_text = re.sub(muster, ersatz, PROFIL_YAML)
    assert yaml_text != PROFIL_YAML
    verzeichnis = tmp_path / "profil"
    verzeichnis.mkdir()
    (verzeichnis / "master.yaml").write_text(yaml_text, encoding="utf-8")

    with pytest.raises(ValueError, match="kontakt.email"):
        Benachrichtiger(verzeichnis / "master.yaml", benutzer="bot@example.org", passwort=PASSWORT)


def _mit_bcc(nachricht: EmailMessage) -> None:
    nachricht["Bcc"] = "fremd@example.org"


def _mit_resent_to(nachricht: EmailMessage) -> None:
    nachricht["Resent-To"] = "fremd@example.org"


def _mit_zweitem_to(nachricht: EmailMessage) -> None:
    # EmailMessage verweigert ein zweites "To" ueber die Schreibweise nachricht["To"] = ...
    # und add_header; ein von woanders gebautes Objekt kann es trotzdem enthalten.
    nachricht._headers.append(("To", "fremd@example.org"))  # type: ignore[attr-defined]


def _mit_doppelter_eigener_adresse(nachricht: EmailMessage) -> None:
    nachricht._headers.append(("To", "erika@example.org"))  # type: ignore[attr-defined]


def _mit_ausgetauschtem_to(nachricht: EmailMessage) -> None:
    del nachricht["To"]
    nachricht["To"] = "fremd@example.org"


@pytest.mark.parametrize(
    "verfaelschung",
    [_mit_bcc, _mit_resent_to, _mit_zweitem_to, _mit_doppelter_eigener_adresse, _mit_ausgetauschtem_to],
    ids=["bcc", "resent-to", "zweites-to", "doppeltes-eigenes-to", "ausgetauschtes-to"],
)
def test_jede_abweichung_vom_einzigen_empfaenger_wird_vor_dem_verbindungsaufbau_gesperrt(
    tmp_path: Path, monkeypatch, verfaelschung
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _benachrichtiger(tmp_path)
    echt = benachrichtiger.nachricht_bauen

    def verfaelscht(betreff, text, anhaenge=()):
        nachricht = echt(betreff, text, anhaenge)
        verfaelschung(nachricht)
        return nachricht

    monkeypatch.setattr(benachrichtiger, "nachricht_bauen", verfaelscht)

    with pytest.raises(EmpfaengerGesperrt):
        benachrichtiger.senden("Freigabe", "Text\n")
    assert smtp.instanzen == []


def test_kopfzeilen_injektion_im_dateinamen_bleibt_eine_zeile_und_fuegt_keinen_empfaenger_hinzu(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)

    _benachrichtiger(tmp_path).senden(
        "Freigabe", "Text\n", (Anhang("Anschreiben.pdf\r\nBcc: x@y.example", b"%PDF-1.4 x"),)
    )

    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    anhang = next(nachricht.iter_attachments())
    roh = nachricht.as_bytes()
    assert an == ["erika@example.org"]
    assert nachricht.get_all("Bcc") is None
    assert anhang.get_all("Bcc") is None
    assert anhang.get_filename() == "Anschreiben.pdf Bcc: x@y.example"
    assert not any(zeile.lower().startswith(b"bcc") for zeile in roh.splitlines())


# --- Task 24: Durchsicht an genau eine zweite, fest konfigurierte Adresse -----------

PRUEFER = "pruefer@example.org"


def _zip_bytes(dateien: dict[str, str]) -> bytes:
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as archiv:
        for name, text in dateien.items():
            archiv.writestr(name, text)
    return puffer.getvalue()


PAKET = _zip_bytes({"Steckbrief.txt": "Firma: Beispiel GmbH\n"})


def _mit_durchsicht(tmp_path: Path, durchsicht_an: str | None = PRUEFER) -> Benachrichtiger:
    return Benachrichtiger(
        profil_anlegen(tmp_path / "profil"),
        benutzer="bot@example.org",
        passwort=PASSWORT,
        durchsicht_an=durchsicht_an,
    )


def test_durchsicht_geht_nur_an_die_pruefadresse_ueber_implizites_tls(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _mit_durchsicht(tmp_path)

    benachrichtiger.durchsicht_senden(
        "Zur Durchsicht: Beispiel GmbH",
        "Grüße\n",
        (Anhang("Bewerbung.zip", PAKET, untertyp="zip"),),
    )

    assert benachrichtiger.durchsicht_eingerichtet
    (instanz,) = smtp.instanzen
    assert (instanz.host, instanz.port) == ("smtp.gmail.com", 465)
    assert instanz.context.verify_mode == ssl.CERT_REQUIRED
    assert instanz.login_daten == ("bot@example.org", PASSWORT)
    ((nachricht, von, an),) = instanz.gesendet
    assert (von, an) == ("bot@example.org", [PRUEFER])
    assert nachricht.get_all("To") == [PRUEFER]
    for kopf in ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc"):
        assert nachricht.get_all(kopf) is None
    anhang = next(nachricht.iter_attachments())
    assert anhang.get_content_type() == "application/zip"
    assert (anhang.get_filename(), anhang.get_content()) == ("Bewerbung.zip", PAKET)
    assert PRUEFER not in repr(benachrichtiger)


def test_freigabe_mail_bleibt_bei_der_eigenen_adresse_auch_mit_durchsicht(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)

    _mit_durchsicht(tmp_path).senden("Freigabe", "Text\n", (Anhang("Anschreiben.pdf", b"%PDF"),))

    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    assert nachricht.get_all("To") == ["erika@example.org"]
    assert next(nachricht.iter_attachments()).get_content_type() == "application/pdf"


@pytest.mark.parametrize("leer", [None, "", "   "])
def test_ohne_durchsicht_adresse_wird_vor_dem_verbindungsaufbau_gesperrt(
    tmp_path: Path, monkeypatch, leer: str | None
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _mit_durchsicht(tmp_path, leer)

    assert not benachrichtiger.durchsicht_eingerichtet
    with pytest.raises(EmpfaengerGesperrt) as fehler:
        benachrichtiger.durchsicht_senden("Zur Durchsicht", "Text\n")
    assert "BENACHRICHTIGUNG_DURCHSICHT_AN" in str(fehler.value)
    assert smtp.instanzen == []


def _mit_kopie(nachricht: EmailMessage) -> None:
    nachricht["Cc"] = "fremd@example.org"


def _an_die_eigene_adresse(nachricht: EmailMessage) -> None:
    del nachricht["To"]
    nachricht["To"] = "erika@example.org"


def _mit_zweitem_pruefer(nachricht: EmailMessage) -> None:
    nachricht._headers.append(("To", PRUEFER))  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "verfaelschung",
    [
        _mit_kopie,
        _mit_bcc,
        _mit_resent_to,
        _mit_zweitem_to,
        _mit_zweitem_pruefer,
        _mit_ausgetauschtem_to,
        _an_die_eigene_adresse,
    ],
    ids=[
        "cc",
        "bcc",
        "resent-to",
        "zweites-to",
        "doppeltes-pruefer-to",
        "ausgetauschtes-to",
        "eigene-adresse",
    ],
)
def test_jede_abweichung_von_der_pruefadresse_wird_vor_dem_verbindungsaufbau_gesperrt(
    tmp_path: Path, monkeypatch, verfaelschung
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _mit_durchsicht(tmp_path)
    echt = benachrichtiger.durchsicht_bauen

    def verfaelscht(betreff, text, anhaenge=()):
        nachricht = echt(betreff, text, anhaenge)
        verfaelschung(nachricht)
        return nachricht

    monkeypatch.setattr(benachrichtiger, "durchsicht_bauen", verfaelscht)

    with pytest.raises(EmpfaengerGesperrt) as fehler:
        benachrichtiger.durchsicht_senden("Zur Durchsicht", "Text\n")
    assert smtp.instanzen == []
    assert "@" not in str(fehler.value)


def test_kopfzeilen_injektion_in_der_durchsicht_erzeugt_keinen_weiteren_empfaenger(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)

    _mit_durchsicht(tmp_path).durchsicht_senden(
        "Zur Durchsicht\r\nBcc: fremd@example.org",
        "Text\n",
        (Anhang("Bewerbung.zip\r\nBcc: x@y.example", PAKET, untertyp="zip"),),
    )

    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == [PRUEFER]
    assert nachricht["Subject"] == "Zur Durchsicht Bcc: fremd@example.org"
    assert next(nachricht.iter_attachments()).get_filename() == "Bewerbung.zip Bcc: x@y.example"
    assert not any(z.lower().startswith(b"bcc") for z in nachricht.as_bytes().splitlines())


@pytest.mark.parametrize(
    "wert",
    [
        "pruefer@example.org, fremd@example.org",
        "pruefer@example.org;fremd@example.org",
        "Prüfer <pruefer@example.org>",
        "pruefer@example.org\nBcc: fremd@example.org",
        "prüfer@example.org",
        "pruefer@example.org​",
        "pruefer\x7f@example.org",
        "kein-adresse",
    ],
    ids=[
        "komma",
        "semikolon",
        "anzeigename",
        "zeilenumbruch",
        "umlaut",
        "zero-width",
        "steuerzeichen",
        "keine",
    ],
)
def test_ungueltige_durchsicht_adresse_wird_ohne_den_wert_abgelehnt(
    tmp_path: Path, wert: str
) -> None:
    with pytest.raises(ValueError, match="BENACHRICHTIGUNG_DURCHSICHT_AN") as fehler:
        _mit_durchsicht(tmp_path, wert)

    sichtbar = str(fehler.value) + repr(fehler.value) + repr(fehler.value.args)
    assert "@" not in sichtbar
    assert "pruefer" not in sichtbar and "prüfer" not in sichtbar.lower()


def test_passwort_bleibt_auch_auf_dem_durchsicht_weg_verborgen(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(
        535, ("rejected " + PASSWORT).encode("utf-8")
    )

    with pytest.raises(BenachrichtigungsFehler) as fehler:
        _mit_durchsicht(tmp_path).durchsicht_senden("Zur Durchsicht", "Text\n")

    sichtbar = str(fehler.value) + repr(fehler.value) + "".join(
        traceback.format_exception(fehler.value)
    )
    assert "535" in sichtbar
    assert PASSWORT not in sichtbar
    assert base64.b64encode(PASSWORT.encode("utf-8")).decode("ascii") not in sichtbar


def test_anhang_kennt_nur_pdf_und_zip() -> None:
    assert Anhang("a.pdf", b"x").untertyp == "pdf"
    with pytest.raises(ValueError):
        Anhang("a.html", b"x", untertyp="html")


# --- Task 24, Fix-Runde 1: Tiefenverteidigung -----------------------------------------


def test_senden_mit_auf_die_pruefadresse_getauschtem_to_wird_gesperrt(
    tmp_path: Path, monkeypatch
) -> None:
    """Die Freigabe-Mail (mit Links) darf nie an die Pruefadresse gehen, auch
    wenn sie eingerichtet ist."""
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _mit_durchsicht(tmp_path)
    echt = benachrichtiger.nachricht_bauen

    def an_den_pruefer(betreff, text, anhaenge=()):
        nachricht = echt(betreff, text, anhaenge)
        del nachricht["To"]
        nachricht["To"] = PRUEFER
        return nachricht

    monkeypatch.setattr(benachrichtiger, "nachricht_bauen", an_den_pruefer)

    with pytest.raises(EmpfaengerGesperrt):
        benachrichtiger.senden("Freigabe", "Text\n")
    assert smtp.instanzen == []


@pytest.mark.parametrize("durchsicht_an", [PRUEFER, None], ids=["mit-durchsicht", "ohne"])
def test_zustellen_verbindet_sich_nur_fuer_eine_der_beiden_adressen(
    tmp_path: Path, monkeypatch, durchsicht_an: str | None
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _mit_durchsicht(tmp_path, durchsicht_an)
    fremd = EmailMessage()
    fremd["From"] = "bot@example.org"
    fremd["To"] = "fremd@example.org"
    fremd.set_content("Text\n")

    with pytest.raises(EmpfaengerGesperrt):
        benachrichtiger._zustellen(fremd, "fremd@example.org")
    if durchsicht_an is None:
        # Ohne eingerichtete Pruefadresse ist auch sie fremd.
        an_pruefer = EmailMessage()
        an_pruefer["From"] = "bot@example.org"
        an_pruefer["To"] = PRUEFER
        an_pruefer.set_content("Text\n")
        with pytest.raises(EmpfaengerGesperrt):
            benachrichtiger._zustellen(an_pruefer, PRUEFER)
    assert smtp.instanzen == []


@pytest.mark.parametrize(
    ("kopf", "wert", "an"),
    [
        ("Cc", "fremd@example.org", "erika@example.org"),
        ("Bcc", "fremd@example.org", PRUEFER),
        ("To", None, PRUEFER),
    ],
    ids=["cc-zur-eigenen", "bcc-zur-pruefadresse", "to-passt-nicht-zum-umschlag"],
)
def test_zustellen_prueft_die_kopfzeilen_fuer_den_empfaenger_erneut(
    tmp_path: Path, monkeypatch, kopf: str, wert: str | None, an: str
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _mit_durchsicht(tmp_path)
    if wert is None:
        # Kopfzeile an die eigene Adresse, Umschlag an die Pruefadresse.
        nachricht = benachrichtiger.nachricht_bauen("Freigabe", "Text\n")
    else:
        nachricht = (
            benachrichtiger.nachricht_bauen("Freigabe", "Text\n")
            if an == "erika@example.org"
            else benachrichtiger.durchsicht_bauen("Zur Durchsicht", "Text\n")
        )
        nachricht[kopf] = wert

    with pytest.raises(EmpfaengerGesperrt):
        benachrichtiger._zustellen(nachricht, an)
    assert smtp.instanzen == []


# Die echten Link-Formen: zustellung.nachricht baut `/freigabe/<id>?t=<token>`,
# freigabe.html `/freigabe/<id>/anschreiben.pdf?t=<token>`; dazu ein weiterer
# Parameter vor `t`.
ECHTE_LINKS = [
    "https://h.example/freigabe/abc?t=xyz",
    "https://h.example/freigabe/abc/anschreiben.pdf?t=xyz",
    "https://h.example/freigabe/abc?x=1&t=xyz",
]


def _verweigerte_faelle() -> list:
    faelle = []
    for nr, link in enumerate(ECHTE_LINKS):
        faelle += [
            pytest.param("Zur Durchsicht", f"Link: {link}\n", None, id=f"text-{nr}"),
            pytest.param(f"Zur Durchsicht {link}", "Text\n", None, id=f"betreff-{nr}"),
            pytest.param(
                "Zur Durchsicht",
                "Text\n",
                _zip_bytes({"Steckbrief.txt": f"Freigeben: {link}\n"}),
                id=f"textdatei-im-zip-{nr}",
            ),
            pytest.param(
                "Zur Durchsicht",
                "Text\n",
                _zip_bytes({"Stellenanzeige.txt": f"Hier bewerben\n{link}\n"}),
                id=f"stellenanzeige-im-zip-{nr}",
            ),
        ]
    faelle.append(pytest.param("Zur Durchsicht", "Text\n", b"PK kein zip", id="unlesbares-zip"))
    return faelle


@pytest.mark.parametrize(("betreff", "text", "anhang"), _verweigerte_faelle())
def test_durchsicht_mit_freigabe_link_wird_vor_dem_verbindungsaufbau_verweigert(
    tmp_path: Path, monkeypatch, betreff: str, text: str, anhang: bytes | None
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    anhaenge = () if anhang is None else (Anhang("Bewerbung.zip", anhang, untertyp="zip"),)

    with pytest.raises(InhaltGesperrt) as fehler:
        _mit_durchsicht(tmp_path).durchsicht_senden(betreff, text, anhaenge)

    assert smtp.instanzen == []
    assert "?t=" not in str(fehler.value) and "abc" not in str(fehler.value)


def test_stolperdraht_bleibt_bei_langem_anzeigentext_ohne_leerraum_schnell() -> None:
    # 200 KB "/freigabe/" ohne Leerraum: ohne Begrenzung ~40 s, begrenzt linear.
    import time

    from bewerbung.zentrale import benachrichtigung

    text = "/freigabe/" * 20_000
    start = time.monotonic()
    treffer = benachrichtigung._FREIGABE_LINK.search(text)
    dauer = time.monotonic() - start

    assert treffer is None
    assert dauer < 5
    assert benachrichtigung._FREIGABE_LINK.search(text + "?t=x") is not None


# Fremder Anzeigentext darf "/freigabe/" enthalten, solange es kein Link mit
# Token-Parameter ist.
HARMLOSE_PFADE = [
    "https://firma.example/karriere/freigabe/formular",
    "https://firma.example/freigabe/",
    "https://firma.example/freigabe/abc?x=1",
    "https://firma.example/freigabe/formular und danach ?t=nichts",
    "https://firma.example/freigabe/formular#t=abschnitt",
]


@pytest.mark.parametrize("pfad", HARMLOSE_PFADE)
def test_durchsicht_mit_freigabe_pfad_ohne_token_parameter_wird_unveraendert_zugestellt(
    tmp_path: Path, monkeypatch, pfad: str
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    paket = _zip_bytes(
        {
            "Steckbrief.txt": f"Anzeige: {pfad}\n",
            "Stellenanzeige.txt": f"Jetzt bewerben: {pfad}\n",
        }
    )

    _mit_durchsicht(tmp_path).durchsicht_senden(
        f"Zur Durchsicht {pfad}",
        f"Anzeige: {pfad}\n",
        (Anhang("Bewerbung.zip", paket, untertyp="zip"),),
    )

    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == [PRUEFER]
    assert pfad in nachricht["Subject"]
    assert next(nachricht.iter_attachments()).get_content() == paket


# --- Fassung im Betreff, auch bei langem Titel -------------------------------------


def test_kurzer_betreff_bekommt_die_fassung_unveraendert_angehaengt() -> None:
    assert (
        betreff_mit_fassung("Zur Durchsicht: Beispiel GmbH – Engineer", 2)
        == "Zur Durchsicht: Beispiel GmbH – Engineer (Fassung 2)"
    )


def test_langer_titel_behaelt_die_fassung() -> None:
    b = betreff_mit_fassung("Zur Durchsicht: " + "x" * 400, 3)

    assert b.endswith("(Fassung 3)") and len(b) <= BETREFF_MAXLAENGE and "…" in b
    assert b.startswith("Zur Durchsicht: xxx")


def test_betreff_passt_auf_das_zeichen_genau_und_wird_erst_darueber_gekuerzt() -> None:
    suffix = " (Fassung 12)"
    genau = "k" * (BETREFF_MAXLAENGE - len(suffix))

    assert betreff_mit_fassung(genau, 12) == genau + suffix
    assert len(betreff_mit_fassung(genau, 12)) == BETREFF_MAXLAENGE

    ein_zeichen_zu_lang = betreff_mit_fassung(genau + "k", 12)
    assert len(ein_zeichen_zu_lang) == BETREFF_MAXLAENGE
    assert ein_zeichen_zu_lang == "k" * (len(genau) - 1) + "…" + suffix


def test_betreff_mit_fassung_kuerzt_auch_auf_eine_andere_maxlaenge() -> None:
    b = betreff_mit_fassung("Freigabe Unterlagen: " + "y" * 100, 1, maxlaenge=50)

    assert len(b) == 50 and b.endswith("… (Fassung 1)")


def test_die_fassung_geht_der_laengengrenze_vor() -> None:
    assert betreff_mit_fassung("Kopf", 4, maxlaenge=5) == "(Fassung 4)"
    assert betreff_mit_fassung("Kopf", 4, maxlaenge=13) == "… (Fassung 4)"


def test_gekuerzter_betreff_geht_unbeschnitten_durch_die_mail(tmp_path: Path) -> None:
    """Der Betreff, den betreff_mit_fassung liefert, ist kurz genug, dass _bauen
    ihn nicht noch einmal von hinten abschneidet."""
    betreff = betreff_mit_fassung("Freigabe Unterlagen: " + "z" * 500, 7)

    nachricht = _benachrichtiger(tmp_path).nachricht_bauen(betreff, "Text\n")

    assert nachricht["Subject"] == betreff
    assert nachricht["Subject"].endswith("(Fassung 7)")
