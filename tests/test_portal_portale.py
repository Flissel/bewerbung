import pytest

from bewerbung.portal.felder import Feld
from bewerbung.portal.portale import (
    COOKIE_JA,
    COOKIE_NEIN,
    Fundstelle,
    cookie_sparsam,
    eindeutige_zuordnung,
    feste_zuordnung,
    felder_aus_seite,
    finde_formular,
    formular_finden,
    hindernis,
    portalart,
)


def _feld(feld_id, *, name="", label="", typ="text", pflicht=False, optionen=(), autocomplete=""):
    return Feld(feld_id, name or feld_id, label, typ, pflicht, tuple(optionen), autocomplete)


def test_portalart():
    assert portalart("https://www.arbeitnow.com/jobs/companies/x-123") == "arbeitnow"
    assert portalart("https://arbeitnow.com/view/abc") == "arbeitnow"
    assert portalart("https://evil.example/arbeitnow.com") == "unbekannt"
    assert portalart("https://notarbeitnow.com/") == "unbekannt"
    assert portalart("kein url") == "unbekannt"


def test_felder_aus_seite_nur_sichtbare_und_tolerant():
    felder = felder_aus_seite(
        [
            {"id": "a", "name": "first_name", "label": "Vorname", "typ": "text", "pflicht": True,
             "optionen": [], "autocomplete": "Given-Name", "sichtbar": True},
            {"name": "hp", "typ": "text", "sichtbar": False},
            {"id": "t", "typ": "hidden", "sichtbar": True},
            {"id": "s", "typ": "submit"},
            {"typ": "text"},
            {"name": "land", "typ": "select", "optionen": ["DE", 3, "AT"]},
        ]
    )
    assert [f.feld_id for f in felder] == ["a", "land"]
    assert felder[0].autocomplete == "given-name"
    assert felder[0].pflicht is True
    assert felder[1].optionen == ("DE", "AT")


def test_feste_zuordnung_arbeitnow():
    felder = [
        _feld("id1", name="first_name"),
        _feld("id2", name="last_name"),
        _feld("id3", name="email"),
        _feld("id4", name="cv_or_resume", typ="file"),
        _feld("id5", name="noch_was"),
    ]
    assert feste_zuordnung("arbeitnow", felder) == {
        "id1": "vorname",
        "id2": "nachname",
        "id3": "email",
        "id4": "lebenslauf",
    }
    assert feste_zuordnung("unbekannt", felder) == {}


def test_eindeutige_zuordnung_nur_klare_felder():
    felder = [
        _feld("a", autocomplete="given-name"),
        _feld("b", autocomplete="family-name"),
        _feld("c", typ="email"),
        _feld("d", autocomplete="tel"),
        _feld("e", autocomplete="country-name"),
        _feld("name", label="Ihr Name"),
        _feld("f1", label="Lebenslauf", typ="file"),
        _feld("f2", label="Cover Letter", typ="file"),
        _feld("f3", label="Zeugnisse", typ="file"),
    ]
    assert eindeutige_zuordnung(felder) == {
        "a": "vorname",
        "b": "nachname",
        "c": "email",
        "d": "telefon",
        "e": "land",
        "f1": "lebenslauf",
        "f2": "anschreiben",
    }


def test_hindernis_erkennt_captcha_anmeldung_bot_falle():
    sauber = [{"name": "email", "typ": "email", "sichtbar": True}]
    assert hindernis("<form></form>", sauber) == "keins"
    assert hindernis('<div class="g-recaptcha"></div>', sauber) == "captcha"
    assert hindernis('<input type="password" name="pw">', sauber) == "anmeldung"
    assert hindernis("", [{"name": "website", "typ": "text", "sichtbar": False}]) == "bot_falle"
    assert hindernis("", [{"name": "hp", "typ": "text", "sichtbar": False}]) == "bot_falle"
    assert hindernis("", [{"name": "form_timestamp", "typ": "hidden", "sichtbar": False}]) == "bot_falle"
    # Ein sichtbares Website-Feld ist ein normales Feld, keine Falle.
    assert hindernis("", [{"name": "website", "typ": "text", "sichtbar": True}]) == "keins"
    # "hp" nur als eigenes Wort.
    assert hindernis("", [{"name": "shipping", "typ": "text", "sichtbar": False}]) == "keins"


