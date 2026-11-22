from urllib.parse import urlsplit

import pytest

from bewerbung.portal import sperre as sperre_modul
from bewerbung.portal.sperre import GesperrteAnfrage, Sperre, an_kontext_haengen

OEFFENTLICH = "93.184.216.34"


@pytest.fixture(autouse=True)
def _kein_echtes_dns(monkeypatch):
    """Kein Test loest echt auf: Der System-Aufloeser wirft, jeder Test reicht einen Fake."""

    def verboten(host):
        raise AssertionError(f"echtes DNS im Test: {host}")

    monkeypatch.setattr(sperre_modul, "_system_aufloeser", verboten)


class _Aufloeser:
    """Fake-DNS: Host -> Adressen; ein fehlender Host wirft wie getaddrinfo."""

    def __init__(self, eintraege=None, standard=(OEFFENTLICH,)):
        self.eintraege = dict(eintraege or {})
        self.standard = standard
        self.gefragt: list[str] = []

    def __call__(self, host):
        self.gefragt.append(host)
        if host in self.eintraege:
            wert = self.eintraege[host]
            if isinstance(wert, Exception):
                raise wert
            return list(wert)
        if self.standard is None:
            raise OSError("Name or service not known")
        return list(self.standard)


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


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1\\@example.com/",  # Browser lesen \ als Pfadtrenner: Host 10.0.0.1
        "http://example.com\\@sales-ui/",
        "https://exämple.com/",  # Nicht-ASCII: Chromium liefert Punycode, sonst stimmt etwas nicht
        "https://ex ample.com/",
        "https://example.com%2e/",
        "https://nas.tail1234.ts.net/",  # Tailscale MagicDNS
        "https://ts.net/",
        "file:///etc/passwd",
        "ftp://10.0.0.1/",
        "gopher://localhost/",
        "chrome://settings/",
    ],
)
def test_weitere_interne_formen(url):
    """R46: `\\` im netloc, unparsebare oder Nicht-ASCII-Hosts, `.ts.net` und unbekannte Schemata
    ohne oeffentlichen Host gelten als intern."""
    s = Sperre()
    assert s.ist_intern(url)
    s.oeffnen()
    assert s.entscheide("GET", url) == "abbrechen"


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
        self.code = None

    def abort(self, code=None):
        self.aufruf = "abort"
        self.code = code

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
    s = Sperre(aufloeser=_Aufloeser())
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
    an_kontext_haengen(k, Sperre(aufloeser=_Aufloeser()))
    r = _Route("DELETE", "https://example.com/x")
    k.routen[0][1](r)
    assert r.aufruf == "abort"


def _haengen(aufloeser, uhr=lambda: 0.0):
    k = _Kontext()
    s = Sperre(aufloeser=aufloeser, uhr=uhr)
    an_kontext_haengen(k, s)
    s.oeffnen()
    return s, k.routen[0][1], k.ws_routen[0][1]


@pytest.mark.parametrize(
    ("adressen", "ergebnis"),
    [
        (["10.0.0.1"], "abort"),
        ([OEFFENTLICH, "10.0.0.1"], "abort"),  # eine nicht-globale Adresse genuegt
        (["100.101.102.103"], "abort"),  # CGNAT / Tailscale
        (["169.254.169.254"], "abort"),  # Link-Local, Cloud-Metadaten
        (["fd12:3456::1"], "abort"),  # ULA
        (["::ffff:127.0.0.1"], "abort"),
        (["kein-ip"], "abort"),  # unlesbare Antwort: fail closed
        ([OEFFENTLICH], "continue"),
        ([OEFFENTLICH, "2606:4700::1111"], "continue"),
    ],
)
def test_routen_handler_prueft_die_aufgeloesten_adressen(adressen, ergebnis):
    """R46: `10.0.0.1.nip.io` ist ein oeffentlicher Name fuer eine interne Adresse. Der Handler
    loest auf und bricht ab, wenn irgendeine Adresse nicht global ist."""
    aufloeser = _Aufloeser({"10.0.0.1.nip.io": adressen})
    s, route_h, ws_h = _haengen(aufloeser)
    r = _Route("GET", "https://10.0.0.1.nip.io/x?a=1")
    route_h(r)
    assert r.aufruf == ergebnis
    assert aufloeser.gefragt == ["10.0.0.1.nip.io"]  # nur der Host, nie Pfad oder Query
    w = _WS("wss://10.0.0.1.nip.io/live")
    ws_h(w)
    assert w.aufruf == ("close" if ergebnis == "abort" else "connect")
    assert s.gesperrte == []  # interne Ziele zaehlen nicht als Sperre-Abbruch


