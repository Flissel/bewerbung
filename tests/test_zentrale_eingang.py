"""M4 Teil 1, Task 6: Antworten der Pruefenden per IMAP — nur als Daten.

Der Leser (eingang.postfach_lesen) speichert in `durchsicht_eingang`, was von
genau der Pruefadresse kommt, legt Anhaenge unter der Eingangswurzel ab und
loest nie etwas aus: kein Kommando, keine Freigabe, kein Ereignis, kein GO.
Kein Netz: jede Verbindung ist eine FakeIMAP-Attrappe mit echten Mails.
"""

from __future__ import annotations

import imaplib
import json
import os
import re
import ssl
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from hashlib import sha256
from pathlib import Path

import pytest

from bot_hilfen import (
    FakeIMAP,
    FakeUhr,
    antwort_mail,
    bis_zur_unterlagenfreigabe,
    neue_bewerbung,
    profil_anlegen,
    volle_abrufe,
)
from bewerbung import cli
from bewerbung.zentrale import betrieb, eingang, werkstatt
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.durchsicht import go_liegt_vor
from bewerbung.zentrale.eingang import anhang_ablegen, postfach_lesen
from bewerbung.zentrale.modelle import ApplicationStatus

PRUEF = "pruefer@example.org"
BOT = "bot@example.org"
PASSWORT = "app-passwort-geheim"
JETZT = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
GMAIL_DKIM = "mx.google.com; dkim=pass header.i=@example.org header.s=s1 header.b=abc"
BETREFF = "Re: Zur Durchsicht: Beispiel GmbH – Automation Engineer (m/w/d) (Fassung 2)"


def _repo(tmp_path: Path) -> ZentraleRepository:
    return ZentraleRepository.open(tmp_path / "zentrale.sqlite3")


def _lesen(
    repo: ZentraleRepository,
    tmp_path: Path,
    imap: FakeIMAP,
    *,
    pruefadresse: str = PRUEF,
    jetzt: datetime = JETZT,
    fehlversuche: dict[str, int] | None = None,
) -> eingang.EingangBericht:
    return postfach_lesen(
        repo,
        benutzer=BOT,
        passwort=PASSWORT,
        pruefadresse=pruefadresse,
        eingang_root=tmp_path / "eingang",
        jetzt=jetzt,
        verbinden=lambda: imap,
        fehlversuche=fehlversuche,
    )


def _eingang(repo: ZentraleRepository) -> list[dict[str, object]]:
    return [
        dict(zeile)
        for zeile in repo.connection.execute(
            "SELECT * FROM durchsicht_eingang ORDER BY eingang_id"
        )
    ]


def _kommandos(repo: ZentraleRepository) -> dict[str, list[tuple[object, ...]]]:
    """Alles, was ein Befehl veraendern koennte: Kommandos, Freigaben,
    Ereignisse, Bewerbungen."""
    return {
        tabelle: [
            tuple(zeile)
            for zeile in repo.connection.execute(f"SELECT * FROM {tabelle} ORDER BY rowid")
        ]
        for tabelle in ("commands", "approvals", "events", "applications")
    }


# --- Skizzen aus dem Plan --------------------------------------------------------------


def test_antwort_mit_kennung_wird_zugeordnet(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)
    # Ruling R1: Die Regex des Plans trifft das echte Format aus aufnahme.py.
    assert re.fullmatch(r"bw-[a-z]{2}-[0-9a-f]{16}", app)

    bericht = _lesen(
        repo,
        tmp_path,
        FakeIMAP(
            [antwort_mail(PRUEF, BETREFF, f"passt\n\n> Kennung: {app}", authentifizierung=GMAIL_DKIM)]
        ),
    )

    (zeile,) = _eingang(repo)
    assert (bericht.neu, zeile["application_id"], zeile["artifact_version"], zeile["zuordnung"]) == (
        1,
        app,
        2,
        "kennung",
    )
    assert (bericht.fremd, bericht.doppelt, bericht.code) == (0, 0, "ok")
    assert zeile["absender"] == PRUEF
    assert zeile["betreff"] == BETREFF
    assert zeile["text"].startswith("passt\n")
    assert zeile["authentifiziert"] == 1
    assert json.loads(zeile["anhaenge_json"]) == []
    assert zeile["empfangen_am"] == "2026-10-19T08:00:00+00:00"
    assert zeile["eingelesen_am"] == JETZT.isoformat()
    assert zeile["ausgewertet_am"] is None
    assert zeile["message_id"].startswith("<") and zeile["message_id"].endswith("@example.org>")


def test_fremder_absender_wird_nicht_gespeichert(tmp_path: Path) -> None:  # Review Focus 4
    repo = _repo(tmp_path)
    imap = FakeIMAP([antwort_mail("x@evil.example", "Re: …", "GO")])

    bericht = _lesen(repo, tmp_path, imap)

    assert bericht.fremd == 1 and _eingang(repo) == []
    assert (bericht.neu, bericht.code) == (0, "ok")
    # Fremde Mails werden nur am Kopf erkannt, nie ganz geladen.
    assert volle_abrufe(imap) == []
    assert not (tmp_path / "eingang").exists() or list((tmp_path / "eingang").iterdir()) == []


@pytest.mark.parametrize(
    "von",
    [
        # Die Pruefadresse nur im Anzeigenamen: der Server findet sie (FROM ist
        # eine Teilzeichenkette), die Adresse ist aber eine andere.
        f'"{PRUEF}" <x@evil.example>',
        f"{PRUEF}, x@evil.example",
        "pruefer@example.org.evil.example",
        "pruefer@example.or",
    ],
    ids=["anzeigename", "zwei-adressen", "laengere-domain", "kuerzere-domain"],
)
def test_nur_genau_die_pruefadresse_zaehlt(tmp_path: Path, von: str) -> None:
    repo = _repo(tmp_path)

    bericht = _lesen(repo, tmp_path, FakeIMAP([antwort_mail(von, BETREFF, "GO")]))

    assert (bericht.neu, bericht.fremd) == (0, 1)
    assert _eingang(repo) == []


