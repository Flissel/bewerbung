"""Anzeige-Abfrage: nur Status, nur geprueft, nie ein Rumpf (ohne Netz)."""

from __future__ import annotations

import http.client
import sqlite3
import ssl
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from bot_hilfen import neue_bewerbung

from bewerbung.zentrale import anzeige_pruefung, impressum
from bewerbung.zentrale.anzeige_pruefung import (
    AnzeigeAbruf,
    abfragen,
    darstellung,
    einordnen,
    faellig,
    lage,
    pruefbare_adresse,
    vermerken,
)
from bewerbung.zentrale.datenbank import ZentraleRepository


class Netz:
    def __init__(self, ips=("93.184.216.34",), status=200, fehler=None):  # type: ignore[no-untyped-def]
        self.ips, self.status, self.fehler = list(ips), status, fehler
        self.gefragt: list[str] = []
        self.abrufe: list[tuple[str, str, str]] = []

    def aufloeser(self, host: str) -> list[str]:
        self.gefragt.append(host)
        return list(self.ips)

    def abrufer(self, url: str, host: str, ip: str) -> int:
        self.abrufe.append((url, host, ip))
        if self.fehler is not None:
            raise self.fehler
        return self.status

    def abruf(self) -> AnzeigeAbruf:
        return AnzeigeAbruf(self.aufloeser, self.abrufer)


@pytest.mark.parametrize(
    ("status", "erwartet"),
    [
        (404, "weg"),
        (410, "weg"),
        (200, "online"),
        (204, "unklar"),
        (301, "unklar"),
        (302, "unklar"),
        (401, "unklar"),
        (403, "unklar"),
        (429, "unklar"),
        (500, "unklar"),
        (503, "unklar"),
    ],
)
def test_einordnen(status: int, erwartet: str) -> None:
    assert einordnen(status) == erwartet


@pytest.mark.parametrize(
    "url",
    [
        None,
        4711,
        "",
        "http://jobs.example.org/1",
        "https://jobs.example.org:8443/1",
        "https://u:p@jobs.example.org/1",
        "https://93.184.216.34/1",
        "https://[2606:2800:220:1::1]/1",
        "https://www.linkedin.com/jobs/1",
        "https://de.linkedin.com/x",
        "https://linkedin.com./x",
        "https://www.stepstone.de/x",
        "https://de.indeed.com/x",
        "https://indeed.de/x",
        "https://jobs.example.org/a b",
        "https://jobs.example.org/\x00",
        "https://jobs.example.org/" + "a" * 2000,
        "https:///nur-pfad",
        "https://jobs.example.org/\u00a0x",
        "https://jobs.example.org/\tx",
        "https://\uff4c\uff49\uff4e\uff4b\uff45\uff44\uff49\uff4e.com/jobs/1",
        "https://www.linkedin\u3002com/x",
        "https://\u017ftepstone.de/x",
        "https://\u24c1inkedin.com/x",
        "https://INDEED\uff0ecom/x",
        "https://a..example.org/x",
        "https://.example.org/x",
        "https://1572395042/x",
        "https://0x5db8d822/x",
        "https://" + "a" * 64 + ".example.org/x",
    ],
)
def test_nie_pruefbar(url: object) -> None:
    assert pruefbare_adresse(url) is None


def test_pruefbar() -> None:
    assert pruefbare_adresse("https://www.arbeitnow.com/jobs/x?y=1") == (
        "https://www.arbeitnow.com/jobs/x?y=1",
        "www.arbeitnow.com",
    )
    gefunden = pruefbare_adresse("https://Jobs.Example.org:443/1")
    assert gefunden is not None and gefunden[1] == "jobs.example.org"
    assert pruefbare_adresse("https://notlinkedin.com/x") is not None


def test_abfragen_fragt_nur_die_erste_ip() -> None:
    netz = Netz(ips=("93.184.216.34", "93.184.216.35"), status=410)
    assert abfragen("https://jobs.example.org/1", "jobs.example.org", netz.abruf()) == ("weg", "410")
    assert netz.abrufe == [("https://jobs.example.org/1", "jobs.example.org", "93.184.216.34")]


@pytest.mark.parametrize(
    ("fehler", "code"),
    [
        (TimeoutError(), "zeitlimit"),
        (ssl.SSLError(), "tls"),
        (ConnectionResetError(), "verbindung"),
        (http.client.BadStatusLine("x"), "http"),
        (ValueError(), "fehler"),
    ],
)
def test_abfragen_fehler_ist_unklar(fehler: Exception, code: str) -> None:
    assert abfragen("https://jobs.example.org/1", "jobs.example.org", Netz(fehler=fehler).abruf()) == ("unklar", code)