def test_aufloesefehler_bricht_ab_wie_ein_unbekannter_name():
    """Laesst sich der Host nicht aufloesen (Fehler, Zeitueberschreitung), geht nichts raus. Der
    Abbruch lautet `namenotresolved`: Der Worker erkennt so weiter `dns_fehler` (offline)."""
    s, route_h, ws_h = _haengen(_Aufloeser({"weg.example.com": TimeoutError()}, standard=None))
    r = _Route("GET", "https://weg.example.com/")
    route_h(r)
    assert (r.aufruf, r.code) == ("abort", "namenotresolved")
    r = _Route("GET", "https://gibtsnicht.example.org/")
    route_h(r)
    assert (r.aufruf, r.code) == ("abort", "namenotresolved")
    w = _WS("wss://weg.example.com/live")
    ws_h(w)
    assert w.aufruf == "close"


def test_interne_namen_werden_nicht_erst_aufgeloest():
    aufloeser = _Aufloeser()
    _, route_h, _ = _haengen(aufloeser)
    for url in ("https://nas.tail1234.ts.net/", "http://10.0.0.1/", "http://sales-ui:8791/",
                "https://93.184.216.34/"):
        route_h(_Route("GET", url))
    assert aufloeser.gefragt == []  # IP-Literale und interne Namen entscheidet die Form


def test_aufloesung_wird_kurz_gemerkt():
    zeit = [0.0]
    aufloeser = _Aufloeser()
    _, route_h, _ = _haengen(aufloeser, uhr=lambda: zeit[0])
    for _ in range(3):
        route_h(_Route("GET", "https://example.com/a"))
    assert aufloeser.gefragt == ["example.com"]
    zeit[0] += 61
    route_h(_Route("GET", "https://EXAMPLE.com./b"))
    assert aufloeser.gefragt == ["example.com", "example.com"]


def test_aufloesefehler_wird_nur_kurz_gemerkt():
    zeit = [0.0]
    aufloeser = _Aufloeser(standard=None)
    _, route_h, _ = _haengen(aufloeser, uhr=lambda: zeit[0])
    route_h(_Route("GET", "https://example.com/a"))
    route_h(_Route("GET", "https://example.com/a"))
    assert aufloeser.gefragt == ["example.com"]
    zeit[0] += 6
    route_h(_Route("GET", "https://example.com/a"))
    assert aufloeser.gefragt == ["example.com", "example.com"]


def test_warnung_intern_hoechstens_einmal_je_minute_und_host(caplog):
    """Ein DNS-Sinkhole liefert fuer viele Anfragen interne Adressen: Die Warnung kommt je Host
    hoechstens einmal pro Minute (Routen und WebSockets zusammen), abgebrochen wird jedes Mal
    (R63)."""
    import logging

    caplog.set_level(logging.WARNING, logger=sperre_modul.__name__)
    zeit = [0.0]
    aufloeser = _Aufloeser({"sinkhole.example.com": ["0.0.0.0"]})
    _, route_h, ws_h = _haengen(aufloeser, uhr=lambda: zeit[0])

    def warnungen():
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    for _ in range(5):
        r = _Route("GET", "https://sinkhole.example.com/pixel?id=1")
        route_h(r)
        assert r.aufruf == "abort"
    w = _WS("wss://sinkhole.example.com/live")
    ws_h(w)
    assert w.aufruf == "close"
    route_h(_Route("GET", "http://10.0.0.1/"))  # ein anderer Host warnt fuer sich
    assert len(warnungen()) == 2
    assert all("?" not in t and "id=1" not in t for t in warnungen())
    zeit[0] += 59
    route_h(_Route("GET", "https://sinkhole.example.com/a"))
    assert len(warnungen()) == 2
    zeit[0] += 2
    route_h(_Route("GET", "https://sinkhole.example.com/a"))
    assert len(warnungen()) == 3
    assert "sinkhole.example.com" in warnungen()[-1]