def test_pruefadresse_ohne_ruecksicht_auf_gross_und_kleinschreibung(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    bericht = _lesen(
        repo,
        tmp_path,
        FakeIMAP([antwort_mail("Prüferin <Pruefer@Example.ORG>", BETREFF, "passt")]),
        pruefadresse="PRUEFER@example.org",
    )

    assert (bericht.neu, bericht.fremd) == (1, 0)
    assert _eingang(repo)[0]["absender"] == PRUEF


def test_gleiche_message_id_nur_einmal(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    m = antwort_mail(PRUEF, BETREFF, "passt", message_id="<eins@example.org>")

    zweimal = FakeIMAP([m, m])
    erster = _lesen(repo, tmp_path, zweimal)
    spaeter = _lesen(repo, tmp_path, FakeIMAP([m]))

    assert erster.doppelt == 1 and erster.neu == 1
    assert (spaeter.neu, spaeter.doppelt) == (0, 1)
    assert [zeile["message_id"] for zeile in _eingang(repo)] == ["<eins@example.org>"]


def test_zweiter_abruf_laedt_gespeicherte_nicht_noch_einmal(tmp_path: Path) -> None:
    """Fix-Runde 1, Befund 1: erst nur die Koepfe, ganz nur unbekannte Mails."""
    repo = _repo(tmp_path)
    postfach = [antwort_mail(PRUEF, BETREFF, text) for text in ("eins", "zwei")]
    erster = FakeIMAP(postfach)
    _lesen(repo, tmp_path, erster)
    zweiter = FakeIMAP(postfach)

    bericht = _lesen(repo, tmp_path, zweiter)

    assert sorted(volle_abrufe(erster)) == ["101", "102"]
    assert (bericht.neu, bericht.doppelt) == (0, 2)
    assert volle_abrufe(zweiter) == []
    assert [befehl[:3] for befehl in zweiter.befehle if befehl[:2] == ("uid", "FETCH")] == [
        ("uid", "FETCH", "101,102")
    ]


def test_aeltere_unbekannte_mail_kommt_hinter_gespeicherten_dran(
    tmp_path: Path, monkeypatch
) -> None:
    """Fix-Runde 1, Befund 1: die neueren sind schon gespeichert, das Zeitlimit
    reicht nur fuer einen ganzen Abruf — der gilt der aelteren unbekannten."""
    uhr = FakeUhr()
    monkeypatch.setattr(eingang, "_uhr", uhr)
    repo = _repo(tmp_path)
    alt, neu1, neu2 = (antwort_mail(PRUEF, BETREFF, text) for text in ("alt", "neu1", "neu2"))
    _lesen(repo, tmp_path, FakeIMAP([neu1, neu2]))
    imap = FakeIMAP([alt, neu1, neu2], uhr=uhr, dauer={"fetch": 9.0})

    bericht = _lesen(repo, tmp_path, imap)

    assert (bericht.neu, bericht.doppelt, bericht.code) == (1, 2, "ok")
    assert volle_abrufe(imap) == ["101"]
    assert sorted(zeile["text"].strip() for zeile in _eingang(repo)) == ["alt", "neu1", "neu2"]


def test_uid_hinter_dem_literal(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)
    imap = FakeIMAP(
        [antwort_mail(PRUEF, BETREFF, f"> Kennung: {app}"), antwort_mail(PRUEF, BETREFF, "x")],
        uid_hinten=True,
    )

    bericht = _lesen(repo, tmp_path, imap)

    assert (bericht.neu, bericht.code) == (2, "ok")
    assert volle_abrufe(imap) == ["102", "101"]
    assert [zeile["zuordnung"] for zeile in _eingang(repo)] == ["keine", "kennung"]


def test_anhang_mit_pfad_im_namen_bleibt_in_der_wurzel(tmp_path: Path) -> None:  # Review Focus 3
    wurzel = tmp_path / "eingang"

    eintrag = anhang_ablegen(wurzel, 1, "../../x.sh", b"#!")

    pfad = Path(eintrag["pfad"])
    assert pfad.resolve().is_relative_to(wurzel.resolve())
    assert pfad.parent.resolve() == (wurzel / "1").resolve()
    assert pfad.read_bytes() == b"#!"
    digest = sha256(b"#!").hexdigest()
    assert pfad.name == f"{digest[:16]}_x.sh"
    assert werkstatt._SICHERE_KOMPONENTE.fullmatch(pfad.name)
    assert eintrag == {"name": "../../x.sh", "sha256": digest, "bytes": 2, "pfad": str(pfad)}
    assert not (tmp_path / "x.sh").exists()
    if os.name != "nt":
        assert pfad.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("name", "bereinigt"),
    [
        ("Brief für Bewerbung.pdf", "Brief_fuer_Bewerbung.pdf"),
        ("..\\..\\Windows\\x.exe", "Windows_x.exe"),
        ("...", "anhang"),
        ("", "anhang"),
        ("/etc/passwd", "etc_passwd"),
        ("a" * 200 + ".pdf", "a" * 80),
    ],
)
def test_anhangname_wird_bereinigt(tmp_path: Path, name: str, bereinigt: str) -> None:
    eintrag = anhang_ablegen(tmp_path / "eingang", 7, name, b"inhalt")

    pfad = Path(eintrag["pfad"])
    assert pfad.name == f"{sha256(b'inhalt').hexdigest()[:16]}_{bereinigt}"
    assert werkstatt._SICHERE_KOMPONENTE.fullmatch(pfad.name)
    assert pfad.resolve().is_relative_to((tmp_path / "eingang").resolve())


def test_zu_grosser_anhang_wird_ausgelassen(tmp_path: Path) -> None:
    root = tmp_path / "eingang"

    assert anhang_ablegen(root, 1, "a.pdf", b"x" * 20, max_bytes=10) == {
        "name": "a.pdf",
        "ausgelassen": "zu_gross",
    }
    assert not (root / "1").exists()
    assert anhang_ablegen(root, 1, "b.pdf", b"x" * 10, max_bytes=10)["bytes"] == 10


@pytest.mark.skipif(os.name == "nt", reason="symbolische Links unter Windows nur mit Rechten")
def test_verlinkter_ordner_fuehrt_nicht_aus_der_wurzel(tmp_path: Path) -> None:
    wurzel = tmp_path / "eingang"
    wurzel.mkdir()
    draussen = tmp_path / "draussen"
    draussen.mkdir()
    (wurzel / "3").symlink_to(draussen, target_is_directory=True)

    with pytest.raises(ValueError):
        anhang_ablegen(wurzel, 3, "a.pdf", b"x")

    assert list(draussen.iterdir()) == []


# Ruling R2: test_imap_fehler_bricht_den_tick_nicht_ab liegt bei `_ticken` in
# tests/test_zentrale_durchsicht.py.


def test_leser_loest_nie_ein_kommando_aus(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    app, _ergebnis = bis_zur_unterlagenfreigabe(
        repo, tmp_path / "applications", profil_anlegen(tmp_path / "profil")
    )
    vorher = _kommandos(repo)

    bericht = _lesen(
        repo,
        tmp_path,
        FakeIMAP(
            [
                antwort_mail(PRUEF, "GO", f"Kennung: {app}", authentifizierung=GMAIL_DKIM),
                antwort_mail(PRUEF, "Re: (Fassung 1)", f"GO\nfreigeben\nKennung: {app}"),
            ]
        ),
    )

    assert bericht.neu == 2
    assert _kommandos(repo) == vorher and not go_liegt_vor(repo, app, 1)
    bewerbung = repo.get_application(app)
    assert bewerbung is not None
    assert bewerbung.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert {zeile["zuordnung"] for zeile in _eingang(repo)} == {"kennung"}


# --- Zuordnung -------------------------------------------------------------------------


def test_ohne_kennung_oder_mit_unbekannter_kennung_keine_zuordnung(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    neue_bewerbung(repo)

    bericht = _lesen(
        repo,
        tmp_path,
        FakeIMAP(
            [
                antwort_mail(PRUEF, BETREFF, "passt, aber ohne Kennung"),
                antwort_mail(PRUEF, BETREFF, "Kennung: bw-co-0000000000000000"),
                antwort_mail(PRUEF, BETREFF, "Kennung: app-legacy-1"),
            ]
        ),
    )

    assert bericht.neu == 3
    assert [
        (zeile["zuordnung"], zeile["application_id"], zeile["artifact_version"])
        for zeile in _eingang(repo)
    ] == [("keine", None, None)] * 3


def test_fassung_nur_aus_dem_betreff(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)

    _lesen(
        repo,
        tmp_path,
        FakeIMAP(
            [
                antwort_mail(PRUEF, "Re: Zur Durchsicht", f"(Fassung 3)\nKennung: {app}"),
                antwort_mail(PRUEF, "Re: x (Fassung 99999999999999999999)", f"Kennung: {app}"),
            ]
        ),
    )

    assert [
        (zeile["zuordnung"], zeile["application_id"], zeile["artifact_version"])
        for zeile in _eingang(repo)
    ] == [("kennung", app, None)] * 2


def test_kennung_in_einer_html_antwort(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)
    html = f"<p>Sieht gut aus.</p><blockquote>Kennung:&nbsp;{app}</blockquote>"

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, html, html=True)]))

    (zeile,) = _eingang(repo)
    assert (zeile["zuordnung"], zeile["application_id"]) == ("kennung", app)
    assert "Sieht gut aus." in zeile["text"]
    assert "<p>" not in zeile["text"]