class _Knopf:
    def __init__(self, text, geklickt):
        self.text = text
        self._geklickt = geklickt

    def inner_text(self):
        return self.text

    def click(self):
        self._geklickt.append(self.text)


class _Locator:
    def __init__(self, knoepfe):
        self._knoepfe = knoepfe

    def all(self):
        return self._knoepfe


class _CookieSeite:
    def __init__(self, texte):
        self.geklickt: list[str] = []
        self._knoepfe = [_Knopf(t, self.geklickt) for t in texte]

    def get_by_role(self, rolle):
        assert rolle == "button"
        return _Locator(self._knoepfe)


def test_cookie_sparsam_klickt_nie_alle_akzeptieren():
    seite = _CookieSeite(["Alle akzeptieren", "Optionen verwalten", "Nur notwendige", "Speichern"])
    assert cookie_sparsam(seite, "arbeitnow") is True
    assert seite.geklickt == ["Optionen verwalten", "Nur notwendige", "Speichern"]
    assert not any(COOKIE_JA.search(t) for t in seite.geklickt)

    seite = _CookieSeite(["Alle akzeptieren", "Alle ablehnen"])
    assert cookie_sparsam(seite, "unbekannt") is True
    assert seite.geklickt == ["Alle ablehnen"]

    # Nur Zustimmung vorhanden: nichts klicken, Banner bleibt fuer Felix.
    seite = _CookieSeite(["Alle akzeptieren"])
    assert cookie_sparsam(seite, "unbekannt") is False
    assert seite.geklickt == []

    # Ein Knopf, der beides sagt, zaehlt als Zustimmung.
    seite = _CookieSeite(["Nur notwendige akzeptieren"])
    assert cookie_sparsam(seite, "unbekannt") is False
    assert seite.geklickt == []

    # Zwei gleichwertige Ablehnen-Knoepfe sind nicht eindeutig.
    seite = _CookieSeite(["Ablehnen", "Reject all"])
    assert cookie_sparsam(seite, "unbekannt") is False
    assert seite.geklickt == []

    assert COOKIE_NEIN.search("Only necessary") and not COOKIE_JA.search("Only necessary")


_FORMULAR = (
    '<form><input name="first_name"><input name="last_name">'
    '<input type="file" name="cv"></form>'
)
_AGGREGATOR = '<a href="https://jobs.example/apply">Jetzt bewerben</a><form><input type="search" name="q"></form>'


class TargetClosedError(Exception):
    """Gleicher Klassenname wie bei Playwright: Der Browser ist weg."""


class _Seite:
    def __init__(
        self, seiten, url, *, weiterleitungen=None, fehler_beim_goto=None, fehler_beim_laden=None,
        fehler_beim_lesen=None,
    ):
        self._seiten = seiten
        self.url = url
        self.weiterleitungen = weiterleitungen or {}
        self.fehler_beim_goto = fehler_beim_goto
        self.fehler_beim_laden = fehler_beim_laden
        self.fehler_beim_lesen = fehler_beim_lesen or {}  # Adresse -> Ausnahme von content()
        self.besucht: list[str] = []
        self.optionen: list[dict] = []

    def content(self):
        if self.url in self.fehler_beim_lesen:
            raise self.fehler_beim_lesen[self.url]
        return self._seiten[self.url]

    def goto(self, url, **optionen):
        self.besucht.append(url)
        self.optionen.append(optionen)
        if self.fehler_beim_goto is not None:
            raise self.fehler_beim_goto
        self.url = self.weiterleitungen.get(url, url)

    def wait_for_load_state(self, *_a, **_k):
        if self.fehler_beim_laden is not None:
            raise self.fehler_beim_laden

    def get_by_role(self, *_a, **_k):  # pragma: no cover - darf nie gebraucht werden
        raise AssertionError("finde_formular klickt nicht")