def test_festgehaltener_host_gilt_bis_zum_neuen_lauf():
    """Bei der Uebergabe haelt die Sperre die Aufloesung des Formular-Hosts fest (R62): Scheitert
    nach Ablauf des Merkens eine neue Aufloesung, bleibt er `extern`, kein Abbruch bei einem
    spaeteren DNS-Ausfall (R69). Ein neuer Lauf vergisst ihn."""
    zeit = [0.0]
    aufloeser = _Aufloeser()
    s, route_h, _ = _haengen(aufloeser, uhr=lambda: zeit[0])
    assert s.festhalten("https://Jobs.Example.org./stelle?x=1") == "extern"
    aufloeser.eintraege["jobs.example.org"] = OSError("weg")
    zeit[0] += 3600
    r = _Route("POST", "https://jobs.example.org/bewerbung")
    route_h(r)
    assert r.aufruf == "continue"
    assert aufloeser.gefragt == ["jobs.example.org", "jobs.example.org"]
    s.neuer_lauf()
    zeit[0] += 6  # der gemerkte Fehlschlag ist abgelaufen
    assert s.ziel_pruefen("https://jobs.example.org/") == "unaufloesbar"


@pytest.mark.parametrize("fehler", [OSError("weg"), TimeoutError(), []])
def test_festgehaltener_host_ersetzt_nur_eine_gescheiterte_aufloesung(fehler):
    """Zeitueberschreitung, Fehler oder leere Antwort: Der festgehaltene Formular-Host bleibt
    `extern`, auch solange der Fehlschlag gemerkt ist (R69)."""
    zeit = [0.0]
    aufloeser = _Aufloeser()
    s, _, _ = _haengen(aufloeser, uhr=lambda: zeit[0])
    assert s.festhalten("https://jobs.example.org/") == "extern"
    aufloeser.eintraege["jobs.example.org"] = fehler
    zeit[0] += 61
    assert s.ziel_pruefen("https://jobs.example.org/") == "extern"
    zeit[0] += 1  # gemerkter Fehlschlag
    assert s.ziel_pruefen("https://jobs.example.org/") == "extern"
    assert aufloeser.gefragt == ["jobs.example.org", "jobs.example.org"]


def test_frisches_intern_schlaegt_den_festgehaltenen_host():
    """Laeuft das Merken des festgehaltenen Formular-Hosts ab und sagt die neue Aufloesung
    `intern` (DNS-Rebinding), gilt `intern`: Abbruch (R69). Bis dahin bleibt es beim Gemerkten."""
    zeit = [0.0]
    aufloeser = _Aufloeser()
    s, route_h, _ = _haengen(aufloeser, uhr=lambda: zeit[0])
    assert s.festhalten("https://jobs.example.org/") == "extern"
    aufloeser.eintraege["jobs.example.org"] = ["10.0.0.1"]
    zeit[0] += 30
    assert s.ziel_pruefen("https://jobs.example.org/") == "extern"  # noch gemerkt
    zeit[0] += 31
    r = _Route("POST", "https://jobs.example.org/bewerbung")
    route_h(r)
    assert r.aufruf == "abort"
    assert s.ziel_pruefen("https://jobs.example.org/") == "intern"


def test_unaufloesbarer_host_wird_nicht_festgehalten():
    zeit = [0.0]
    aufloeser = _Aufloeser(standard=None)
    s, _, _ = _haengen(aufloeser, uhr=lambda: zeit[0])
    assert s.festhalten("https://jobs.example.org/") == "unaufloesbar"
    aufloeser.standard = (OEFFENTLICH,)
    zeit[0] += 6
    assert s.ziel_pruefen("https://jobs.example.org/") == "extern"


def test_interner_host_wird_festgehalten_wie_er_ist():
    aufloeser = _Aufloeser({"10.0.0.1.nip.io": ["10.0.0.1"]})
    s, _, _ = _haengen(aufloeser)
    assert s.festhalten("https://10.0.0.1.nip.io/") == "intern"
    aufloeser.eintraege["10.0.0.1.nip.io"] = [OEFFENTLICH]
    assert s.ziel_pruefen("https://10.0.0.1.nip.io/") == "intern"


