import pytest

from bewerbung.portal.sperre import GesperrteAnfrage, Sperre, an_kontext_haengen


def test_vor_freigabe_nur_lesende_anfragen():
    s = Sperre(uhr=lambda: 7.0)
    for m in ("GET", "HEAD", "OPTIONS", "get"):
        assert s.entscheide(m, "https://boards.greenhouse.io/x?a=1") == "weiter"
    assert s.gesperrte == []
    for m in ("POST", "PUT", "PATCH", "DELETE"):
        assert s.entscheide(m, "https://boards.greenhouse.io/apply/x?name=Felix#frag") == "abbrechen"
    assert len(s.gesperrte) == 4
    a = s.gesperrte[0]
    assert a == GesperrteAnfrage("POST", "boards.greenhouse.io", "/apply/x", 7.0)
    for a in s.gesperrte:
        assert "?" not in a.pfad_kurz and "#" not in a.pfad_kurz and "Felix" not in repr(a)


def test_pfad_kurz_ist_begrenzt():
    s = Sperre()
    s.entscheide("POST", "https://example.com/" + "a" * 500)
    assert len(s.gesperrte[0].pfad_kurz) == 120


def test_cloudflare_pruefung_laeuft_durch():
    s = Sperre()
    assert s.entscheide("POST", "https://x.example.com/cdn-cgi/challenge-platform/h/b/flow") == "weiter"
    assert s.entscheide("POST", "https://challenges.cloudflare.com/turnstile/v0/api") == "weiter"
    assert s.entscheide("POST", "http://challenges.cloudflare.com/x") == "abbrechen"
    assert s.entscheide("POST", "https://x.example.com/cdn-cgi/challenge-platform/../apply") == "abbrechen"
    assert s.entscheide("POST", "https://x.example.com/cdn-cgi/other") == "abbrechen"
    assert s.entscheide("POST", "https://challenges.cloudflare.com.evil.example/x") == "abbrechen"


def test_nach_oeffnen_geht_post_raus_nach_erfolg_nicht_mehr():
    s = Sperre()
    assert not s.offen and not s.erfolg
    s.oeffnen()
    assert s.entscheide("POST", "https://example.com/apply") == "weiter"
    s.nach_erfolg()
    assert not s.offen and s.erfolg
    assert s.entscheide("POST", "https://example.com/apply") == "abbrechen"
    s.neuer_lauf()
    assert not s.offen and not s.erfolg and s.gesperrte == []


def test_schliessen():
    s = Sperre()
    s.oeffnen()
    s.schliessen()
    assert s.entscheide("PUT", "https://example.com/") == "abbrechen"


@pytest.mark.parametrize(
    "url",
    [
        "http://sales-ui:8791/x",
        "http://localhost/",
        "ws://172.18.0.5/websockify",
        "http://[::1]/",
        "http://10.0.0.1/",
        "http://169.254.169.254/",
        "http://bewerbung-portal:6080/",
        "https://foo.internal/",
        "http://LOCALHOST./",
        "http://foo.local/",
        "http://nas.lan/",
        "http://router.home.arpa/",
        "http://a.localhost/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:10.1.2.3]/",
        "http://0.0.0.0/",
        "http://[fe80::1]/",
        "http://224.0.0.1/",
        "http://100.64.0.1/",
        "http://2130706433/",
        "http://0x7f.1/",
        "http://127.1/",
        "http://0177.0.0.1/",
        "http:///x",
        "http://[::1/",
        "ftp://10.0.0.1/",
        "http://intern.example.org/",
    ],
)
@pytest.mark.parametrize("methode", ["GET", "POST"])
def test_interne_ziele_immer_gesperrt(url, methode):
    s = Sperre(interne_namen=frozenset({"intern.example.org"}))
    assert s.ist_intern(url) or url.startswith("ftp:")
    assert s.entscheide(methode, url) == "abbrechen"
    s.oeffnen()
    assert s.entscheide(methode, url) == "abbrechen"
    # interne Ziele zaehlen nicht als Sperre-Abbruch
    assert s.gesperrte == []


@pytest.mark.parametrize(
    "url",
    ["https://boards.greenhouse.io/x", "http://93.184.216.34/", "https://[2606:4700::1111]/", "wss://example.com/ws"],
)
def test_externe_ziele_nicht_intern(url):
    assert not Sperre().ist_intern(url)


@pytest.mark.parametrize("url", ["data:text/html,hi", "blob:https://example.com/uuid", "about:blank"])
def test_nicht_netz_schemata(url):
    s = Sperre()
    assert not s.ist_intern(url)
    assert s.entscheide("GET", url) == "weiter"
    assert s.entscheide("POST", url) == "abbrechen"


@pytest.mark.parametrize("url", ["ftp://example.com/x", "file:///etc/passwd", "gopher://example.com/"])
def test_unbekannte_schemata_abbrechen(url):
    s = Sperre()
    s.oeffnen()
    assert s.entscheide("GET", url) == "abbrechen"


def test_kein_oeffnen_nach_erfolg():
    s = Sperre()
    s.nach_erfolg()
    with pytest.raises(ValueError):
        s.oeffnen()


class _Req:
    def __init__(self, methode, url):
        self.method = methode
        self.url = url


class _Route:
    def __init__(self, methode, url):
        self.request = _Req(methode, url)
        self.aufruf = None

    def abort(self):
        self.aufruf = "abort"

    def continue_(self):
        self.aufruf = "continue"


class _WS:
    def __init__(self, url):
        self.url = url
        self.aufruf = None

    def close(self):
        self.aufruf = "close"

    def connect_to_server(self):
        self.aufruf = "connect"


class _Kontext:
    def __init__(self):
        self.routen = []
        self.ws_routen = []

    def route(self, muster, handler):
        self.routen.append((muster, handler))

    def route_web_socket(self, muster, handler):
        self.ws_routen.append((muster, handler))


def test_an_kontext_haengen_mit_fake():
    k = _Kontext()
    s = Sperre()
    gemeldet = []
    an_kontext_haengen(k, s, bei_sperre=gemeldet.append)
    assert [m for m, _ in k.routen] == ["**/*"]
    assert [m for m, _ in k.ws_routen] == ["**/*"]
    route_h = k.routen[0][1]
    ws_h = k.ws_routen[0][1]

    r = _Route("GET", "https://example.com/a")
    route_h(r)
    assert r.aufruf == "continue"

    r = _Route("POST", "https://example.com/apply?x=1")
    route_h(r)
    assert r.aufruf == "abort"
    assert len(gemeldet) == 1 and gemeldet[0].pfad_kurz == "/apply"

    r = _Route("GET", "http://10.0.0.1/")
    route_h(r)
    assert r.aufruf == "abort"
    assert len(gemeldet) == 1  # interne Ziele: kein bei_sperre

    s.oeffnen()
    r = _Route("POST", "https://example.com/apply")
    route_h(r)
    assert r.aufruf == "continue"

    w = _WS("ws://172.18.0.5/websockify")
    ws_h(w)
    assert w.aufruf == "close"
    w = _WS("wss://example.com/live")
    ws_h(w)
    assert w.aufruf == "connect"


def test_an_kontext_haengen_ohne_callback():
    k = _Kontext()
    an_kontext_haengen(k, Sperre())
    r = _Route("DELETE", "https://example.com/x")
    k.routen[0][1](r)
    assert r.aufruf == "abort"