def test_finde_formular_auf_der_seite():
    seite = _Seite({"https://a.example/job": _FORMULAR}, "https://a.example/job")
    assert finde_formular(seite, "https://a.example/job") == "https://a.example/job"
    assert seite.besucht == []


def test_finde_formular_ein_sprung_per_navigation():
    seite = _Seite(
        {"https://a.example/job": _AGGREGATOR, "https://jobs.example/apply": _FORMULAR},
        "https://a.example/job",
    )
    assert finde_formular(seite, "https://a.example/job") == "https://jobs.example/apply"
    assert seite.besucht == ["https://jobs.example/apply"]


def test_finde_formular_nichts_gefunden():
    seite = _Seite({"https://a.example/job": "<p>nix</p>"}, "https://a.example/job")
    assert finde_formular(seite, "https://a.example/job") is None
    seite = _Seite(
        {"https://a.example/job": _AGGREGATOR, "https://jobs.example/apply": "<p>leer</p>"},
        "https://a.example/job",
    )
    assert finde_formular(seite, "https://a.example/job") is None


def test_cookie_sparsam_arbeitnow_bricht_ab_ohne_nur_notwendige():
    seite = _CookieSeite(["Alle akzeptieren", "Optionen verwalten", "Speichern"])
    assert cookie_sparsam(seite, "arbeitnow") is False
    assert "Speichern" not in seite.geklickt
    assert "Alle akzeptieren" not in seite.geklickt


def test_cookie_sparsam_arbeitnow_nur_notwendige_akzeptieren_ist_zustimmung():
    seite = _CookieSeite(
        ["Alle akzeptieren", "Optionen verwalten", "Nur notwendige akzeptieren", "Speichern"]
    )
    assert cookie_sparsam(seite, "arbeitnow") is False
    assert "Speichern" not in seite.geklickt
    assert "Nur notwendige akzeptieren" not in seite.geklickt
    assert "Alle akzeptieren" not in seite.geklickt


ANZEIGE = "https://jobs.beispiel.de/stelle/42"
APPLY = ANZEIGE + "/apply"
ASHBY = "https://jobs.ashbyhq.com/beispiel/1234/application?utm_source=jobs.beispiel.de"
APPLY_LINK = '<a href="/stelle/42/apply" title="Apply for Data Engineer"><button>›</button></a>'
_LEER = "<p>Danke</p>"


def test_formular_auf_der_anzeige():
    seite = _Seite({ANZEIGE: _FORMULAR}, ANZEIGE)
    assert formular_finden(seite, ANZEIGE) == Fundstelle(ANZEIGE, ANZEIGE, "formular")
    assert seite.besucht == []


def test_formular_auf_der_anzeige_mit_http_hat_keine_adresse():
    http = "http://jobs.beispiel.de/stelle/42"
    seite = _Seite({http: _FORMULAR}, http)
    assert formular_finden(seite, http) == Fundstelle(formular=http, adresse=None, art=None)


def test_weiterleitung_auf_bekanntes_system_ohne_formular():  # BJAK-Form, §12
    seite = _Seite(
        {ANZEIGE: APPLY_LINK, ASHBY: '<div id="root"></div>'}, ANZEIGE, weiterleitungen={APPLY: ASHBY}
    )
    assert formular_finden(seite, ANZEIGE) == Fundstelle(formular=None, adresse=ASHBY, art="system")
    assert seite.besucht == [APPLY]
    assert seite.optionen == [{"wait_until": "commit", "timeout": 90_000}]