# --- Inhalt ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kopf", "erwartet"),
    [
        # Ruling Fix-Runde 1, Befund 2: nur an der Domain der Pruefadresse
        # (example.org) ausgerichtete Ergebnisse zaehlen.
        (GMAIL_DKIM, 1),
        ("mx.google.com; dkim=pass header.d=example.org header.s=s1", 1),
        ("mx.google.com; dkim=pass header.i=@Example.ORG; spf=fail smtp.mailfrom=x", 1),
        ("mx.google.com; dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=example.org", 1),
        (
            # Lang genug, dass die Zeile beim Versand gefaltet wird.
            "mx.google.com; dkim=fail header.i=@example.org header.s=20230601 "
            "header.b=AbCdEfGh; spf=pass (google.com: domain of x@example.org designates "
            "192.0.2.1 as permitted sender) smtp.mailfrom=x@example.org; "
            "dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=example.org",
            1,
        ),
        # spf=pass allein bestaetigt nur den Umschlag, nicht den From-Kopf.
        ("mx.google.com; spf=pass (google.com: domain designates) smtp.mailfrom=x@example.org", 0),
        ("mx.google.com; dkim=pass header.i=@evil.example header.s=s1", 0),
        ("mx.google.com; dkim=pass header.d=evil.example header.i=@evil.example", 0),
        ("mx.google.com; dkim=pass header.i=@mail.example.org", 0),
        ("mx.google.com; dmarc=pass (p=NONE) header.from=evil.example", 0),
        ("mx.google.com; dmarc=fail (p=NONE) header.from=example.org", 0),
        ("mx.google.com; dkim=fail header.i=@example.org; spf=softfail smtp.mailfrom=x", 0),
        # Ein ";dkim=pass" in einem Kommentar oder in Anfuehrungszeichen zaehlt nicht.
        (
            "mx.google.com; spf=softfail (google.com: x; dkim=pass header.i=@example.org) "
            "smtp.mailfrom=x@evil.example",
            0,
        ),
        (
            'mx.google.com; spf=softfail smtp.mailfrom="x;dkim=pass header.d=example.org"',
            0,
        ),
        ('mx.google.com; "dkim=pass" header.d=example.org', 0),
        ("mx.google.com; spf=fail (offen; dkim=pass header.d=example.org", 0),
        ("evil.example; dkim=pass header.d=example.org", 0),
        # Gmails Zeile steht oben; eine gefaelschte darunter zaehlt nicht.
        (("mx.google.com; dkim=fail; spf=fail", "mx.google.com; dkim=pass header.d=example.org"), 0),
        ((), 0),
    ],
    ids=[
        "dkim-i",
        "dkim-d",
        "dkim-gross",
        "dmarc",
        "gefaltet",
        "spf-allein",
        "dkim-fremd-i",
        "dkim-fremd-d",
        "dkim-subdomain",
        "dmarc-fremd",
        "dmarc-fail",
        "fail",
        "im-kommentar",
        "in-anfuehrungszeichen",
        "methode-zitiert",
        "kommentar-offen",
        "fremder-pruefer",
        "gefaelscht",
        "ohne",
    ],
)
def test_authentifiziert_nur_mit_bestandener_gmail_pruefung(
    tmp_path: Path, kopf: str | tuple[str, ...], erwartet: int
) -> None:
    repo = _repo(tmp_path)

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, "x", authentifizierung=kopf)]))

    assert _eingang(repo)[0]["authentifiziert"] == erwartet


def test_anhaenge_werden_abgelegt_und_vermerkt(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(eingang, "MAX_ANHANG_BYTES", 100)
    repo = _repo(tmp_path)
    brief = b"%PDF-1.4 korrigierter Brief"

    bericht = _lesen(
        repo,
        tmp_path,
        FakeIMAP(
            [
                antwort_mail(
                    PRUEF,
                    BETREFF,
                    "Brief anbei",
                    anhaenge=(("Brief.pdf", brief), ("../../x.sh", b"#!"), ("gross.zip", b"z" * 101)),
                )
            ]
        ),
    )

    assert bericht.neu == 1
    (zeile,) = _eingang(repo)
    eintraege = json.loads(zeile["anhaenge_json"])
    assert [e["name"] for e in eintraege] == ["Brief.pdf", "../../x.sh", "gross.zip"]
    assert eintraege[2] == {"name": "gross.zip", "ausgelassen": "zu_gross"}
    wurzel = (tmp_path / "eingang").resolve()
    for eintrag, inhalt in zip(eintraege[:2], (brief, b"#!")):
        pfad = Path(eintrag["pfad"])
        assert pfad.resolve().parent == wurzel / str(zeile["eingang_id"])
        assert pfad.read_bytes() == inhalt
        assert eintrag["sha256"] == sha256(inhalt).hexdigest()
        assert eintrag["bytes"] == len(inhalt)
    assert "Brief anbei" in zeile["text"]


def test_text_wird_auf_50000_zeichen_gekappt(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, "a" * 60_000)]))

    assert len(_eingang(repo)[0]["text"]) == 50_000


def test_kennung_am_ende_einer_langen_antwort_zaehlt_trotz_kappung(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)
    text = "Viele Anmerkungen.\n" * 4_000 + f"> Kennung: {app}\n"
    assert len(text) > 50_000

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, text)]))

    (zeile,) = _eingang(repo)
    assert (zeile["zuordnung"], zeile["application_id"], len(zeile["text"])) == (
        "kennung",
        app,
        50_000,
    )


def test_html_ohne_stil_und_skript(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    html = (
        "<html><head><style>p { color: red; }</style><script>alert(1)</script></head>"
        "<body><p>Passt so.</p></body></html>"
    )

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, html, html=True)]))

    text = _eingang(repo)[0]["text"]
    assert "Passt so." in text
    assert "color" not in text and "alert" not in text


def _ohne_message_id(roh: bytes) -> bytes:
    nachricht = message_from_bytes(roh, policy=policy.default)
    del nachricht["Message-ID"]
    return nachricht.as_bytes()


def test_ohne_message_id_und_datum_trotzdem_nur_einmal(tmp_path: Path) -> None:
    """Ersatzkennung aus Date, From und Subject: schon am Kopf erkennbar, also
    beim zweiten Abruf ohne ganzen Download als doppelt."""
    repo = _repo(tmp_path)
    roh = _ohne_message_id(antwort_mail(PRUEF, BETREFF, "passt", datum=None))
    anders = _ohne_message_id(antwort_mail(PRUEF, BETREFF + " (2)", "passt", datum=None))

    erster = _lesen(repo, tmp_path, FakeIMAP([roh, anders]))
    nochmal = FakeIMAP([roh, anders])
    zweiter = _lesen(repo, tmp_path, nochmal)

    assert (erster.neu, zweiter.neu, zweiter.doppelt) == (2, 0, 2)
    assert volle_abrufe(nochmal) == []
    kennungen = [zeile["message_id"] for zeile in _eingang(repo)]
    assert all(re.fullmatch(r"ohne-id:[0-9a-f]{64}", kennung) for kennung in kennungen)
    assert len(set(kennungen)) == 2
    assert _eingang(repo)[0]["empfangen_am"] == JETZT.isoformat()


# --- IMAP: nur lesend, Fehler nur als Typname ------------------------------------------