@pytest.mark.parametrize("antwort", [[OEFFENTLICH], OSError("weg")])
def test_laufende_pruefung_ist_sichtbar(antwort):
    """Waehrend der Aufloesung zaehlt `pruefungen_laufen`, danach steht ihr Ende in
    `pruefung_ende`, auch bei einem Fehler (R62: solange ruht keine Absende-Gruppe)."""
    zeit = [10.0]
    waehrend = []

    def aufloeser(host):
        waehrend.append(s.pruefungen_laufen)
        zeit[0] += 4
        if isinstance(antwort, Exception):
            raise antwort
        return antwort

    s = Sperre(uhr=lambda: zeit[0], aufloeser=aufloeser)
    assert (s.pruefungen_laufen, s.pruefung_ende) == (0, float("-inf"))
    s.ziel_pruefen("https://example.com/")
    assert waehrend == [1]
    assert (s.pruefungen_laufen, s.pruefung_ende) == (0, 14.0)
    s.ziel_pruefen("https://example.com/")  # gemerkt: keine neue Pruefung
    assert (waehrend, s.pruefung_ende) == ([1], 14.0)


def test_system_aufloeser_bricht_nach_der_frist_ab(monkeypatch):
    """Der echte Aufloeser laeuft im Thread mit Frist; haengt getaddrinfo, wirft er (fail closed).
    Hier mit einem haengenden Fake statt echtem DNS."""
    import threading

    frei = threading.Event()

    def haengt(*_args, **_kwargs):
        frei.wait(5)
        return []

    monkeypatch.undo()  # den Schutz vor echtem DNS fuer diesen Test aufheben ...
    monkeypatch.setattr(sperre_modul.socket, "getaddrinfo", haengt)  # ... ohne echtes DNS
    monkeypatch.setattr(sperre_modul, "_AUFLOESEN_S", 0.05)
    try:
        with pytest.raises(TimeoutError):
            sperre_modul._system_aufloeser("example.com")
    finally:
        frei.set()


# --- Verbotene Hosts (LinkedIn, StepStone, Indeed) ----------------------------------------------

VERBOTEN_ASCII = (
    "https://linkedin.com/jobs",
    "https://www.linkedin.com/jobs/view/1?trk=x#frag",
    "https://px.ads.linkedin.com/collect?pid=1",  # Unterressource (Insight-Pixel)
    "https://www.stepstone.de/stellenangebote--1.html",
    "https://de.indeed.com/viewjob?jk=1",
    "https://indeed.de/",
    "https://LINKEDIN.COM./x",
    "http://a_b.linkedin.com/x",  # Unterstrich: keine saubere Domain, aber Subdomain
)
VERBOTEN_UNICODE = (
    "https://ｌｉｎｋｅｄｉｎ.com/jobs/1",  # Vollbreite
    "https://www.linkedin。com/x",  # ideographischer Punkt
    "https://ſtepstone.de/x",  # langes s
    "https://INDEED．com/x",  # vollbreiter Punkt
    "https://Ⓛinkedin.com/x",  # eingekreistes L
    "https://linked%69n.com/x",  # Chromium dekodiert Prozentzeichen im Host
)
NICHT_VERBOTEN = (
    "https://linkedin.com.example.org/",
    "https://notlinkedin.com/",
    "https://stepstone.de.example.org/apply",
    "https://indeed.co/",
    "https://example.com/?weiter=linkedin.com",
    "https://example.com/linkedin.com/apply",
    "https://indeed.com@example.com/",  # Nutzer im netloc, Host ist example.com
    "https://boards.greenhouse.io/x",
    "data:text/html,linkedin.com",
    "about:blank",
)


def test_verbotene_hosts_wie_in_der_zentrale():
    """Dieselbe Liste an drei Stellen: Der Worker importiert die Zentrale nicht."""
    from bewerbung.zentrale import anzeige_pruefung, portal_weg

    assert sperre_modul.VERBOTENE_HOSTS == portal_weg.VERBOTENE_HOSTS
    assert sperre_modul.VERBOTENE_HOSTS == anzeige_pruefung.VERBOTENE_HOSTS