def test_weiterleitung_auf_formular_ist_art_formular():
    ziel = "https://bewerben.firma.example/form/7?src=x"
    seite = _Seite({ANZEIGE: APPLY_LINK, ziel: _FORMULAR}, ANZEIGE, weiterleitungen={APPLY: ziel})
    assert formular_finden(seite, ANZEIGE, laden_ms=5_000) == Fundstelle(ziel, ziel, "formular")
    assert seite.optionen == [{"wait_until": "commit", "timeout": 5_000}]


def test_fremder_host_ohne_formular_ist_link():
    ziel = "https://karriere.firma.example/jobs/9"
    seite = _Seite({ANZEIGE: APPLY_LINK, ziel: _LEER}, ANZEIGE, weiterleitungen={APPLY: ziel})
    assert formular_finden(seite, ANZEIGE) == Fundstelle(formular=None, adresse=ziel, art="link")


def test_gleicher_host_ohne_formular_ohne_adresse():
    seite = _Seite({ANZEIGE: APPLY_LINK, APPLY: _LEER}, ANZEIGE)
    assert formular_finden(seite, ANZEIGE) == Fundstelle()
    assert seite.besucht == [APPLY]


def test_http_ziel_ohne_adresse():
    ziel = "http://jobs.ashbyhq.com/beispiel/1234"
    seite = _Seite({ANZEIGE: APPLY_LINK, ziel: _LEER}, ANZEIGE, weiterleitungen={APPLY: ziel})
    assert formular_finden(seite, ANZEIGE) == Fundstelle(formular=None, adresse=None, art=None)


def test_keine_kandidaten_ohne_sprung():
    seite = _Seite({ANZEIGE: "<p>nix</p>"}, ANZEIGE)
    assert formular_finden(seite, ANZEIGE) == Fundstelle()
    assert seite.besucht == []


def test_sprung_scheitert_ohne_adresse_browser_tot_wirft():
    seite = _Seite({ANZEIGE: APPLY_LINK}, ANZEIGE, fehler_beim_goto=RuntimeError("net::ERR"))
    assert formular_finden(seite, ANZEIGE) == Fundstelle()
    seite = _Seite({ANZEIGE: APPLY_LINK}, ANZEIGE, fehler_beim_goto=TargetClosedError("zu"))
    with pytest.raises(TargetClosedError):
        formular_finden(seite, ANZEIGE)
    verpackt = RuntimeError("Sprung")
    verpackt.__cause__ = TargetClosedError("zu")
    seite = _Seite({ANZEIGE: APPLY_LINK}, ANZEIGE, fehler_beim_goto=verpackt)
    with pytest.raises(RuntimeError):
        formular_finden(seite, ANZEIGE)


def test_ladefehler_nach_dem_commit_ist_egal_browser_tot_wirft():
    seite = _Seite(
        {ANZEIGE: APPLY_LINK, ASHBY: _LEER}, ANZEIGE,
        weiterleitungen={APPLY: ASHBY}, fehler_beim_laden=TimeoutError("lahm"),
    )
    assert formular_finden(seite, ANZEIGE) == Fundstelle(None, ASHBY, "system")
    seite = _Seite(
        {ANZEIGE: APPLY_LINK, ASHBY: _LEER}, ANZEIGE,
        weiterleitungen={APPLY: ASHBY}, fehler_beim_laden=TargetClosedError("zu"),
    )
    with pytest.raises(TargetClosedError):
        formular_finden(seite, ANZEIGE)


def test_finde_formular_liefert_nur_die_formularseite():
    seite = _Seite(
        {ANZEIGE: APPLY_LINK, ASHBY: '<div id="root"></div>'}, ANZEIGE, weiterleitungen={APPLY: ASHBY}
    )
    assert finde_formular(seite, ANZEIGE) is None


def _browser_tot_verpackt() -> RuntimeError:
    verpackt = RuntimeError("Lesen")
    verpackt.__cause__ = TargetClosedError("zu")
    return verpackt