def test_postfach_wird_nur_lesend_geoeffnet_und_durchsucht(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(eingang, "_uhr", FakeUhr())
    repo = _repo(tmp_path)
    imap = FakeIMAP(
        [
            antwort_mail(PRUEF, BETREFF, "eins"),
            antwort_mail("x@evil.example", BETREFF, "fremd"),
            antwort_mail(PRUEF, BETREFF, "zwei"),
        ]
    )

    _lesen(repo, tmp_path, imap)

    assert imap.login_daten == (BOT, PASSWORT)
    assert imap.befehle == [
        ("login", BOT),
        ("select", "INBOX", True),
        ("uid", "SEARCH", None, "FROM", f'"{PRUEF}"', "SINCE", "05-Oct-2026"),
        # Erst nur die Koepfe aller Treffer ...
        (
            "uid",
            "FETCH",
            "101,102,103",
            "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID DATE FROM SUBJECT)])",
        ),
        # ... dann ganz nur die unbekannten der Pruefadresse, die neueste zuerst.
        ("uid", "FETCH", "103", "(BODY.PEEK[])"),
        ("uid", "FETCH", "101", "(BODY.PEEK[])"),
        ("logout",),
    ]
    assert imap.abgemeldet
    # Vor jedem Befehl die Restzeit (hier steht die Uhr), zum Abmelden 2 s.
    assert imap.sock.zeitlimits == [20.0] * 6 + [eingang.ABMELDEN_S] == [20.0] * 6 + [2.0]


def test_ohne_pruefadresse_ist_der_eingang_aus(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    def verbinden() -> FakeIMAP:
        raise AssertionError("ohne Pruefadresse keine Verbindung")

    bericht = postfach_lesen(
        repo,
        benutzer=BOT,
        passwort=PASSWORT,
        pruefadresse="  ",
        eingang_root=tmp_path / "eingang",
        jetzt=JETZT,
        verbinden=verbinden,
    )

    assert bericht == eingang.EingangBericht(neu=0, fremd=0, doppelt=0, code="aus")


def test_eingangswurzel_wird_angelegt(tmp_path: Path) -> None:  # Ruling R4
    repo = _repo(tmp_path)
    wurzel = tmp_path / "daten" / "eingang"

    bericht = postfach_lesen(
        repo,
        benutzer=BOT,
        passwort=PASSWORT,
        pruefadresse=PRUEF,
        eingang_root=wurzel,
        jetzt=JETZT,
        verbinden=lambda: FakeIMAP([]),
    )

    assert bericht.code == "ok"
    assert wurzel.is_dir()
    if os.name != "nt":
        assert wurzel.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    ("befehl", "fehler", "code"),
    [
        # Final-Review M6: eine abgelehnte Anmeldung hat einen festen Code statt
        # des Typnamens "error", den jeder andere Protokollfehler auch traegt.
        ("login", imaplib.IMAP4.error(f"[AUTHENTICATIONFAILED] {BOT} {PASSWORT}"), "anmeldung"),
        # Bricht die Verbindung waehrend der Anmeldung ab, bleibt es der Typname.
        ("login", imaplib.IMAP4.abort(f"socket error {PASSWORT}"), "abort"),
        ("select", TimeoutError(f"{PRUEF} antwortet nicht"), "TimeoutError"),
        ("search", imaplib.IMAP4.abort(f"socket error {PASSWORT}"), "abort"),
        ("fetch", ssl.SSLError(f"{PRUEF}"), "SSLError"),
    ],
)
def test_imap_fehler_nur_als_typname(
    tmp_path: Path, caplog, befehl: str, fehler: BaseException, code: str
) -> None:
    repo = _repo(tmp_path)
    imap = FakeIMAP([antwort_mail(PRUEF, BETREFF, "x")], fehler_bei={befehl: fehler})

    bericht = _lesen(repo, tmp_path, imap)

    assert bericht == eingang.EingangBericht(neu=0, fremd=0, doppelt=0, code=code)
    assert _eingang(repo) == []
    assert imap.abgemeldet
    assert PASSWORT not in caplog.text and PRUEF not in caplog.text


def test_verbindungsfehler_und_abgelehnte_auswahl(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    def verbinden() -> FakeIMAP:
        raise OSError(f"keine Verbindung fuer {BOT} mit {PASSWORT}")

    bericht = postfach_lesen(
        repo,
        benutzer=BOT,
        passwort=PASSWORT,
        pruefadresse=PRUEF,
        eingang_root=tmp_path / "eingang",
        jetzt=JETZT,
        verbinden=verbinden,
    )
    assert bericht.code == "OSError"

    abgelehnt = FakeIMAP([antwort_mail(PRUEF, BETREFF, "x")])
    abgelehnt.select = lambda *_a, **_k: ("NO", [b"[NONEXISTENT] Unknown Mailbox"])  # type: ignore[method-assign]
    assert _lesen(repo, tmp_path, abgelehnt).code == "PostfachFehler"
    assert _eingang(repo) == []


def test_echte_verbindung_prueft_das_zertifikat(tmp_path: Path, monkeypatch) -> None:
    aufrufe: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def imap4_ssl(*werte: object, **optionen: object) -> FakeIMAP:
        aufrufe.append((werte, optionen))
        return FakeIMAP([])

    monkeypatch.setattr(eingang.imaplib, "IMAP4_SSL", imap4_ssl)
    repo = _repo(tmp_path)

    bericht = postfach_lesen(
        repo,
        benutzer=BOT,
        passwort=PASSWORT,
        pruefadresse=PRUEF,
        eingang_root=tmp_path / "eingang",
        jetzt=JETZT,
    )

    assert bericht.code == "ok"
    ((werte, optionen),) = aufrufe
    assert werte == ("imap.gmail.com", 993)
    assert optionen["timeout"] == eingang.IMAP_TIMEOUT_S == 20.0
    kontext = optionen["ssl_context"]
    assert isinstance(kontext, ssl.SSLContext)
    assert kontext.verify_mode == ssl.CERT_REQUIRED and kontext.check_hostname


def test_zeitlimit_stoppt_den_abruf_nach_der_neuesten(tmp_path: Path, monkeypatch) -> None:
    uhr = FakeUhr()
    monkeypatch.setattr(eingang, "_uhr", uhr)
    repo = _repo(tmp_path)
    imap = FakeIMAP(
        [antwort_mail(PRUEF, BETREFF, text) for text in ("alt", "mittel", "neu")],
        uhr=uhr,
        dauer={"fetch": 12.0},
    )

    bericht = _lesen(repo, tmp_path, imap)

    assert (bericht.neu, bericht.code) == (1, "TimeoutError")
    assert [zeile["text"].strip() for zeile in _eingang(repo)] == ["neu"]
    assert volle_abrufe(imap) == ["103"]
    assert imap.abgemeldet


@pytest.mark.parametrize(
    ("dauer", "zeitlimits", "letzter_befehl"),
    [
        # Nach Anmeldung und Auswahl ist die Frist um: keine Suche mehr.
        ({"login": 12.0, "select": 9.0}, [20.0, 8.0, 2.0], ("select", "INBOX", True)),
        # Weniger als 0,5 s Rest: der Befehl bekommt 0,5 s, danach ist Schluss.
        ({"login": 19.8, "select": 0.5}, [20.0, 0.5, 2.0], ("select", "INBOX", True)),
        # Die Verbindung allein dauert zu lange: keine Anmeldung mehr.
        ({"verbinden": 21.0}, [2.0], None),
    ],
    ids=["nach-auswahl", "halbe-sekunde", "beim-verbinden"],
)
def test_frist_gilt_fuer_jeden_imap_befehl(
    tmp_path: Path,
    monkeypatch,
    dauer: dict[str, float],
    zeitlimits: list[float],
    letzter_befehl: tuple[object, ...] | None,
) -> None:
    """Fix-Runde 1, Befund 3: vor jedem Befehl Restzeit als Socket-Zeitlimit,
    Frist vor LOGIN, EXAMINE, SEARCH und jedem FETCH; Abmelden mit 2 s."""
    uhr = FakeUhr()
    monkeypatch.setattr(eingang, "_uhr", uhr)
    repo = _repo(tmp_path)
    imap = FakeIMAP([antwort_mail(PRUEF, BETREFF, "x")], uhr=uhr, dauer=dauer)

    def verbinden() -> FakeIMAP:
        uhr.vorstellen(dauer.get("verbinden", 0.0))
        return imap

    bericht = postfach_lesen(
        repo,
        benutzer=BOT,
        passwort=PASSWORT,
        pruefadresse=PRUEF,
        eingang_root=tmp_path / "eingang",
        jetzt=JETZT,
        verbinden=verbinden,
    )

    assert bericht == eingang.EingangBericht(neu=0, fremd=0, doppelt=0, code="TimeoutError")
    assert imap.sock.zeitlimits == zeitlimits
    befehle = [befehl for befehl in imap.befehle if befehl != ("logout",)]
    assert (befehle[-1] if befehle else None) == letzter_befehl
    assert imap.befehle[-1] == ("logout",)
    assert _eingang(repo) == []


def test_zeitbudget_des_eingangs() -> None:
    """Die Frist plus hoechstens 0,5 s fuer den letzten Befehl plus 2 s Abmelden."""
    assert eingang.IMAP_HOECHSTDAUER_S == eingang.IMAP_TIMEOUT_S + 0.5 + eingang.ABMELDEN_S == 22.5


# --- Giftige Nachricht (Fix-Runde 1, Befund 4) ------------------------------------------


def _gift_ablegen(monkeypatch) -> None:
    echt = eingang.anhang_ablegen

    def ablegen(wurzel: Path, eingang_id: int, name: str, daten: bytes, **optionen: object) -> dict:
        if name == "gift.pdf":
            raise OSError(f"kaputt {PRUEF}")
        return echt(wurzel, eingang_id, name, daten, **optionen)

    monkeypatch.setattr(eingang, "anhang_ablegen", ablegen)


def test_giftige_nachricht_wird_nach_drei_versuchen_uebersprungen(
    tmp_path: Path, monkeypatch
) -> None:
    _gift_ablegen(monkeypatch)
    repo = _repo(tmp_path)
    gift = antwort_mail(
        PRUEF, BETREFF, "gift", message_id="<gift@example.org>", anhaenge=(("gift.pdf", b"x"),)
    )
    gut = antwort_mail(PRUEF, BETREFF, "gut", message_id="<gut@example.org>")
    fehlversuche: dict[str, int] = {}
    berichte = []
    abrufe = []
    for _ in range(4):
        imap = FakeIMAP([gut, gift])
        berichte.append(_lesen(repo, tmp_path, imap, fehlversuche=fehlversuche))
        abrufe.append(volle_abrufe(imap))

    # Der Fehler der einen Nachricht verdeckt nicht, dass die andere gespeichert wurde.
    assert berichte[0] == eingang.EingangBericht(1, 0, 0, "OSError", uebersprungen=0)
    assert berichte[1] == berichte[2] == eingang.EingangBericht(0, 0, 1, "OSError", uebersprungen=0)
    assert berichte[3] == eingang.EingangBericht(0, 0, 1, "ok", uebersprungen=1)
    assert abrufe == [["102", "101"], ["102"], ["102"], []]
    assert fehlversuche == {"<gift@example.org>": 3}
    assert [zeile["text"].strip() for zeile in _eingang(repo)] == ["gut"]


def test_tick_merkt_sich_fehlversuche_im_aufruf(tmp_path: Path, monkeypatch) -> None:
    _gift_ablegen(monkeypatch)
    repo = _repo(tmp_path)
    gift = antwort_mail(
        PRUEF, BETREFF, "gift", message_id="<gift@example.org>", anhaenge=(("gift.pdf", b"x"),)
    )
    aufruf = eingang.EingangAufruf(
        benutzer=BOT,
        passwort=PASSWORT,
        pruefadresse=PRUEF,
        eingang_root=tmp_path / "eingang",
        verbinden=lambda: FakeIMAP([gift]),
    )

    codes = [
        betrieb._eingang_lesen(repo, aufruf, JETZT + timedelta(minutes=5 * schritt))
        for schritt in range(4)
    ]

    assert [(b.code, b.uebersprungen) for b in codes] == [("OSError", 0)] * 3 + [("ok", 1)]
    assert aufruf.fehlversuche == {"<gift@example.org>": 3}
    assert "gift@example.org" not in repr(aufruf)


def test_kaputte_nachricht_haelt_die_uebrigen_nicht_auf(tmp_path: Path, monkeypatch) -> None:
    echt = eingang.anhang_ablegen

    def ablegen(wurzel: Path, eingang_id: int, name: str, daten: bytes, **optionen: object) -> dict:
        if name == "kaputt.pdf":
            raise OSError(f"Platte voll {PRUEF}")
        return echt(wurzel, eingang_id, name, daten, **optionen)

    monkeypatch.setattr(eingang, "anhang_ablegen", ablegen)
    repo = _repo(tmp_path)
    kaputt = antwort_mail(
        PRUEF, BETREFF, "mit Anhang", anhaenge=(("gut.pdf", b"1"), ("kaputt.pdf", b"2"))
    )
    gut = antwort_mail(PRUEF, BETREFF, "ohne Anhang")

    bericht = _lesen(repo, tmp_path, FakeIMAP([gut, kaputt]))

    assert (bericht.neu, bericht.code) == (1, "OSError")
    assert [zeile["text"].strip() for zeile in _eingang(repo)] == ["ohne Anhang"]
    # Die Nachricht mit dem gescheiterten Anhang hinterlaesst keine Datei.
    assert [p for p in (tmp_path / "eingang").rglob("*") if p.is_file()] == []

    monkeypatch.setattr(eingang, "anhang_ablegen", echt)
    nachgeholt = _lesen(repo, tmp_path, FakeIMAP([gut, kaputt]))

    assert (nachgeholt.neu, nachgeholt.doppelt, nachgeholt.code) == (1, 1, "ok")
    zeile = _eingang(repo)[-1]
    assert [e["name"] for e in json.loads(zeile["anhaenge_json"])] == ["gut.pdf", "kaputt.pdf"]


def test_leser_mit_offener_transaktion_aendert_nichts(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    repo.connection.execute("BEGIN IMMEDIATE")

    bericht = _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, "x")]))

    assert bericht.code == "RuntimeError"
    assert repo.connection.in_transaction
    repo.connection.rollback()
    assert _eingang(repo) == []


