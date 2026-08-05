import httpx
import pytest

from bewerbung.portal.aufloesen import FormularNichtGefunden, finde_formular

FORMULAR = '<html><body><form><input id="first_name" name="first_name" required></form></body></html>'


def client_mit(seiten: dict[str, str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        schluessel = str(request.url)
        if schluessel not in seiten:
            return httpx.Response(404, text="weg")
        return httpx.Response(200, text=seiten[schluessel], headers={"content-type": "text/html"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_seite_ist_schon_das_formular():
    client = client_mit({"https://boards.greenhouse.io/x/jobs/1": FORMULAR})
    assert finde_formular("https://boards.greenhouse.io/x/jobs/1", client) == (
        "https://boards.greenhouse.io/x/jobs/1"
    )


def test_folgt_dem_bewerbungslink():
    client = client_mit(
        {
            "https://www.get-in-it.de/job/42": (
                '<a href="https://boards.greenhouse.io/x/jobs/1">Jetzt bewerben</a>'
            ),
            "https://boards.greenhouse.io/x/jobs/1": FORMULAR,
        }
    )
    assert finde_formular("https://www.get-in-it.de/job/42", client) == (
        "https://boards.greenhouse.io/x/jobs/1"
    )


def test_erkennt_apply_now_auf_englisch():
    client = client_mit(
        {
            "https://www.example.org/j": '<a href="https://x.jobs.personio.de/job/9">Apply now</a>',
            "https://x.jobs.personio.de/job/9": FORMULAR,
        }
    )
    assert finde_formular("https://www.example.org/j", client) == "https://x.jobs.personio.de/job/9"


def test_haelt_an_statt_zu_raten():
    """Kein Formular, kein Bewerbungslink - dann wird nicht geraten."""
    client = client_mit({"https://www.example.org/j": "<p>Nur Text</p>"})
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://www.example.org/j", client)


def test_endlosschleife_wird_begrenzt():
    seiten = {
        "https://a.example.org/": '<a href="https://b.example.org/">Jetzt bewerben</a>',
        "https://b.example.org/": '<a href="https://a.example.org/">Jetzt bewerben</a>',
    }
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://a.example.org/", client_mit(seiten), max_spruenge=3)


def test_fehlerstatus_fuehrt_zu_klarer_meldung():
    client = client_mit({})
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://www.example.org/weg", client)