def test_nicht_oeffentliche_ip_wird_nicht_abgefragt() -> None:
    netz = Netz(ips=("10.0.0.1",))
    assert abfragen("https://jobs.example.org/1", "jobs.example.org", netz.abruf()) == ("unklar", "nicht_oeffentlich")
    assert netz.abrufe == []


def test_ohne_adresse_ist_unklar() -> None:
    assert abfragen("https://jobs.example.org/1", "jobs.example.org", Netz(ips=()).abruf()) == ("unklar", "dns")


def test_verbotene_hosts_wie_portal_weg() -> None:
    from bewerbung.zentrale import portal_weg

    assert anzeige_pruefung.VERBOTENE_HOSTS == portal_weg.VERBOTENE_HOSTS


def test_echter_abruf_nutzt_die_gehaerteten_helfer(monkeypatch: pytest.MonkeyPatch) -> None:
    gesehen: dict[str, object] = {}

    def falsch_get(url: str, host: str, ip: str, *, user_agent: str, rumpf_lesen: bool):  # type: ignore[no-untyped-def]
        gesehen.update(user_agent=user_agent, rumpf_lesen=rumpf_lesen)
        return 404, {}, b""

    monkeypatch.setattr(impressum, "_https_get", falsch_get)
    assert AnzeigeAbruf().aufloeser is impressum._dns
    assert AnzeigeAbruf().abrufer("https://a.example.org/", "a.example.org", "93.184.216.34") == 404
    assert gesehen == {"user_agent": "bewerbung-zentrale/1 (+anzeige)", "rumpf_lesen": False}


def test_aufloeser_mit_unicodefehler_ist_unklar_dns() -> None:
    def kaputt(host: str) -> list[str]:
        raise UnicodeError("label empty")

    netz = Netz()
    assert abfragen("https://a.example.org/", "a.example.org", AnzeigeAbruf(kaputt, netz.abrufer)) == ("unklar", "dns")
    assert netz.abrufe == []


def test_anzeige_pfad_loggt_keine_ip(caplog: pytest.LogCaptureFixture) -> None:
    netz = Netz(ips=("10.0.0.1",))
    with caplog.at_level("DEBUG"):
        abfragen("https://jobs.example.org/1", "jobs.example.org", netz.abruf())
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "10.0.0.1" not in text and "adressen" not in text


def test_normalisierter_host_wird_zurueckgegeben() -> None:
    gefunden = pruefbare_adresse("https://B\u00fccher.example.org/x?y=1")
    assert gefunden == ("https://B\u00fccher.example.org/x?y=1", "xn--bcher-kva.example.org")


def test_log_enthaelt_nur_host_und_code(caplog: pytest.LogCaptureFixture) -> None:
    netz = Netz(status=410)
    with caplog.at_level("INFO", logger="bewerbung.zentrale.anzeige_pruefung"):
        abfragen("https://jobs.example.org/geheim?x=1", "jobs.example.org", netz.abruf())
    assert [r.getMessage() for r in caplog.records] == ["Anzeige: jobs.example.org 410"]


# --- Pruefungen speichern und lesen (Schema 14) -------------------------------------

T0 = datetime(2026, 11, 21, 8, 0, tzinfo=timezone.utc)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    repository.bid = neue_bewerbung(repository)  # type: ignore[attr-defined]
    try:
        yield repository
    finally:
        repository.connection.close()


def _reihe(repo: ZentraleRepository, *zeilen: tuple[int, str, str]) -> None:
    for stunden, ergebnis, code in zeilen:
        vermerken(
            repo,
            repo.bid,  # type: ignore[attr-defined]
            fassung=1,
            adresse="https://jobs.example.org/1",
            ergebnis=ergebnis,  # type: ignore[arg-type]
            code=code,
            am=T0 + timedelta(hours=stunden),
        )


def test_ohne_pruefung_faellig_ohne_darstellung(repo) -> None:  # type: ignore[no-untyped-def]
    ergebnis = lage(repo, repo.bid)
    assert ergebnis.letzte_pruefung is None and not ergebnis.offline and faellig(ergebnis, T0)
    assert darstellung(repo, repo.bid) is None


def test_online_naechste_nach_12_stunden(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "online", "200"))
    ergebnis = lage(repo, repo.bid)
    assert ergebnis.naechste_ab == T0 + timedelta(hours=12)
    assert not faellig(ergebnis, T0 + timedelta(hours=11, minutes=59))
    assert faellig(ergebnis, T0 + timedelta(hours=12))


def test_nach_weg_naechste_nach_6_stunden(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "weg", "410"))
    ergebnis = lage(repo, repo.bid)
    assert (ergebnis.naechste_ab, ergebnis.offline) == (T0 + timedelta(hours=6), False)