# --- Betreiberbefehl durchsicht-eingang ------------------------------------------------


def _befehl(datenbank: Path, *argumente: str) -> int:
    return cli.main(["durchsicht-eingang", *argumente, "--database", str(datenbank)])


def _mit_zwei_eintraegen(tmp_path: Path) -> tuple[Path, str]:
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)
    _lesen(
        repo,
        tmp_path,
        FakeIMAP(
            [
                antwort_mail(
                    PRUEF,
                    BETREFF,
                    f"Bitte Absatz 2 kuerzen.\n> Kennung: {app}",
                    authentifizierung=GMAIL_DKIM,
                    anhaenge=(("Brief.pdf", b"%PDF"),),
                ),
                antwort_mail(PRUEF, "Frage \x1b[31mrot\x1b[0m", "Wie geht es weiter?"),
            ]
        ),
    )
    repo.connection.close()
    return tmp_path / "zentrale.sqlite3", app


def test_durchsicht_eingang_listet_ohne_rumpf(tmp_path: Path, capsys) -> None:
    datenbank, app = _mit_zwei_eintraegen(tmp_path)

    assert _befehl(datenbank) == 0

    ausgabe = capsys.readouterr().out
    # Neueste zuerst gelesen: Eintrag 1 ist die Frage, Eintrag 2 die Antwort.
    assert "#1" in ausgabe and "#2" in ausgabe
    assert f"{app} (Fassung 2)" in ausgabe
    assert "keine" in ausgabe
    assert BETREFF in ausgabe
    assert "Brief.pdf" in ausgabe
    assert "authentifiziert: ja" in ausgabe and "authentifiziert: nein" in ausgabe
    assert "Bitte Absatz 2 kuerzen" not in ausgabe
    assert "Wie geht es weiter" not in ausgabe
    assert "\x1b" not in ausgabe
    assert PRUEF not in ausgabe


def test_durchsicht_eingang_text_und_nur_neue(tmp_path: Path, capsys) -> None:
    datenbank, app = _mit_zwei_eintraegen(tmp_path)
    repo = ZentraleRepository.open(datenbank)
    with repo.connection:
        repo.connection.execute(
            "UPDATE durchsicht_eingang SET ausgewertet_am = ? WHERE application_id = ?",
            (JETZT.isoformat(), app),
        )
    repo.connection.close()

    assert _befehl(datenbank, "--neu") == 0
    nur_neu = capsys.readouterr().out
    assert _befehl(datenbank, "--text", "2") == 0
    rumpf = capsys.readouterr().out

    assert "#1" in nur_neu and "#2" not in nur_neu
    assert "Bitte Absatz 2 kuerzen." in rumpf and f"> Kennung: {app}" in rumpf
    assert "#2" in rumpf and "Wie geht es weiter" not in rumpf