@pytest.mark.parametrize("url", VERBOTEN_ASCII + VERBOTEN_UNICODE)
def test_verbotener_host_wird_erkannt_wie_chromium_ihn_anspricht(url):
    assert sperre_modul.verboten(url)


@pytest.mark.parametrize("url", NICHT_VERBOTEN)
def test_andere_hosts_sind_nicht_verboten(url):
    assert not sperre_modul.verboten(url)


@pytest.mark.parametrize(
    "url", ["https://a..linkedin.com/", "https://" + "a" * 64 + ".example.com/"]
)
def test_host_den_idna_nicht_abbildet_gilt_als_verboten(url):
    """Nicht pruefbar heisst: nichts geht raus."""
    assert sperre_modul.verboten(url)


@pytest.mark.parametrize("roh", [urlsplit(u).hostname for u in VERBOTEN_UNICODE[:5]])
def test_host_normal_wie_in_der_zentrale(roh):
    from bewerbung.zentrale import impressum

    assert sperre_modul._host_angesprochen(roh) == impressum._host_normal(roh)


@pytest.mark.parametrize("url", VERBOTEN_ASCII + VERBOTEN_UNICODE)
@pytest.mark.parametrize("methode", ["GET", "HEAD", "OPTIONS", "POST"])
def test_verbotener_host_wird_immer_abgebrochen(url, methode):
    """Auch lesend, auch nach der Freigabe; zaehlt nicht als Sperre-Abbruch von Felix' Daten."""
    s = Sperre()
    assert s.entscheide(methode, url) == "abbrechen"
    s.oeffnen()
    assert s.entscheide(methode, url) == "abbrechen"
    assert s.gesperrte == []


@pytest.mark.parametrize("url", VERBOTEN_ASCII + VERBOTEN_UNICODE)
def test_routen_handler_bricht_verbotene_hosts_ohne_aufloesung_ab(url):
    aufloeser = _Aufloeser()
    k = _Kontext()
    s = Sperre(aufloeser=aufloeser)
    gemeldet = []
    an_kontext_haengen(k, s, bei_sperre=gemeldet.append)
    s.oeffnen()
    route_h, ws_h = k.routen[0][1], k.ws_routen[0][1]
    r = _Route("GET", url)
    route_h(r)
    assert (r.aufruf, r.code) == ("abort", "blockedbyclient")
    w = _WS(url.replace("https://", "wss://", 1).replace("http://", "ws://", 1))
    ws_h(w)
    assert w.aufruf == "close"
    assert aufloeser.gefragt == []  # ein verbotener Name wird nicht einmal aufgeloest
    assert gemeldet == [] and s.gesperrte == []


def test_verbotener_host_im_log_nur_host_und_methode(caplog):
    import logging

    caplog.set_level(logging.DEBUG, logger=sperre_modul.__name__)
    _, route_h, ws_h = _haengen(_Aufloeser())
    route_h(_Route("POST", "https://www.linkedin.com/jobs/apply/42?name=Felix#x"))
    ws_h(_WS("wss://ｌｉｎｋｅｄｉｎ.com/live?token=geheim"))
    texte = [r.getMessage() for r in caplog.records]
    assert any("POST" in t and "www.linkedin.com" in t for t in texte)
    assert any("linkedin.com" in t for t in texte if "POST" not in t)
    for t in texte:
        for geheim in ("/jobs", "apply", "42", "Felix", "name=", "live", "token", "geheim"):
            assert geheim not in t


def test_verbotener_host_meldet_hoechstens_einmal_je_minute_und_host(caplog):
    """Ein Insight-Pixel fragt je Seite mehrmals: INFO je Host hoechstens einmal pro Minute,
    abgebrochen wird jedes Mal."""
    import logging

    caplog.set_level(logging.INFO, logger=sperre_modul.__name__)
    zeit = [0.0]
    _, route_h, _ = _haengen(_Aufloeser(), uhr=lambda: zeit[0])

    def meldungen():
        return [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]

    for _ in range(5):
        r = _Route("GET", "https://px.ads.linkedin.com/collect")
        route_h(r)
        assert r.aufruf == "abort"
    assert len(meldungen()) == 1
    zeit[0] += 61
    route_h(_Route("GET", "https://px.ads.linkedin.com/collect"))
    assert len(meldungen()) == 2