def test_lesefehler_auf_dem_ziel_behaelt_die_adresse():  # Seite navigiert noch (JS-Weiterleitung)
    seite = _Seite(
        {ANZEIGE: APPLY_LINK}, ANZEIGE, weiterleitungen={APPLY: ASHBY},
        fehler_beim_lesen={ASHBY: RuntimeError("Page.content: page is navigating")},
    )
    assert formular_finden(seite, ANZEIGE) == Fundstelle(None, ASHBY, "system")
    ziel = "https://karriere.firma.example/jobs/9"
    seite = _Seite(
        {ANZEIGE: APPLY_LINK}, ANZEIGE, weiterleitungen={APPLY: ziel},
        fehler_beim_lesen={ziel: RuntimeError("page is navigating")}, fehler_beim_laden=TimeoutError("lahm"),
    )
    assert formular_finden(seite, ANZEIGE) == Fundstelle(None, ziel, "link")
    seite = _Seite(
        {ANZEIGE: APPLY_LINK}, ANZEIGE, fehler_beim_lesen={APPLY: RuntimeError("page is navigating")}
    )
    assert formular_finden(seite, ANZEIGE) == Fundstelle()
    seite = _Seite(
        {ANZEIGE: APPLY_LINK}, ANZEIGE, weiterleitungen={APPLY: "http://jobs.ashbyhq.com/x"},
        fehler_beim_lesen={"http://jobs.ashbyhq.com/x": RuntimeError("page is navigating")},
    )
    assert formular_finden(seite, ANZEIGE) == Fundstelle()


@pytest.mark.parametrize("fehler", [TargetClosedError("zu"), _browser_tot_verpackt()])
def test_lesefehler_auf_dem_ziel_browser_tot_wirft(fehler):
    seite = _Seite(
        {ANZEIGE: APPLY_LINK}, ANZEIGE, weiterleitungen={APPLY: ASHBY}, fehler_beim_lesen={ASHBY: fehler}
    )
    with pytest.raises(type(fehler)):
        formular_finden(seite, ANZEIGE)


def test_lesefehler_auf_der_anzeige_ist_kein_formular():
    seite = _Seite({ANZEIGE: _FORMULAR}, ANZEIGE, fehler_beim_lesen={ANZEIGE: RuntimeError("navigating")})
    assert formular_finden(seite, ANZEIGE) == Fundstelle()
    assert seite.besucht == []


@pytest.mark.parametrize("fehler", [TargetClosedError("zu"), _browser_tot_verpackt()])
def test_lesefehler_auf_der_anzeige_browser_tot_wirft(fehler):
    seite = _Seite({ANZEIGE: _FORMULAR}, ANZEIGE, fehler_beim_lesen={ANZEIGE: fehler})
    with pytest.raises(type(fehler)):
        formular_finden(seite, ANZEIGE)


@pytest.mark.parametrize(
    "ziel",
    [
        "https://www.linkedin.com/jobs/view/1/apply",
        "https://ｌｉｎｋｅｄｉｎ.com/apply",
        "https://www.linkedin。com/apply",
        "https://ſtepstone.de/apply",
        "https://INDEED．com/apply",
    ],
)
def test_kein_sprung_auf_verbotenen_host(ziel):
    seite = _Seite({ANZEIGE: f'<a href="{ziel}">Jetzt bewerben</a>'}, ANZEIGE)
    assert formular_finden(seite, ANZEIGE) == Fundstelle()
    assert seite.besucht == []


def test_sprung_auf_den_ersten_erlaubten_kandidaten():
    html = '<a href="https://de.indeed.com/apply">Jetzt bewerben</a>' + APPLY_LINK
    seite = _Seite({ANZEIGE: html, APPLY: _FORMULAR}, ANZEIGE)
    assert formular_finden(seite, ANZEIGE) == Fundstelle(APPLY, APPLY, "formular")
    assert seite.besucht == [APPLY]