def test_durchsicht_eingang_bedienfehler(tmp_path: Path, capsys) -> None:
    datenbank, _app = _mit_zwei_eintraegen(tmp_path)
    fehlt = tmp_path / "fehlt.sqlite3"

    assert _befehl(datenbank, "--text", "99") == 2
    assert "Eintrag unbekannt" in capsys.readouterr().err
    assert _befehl(fehlt) == 2
    assert "Datenbank nicht gefunden" in capsys.readouterr().err
    assert not fehlt.exists()


def test_durchsicht_eingang_ohne_eintraege(tmp_path: Path, capsys) -> None:
    _repo(tmp_path).connection.close()

    assert _befehl(tmp_path / "zentrale.sqlite3") == 0

    assert "Keine Einträge" in capsys.readouterr().out


# --- Final-Review M1: Kennung am Zeilenanfang, die letzte Fassung im Betreff --------------


def test_kennung_und_fassung_aus_der_anzeige_gewinnen_nicht(tmp_path: Path) -> None:
    """Firma und Stelle stammen aus der Anzeige und stehen in der Durchsicht-Mail
    vor der Kennung, die Rolle im Betreff vor "(Fassung N)". Eine praeparierte
    Anzeige darf die Antwort weder einer anderen Bewerbung noch einer anderen
    Fassung zuordnen: zaehlt nur eine Zeile, die (nach Zitatzeichen und
    Leerraum) mit "Kennung: " beginnt, und die letzte Fassung im Betreff."""
    repo = _repo(tmp_path)
    echt = neue_bewerbung(repo)
    fremd = neue_bewerbung(repo, url="https://jobs.example.test/stelle/2", firma="Fremd AG")
    rolle = f"Engineer Kennung: {fremd} (Fassung 1)"
    text = (
        "Passt so.\n\n"
        f"> Zur Durchsicht: Bewerbung bei Fremd AG Kennung: {fremd} (Fassung 2)\n"
        ">\n"
        f"> Firma:    Fremd AG Kennung: {fremd}\n"
        f"> Stelle:   {rolle}\n"
        f"> Kennung: {echt}\n"
    )

    _lesen(
        repo,
        tmp_path,
        FakeIMAP([antwort_mail(PRUEF, f"Re: Zur Durchsicht: Fremd AG – {rolle} (Fassung 2)", text)]),
    )

    (zeile,) = _eingang(repo)
    assert (zeile["zuordnung"], zeile["application_id"], zeile["artifact_version"]) == (
        "kennung",
        echt,
        2,
    )


@pytest.mark.parametrize(
    "zeile",
    ["Kennung: {app}", "> Kennung: {app}", ">> > Kennung: {app}", "   Kennung: {app}", ">\tKennung: {app}"],
    ids=["ohne-zitat", "zitiert", "doppelt-zitiert", "eingerueckt", "tab"],
)
def test_kennung_am_zeilenanfang_auch_zitiert_oder_eingerueckt(tmp_path: Path, zeile: str) -> None:
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, "ok\n" + zeile.format(app=app))]))

    assert _eingang(repo)[0]["application_id"] == app


def test_kennung_mitten_in_einer_zeile_ordnet_nicht_zu(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, f"Firma: X Kennung: {app}")]))

    (zeile,) = _eingang(repo)
    assert (zeile["zuordnung"], zeile["application_id"], zeile["artifact_version"]) == (
        "keine",
        None,
        None,
    )


def test_umbrochene_stelle_mit_kennung_vor_der_echten_gewinnt_nicht(tmp_path: Path) -> None:
    """Vor Task 7, K1: Ein Mailprogramm, das zitierten Text neu umbricht
    (format=flowed, harte Umbrueche), kann eine praeparierte Rolle so
    umbrechen, dass eine eigene Zeile "> Kennung: <andere>" entsteht — vor der
    echten Kennungszeile, denn Firma, Stelle und Anzeige stehen in der
    Durchsicht-Mail davor (durchsicht._mailtext). Es gilt die letzte
    bestehende Kennung, wie beim Betreff die letzte "(Fassung N)"."""
    repo = _repo(tmp_path)
    id_a = neue_bewerbung(repo)
    id_b = neue_bewerbung(repo, url="https://jobs.example.test/stelle/2", firma="Fremd AG")
    text = (
        "Passt so.\n\n"
        "> Zur Durchsicht: Bewerbung bei Beispiel GmbH (Fassung 2)\n"
        ">\n"
        "> Firma:    Beispiel GmbH\n"
        "> Stelle:   Automation Engineer (m/w/d) mit einer sehr langen Rolle,\n"
        f"> Kennung: {id_b}\n"
        "> Anzeige:  hxxps[:]//jobs.example.test/stelle/1\n"
        f"> Kennung: {id_a}\n"
    )

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, BETREFF, text)]))

    (zeile,) = _eingang(repo)
    assert (zeile["zuordnung"], zeile["application_id"], zeile["artifact_version"]) == (
        "kennung",
        id_a,
        2,
    )


def test_abgelehnte_anmeldung_ohne_ausnahme_meldet_ebenfalls_anmeldung(tmp_path: Path) -> None:
    """Final-Review M6: auch ein LOGIN mit NO statt Ausnahme ist "anmeldung"."""
    repo = _repo(tmp_path)
    imap = FakeIMAP([antwort_mail(PRUEF, BETREFF, "x")])
    imap.login = lambda *_a: ("NO", [f"[AUTHENTICATIONFAILED] {PASSWORT}".encode()])  # type: ignore[method-assign]

    bericht = _lesen(repo, tmp_path, imap)

    assert bericht == eingang.EingangBericht(neu=0, fremd=0, doppelt=0, code="anmeldung")
    assert imap.befehle == [("logout",)]
    assert _eingang(repo) == []


# --- Final-Review M7: Freigabe-Links aus dem Eingang schwaerzen ----------------------------

TOKEN = "Geheim_Token-0123456789abcdefghijABCDEFGHIJ"
TOKEN2 = "Zweites_Token-9876543210zyxwvutsrqZYXWVUTSRQ"


def test_zitierte_freigabe_mail_speichert_keinen_token(tmp_path: Path, capsys) -> None:
    """Eine Antwort, die Felix' Freigabe-Mail zitiert oder weiterleitet, truege
    lebende Einmal-Links in `durchsicht_eingang.text` — und ueber
    `durchsicht-eingang --text` in die Sitzung des Agenten (Spec §8). Der ganze
    Link samt Token wird beim Speichern ersetzt; ein Pfad "/freigabe/" ohne
    Token-Parameter (fremde Anzeige) bleibt."""
    repo = _repo(tmp_path)
    app = neue_bewerbung(repo)
    basis = "https://zentrale.example.test:8444"
    text = (
        "Bitte noch nicht freigeben, erst Absatz 2 aendern.\n\n"
        "> Entscheiden (nur im Tailnet erreichbar, jeder Link wirkt genau einmal):\n"
        f">   Freigeben: {basis}/freigabe/apr-1?t={TOKEN}\n"
        f">   Überarbeiten (erst neuen Entwurf einreichen): <{basis}/freigabe/apr-2?t={TOKEN2}>\n"
        f"> Vorschau: {basis}/freigabe/apr-1/anschreiben.pdf?x=1&t={TOKEN}\n"
        "> Anzeige: https://firma.example/karriere/freigabe/formular\n"
        f"> Kennung: {app}\n"
    )
    betreff = f"WG: Freigabe Unterlagen {basis}/freigabe/apr-1?t={TOKEN} (Fassung 1)"

    _lesen(repo, tmp_path, FakeIMAP([antwort_mail(PRUEF, betreff, text)]))

    (zeile,) = _eingang(repo)
    gespeichert = zeile["text"] + zeile["betreff"]
    for geheim in (TOKEN, TOKEN2, "?t=", "&t=", "apr-1", "apr-2"):
        assert geheim not in gespeichert, geheim
    assert zeile["text"].count("[Freigabe-Link entfernt]") == 3
    assert ">   Freigeben: [Freigabe-Link entfernt]\n" in zeile["text"]
    assert "<[Freigabe-Link entfernt]>" in zeile["text"]
    assert "Bitte noch nicht freigeben, erst Absatz 2 aendern." in zeile["text"]
    assert "https://firma.example/karriere/freigabe/formular" in zeile["text"]
    assert zeile["betreff"] == "WG: Freigabe Unterlagen [Freigabe-Link entfernt] (Fassung 1)"
    # Die Zuordnung leidet nicht.
    assert (zeile["zuordnung"], zeile["application_id"], zeile["artifact_version"]) == (
        "kennung",
        app,
        1,
    )
    repo.connection.close()

    assert _befehl(tmp_path / "zentrale.sqlite3", "--text", str(zeile["eingang_id"])) == 0
    ausgabe = capsys.readouterr().out
    assert TOKEN not in ausgabe and TOKEN2 not in ausgabe