def test_zweimal_weg_mit_6_stunden_ist_offline(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "weg", "410"), (6, "weg", "410"))
    ergebnis = lage(repo, repo.bid)
    assert (ergebnis.offline, ergebnis.erste_weg, ergebnis.zweite_weg, ergebnis.eindeutig_code) == (
        True,
        T0,
        T0 + timedelta(hours=6),
        "410",
    )


def test_zweimal_weg_unter_6_stunden_ist_nicht_offline(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "weg", "410"), (5, "weg", "410"))
    assert not lage(repo, repo.bid).offline


def test_unklar_dazwischen_zaehlt_nicht(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "weg", "410"), (3, "unklar", "503"), (6, "weg", "404"))
    ergebnis = lage(repo, repo.bid)
    assert ergebnis.offline and ergebnis.eindeutig_code == "404"


def test_online_dazwischen_setzt_zurueck(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "weg", "410"), (6, "online", "200"), (12, "weg", "410"))
    assert not lage(repo, repo.bid).offline


def test_unklar_nach_weg_wiederholt_nach_6_stunden(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "weg", "410"), (6, "unklar", "zeitlimit"))
    assert lage(repo, repo.bid).naechste_ab == T0 + timedelta(hours=12)


def test_nur_unklar(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "unklar", "403"))
    ergebnis = lage(repo, repo.bid)
    assert (ergebnis.letzte_eindeutig, ergebnis.naechste_ab) == (None, T0 + timedelta(hours=12))


def test_darstellung(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "weg", "410"))
    assert darstellung(repo, repo.bid) == {
        "letzte": "weg",
        "code": "410",
        "geprueft_am": T0.isoformat(),
        "offline": False,
        "naechste_ab": (T0 + timedelta(hours=6)).isoformat(),
    }


@pytest.mark.parametrize(
    ("spalte", "wert"), [("ergebnis", "kaputt"), ("adresse", "http://x.example.org/")]
)
def test_tabelle_weist_falsches_ab(repo, spalte, wert) -> None:  # type: ignore[no-untyped-def]
    werte = {"ergebnis": "online", "adresse": "https://x.example.org/"} | {spalte: wert}
    with pytest.raises(sqlite3.IntegrityError):
        repo.connection.execute(
            "INSERT INTO anzeige_pruefungen(application_id, fassung, adresse, geprueft_am,"
            " ergebnis, code) VALUES (?, 1, ?, ?, ?, '200')",
            (repo.bid, werte["adresse"], T0.isoformat(), werte["ergebnis"]),
        )


def test_zeit_ohne_zeitzone_ist_valueerror_und_schreibt_nichts(repo) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError):
        vermerken(
            repo,
            repo.bid,
            fassung=1,
            adresse="https://x.example.org/",
            ergebnis="online",
            code="200",
            am=datetime(2026, 11, 21, 8, 0),
        )
    assert repo.connection.execute("SELECT COUNT(*) FROM anzeige_pruefungen").fetchone()[0] == 0


@pytest.mark.parametrize(
    "falsch",
    [
        {"ergebnis": "kaputt"},
        {"code": ""},
        {"code": "x" * 41},
        {"adresse": "http://x.example.org/"},
        {"adresse": "https://x.example.org/" + "a" * 2000},
    ],
)
def test_vermerken_prueft_vor_dem_schreiben(repo, falsch) -> None:  # type: ignore[no-untyped-def]
    werte = {"adresse": "https://x.example.org/", "ergebnis": "online", "code": "200"} | falsch
    with pytest.raises(ValueError):
        vermerken(repo, repo.bid, fassung=1, am=T0, **werte)
    assert repo.connection.execute("SELECT COUNT(*) FROM anzeige_pruefungen").fetchone()[0] == 0


def test_unlesbare_zeit_faellt_weg(repo) -> None:  # type: ignore[no-untyped-def]
    _reihe(repo, (0, "online", "200"))
    for zeit in ("kaputt", "2026-11-21T20:00:00"):
        repo.connection.execute(
            "INSERT INTO anzeige_pruefungen(application_id, fassung, adresse, geprueft_am,"
            " ergebnis, code) VALUES (?, 1, 'https://x.example.org/', ?, 'weg', '410')",
            (repo.bid, zeit),
        )
    repo.connection.commit()
    ergebnis = lage(repo, repo.bid)
    assert (ergebnis.letzte_pruefung, ergebnis.letzte_eindeutig) == (T0, "online")


def test_verlauf_gilt_ueber_alle_fassungen(repo) -> None:  # type: ignore[no-untyped-def]
    for fassung, stunden in ((1, 0), (2, 6)):
        vermerken(
            repo,
            repo.bid,
            fassung=fassung,
            adresse="https://x.example.org/",
            ergebnis="weg",
            code="410",
            am=T0 + timedelta(hours=stunden),
        )
    assert lage(repo, repo.bid).offline
