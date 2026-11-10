from bewerbung.portal.felder import Feld
from bewerbung.portal.portale import (
    COOKIE_JA,
    COOKIE_NEIN,
    cookie_sparsam,
    eindeutige_zuordnung,
    feste_zuordnung,
    felder_aus_seite,
    finde_formular,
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


class _Seite:
    def __init__(self, seiten, url):
        self._seiten = seiten
        self.url = url
        self.besucht: list[str] = []

    def content(self):
        return self._seiten[self.url]

    def goto(self, url):
        self.besucht.append(url)
        self.url = url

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