# --- Final-Review M8 / vor Task 7, K2: wann ein gescheiterter Einzelabruf zaehlt ----------


def _alt_und_neu() -> tuple[bytes, bytes]:
    return (
        antwort_mail(PRUEF, BETREFF, "alt", message_id="<alt@example.org>"),
        antwort_mail(PRUEF, BETREFF, "neu", message_id="<neu@example.org>"),
    )


@pytest.mark.parametrize(
    ("fehler", "code"),
    [
        # So lehnt Gmail eine einzelne kaputte Nachricht ab: ohne Antwortcode.
        ("NO Some messages could not be FETCHed (Failure)", "PostfachFehler"),
        (imaplib.IMAP4.error(f"FETCH command error: BAD [b'{PASSWORT}']"), "error"),
    ],
    ids=["no", "bad"],
)
def test_abgelehnter_einzelabruf_haelt_aeltere_nicht_auf(
    tmp_path: Path, fehler: BaseException | str, code: str
) -> None:
    """NO (oder BAD) ohne Antwortcode fuer eine voruebergehende Lage auf den
    ganzen Abruf einer Nachricht, waehrend eine andere im selben Abruf gelingt:
    die Verbindung steht, die aelteren unbekannten kommen dran. Die abgelehnte
    zaehlt als Fehlversuch — auch in den Abrufen danach, in denen sonst nichts
    mehr abzurufen ist — und wird nach drei Versuchen uebersprungen."""
    repo = _repo(tmp_path)
    alt, neu = _alt_und_neu()
    fehlversuche: dict[str, int] = {}
    berichte = []
    abrufe = []
    for _ in range(4):
        imap = FakeIMAP([alt, neu], abruf_fehler={"102": fehler})
        berichte.append(_lesen(repo, tmp_path, imap, fehlversuche=fehlversuche))
        abrufe.append(volle_abrufe(imap))

    assert berichte[0] == eingang.EingangBericht(1, 0, 0, code, uebersprungen=0)
    assert berichte[1] == berichte[2] == eingang.EingangBericht(0, 0, 1, code, uebersprungen=0)
    assert berichte[3] == eingang.EingangBericht(0, 0, 1, "ok", uebersprungen=1)
    assert abrufe == [["102", "101"], ["102"], ["102"], []]
    assert fehlversuche == {"<neu@example.org>": 3}
    assert [zeile["text"].strip() for zeile in _eingang(repo)] == ["alt"]


@pytest.mark.parametrize(
    ("fehler", "code"),
    [
        ("NO [UNAVAILABLE] Temporary System Error", "PostfachFehler"),
        ("NO [SERVERBUG] Internal server error", "PostfachFehler"),
        ("NO [INUSE] Mailbox in use", "PostfachFehler"),
        # Antwortcodes sind Atome: Gross- und Kleinschreibung zaehlt nicht.
        ("NO [limit] Too many concurrent FETCH commands", "PostfachFehler"),
        # BAD wirft imaplib als IMAP4.error, die Antwort steht im Text.
        (imaplib.IMAP4.error("FETCH command error: BAD [b'[UNAVAILABLE] Try again']"), "error"),
    ],
    ids=["unavailable", "serverbug", "inuse", "limit-klein", "bad-unavailable"],
)
def test_voruebergehend_gestoerter_server_zaehlt_keinen_fehlversuch(
    tmp_path: Path, fehler: BaseException | str, code: str
) -> None:
    """K2: Antwortet der Server drei Abrufe lang auf den einzigen Vollabruf mit
    einem Antwortcode fuer eine voruebergehende Lage (RFC 5530), liegt es am
    Server, nicht an der Nachricht: der Abruf endet ohne Fehlversuch, und der
    vierte, gesunde Abruf speichert sie."""
    repo = _repo(tmp_path)
    mail = antwort_mail(PRUEF, BETREFF, "gestoert", message_id="<gestoert@example.org>")
    fehlversuche: dict[str, int] = {}

    berichte = [
        _lesen(repo, tmp_path, FakeIMAP([mail], abruf_fehler={"101": fehler}), fehlversuche=fehlversuche)
        for _ in range(3)
    ]

    assert berichte == [eingang.EingangBericht(0, 0, 0, code)] * 3
    assert fehlversuche == {}

    gesund = FakeIMAP([mail])
    assert _lesen(repo, tmp_path, gesund, fehlversuche=fehlversuche) == eingang.EingangBericht(
        1, 0, 0, "ok"
    )
    assert volle_abrufe(gesund) == ["101"]
    assert [zeile["text"].strip() for zeile in _eingang(repo)] == ["gestoert"]
    assert fehlversuche == {}


def test_voruebergehender_antwortcode_ohne_gelungenen_abruf_beendet_den_abruf(
    tmp_path: Path,
) -> None:
    """K2: Ist im selben Abruf noch kein Vollabruf gelungen, endet der Abruf beim
    ersten NO [UNAVAILABLE] — ohne Fehlversuch und ohne die aelteren noch
    anzufragen (der Server ist gestoert); sie kommen im naechsten Abruf dran."""
    repo = _repo(tmp_path)
    alt, neu = _alt_und_neu()
    fehlversuche: dict[str, int] = {}
    imap = FakeIMAP([alt, neu], abruf_fehler={"102": "NO [UNAVAILABLE] Temporary System Error"})

    bericht = _lesen(repo, tmp_path, imap, fehlversuche=fehlversuche)

    assert bericht == eingang.EingangBericht(0, 0, 0, "PostfachFehler")
    assert volle_abrufe(imap) == ["102"]
    assert fehlversuche == {}
    assert imap.abgemeldet
    assert _eingang(repo) == []


def test_voruebergehender_antwortcode_zaehlt_wenn_ein_anderer_abruf_gelang(
    tmp_path: Path,
) -> None:
    """K2: Ist im selben Abruf schon ein anderer Vollabruf gelungen, steht der
    Server; ein NO [UNAVAILABLE] fuer diese eine Nachricht zaehlt dann als
    Fehlversuch. Im naechsten Abruf, in dem vorher nichts gelingt, endet der
    Abruf wieder ohne Fehlversuch."""
    repo = _repo(tmp_path)
    alt, neu = _alt_und_neu()
    fehlversuche: dict[str, int] = {}
    fehler = {"101": "NO [UNAVAILABLE] Temporary System Error"}

    erster = FakeIMAP([alt, neu], abruf_fehler=fehler)
    assert _lesen(repo, tmp_path, erster, fehlversuche=fehlversuche) == eingang.EingangBericht(
        1, 0, 0, "PostfachFehler"
    )
    assert volle_abrufe(erster) == ["102", "101"]
    assert fehlversuche == {"<alt@example.org>": 1}

    zweiter = FakeIMAP([alt, neu], abruf_fehler=fehler)
    assert _lesen(repo, tmp_path, zweiter, fehlversuche=fehlversuche) == eingang.EingangBericht(
        0, 0, 1, "PostfachFehler"
    )
    assert volle_abrufe(zweiter) == ["101"]
    assert fehlversuche == {"<alt@example.org>": 1}
    assert [zeile["text"].strip() for zeile in _eingang(repo)] == ["neu"]


@pytest.mark.parametrize(
    ("fehler", "code"),
    [
        (TimeoutError(f"{PRUEF} antwortet nicht"), "TimeoutError"),
        (imaplib.IMAP4.abort(f"socket error {PASSWORT}"), "abort"),
        (ConnectionResetError(f"{PRUEF} hat getrennt"), "ConnectionResetError"),
    ],
    ids=["zeitlimit", "abbruch", "oserror"],
)
def test_einzelabruf_mit_zeitlimit_oder_abbruch_ist_kein_fehlversuch(
    tmp_path: Path, caplog, fehler: BaseException, code: str
) -> None:
    """K2 (ersetzt die Zaehlung aus Final-Review M8): Laeuft der ganze Abruf
    einer Nachricht ins Zeitlimit des Sockets (es ist die Restzeit des Abrufs),
    bricht die Verbindung ab oder meldet der Socket einen anderen OSError, ist
    das ein Verbindungsproblem. Der Abruf endet (die Verbindung ist in
    unbekanntem Zustand), die Nachricht zaehlt aber nicht als Fehlversuch —
    sonst liesse eine langsame Leitung alle offenen Antworten bis zum Neustart
    ueberspringen. Der naechste gesunde Abruf holt beide."""
    repo = _repo(tmp_path)
    alt, neu = _alt_und_neu()
    fehlversuche: dict[str, int] = {}
    berichte = []
    abrufe = []
    for _ in range(3):
        imap = FakeIMAP([alt, neu], abruf_fehler={"102": fehler})
        berichte.append(_lesen(repo, tmp_path, imap, fehlversuche=fehlversuche))
        abrufe.append(volle_abrufe(imap))
        assert imap.abgemeldet

    assert berichte == [eingang.EingangBericht(0, 0, 0, code)] * 3
    assert abrufe == [["102"]] * 3
    assert fehlversuche == {}

    gesund = FakeIMAP([alt, neu])
    assert _lesen(repo, tmp_path, gesund, fehlversuche=fehlversuche) == eingang.EingangBericht(
        2, 0, 0, "ok"
    )
    assert volle_abrufe(gesund) == ["102", "101"]
    assert sorted(zeile["text"].strip() for zeile in _eingang(repo)) == ["alt", "neu"]
    assert PASSWORT not in caplog.text and PRUEF not in caplog.text


def test_abgelaufene_frist_vor_dem_abruf_ist_kein_fehlversuch(tmp_path: Path, monkeypatch) -> None:
    """Ist die Frist schon vor dem Befehl um, kann die Nachricht nichts dafuer:
    kein Fehlversuch, sie kommt im naechsten Abruf als erste dran."""
    uhr = FakeUhr()
    monkeypatch.setattr(eingang, "_uhr", uhr)
    repo = _repo(tmp_path)
    imap = FakeIMAP(
        [antwort_mail(PRUEF, BETREFF, text) for text in ("alt", "mittel", "neu")],
        uhr=uhr,
        dauer={"fetch": 12.0},
    )
    fehlversuche: dict[str, int] = {}

    bericht = _lesen(repo, tmp_path, imap, fehlversuche=fehlversuche)

    assert (bericht.neu, bericht.code) == (1, "TimeoutError")
    assert volle_abrufe(imap) == ["103"]
    assert fehlversuche == {}


# --- Final-Review I3: durchsicht-eingang als Arbeitsliste ----------------------------------


def test_durchsicht_eingang_listet_in_der_reihenfolge_des_empfangs(tmp_path: Path, capsys) -> None:
    """Ein Abruf speichert die neueste zuerst; gelesen werden muessen die
    Antworten aber in der Reihenfolge, in der sie kamen ("Bitte X aendern",
    dann "GO")."""
    repo = _repo(tmp_path)
    _lesen(
        repo,
        tmp_path,
        FakeIMAP(
            [
                antwort_mail(PRUEF, "Re: zuerst", "Bitte X aendern.", datum="Mon, 19 Oct 2026 10:00:00 +0200"),
                antwort_mail(PRUEF, "Re: danach", "GO", datum="Mon, 19 Oct 2026 10:05:00 +0200"),
            ]
        ),
    )
    assert [zeile["betreff"] for zeile in _eingang(repo)] == ["Re: danach", "Re: zuerst"]
    repo.connection.close()

    assert _befehl(tmp_path / "zentrale.sqlite3") == 0

    ausgabe = capsys.readouterr().out
    assert ausgabe.index("Re: zuerst") < ausgabe.index("Re: danach")
    assert ausgabe.index("#2 ") < ausgabe.index("#1 ")


def test_durchsicht_eingang_erledigt_setzt_ausgewertet_genau_einmal(tmp_path: Path, capsys) -> None:
    datenbank, _app = _mit_zwei_eintraegen(tmp_path)

    assert _befehl(datenbank, "--erledigt", "1") == 0
    erste = capsys.readouterr().out
    repo = ZentraleRepository.open(datenbank)
    (gesetzt,) = repo.connection.execute(
        "SELECT ausgewertet_am FROM durchsicht_eingang WHERE eingang_id = 1"
    ).fetchone()
    repo.connection.close()
    assert gesetzt is not None and datetime.fromisoformat(gesetzt).utcoffset() is not None

    # Ein zweites Mal aendert nichts: der erste Zeitpunkt bleibt.
    assert _befehl(datenbank, "--erledigt", "1") == 0
    zweite = capsys.readouterr().out
    repo = ZentraleRepository.open(datenbank)
    werte = dict(
        tuple(zeile)
        for zeile in repo.connection.execute(
            "SELECT eingang_id, ausgewertet_am FROM durchsicht_eingang"
        )
    )
    repo.connection.close()
    assert werte == {1: gesetzt, 2: None}
    assert "#1" in erste and "ausgewertet" in erste
    assert "#1" in zweite and "schon" in zweite

    assert _befehl(datenbank, "--neu") == 0
    nur_neu = capsys.readouterr().out
    assert "#2" in nur_neu and "#1" not in nur_neu


def test_durchsicht_eingang_erledigt_mit_unbekanntem_eintrag(tmp_path: Path, capsys) -> None:
    datenbank, _app = _mit_zwei_eintraegen(tmp_path)

    assert _befehl(datenbank, "--erledigt", "99") == 2

    assert "Eintrag unbekannt: 99" in capsys.readouterr().err
    repo = ZentraleRepository.open(datenbank)
    try:
        assert repo.connection.execute(
            "SELECT COUNT(*) FROM durchsicht_eingang WHERE ausgewertet_am IS NOT NULL"
        ).fetchone()[0] == 0
    finally:
        repo.connection.close()
    with pytest.raises(SystemExit):
        _befehl(datenbank, "--erledigt", "1", "--text", "1")


def test_durchsicht_eingang_text_nennt_den_pfad_jedes_anhangs(tmp_path: Path, capsys) -> None:
    """Spec B3: die Sitzung am PC muss das PDF der Pruefenden holen koennen,
    ohne SQLite von Hand zu fragen."""
    datenbank, _app = _mit_zwei_eintraegen(tmp_path)
    repo = ZentraleRepository.open(datenbank)
    (roh,) = repo.connection.execute(
        "SELECT anhaenge_json FROM durchsicht_eingang WHERE eingang_id = 2"
    ).fetchone()
    repo.connection.close()
    (eintrag,) = json.loads(roh)

    assert _befehl(datenbank, "--text", "2") == 0

    ausgabe = capsys.readouterr().out
    assert f"Datei: Brief.pdf -> {eintrag['pfad']}" in ausgabe
    assert ausgabe.index(eintrag["pfad"]) < ausgabe.index("Bitte Absatz 2 kuerzen.")
    # Ohne --text kein Pfad (die Liste bleibt kurz).
    assert _befehl(datenbank) == 0
    assert eintrag["pfad"] not in capsys.readouterr().out
